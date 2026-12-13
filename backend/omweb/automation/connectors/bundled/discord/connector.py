"""Bundled Discord connector -- Gateway-first, REST fallback.

The connector is a self-contained class that the SDK runner
instantiates with no arguments. All configuration arrives via the
``initialize`` RPC after the child process starts.

Design notes
------------

1. **Gateway is the default inbound transport.** Discord's HTTP webhook
   events do not carry ``MESSAGE_CREATE`` for guild channels, so a
   WebSocket is the only way to receive ordinary messages in real time.
   The socket is outbound, which suits a local-first install: no public
   URL, tunnel, or certificate is required.

2. **The host contract does not change.** The Gateway task fills a
   bounded in-memory buffer; ``fetch_inbound`` drains it. The poller
   still pulls on its timer, so no host-side code had to change. Set
   ``mode: "polling"`` in the connection config to fall back to the
   legacy REST reader.

3. **``channel_ids`` is now optional.** Gateway delivers messages for
   every channel the bot can see. When ``channel_ids`` is present it
   acts as an allowlist, which keeps existing configs working.

4. **The bot never ingests its own replies.** ``author.bot`` and the
   resolved bot user id are both checked. Without this the poller would
   pick up the reply, re-trigger the automation, and loop forever.

5. **Rate limits surface as error codes, not sleeps.** A 429 is reported
   as ``error_code="rate_limited"`` with the server's ``retry_after`` in
   the message; the outbox worker owns the retry decision.

6. **Configuration shape.**

       {
         "bot_token": "...",           required
         "mode": "gateway",            optional, or "polling"
         "channel_ids": ["..."],       optional allowlist
         "intents": 37377,             optional advanced override
         "offset": 0                   optional, polling mode only
       }
"""

from __future__ import annotations

import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any

import httpx

from omweb.automation.connectors.bundled.discord.gateway import (
    DEFAULT_INTENTS,
    DiscordGatewayClient,
)

logger = logging.getLogger(
    "omweb.automation.connectors.bundled.discord"
)

_DISCORD_API_BASE = "https://discord.com/api/v10"
_DEFAULT_HTTP_TIMEOUT_SECONDS = 30
_MAX_FETCH_LIMIT = 50

# Bounded so a stalled poller cannot exhaust the child's memory.
_BUFFER_MAX_MESSAGES = 5000
_SEEN_ID_WINDOW = 10_000


