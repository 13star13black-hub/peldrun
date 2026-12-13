"""Slack Socket Mode client for the bundled connector.

Why Socket Mode
---------------
Socket Mode delivers Events API payloads over an OUTBOUND WebSocket, so
the app needs no public HTTP Request URL, tunnel, or certificate. That
makes it the correct transport for a local-first install.

Protocol (verified against Slack's Socket Mode documentation)
------------------------------------------------------------
1. ``POST apps.connections.open`` with the app-level token (``xapp-``)
   in the Authorization header returns a single-use ``wss://`` URL.
2. Connect to that URL verbatim -- it is already authenticated, so no
   extra query parameters are added.
3. Slack sends ``{"type": "hello", ...}`` once the link is live.
4. Every event arrives wrapped in an envelope::

       {"envelope_id": "...", "type": "events_api",
        "payload": {...}, "accepts_response_payload": false}

   The envelope MUST be acknowledged by echoing ``envelope_id`` back.
   Unacknowledged envelopes are redelivered, which would duplicate work.
5. Slack periodically asks the client to reconnect::

       {"type": "disconnect", "reason": "warning"}            (~10s notice)
       {"type": "disconnect", "reason": "refresh_requested"}
       {"type": "disconnect", "reason": "link_disabled"}      (Socket Mode off)

   ``too_many_websockets`` means the app exceeded the 10-connection cap.

Contract with the connector
---------------------------
``on_event`` receives the RAW inner event payload and must be fast and
synchronous -- it only appends to a buffer. Normalization (which may call
``users.info``) happens later inside the connector's async
``fetch_inbound``. The host-side RPC contract is unchanged: the poller
still pulls on its timer, but the pull is a memory read.

Liveness
--------
Slack answers WebSocket protocol pings, so aiohttp's ``heartbeat`` is used
for zombie detection. There is no application-level heartbeat in Socket
Mode.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any, Callable

import aiohttp

logger = logging.getLogger(
    "omweb.automation.connectors.bundled.slack.socket_mode"
)

_API_BASE = "https://slack.com/api"

# Disconnect reasons that must NOT be retried: retrying cannot succeed
# until a human changes the app configuration.
_FATAL_DISCONNECT_REASONS = frozenset({"link_disabled", "socket_mode_disabled"})

# apps.connections.open errors that indicate a permanent credential or
# configuration problem rather than a transient outage.
_FATAL_API_ERRORS = frozenset(
    {
        "invalid_auth",
        "not_authed",
        "token_revoked",
        "token_expired",
        "account_inactive",
        "not_allowed_token_type",
        "missing_scope",
        "invalid_arguments",
    }
)

_BACKOFF_START_SECONDS = 1.0
_BACKOFF_MAX_SECONDS = 60.0
_TOO_MANY_SOCKETS_BACKOFF_SECONDS = 60.0
_WS_HEARTBEAT_SECONDS = 30.0

# Envelope types that carry an Events API / interactivity payload. Only
# events_api is consumed today; the others are acknowledged and ignored
# so a future Slack addition never stalls the socket.
_ACKED_ENVELOPE_TYPES = frozenset(
    {"events_api", "interactive", "slash_commands"}
)


class SocketModeFatalError(Exception):
    """Unrecoverable Socket Mode condition -- stop, do not retry."""


class SlackSocketModeClient:
    """Maintains one Socket Mode link and emits raw event payloads."""

    def __init__(
        self,
        *,
        app_token: str,
        on_event: Callable[[dict[str, Any]], None],
    ) -> None:
        self._app_token = app_token
        self._on_event = on_event

        self._task: asyncio.Task[None] | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None

        self._stopping = False
        self._connected = False
        self._fatal: str | None = None
        self._events_received = 0
        self._envelopes_acked = 0
        self._reconnects = 0
        self._app_id: str | None = None
        self._num_connections: int | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Spawn the background link task (idempotent)."""
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(
            self._run(), name="slack-socket-mode"
        )

    async def stop(self) -> None:
        """Close the link and release the HTTP pool."""
        self._stopping = True
        if self._ws is not None:
            try:
                await self._ws.close(code=1000)
            except Exception:
                pass
            self._ws = None
        await self._cancel_task(self._task)
        self._task = None
        if self._session is not None:
            await self._session.close()
            self._session = None
        self._connected = False

    def status(self) -> dict[str, Any]:
        """Diagnostics surfaced through ``fetch_inbound`` and ``health``."""
        return {
            "connected": self._connected,
            "app_id": self._app_id,
            "num_connections": self._num_connections,
            "events_received": self._events_received,
            "envelopes_acked": self._envelopes_acked,
            "reconnects": self._reconnects,
            "fatal_error": self._fatal,
        }

    @staticmethod
    async def _cancel_task(task: asyncio.Task[None] | None) -> None:
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Link supervisor
    # ------------------------------------------------------------------

    async def _run(self) -> None:
        backoff = _BACKOFF_START_SECONDS
        self._session = aiohttp.ClientSession()
        try:
            while not self._stopping:
                established = False
                next_delay: float | None = None
                try:
                    established, next_delay = await self._connect_once()
                except SocketModeFatalError as exc:
                    self._fatal = str(exc)
                    logger.error(
                        "slack.socket_mode.fatal",
                        extra={"reason": str(exc)},
                    )
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "slack.socket_mode.link_error",
                        extra={"error": str(exc)},
                    )
                finally:
                    self._connected = False
                    self._ws = None

                if self._stopping or self._fatal:
                    break

                self._reconnects += 1
                if established:
                    backoff = _BACKOFF_START_SECONDS
                delay = (
                    next_delay
                    if next_delay is not None
                    else backoff + random.uniform(0.0, 1.0)
                )
                await asyncio.sleep(delay)
                backoff = min(backoff * 2.0, _BACKOFF_MAX_SECONDS)
        finally:
            if self._session is not None:
                await self._session.close()
                self._session = None

    async def _connect_once(self) -> tuple[bool, float | None]:
        """Run one socket lifetime.

        Returns ``(reached_hello, explicit_next_delay)``. The delay is
        set only for conditions where Slack asks for a specific pause.
        """
        if self._session is None:
            raise RuntimeError("socket mode session was not created")

        url = await self._open_connection()
        established = False
        next_delay: float | None = None

        async with self._session.ws_connect(
            url,
            max_msg_size=0,
            heartbeat=_WS_HEARTBEAT_SECONDS,
        ) as ws:
            self._ws = ws
            async for frame in ws:
                if frame.type is aiohttp.WSMsgType.TEXT:
                    message = self._decode(frame.data)
                elif frame.type is aiohttp.WSMsgType.BINARY:
                    message = self._decode(frame.data)
                else:
                    # ERROR / CLOSING / CLOSED end this lifetime.
                    break
                if message is None:
                    continue

                kind = message.get("type")

                if kind == "hello":
                    info = message.get("connection_info")
                    if isinstance(info, dict):
                        self._app_id = str(info.get("app_id") or "") or None
                    num = message.get("num_connections")
                    self._num_connections = (
                        int(num) if isinstance(num, int) else None
                    )
                    self._connected = True
                    established = True
                    logger.info(
                        "slack.socket_mode.hello",
                        extra={
                            "app_id": self._app_id,
                            "num_connections": self._num_connections,
                        },
                    )
                    continue

                if kind == "disconnect":
                    reason = str(message.get("reason") or "unknown")
                    if reason in _FATAL_DISCONNECT_REASONS:
                        self._fatal = f"disconnect_{reason}"
                        logger.error(
                            "slack.socket_mode.fatal_disconnect",
                            extra={"reason": reason},
                        )
                        return established, None
                    if reason == "too_many_websockets":
                        # Another process holds the app's sockets. Back
                        # off hard instead of hammering the 10-slot cap.
                        next_delay = _TOO_MANY_SOCKETS_BACKOFF_SECONDS
                    logger.info(
                        "slack.socket_mode.disconnect",
                        extra={"reason": reason},
                    )
                    # "warning" is only a heads-up; the real close
                    # follows. Reconnecting immediately is safe because
                    # apps.connections.open issues a fresh ticket.
                    try:
                        await ws.close(code=4000)
                    except Exception:
                        pass
                    break

                envelope_id = message.get("envelope_id")
                if isinstance(envelope_id, str) and envelope_id:
                    # Acknowledge FIRST. Redelivery of an unacked
                    # envelope would duplicate the inbound message.
                    await self._ack(ws, envelope_id)
                    self._envelopes_acked += 1

                if kind not in _ACKED_ENVELOPE_TYPES:
                    continue
                if kind != "events_api":
                    continue

                payload = message.get("payload")
                if not isinstance(payload, dict):
                    continue
                event = payload.get("event")
                if not isinstance(event, dict):
                    continue
                self._events_received += 1
                try:
                    self._on_event(event)
                except Exception as exc:
                    logger.warning(
                        "slack.socket_mode.on_event_failed",
                        extra={"error": str(exc)},
                    )

        return established, next_delay

    async def _open_connection(self) -> str:
        """Exchange the app-level token for a single-use WSS URL."""
        if self._session is None:
            raise RuntimeError("socket mode session was not created")
        try:
            async with self._session.post(
                f"{_API_BASE}/apps.connections.open",
                headers={
                    "Authorization": f"Bearer {self._app_token}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                timeout=aiohttp.ClientTimeout(total=20),
            ) as response:
                body = await response.json(content_type=None)
        except Exception as exc:
            raise RuntimeError(
                f"apps.connections.open transport failure: {exc}"
            ) from exc

        if not isinstance(body, dict):
            raise RuntimeError("apps.connections.open returned a non-object")
        if not body.get("ok"):
            error = str(body.get("error") or "unknown_error")
            if error in _FATAL_API_ERRORS:
                raise SocketModeFatalError(
                    f"apps.connections.open rejected: {error}. Check the "
                    "app-level token (xapp-), its connections:write scope, "
                    "and that Socket Mode is enabled."
                )
            raise RuntimeError(f"apps.connections.open failed: {error}")
        url = body.get("url")
        if not isinstance(url, str) or not url.startswith("wss://"):
            raise RuntimeError("apps.connections.open returned no wss url")
        return url

    @staticmethod
    async def _ack(
        ws: aiohttp.ClientWebSocketResponse, envelope_id: str
    ) -> None:
        await ws.send_str(
            json.dumps(
                {"envelope_id": envelope_id},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )

    @staticmethod
    def _decode(raw: Any) -> dict[str, Any] | None:
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            parsed = json.loads(raw)
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None


__all__ = ["SlackSocketModeClient", "SocketModeFatalError"]