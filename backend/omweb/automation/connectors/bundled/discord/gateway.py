"""Discord Gateway (WebSocket) client for the bundled connector.

Why Gateway and not webhooks
----------------------------
Discord's HTTP "Webhook Events" catalogue does NOT include
``MESSAGE_CREATE`` for regular guild channels -- it covers application
lifecycle, entitlements, and Social SDK lobby / game-DM messages only.
Reading ordinary channel messages therefore requires a Gateway
WebSocket connection.

Gateway is also the better fit for a local-first product: the socket is
OUTBOUND, so no public HTTPS endpoint, tunnel, or certificate is needed.

Contract with the connector
---------------------------
This client owns one background asyncio task. It hands raw
``MESSAGE_CREATE`` payloads to a callback; the connector normalizes and
buffers them. The host-side RPC contract is unchanged -- the poller
still pulls on its timer, but the pull is now a memory read instead of a
REST round-trip.

Protocol summary (Discord API v10)
----------------------------------
* op 10 HELLO           -> heartbeat_interval in milliseconds
* op 1  HEARTBEAT       -> we send the last sequence; Discord may also
                           request one, which we answer immediately
* op 11 HEARTBEAT_ACK   -> clears the pending-ack flag
* op 2  IDENTIFY        -> starts a fresh session
* op 6  RESUME          -> replays missed events, ends with RESUMED
* op 7  RECONNECT       -> Discord asks us to reconnect and resume
* op 9  INVALID_SESSION -> d=True is resumable, d=False must re-identify
* op 0  DISPATCH        -> carries ``s`` (sequence) and ``t`` (name)

The first heartbeat is delayed by ``interval * jitter`` (jitter in
[0, 1)) so a mass reconnect does not stampede the Gateway.

A missing heartbeat ACK means the socket is a zombie. We close with a
code other than 1000/1001 so the session stays resumable.

Fatal close codes are never retried. Hammering 4004 (bad token) or 4014
(disallowed intents) burns the 1000 IDENTIFY / 24h budget, and exhausting
that budget makes Discord RESET the bot token.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections import deque
from typing import Any, Callable

import aiohttp

logger = logging.getLogger(
    "omweb.automation.connectors.bundled.discord.gateway"
)

_API_BASE = "https://discord.com/api/v10"
_GATEWAY_QUERY = "?v=10&encoding=json"

# Gateway opcodes.
OP_DISPATCH = 0
OP_HEARTBEAT = 1
OP_IDENTIFY = 2
OP_RESUME = 6
OP_RECONNECT = 7
OP_INVALID_SESSION = 9
OP_HELLO = 10
OP_HEARTBEAT_ACK = 11

# Intent bitflags. MESSAGE_CONTENT is privileged and must also be
# toggled on in the Developer Portal, otherwise Discord closes with
# 4014. GUILDS is included so channel/thread metadata stays available.
INTENT_GUILDS = 1 << 0
INTENT_GUILD_MESSAGES = 1 << 9
INTENT_DIRECT_MESSAGES = 1 << 12
INTENT_MESSAGE_CONTENT = 1 << 15
DEFAULT_INTENTS = (
    INTENT_GUILDS
    | INTENT_GUILD_MESSAGES
    | INTENT_DIRECT_MESSAGES
    | INTENT_MESSAGE_CONTENT
)

# Close codes that must never trigger a retry:
#   4004 authentication failed        4010 invalid shard
#   4011 sharding required            4012 invalid API version
#   4013 invalid intents              4014 disallowed intents
FATAL_CLOSE_CODES = frozenset({4004, 4010, 4011, 4012, 4013, 4014})

# Stay below Discord's hard 1000 IDENTIFY / 24h cap. RESUME does not
# count against it, so a healthy connection never comes close.
_MAX_IDENTIFIES_PER_DAY = 900
_IDENTIFY_WINDOW_SECONDS = 86_400.0

_BACKOFF_START_SECONDS = 1.0
_BACKOFF_MAX_SECONDS = 60.0
_MAX_OUTBOUND_PAYLOAD_BYTES = 4096


class GatewayFatalError(Exception):
    """Unrecoverable Gateway condition -- stop, do not retry."""


class DiscordGatewayClient:
    """Maintains one Gateway session and emits MESSAGE_CREATE payloads."""

    def __init__(
        self,
        *,
        token: str,
        on_message: Callable[[dict[str, Any]], None],
        intents: int = DEFAULT_INTENTS,
    ) -> None:
        self._token = token
        self._on_message = on_message
        self._intents = intents

        self._task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None

        # Cached connection state. ``_gateway_url`` comes from
        # GET /gateway/bot; ``_resume_url`` and ``_session_id`` come
        # from READY and are required to resume without re-identifying.
        self._gateway_url: str | None = None
        self._resume_url: str | None = None
        self._session_id: str | None = None
        self._seq: int | None = None

        self._heartbeat_interval = 41.25
        self._ack_pending = False
        self._stopping = False
        self._connected = False
        self._fatal: str | None = None
        self._events_received = 0
        self._identify_times: deque[float] = deque()

        self.bot_user_id: str | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Spawn the background session task (idempotent)."""
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(
            self._run(), name="discord-gateway"
        )

    async def stop(self) -> None:
        """Tear down the session, heartbeat, and HTTP pool."""
        self._stopping = True
        await self._cancel_task(self._heartbeat_task)
        self._heartbeat_task = None
        if self._ws is not None:
            try:
                # 1000 invalidates the session on purpose: shutdown is
                # a deliberate stop, not a transient disconnect.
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
        """Diagnostics surfaced through ``fetch_inbound`` / ``health``."""
        return {
            "connected": self._connected,
            "session_active": self._session_id is not None,
            "events_received": self._events_received,
            "identifies_last_24h": len(self._identify_times),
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
    # Session supervisor
    # ------------------------------------------------------------------

    async def _run(self) -> None:
        backoff = _BACKOFF_START_SECONDS
        self._session = aiohttp.ClientSession()
        try:
            while not self._stopping:
                established = False
                try:
                    established = await self._connect_once()
                except GatewayFatalError as exc:
                    self._fatal = str(exc)
                    logger.error(
                        "discord.gateway.fatal",
                        extra={"reason": str(exc)},
                    )
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "discord.gateway.session_error",
                        extra={"error": str(exc)},
                    )
                finally:
                    await self._cancel_task(self._heartbeat_task)
                    self._heartbeat_task = None
                    self._connected = False
                    self._ws = None

                if self._stopping or self._fatal:
                    break
                # A session that reached READY/RESUMED was healthy, so
                # the next reconnect starts from the short delay again.
                if established:
                    backoff = _BACKOFF_START_SECONDS
                await asyncio.sleep(backoff + random.uniform(0.0, 1.0))
                backoff = min(backoff * 2.0, _BACKOFF_MAX_SECONDS)
        finally:
            if self._session is not None:
                await self._session.close()
                self._session = None

    async def _connect_once(self) -> bool:
        """Run one socket lifetime. Returns True once READY/RESUMED."""
        if self._session is None:
            raise RuntimeError("gateway session was not created")

        url = await self._pick_url()
        established = False

        async with self._session.ws_connect(
            url + _GATEWAY_QUERY,
            max_msg_size=0,
        ) as ws:
            self._ws = ws

            hello = await self._recv_json(ws)
            if not isinstance(hello, dict) or hello.get("op") != OP_HELLO:
                raise RuntimeError("expected HELLO as the first frame")
            interval_ms = (hello.get("d") or {}).get(
                "heartbeat_interval", 41_250
            )
            self._heartbeat_interval = max(
                float(interval_ms) / 1000.0, 1.0
            )
            self._ack_pending = False
            self._heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(ws), name="discord-gateway-heartbeat"
            )

            if self._can_resume():
                await self._send(
                    ws,
                    OP_RESUME,
                    {
                        "token": self._token,
                        "session_id": self._session_id,
                        "seq": self._seq,
                    },
                )
            else:
                self._guard_identify_budget()
                await self._send(
                    ws,
                    OP_IDENTIFY,
                    {
                        "token": self._token,
                        "intents": self._intents,
                        "properties": {
                            "os": "linux",
                            "browser": "peldrun",
                            "device": "peldrun",
                        },
                    },
                )

            async for frame in ws:
                if frame.type is aiohttp.WSMsgType.TEXT:
                    payload = self._decode(frame.data)
                elif frame.type is aiohttp.WSMsgType.BINARY:
                    payload = self._decode(frame.data)
                else:
                    # ERROR / CLOSING / CLOSED end this socket lifetime.
                    break
                if payload is None:
                    continue

                op = payload.get("op")
                seq = payload.get("s")
                if op == OP_DISPATCH and isinstance(seq, int):
                    self._seq = seq

                if op == OP_HEARTBEAT_ACK:
                    self._ack_pending = False
                    continue
                if op == OP_HEARTBEAT:
                    # Discord asked for an out-of-band heartbeat.
                    await self._send(ws, OP_HEARTBEAT, self._seq)
                    continue
                if op == OP_RECONNECT:
                    logger.info("discord.gateway.reconnect_requested")
                    await ws.close(code=4000)
                    break
                if op == OP_INVALID_SESSION:
                    resumable = payload.get("d") is True
                    if not resumable:
                        self._session_id = None
                        self._resume_url = None
                        self._seq = None
                    logger.warning(
                        "discord.gateway.invalid_session",
                        extra={"resumable": resumable},
                    )
                    await ws.close(code=4000)
                    # Discord requires a 1-5 s pause before re-identify.
                    await asyncio.sleep(random.uniform(1.0, 5.0))
                    break
                if op != OP_DISPATCH:
                    continue

                name = payload.get("t")
                data = payload.get("d")
                if name == "READY" and isinstance(data, dict):
                    self._session_id = data.get("session_id")
                    self._resume_url = data.get("resume_gateway_url")
                    user = data.get("user")
                    if isinstance(user, dict) and user.get("id"):
                        self.bot_user_id = str(user["id"])
                    self._connected = True
                    established = True
                    logger.info(
                        "discord.gateway.ready",
                        extra={"bot_user_id": self.bot_user_id},
                    )
                    continue
                if name == "RESUMED":
                    self._connected = True
                    established = True
                    logger.info("discord.gateway.resumed")
                    continue
                if name == "MESSAGE_CREATE" and isinstance(data, dict):
                    self._events_received += 1
                    try:
                        self._on_message(data)
                    except Exception as exc:
                        logger.warning(
                            "discord.gateway.on_message_failed",
                            extra={"error": str(exc)},
                        )

            close_code = ws.close_code
            if close_code in FATAL_CLOSE_CODES:
                self._fatal = f"gateway_close_{close_code}"
                logger.error(
                    "discord.gateway.fatal_close_code",
                    extra={"close_code": close_code},
                )

        return established

    # ------------------------------------------------------------------
    # Heartbeat
    # ------------------------------------------------------------------

    async def _heartbeat_loop(
        self, ws: aiohttp.ClientWebSocketResponse
    ) -> None:
        # Jittered first beat, then a fixed cadence.
        await asyncio.sleep(
            self._heartbeat_interval * random.random()
        )
        while not self._stopping:
            if self._ack_pending:
                # No ACK since the previous beat: zombied connection.
                # Close with a non-1000/1001 code to keep the session
                # resumable, then let the supervisor reconnect.
                logger.warning("discord.gateway.zombie_connection")
                try:
                    await ws.close(code=4000)
                except Exception:
                    pass
                return
            await self._send(ws, OP_HEARTBEAT, self._seq)
            self._ack_pending = True
            await asyncio.sleep(self._heartbeat_interval)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _can_resume(self) -> bool:
        return bool(self._session_id and self._resume_url)

    async def _pick_url(self) -> str:
        if self._can_resume() and self._resume_url:
            return self._resume_url
        if self._gateway_url:
            return self._gateway_url
        if self._session is None:
            raise RuntimeError("gateway session was not created")
        async with self._session.get(
            f"{_API_BASE}/gateway/bot",
            headers={"Authorization": f"Bot {self._token}"},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as response:
            body = await response.json()
        if not isinstance(body, dict) or not body.get("url"):
            raise GatewayFatalError(
                "GET /gateway/bot returned no url -- check the bot token"
            )
        self._gateway_url = str(body["url"])
        return self._gateway_url

    def _guard_identify_budget(self) -> None:
        now = time.monotonic()
        while (
            self._identify_times
            and now - self._identify_times[0] > _IDENTIFY_WINDOW_SECONDS
        ):
            self._identify_times.popleft()
        if len(self._identify_times) >= _MAX_IDENTIFIES_PER_DAY:
            raise GatewayFatalError(
                "identify_budget_exhausted -- stopping to protect the "
                "bot token from a forced reset"
            )
        self._identify_times.append(now)

    @staticmethod
    async def _send(
        ws: aiohttp.ClientWebSocketResponse, op: int, data: Any
    ) -> None:
        payload = json.dumps(
            {"op": op, "d": data},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(payload.encode("utf-8")) > _MAX_OUTBOUND_PAYLOAD_BYTES:
            raise RuntimeError(
                "gateway payload exceeds 4096 bytes (close code 4002)"
            )
        await ws.send_str(payload)

    @staticmethod
    def _decode(raw: Any) -> dict[str, Any] | None:
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            parsed = json.loads(raw)
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    async def _recv_json(
        ws: aiohttp.ClientWebSocketResponse,
    ) -> dict[str, Any] | None:
        frame = await ws.receive()
        if frame.type not in (
            aiohttp.WSMsgType.TEXT,
            aiohttp.WSMsgType.BINARY,
        ):
            return None
        return DiscordGatewayClient._decode(frame.data)


__all__ = [
    "DEFAULT_INTENTS",
    "DiscordGatewayClient",
    "GatewayFatalError",
]