class DiscordConnector:
    """Discord bot connector with Gateway and polling transports."""

    def __init__(self) -> None:
        self._bot_token: str | None = None
        self._bot_user_id: str | None = None
        self._client: httpx.AsyncClient | None = None
        self._mode = "gateway"

        # Optional allowlist. Empty means "every channel the bot sees".
        self._watch_channels: list[str] = []
        self._watch_set: set[str] = set()

        # Gateway inbound buffer plus a bounded dedup window. The host
        # also dedups on (connection_id, external_event_id), so this is
        # belt-and-suspenders against Gateway event replay on resume.
        self._buffer: deque[dict[str, Any]] = deque(
            maxlen=_BUFFER_MAX_MESSAGES
        )
        self._seen_order: deque[str] = deque(maxlen=_SEEN_ID_WINDOW)
        self._seen_ids: set[str] = set()
        self._dropped = 0
        self._gateway: DiscordGatewayClient | None = None

        # Legacy polling state.
        self._offset = 0
        self._channel_offsets: dict[str, int] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self, config: dict[str, Any]) -> None:
        """Read credentials and transport settings, then start inbound."""
        token = config.get("bot_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("initialize requires a non-empty 'bot_token'")
        self._bot_token = token.strip()

        raw_mode = config.get("mode", "gateway")
        self._mode = (
            str(raw_mode).strip().lower()
            if isinstance(raw_mode, str) and raw_mode.strip()
            else "gateway"
        )
        if self._mode not in ("gateway", "polling"):
            self._mode = "gateway"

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
        self._channel_offsets = {ch: 0 for ch in self._watch_channels}

        raw_offset = config.get("offset", 0)
        self._offset = (
            raw_offset
            if isinstance(raw_offset, int) and raw_offset >= 0
            else 0
        )

        if self._client is not None:
            await self._client.aclose()
        self._client = httpx.AsyncClient(
            timeout=_DEFAULT_HTTP_TIMEOUT_SECONDS,
            headers={"Authorization": f"Bot {self._bot_token}"},
        )

        # Resolve our own user id before any inbound can arrive, so the
        # very first reply is already filtered out.
        await self._resolve_bot_identity()

        if self._mode != "gateway":
            logger.info(
                "discord.connector.polling_mode",
                extra={"watch_channels": len(self._watch_channels)},
            )
            return

        intents = config.get("intents", DEFAULT_INTENTS)
        if not isinstance(intents, int) or intents <= 0:
            intents = DEFAULT_INTENTS

        self._gateway = DiscordGatewayClient(
            token=self._bot_token,
            on_message=self._buffer_message,
            intents=intents,
        )
        self._gateway.start()
        logger.info(
            "discord.connector.gateway_started",
            extra={
                "intents": intents,
                "allowlist_channels": len(self._watch_channels),
            },
        )

    async def _resolve_bot_identity(self) -> None:
        if self._client is None:
            return
        try:
            response = await self._client.get(
                f"{_DISCORD_API_BASE}/users/@me"
            )
            body = response.json()
        except Exception as exc:
            logger.warning(
                "discord.connector.bot_identity_failed",
                extra={"error": str(exc)},
            )
            return
        if isinstance(body, dict) and body.get("id"):
            self._bot_user_id = str(body["id"])

    async def health(self) -> dict[str, Any]:
        """Verify the token, and report Gateway state when active."""
        if self._client is None or not self._bot_token:
            return {"ok": False, "error_code": "not_initialized"}
        try:
            response = await self._client.get(
                f"{_DISCORD_API_BASE}/users/@me"
            )
            body = response.json()
        except Exception as exc:
            return {
                "ok": False,
                "error_code": "network_error",
                "error_message": str(exc),
            }
        if not isinstance(body, dict):
            return {"ok": False, "error_code": "malformed_response"}
        if "id" not in body:
            return {
                "ok": False,
                "error_code": str(body.get("code", "unknown")),
                "error_message": str(body.get("message", "")),
            }

        result: dict[str, Any] = {"ok": True, "mode": self._mode}
        if self._gateway is not None:
            status = self._gateway.status()
            result["gateway"] = status
            if status.get("fatal_error"):
                return {
                    "ok": False,
                    "error_code": str(status["fatal_error"]),
                    "error_message": (
                        "Gateway stopped permanently. Check the bot "
                        "token and the privileged intents in the "
                        "Discord Developer Portal."
                    ),
                    "gateway": status,
                }
        return result

    async def shutdown(self) -> None:
        if self._gateway is not None:
            await self._gateway.stop()
            self._gateway = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # Outbound
    # ------------------------------------------------------------------

    async def send(self, params: dict[str, Any]) -> dict[str, Any]:
        """Send one message via the Discord REST API."""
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
        channel_id = payload.get("channel_id")
        content = payload.get("content")
        if not isinstance(channel_id, (str, int)) or not str(
            channel_id
        ).strip():
            return {
                "error_code": "invalid_payload",
                "error_message": "channel_id is required",
            }
        if not isinstance(content, str) or not content.strip():
            return {
                "error_code": "invalid_payload",
                "error_message": "content is required",
            }

        body: dict[str, Any] = {"content": content}
        reply_to = payload.get("reply_to_message_id")
        if reply_to:
            body["message_reference"] = {"message_id": str(reply_to)}

        url = (
            f"{_DISCORD_API_BASE}/channels/"
            f"{str(channel_id).strip()}/messages"
        )
        try:
            response = await self._client.post(url, json=body)
        except Exception as exc:
            return {
                "error_code": "network_error",
                "error_message": str(exc),
            }
        return self._interpret_send_response(response)

    @staticmethod
    def _interpret_send_response(
        response: httpx.Response,
    ) -> dict[str, Any]:
        try:
            body = response.json()
        except Exception as exc:
            return {
                "error_code": "malformed_response",
                "error_message": str(exc),
            }
        if response.status_code in (200, 201) and isinstance(body, dict):
            message_id = body.get("id")
            return {
                "external_message_id": (
                    str(message_id) if message_id else None
                )
            }
        if response.status_code == 429:
            retry_after = (
                body.get("retry_after")
                if isinstance(body, dict)
                else None
            )
            return {
                "error_code": "rate_limited",
                "error_message": f"retry_after={retry_after}",
            }
        if not isinstance(body, dict):
            body = {}
        return {
            "error_code": str(body.get("code", "discord_error")),
            "error_message": str(body.get("message", "")),
        }

    # ------------------------------------------------------------------
    # Inbound
    # ------------------------------------------------------------------

    async def fetch_inbound(
        self, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Return normalized messages, newest transport first.

        In Gateway mode this is a pure memory drain -- it returns
        immediately, which is what ``ConnectorPoller`` expects.
        """
        limit = params.get("limit", _MAX_FETCH_LIMIT)
        if not isinstance(limit, int) or limit <= 0:
            limit = _MAX_FETCH_LIMIT

        if self._mode == "gateway":
            return self._drain_buffer(limit)
        return await self._fetch_via_rest(params, limit)

    def _drain_buffer(self, limit: int) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        while self._buffer and len(messages) < limit:
            messages.append(self._buffer.popleft())
        if messages:
            self._offset = max(
                self._offset,
                int(messages[-1]["external_message_id"]),
            )
        result: dict[str, Any] = {
            "messages": messages,
            "offset": self._offset,
            "mode": "gateway",
        }
        if self._dropped:
            result["dropped_messages"] = self._dropped
        if self._gateway is not None:
            result["gateway"] = self._gateway.status()
        return result

    def _buffer_message(self, raw: dict[str, Any]) -> None:
        """Gateway callback: filter, normalize, and enqueue one message."""
        channel_id = raw.get("channel_id")
        if not isinstance(channel_id, (str, int)):
            return
        channel = str(channel_id)
        if self._watch_set and channel not in self._watch_set:
            return
        parsed = self._parse_message(raw, channel)
        if parsed is None:
            return
        if not self._remember(parsed["external_message_id"]):
            return
        if len(self._buffer) == self._buffer.maxlen:
            self._dropped += 1
            logger.warning(
                "discord.connector.buffer_overflow",
                extra={"dropped_total": self._dropped},
            )
        self._buffer.append(parsed)

    def _remember(self, message_id: str) -> bool:
        """True when the id is new within the bounded dedup window."""
        if message_id in self._seen_ids:
            return False
        if len(self._seen_order) == self._seen_order.maxlen:
            self._seen_ids.discard(self._seen_order[0])
        self._seen_order.append(message_id)
        self._seen_ids.add(message_id)
        return True

    async def _fetch_via_rest(
        self, params: dict[str, Any], limit: int
    ) -> dict[str, Any]:
        """Legacy polling reader, kept as an explicit fallback mode."""
        if self._client is None or not self._bot_token:
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "not_initialized",
            }
        limit = min(limit, _MAX_FETCH_LIMIT)

        override = params.get("channel_ids") or params.get("channel_id")
        if isinstance(override, (str, int)):
            override = [override]
        channels = [
            str(c).strip()
            for c in (override or self._watch_channels)
            if isinstance(c, (str, int)) and str(c).strip()
        ]
        if not channels:
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "no_watch_channels",
                "error_message": (
                    "polling mode needs 'channel_ids' in the connection "
                    "config; Gateway mode does not"
                ),
            }

        collected: list[dict[str, Any]] = []
        for channel in channels:
            cursor = self._channel_offsets.get(channel, 0)
            query: dict[str, Any] = {"limit": limit}
            if cursor > 0:
                query["after"] = str(cursor)
            url = f"{_DISCORD_API_BASE}/channels/{channel}/messages"
            try:
                response = await self._client.get(url, params=query)
                data = response.json()
            except Exception as exc:
                logger.warning(
                    "discord.fetch_inbound.failed",
                    extra={"channel_id": channel, "error": str(exc)},
                )
                continue
            if not isinstance(data, list):
                continue
            for raw in data:
                if not isinstance(raw, dict):
                    continue
                message_id = raw.get("id")
                if not isinstance(message_id, str):
                    continue
                self._channel_offsets[channel] = max(
                    self._channel_offsets.get(channel, 0), int(message_id)
                )
                if not self._remember(message_id):
                    continue
                parsed = self._parse_message(raw, channel)
                if parsed is not None:
                    collected.append(parsed)

        # Snowflake ids are monotonic, so numeric order == chronological.
        collected.sort(key=lambda m: int(m["external_message_id"]))
        self._offset = max(
            self._channel_offsets.values(), default=self._offset
        )
        return {
            "messages": collected,
            "offset": self._offset,
            "mode": "polling",
        }

    # ------------------------------------------------------------------
    # Normalization
    # ------------------------------------------------------------------

    def _parse_message(
        self, raw: dict[str, Any], channel_id: str
    ) -> dict[str, Any] | None:
        """Normalize one Discord message into the wire shape.

        Returns ``None`` for messages we cannot represent (non-text,
        missing fields) AND for the bot's own messages -- ingesting our
        own replies would create an infinite feedback loop.
        """
        message_id = raw.get("id")
        author = raw.get("author")
        content = raw.get("content")
        timestamp = raw.get("timestamp")
        if (
            not isinstance(message_id, str)
            or not isinstance(author, dict)
            or not isinstance(content, str)
        ):
            return None
        if not content.strip():
            return None

        # Discord flags bot authors explicitly; the id comparison is a
        # second guard in case the flag is absent on a replayed event.
        if author.get("bot") is True:
            return None
        bot_id = self._bot_user_id
        if bot_id is None and self._gateway is not None:
            bot_id = self._gateway.bot_user_id
        if bot_id and str(author.get("id")) == bot_id:
            return None

        received_at = self._iso_timestamp(timestamp)
        reference = raw.get("message_reference")
        reply_to_id = (
            reference.get("message_id")
            if isinstance(reference, dict)
            else None
        )
        return {
            "external_message_id": str(message_id),
            "sender_external_id": str(author.get("id")),
            "sender_display_name": (
                author.get("global_name") or author.get("username")
            ),
            "content": content,
            "received_at": received_at,
            "reply_to_external_id": (
                str(reply_to_id) if reply_to_id else None
            ),
            "thread_key": str(channel_id),
            "attachments": [],
            "raw_payload": raw,
        }

    @staticmethod
    def _iso_timestamp(raw: Any) -> str:
        if isinstance(raw, str) and raw:
            try:
                return (
                    datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    .isoformat()
                    .replace("+00:00", "Z")
                )
            except (ValueError, TypeError):
                pass
        return (
            datetime.now(tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )


__all__ = ["DiscordConnector"]
