"""Bundled Slack connector -- Socket Mode first, REST polling fallback.

The connector is a self-contained class that the SDK runner instantiates
with no arguments. All configuration arrives via the ``initialize`` RPC
after the child process starts.

Design notes
------------

1. **Socket Mode is the default inbound transport.** It is an outbound
   WebSocket, so a local install needs no public URL, tunnel, or
   certificate. ``mode: "polling"`` falls back to ``conversations.history``
   for networks that block outbound WebSockets.

2. **The host contract does not change.** The socket task buffers RAW
   events; ``fetch_inbound`` drains and normalizes them. Normalization is
   async because a display name may require ``users.info`` -- doing it in
   the socket callback would block the event loop.

3. **``external_message_id`` is ``"<channel>:<ts>"``.** Slack's ``ts`` is
   unique only WITHIN a channel, while the inbox dedup key is
   ``(connection_id, external_event_id)``. Prefixing the channel makes the
   id globally unique and prevents cross-channel collisions.

4. **``thread_key`` is the channel id**, so a reply node can route back to
   the originating conversation without any manual configuration.

5. **The bot never ingests its own replies.** ``auth.test`` resolves the
   bot's user id and bot id before any inbound can arrive. Other bots are
   ignored by default too, which prevents two automations from looping
   against each other.

6. **Long replies are chunked.** Slack advises keeping ``text`` at or
   below 4,000 characters and truncates beyond 40,000. The connector
   splits on line/word boundaries and threads the continuation under the
   first chunk so a long answer stays readable.

7. **Rate limits surface as error codes, never sleeps.** A 429 becomes
   ``error_code="rate_limited"`` with the server's ``Retry-After`` in the
   message; the outbox worker owns the retry decision.

8. **Configuration shape.**

       {
         "bot_token": "xoxb-...",        required (secret)
         "app_token": "xapp-...",        required for socket mode (secret)
         "mode": "socket",               optional: "socket" | "polling"
         "channel_ids": ["C123"],        optional allowlist
         "ignore_other_bots": true,      optional
         "chunk_chars": 3500             optional
       }
"""

from __future__ import annotations

import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any

import httpx

from omweb.automation.connectors.bundled.slack.socket_mode import (
    SlackSocketModeClient,
)

logger = logging.getLogger(
    "omweb.automation.connectors.bundled.slack"
)

_API_BASE = "https://slack.com/api"
_HTTP_TIMEOUT_SECONDS = 30
_MAX_FETCH_LIMIT = 100

_BUFFER_MAX_EVENTS = 5000
_SEEN_ID_WINDOW = 10_000
_USER_CACHE_MAX = 500

_DEFAULT_CHUNK_CHARS = 3500
_MIN_CHUNK_CHARS = 500
_MAX_CHUNK_CHARS = 3900

# Message subtypes that represent a real, new user utterance. Everything
# else (edits, deletes, joins, bot chatter) is not a new inbound message.
_ACCEPTED_SUBTYPES = frozenset({"", "thread_broadcast", "file_share"})


class SlackConnector:
    """Slack bot connector with Socket Mode and polling transports."""

    def __init__(self) -> None:
        self._bot_token: str | None = None
        self._app_token: str | None = None
        self._bot_user_id: str | None = None
        self._bot_id: str | None = None
        self._team_id: str | None = None
        self._client: httpx.AsyncClient | None = None
        self._mode = "socket"
        self._ignore_other_bots = True
        self._chunk_chars = _DEFAULT_CHUNK_CHARS

        self._watch_channels: list[str] = []
        self._watch_set: set[str] = set()

        # Raw inbound events awaiting normalization, plus a bounded dedup
        # window. The host also dedups, so this is belt-and-suspenders
        # against Slack envelope redelivery.
        self._buffer: deque[dict[str, Any]] = deque(maxlen=_BUFFER_MAX_EVENTS)
        self._seen_order: deque[str] = deque(maxlen=_SEEN_ID_WINDOW)
        self._seen_ids: set[str] = set()
        self._dropped = 0
        self._socket: SlackSocketModeClient | None = None

        self._channel_cursors: dict[str, str] = {}
        self._user_names: dict[str, str] = {}
        self._offset = ""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self, config: dict[str, Any]) -> None:
        """Read credentials and transport settings, then start inbound."""
        token = config.get("bot_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("initialize requires a non-empty 'bot_token'")
        self._bot_token = token.strip()

        app_token = config.get("app_token")
        self._app_token = (
            app_token.strip()
            if isinstance(app_token, str) and app_token.strip()
            else None
        )

        raw_mode = config.get("mode", "socket")
        mode = (
            str(raw_mode).strip().lower()
            if isinstance(raw_mode, str) and raw_mode.strip()
            else "socket"
        )
        # "gateway" is accepted as an alias so a connection copied from a
        # Discord-style config still selects the socket transport.
        self._mode = "polling" if mode == "polling" else "socket"

        if self._mode == "socket" and not self._app_token:
            raise ValueError(
                "socket mode requires an 'app_token' (xapp-) with the "
                "connections:write scope. Add it in the connection's "
                "Secrets panel, or set mode='polling'."
            )

        raw_ignore = config.get("ignore_other_bots", True)
        self._ignore_other_bots = (
            raw_ignore if isinstance(raw_ignore, bool) else True
        )

        raw_chunk = config.get("chunk_chars", _DEFAULT_CHUNK_CHARS)
        if isinstance(raw_chunk, int) and _MIN_CHUNK_CHARS <= raw_chunk <= _MAX_CHUNK_CHARS:
            self._chunk_chars = raw_chunk
        else:
            self._chunk_chars = _DEFAULT_CHUNK_CHARS

        raw_channels = config.get("channel_ids")
        if raw_channels is None:
            single = config.get("channel_id")
            raw_channels = [single] if single else []
        if isinstance(raw_channels, (str, int)):
            raw_channels = [raw_channels]
        if not isinstance(raw_channels, list):
            raw_channels = []
        self._watch_channels = [
            str(c).strip()
            for c in raw_channels
            if isinstance(c, (str, int)) and str(c).strip()
        ]
        self._watch_set = set(self._watch_channels)
        self._channel_cursors = {ch: "" for ch in self._watch_channels}

        if self._client is not None:
            await self._client.aclose()
        self._client = httpx.AsyncClient(
            timeout=_HTTP_TIMEOUT_SECONDS,
            headers={
                "Authorization": f"Bearer {self._bot_token}",
                "Content-Type": "application/json; charset=utf-8",
            },
        )

        # Resolve our own identity BEFORE inbound can arrive, so the very
        # first reply the bot posts is already filtered out.
        await self._resolve_bot_identity()

        if self._mode != "socket":
            logger.info(
                "slack.connector.polling_mode",
                extra={"watch_channels": len(self._watch_channels)},
            )
            return

        self._socket = SlackSocketModeClient(
            app_token=self._app_token or "",
            on_event=self._buffer_event,
        )
        self._socket.start()
        logger.info(
            "slack.connector.socket_mode_started",
            extra={
                "bot_user_id": self._bot_user_id,
                "allowlist_channels": len(self._watch_channels),
            },
        )

    async def _resolve_bot_identity(self) -> None:
        if self._client is None:
            return
        try:
            response = await self._client.post(f"{_API_BASE}/auth.test")
            body = response.json()
        except Exception as exc:
            logger.warning(
                "slack.connector.auth_test_failed",
                extra={"error": str(exc)},
            )
            return
        if not isinstance(body, dict) or not body.get("ok"):
            logger.warning(
                "slack.connector.auth_test_rejected",
                extra={
                    "error": (
                        body.get("error") if isinstance(body, dict) else None
                    )
                },
            )
            return
        self._bot_user_id = str(body.get("user_id") or "") or None
        self._bot_id = str(body.get("bot_id") or "") or None
        self._team_id = str(body.get("team_id") or "") or None

    async def health(self) -> dict[str, Any]:
        """Verify the bot token and report Socket Mode state."""
        if self._client is None or not self._bot_token:
            return {"ok": False, "error_code": "not_initialized"}
        try:
            response = await self._client.post(f"{_API_BASE}/auth.test")
            body = response.json()
        except Exception as exc:
            return {
                "ok": False,
                "error_code": "network_error",
                "error_message": str(exc),
            }
        if not isinstance(body, dict):
            return {"ok": False, "error_code": "malformed_response"}
        if not body.get("ok"):
            return {
                "ok": False,
                "error_code": str(body.get("error") or "unknown"),
                "error_message": "auth.test rejected the bot token",
            }

        result: dict[str, Any] = {
            "ok": True,
            "mode": self._mode,
            "team": body.get("team"),
            "bot_user_id": body.get("user_id"),
        }
        if self._socket is not None:
            status = self._socket.status()
            result["socket_mode"] = status
            if status.get("fatal_error"):
                return {
                    "ok": False,
                    "error_code": str(status["fatal_error"]),
                    "error_message": (
                        "Socket Mode stopped permanently. Check the "
                        "app-level token, its connections:write scope, "
                        "and that Socket Mode is enabled in app settings."
                    ),
                    "socket_mode": status,
                }
        return result

    async def shutdown(self) -> None:
        if self._socket is not None:
            await self._socket.stop()
            self._socket = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # Outbound
    # ------------------------------------------------------------------

    async def send(self, params: dict[str, Any]) -> dict[str, Any]:
        """Post one message, chunking long text into a single thread."""
        if self._client is None or not self._bot_token:
            return {
                "error_code": "not_initialized",
                "error_message": "connector was not initialized",
            }

        payload = params.get("payload") or {}
        if not isinstance(payload, dict):
            return {
                "error_code": "invalid_payload",
                "error_message": "payload must be an object",
            }
        channel = payload.get("channel") or payload.get("channel_id")
        text = payload.get("text")
        if not isinstance(channel, (str, int)) or not str(channel).strip():
            return {
                "error_code": "invalid_payload",
                "error_message": "channel is required",
            }
        if not isinstance(text, str) or not text.strip():
            return {
                "error_code": "invalid_payload",
                "error_message": "text is required",
            }

        channel = str(channel).strip()
        thread_ts = payload.get("thread_ts")
        thread_ts = (
            str(thread_ts).strip()
            if isinstance(thread_ts, (str, int)) and str(thread_ts).strip()
            else None
        )
        unfurl = bool(payload.get("unfurl_links", False))

        chunks = self._split_text(text, self._chunk_chars)
        first_ts: str | None = None
        posted_channel = channel

        for index, part in enumerate(chunks):
            body: dict[str, Any] = {
                "channel": channel,
                "text": part,
                "mrkdwn": True,
                "unfurl_links": unfurl,
                "unfurl_media": unfurl,
            }
            # Continuation chunks thread under the first one so a long
            # answer does not flood the channel timeline.
            parent = thread_ts if index == 0 else (thread_ts or first_ts)
            if parent:
                body["thread_ts"] = parent

            try:
                response = await self._client.post(
                    f"{_API_BASE}/chat.postMessage", json=body
                )
            except Exception as exc:
                return {
                    "error_code": "network_error",
                    "error_message": str(exc),
                }

            outcome = self._interpret_send_response(response)
            if outcome.get("error_code"):
                if first_ts:
                    outcome["partial_external_message_id"] = (
                        f"{posted_channel}:{first_ts}"
                    )
                    outcome["chunks_sent"] = index
                return outcome

            if index == 0:
                first_ts = outcome.get("ts")
                posted_channel = outcome.get("channel") or channel
                if not first_ts:
                    return {
                        "error_code": "malformed_response",
                        "error_message": "chat.postMessage returned no ts",
                    }

        return {
            "external_message_id": f"{posted_channel}:{first_ts}",
            "chunk_count": len(chunks),
        }

    @staticmethod
    def _split_text(text: str, limit: int) -> list[str]:
        """Split on paragraph/line/word boundaries, never mid-word."""
        if len(text) <= limit:
            return [text]
        parts: list[str] = []
        rest = text
        floor = limit // 2
        while len(rest) > limit:
            cut = rest.rfind("\n", 0, limit)
            if cut < floor:
                cut = rest.rfind(" ", 0, limit)
            if cut < floor:
                cut = limit
            head = rest[:cut].rstrip()
            if head:
                parts.append(head)
            rest = rest[cut:].lstrip()
        if rest.strip():
            parts.append(rest)
        return parts or [text]

    @staticmethod
    def _interpret_send_response(response: httpx.Response) -> dict[str, Any]:
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            return {
                "error_code": "rate_limited",
                "error_message": f"retry_after={retry_after}",
            }
        try:
            body = response.json()
        except Exception as exc:
            return {
                "error_code": "malformed_response",
                "error_message": str(exc),
            }
        if not isinstance(body, dict):
            return {
                "error_code": "malformed_response",
                "error_message": "response is not an object",
            }
        if body.get("ok"):
            return {
                "ts": str(body.get("ts")) if body.get("ts") else None,
                "channel": (
                    str(body.get("channel")) if body.get("channel") else None
                ),
            }
        return {
            "error_code": str(body.get("error") or "slack_error"),
            "error_message": str(body.get("error") or ""),
        }

    # ------------------------------------------------------------------
    # Inbound
    # ------------------------------------------------------------------

    async def fetch_inbound(self, params: dict[str, Any]) -> dict[str, Any]:
        """Return normalized messages, oldest first.

        In socket mode this drains a memory buffer and returns
        immediately, which is what ``ConnectorPoller`` expects.
        """
        limit = params.get("limit", _MAX_FETCH_LIMIT)
        if not isinstance(limit, int) or limit <= 0:
            limit = _MAX_FETCH_LIMIT
        limit = min(limit, _MAX_FETCH_LIMIT)

        if self._mode == "socket":
            return await self._drain_buffer(limit)
        return await self._fetch_via_rest(limit)

    def _buffer_event(self, event: dict[str, Any]) -> None:
        """Socket callback: cheap synchronous filters, then buffer RAW.

        Normalization is deferred to ``fetch_inbound`` because it may
        perform an async ``users.info`` lookup.
        """
        if str(event.get("type") or "") != "message":
            return
        subtype = str(event.get("subtype") or "")
        if subtype not in _ACCEPTED_SUBTYPES:
            return

        channel = event.get("channel")
        ts = event.get("ts")
        if not isinstance(channel, str) or not channel:
            return
        if not isinstance(ts, str) or not ts:
            return
        if self._watch_set and channel not in self._watch_set:
            return

        text = event.get("text")
        if not isinstance(text, str) or not text.strip():
            return

        # Never ingest our own output -- that is the infinite-loop guard.
        user = event.get("user")
        bot_id = event.get("bot_id")
        if self._bot_user_id and user == self._bot_user_id:
            return
        if self._bot_id and bot_id == self._bot_id:
            return
        if self._ignore_other_bots and (bot_id or subtype == "bot_message"):
            return
        if not user and not bot_id:
            return

        if not self._remember(f"{channel}:{ts}"):
            return
        if len(self._buffer) == self._buffer.maxlen:
            self._dropped += 1
            logger.warning(
                "slack.connector.buffer_overflow",
                extra={"dropped_total": self._dropped},
            )
        self._buffer.append(event)

    def _remember(self, key: str) -> bool:
        """True when the key is new within the bounded dedup window."""
        if key in self._seen_ids:
            return False
        if len(self._seen_order) == self._seen_order.maxlen:
            self._seen_ids.discard(self._seen_order[0])
        self._seen_order.append(key)
        self._seen_ids.add(key)
        return True

    async def _drain_buffer(self, limit: int) -> dict[str, Any]:
        raw_events: list[dict[str, Any]] = []
        while self._buffer and len(raw_events) < limit:
            raw_events.append(self._buffer.popleft())

        messages: list[dict[str, Any]] = []
        for event in raw_events:
            normalized = await self._normalize(event)
            if normalized is not None:
                messages.append(normalized)

        messages.sort(key=lambda m: float(m["raw_payload"]["ts"]))
        if messages:
            self._offset = str(messages[-1]["raw_payload"]["ts"])

        result: dict[str, Any] = {
            "messages": messages,
            "offset": self._offset,
            "mode": "socket",
        }
        if self._dropped:
            result["dropped_messages"] = self._dropped
        if self._socket is not None:
            result["socket_mode"] = self._socket.status()
        return result

    async def _fetch_via_rest(self, limit: int) -> dict[str, Any]:
        """Polling fallback using ``conversations.history``."""
        if self._client is None or not self._bot_token:
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "not_initialized",
            }
        if not self._watch_channels:
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "no_watch_channels",
                "error_message": (
                    "polling mode needs 'channel_ids' in the connection "
                    "config; socket mode does not"
                ),
            }

        collected: list[dict[str, Any]] = []
        for channel in self._watch_channels:
            query: dict[str, Any] = {"channel": channel, "limit": limit}
            cursor = self._channel_cursors.get(channel) or ""
            if cursor:
                query["oldest"] = cursor
                query["inclusive"] = False
            try:
                response = await self._client.get(
                    f"{_API_BASE}/conversations.history", params=query
                )
                body = response.json()
            except Exception as exc:
                logger.warning(
                    "slack.fetch_inbound.failed",
                    extra={"channel": channel, "error": str(exc)},
                )
                continue
            if not isinstance(body, dict) or not body.get("ok"):
                logger.warning(
                    "slack.fetch_inbound.rejected",
                    extra={
                        "channel": channel,
                        "error": (
                            body.get("error")
                            if isinstance(body, dict)
                            else "malformed"
                        ),
                    },
                )
                continue
            rows = body.get("messages")
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                ts = row.get("ts")
                if not isinstance(ts, str) or not ts:
                    continue
                previous = self._channel_cursors.get(channel) or ""
                if float(ts) > float(previous or 0):
                    self._channel_cursors[channel] = ts
                event = dict(row)
                event.setdefault("type", "message")
                event["channel"] = channel
                if not self._remember(f"{channel}:{ts}"):
                    continue
                normalized = await self._normalize(event)
                if normalized is not None:
                    collected.append(normalized)

        collected.sort(key=lambda m: float(m["raw_payload"]["ts"]))
        if collected:
            self._offset = str(collected[-1]["raw_payload"]["ts"])
        return {
            "messages": collected,
            "offset": self._offset,
            "mode": "polling",
        }

    async def _normalize(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Convert one Slack message event into the platform wire shape."""
        channel = event.get("channel")
        ts = event.get("ts")
        text = event.get("text")
        if not isinstance(channel, str) or not isinstance(ts, str):
            return None
        if not isinstance(text, str) or not text.strip():
            return None

        user = event.get("user")
        sender_id = str(user) if isinstance(user, str) and user else None
        if sender_id is None:
            bot_id = event.get("bot_id")
            sender_id = str(bot_id) if bot_id else None
        if sender_id is None:
            return None

        display_name = await self._resolve_display_name(sender_id, event)
        thread_ts = event.get("thread_ts")
        reply_to = (
            f"{channel}:{thread_ts}"
            if isinstance(thread_ts, str) and thread_ts
            else None
        )

        return {
            "external_message_id": f"{channel}:{ts}",
            "sender_external_id": sender_id,
            "sender_display_name": display_name,
            "content": text,
            "received_at": self._iso_from_ts(ts),
            "reply_to_external_id": reply_to,
            "thread_key": channel,
            "attachments": [],
            "raw_payload": event,
        }

    async def _resolve_display_name(
        self, user_id: str, event: dict[str, Any]
    ) -> str:
        """Best-effort human name, cached, never fatal.

        ``users:read`` may be absent; a missing scope must degrade to the
        raw id rather than drop the message.
        """
        profile = event.get("user_profile")
        if isinstance(profile, dict):
            for key in ("display_name", "real_name", "name"):
                value = profile.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()

        if user_id in self._user_names:
            return self._user_names[user_id]
        if self._client is None or len(self._user_names) >= _USER_CACHE_MAX:
            return user_id
        try:
            response = await self._client.get(
                f"{_API_BASE}/users.info", params={"user": user_id}
            )
            body = response.json()
        except Exception:
            return user_id
        if isinstance(body, dict) and body.get("ok"):
            user = body.get("user")
            if isinstance(user, dict):
                prof = user.get("profile")
                prof = prof if isinstance(prof, dict) else {}
                for value in (
                    prof.get("display_name"),
                    prof.get("real_name"),
                    user.get("real_name"),
                    user.get("name"),
                ):
                    if isinstance(value, str) and value.strip():
                        resolved = value.strip()
                        self._user_names[user_id] = resolved
                        return resolved
        # Cache the negative result too, so a missing scope does not
        # produce one API call per inbound message.
        self._user_names[user_id] = user_id
        return user_id

    @staticmethod
    def _iso_from_ts(ts: str) -> str:
        try:
            seconds = float(ts)
            return (
                datetime.fromtimestamp(seconds, tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
        except (ValueError, TypeError, OSError, OverflowError):
            return (
                datetime.now(tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )


__all__ = ["SlackConnector"]