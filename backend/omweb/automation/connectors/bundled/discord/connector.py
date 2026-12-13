"""Bundled Discord connector -- polling-based message handling.

The connector is a self-contained class that the SDK runner
instantiates with no arguments. All configuration arrives via the
``initialize`` RPC after the child process starts.

Design notes:
1. **Polling only for MVP.** Uses Discord REST API to fetch recent messages.
2. **Offset lives in memory.** The host owns persistence.
3. **Rate limits surface as error codes.** Discord returns 429 with `retry_after`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

logger = logging.getLogger("omweb.automation.connectors.bundled.discord")

_DISCORD_API_BASE = "https://discord.com/api/v10"
_DEFAULT_HTTP_TIMEOUT_SECONDS = 30
_MAX_FETCH_LIMIT = 50

class DiscordConnector:
    """Polling Discord bot connector."""

    def __init__(self) -> None:
        self._bot_token: str | None = None
        self._bot_user_id: str | None = None
        self._offset: int = 0
        self._client: httpx.AsyncClient | None = None
        # Channels declared on the connection config. Discord REST has
        # no global inbox, so every fetch needs an explicit channel id.
        self._watch_channels: list[str] = []
        # Per-channel cursor: channel_id -> last seen snowflake id.
        self._channel_offsets: dict[str, int] = {}

    async def initialize(self, config: dict[str, Any]) -> None:
        """Read the bot token and initial offset from ``config``."""
        token = config.get("bot_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("initialize requires a non-empty 'bot_token'")
        self._bot_token = token.strip()
        raw_offset = config.get("offset", 0)
        self._offset = raw_offset if isinstance(raw_offset, int) and raw_offset >= 0 else 0
        # Read the watched channels from the connection config. Accepts
        # either a ``channel_ids`` list or a single ``channel_id``.
        raw_channels = config.get("channel_ids")
        if raw_channels is None:
            single = config.get("channel_id")
            raw_channels = [single] if single else []
        if isinstance(raw_channels, str):
            raw_channels = [raw_channels]
        self._watch_channels = [
            str(c).strip()
            for c in raw_channels
            if isinstance(c, (str, int)) and str(c).strip()
        ]
        self._channel_offsets = {ch: 0 for ch in self._watch_channels}
        if self._client is not None:
            await self._client.aclose()
        self._client = httpx.AsyncClient(
            timeout=_DEFAULT_HTTP_TIMEOUT_SECONDS,
            headers={"Authorization": f"Bot {self._bot_token}"}
        )
        # Resolve the bot's own user id so we can filter out messages
        # it sent itself. Without this, every reply the bot posts
        # would be picked up by the next poll and re-trigger the
        # automation, producing an infinite loop.
        try:
            me = await self._client.get(f"{_DISCORD_API_BASE}/users/@me")
            me_body = me.json()
            if isinstance(me_body, dict) and "id" in me_body:
                self._bot_user_id = str(me_body["id"])
                logger.info(
                    "discord.connector.bot_identity_resolved",
                    extra={"bot_user_id": self._bot_user_id},
                )
        except Exception as exc:
            logger.warning(
                "discord.connector.bot_identity_failed",
                extra={"error": str(exc)},
            )

    async def health(self) -> dict[str, Any]:
        """Call ``users/@me`` to verify the token is still valid."""
        if self._client is None or not self._bot_token:
            return {"ok": False, "error_code": "not_initialized"}
        url = f"{_DISCORD_API_BASE}/users/@me"
        try:
            response = await self._client.get(url)
            body = response.json()
        except Exception as exc:
            return {"ok": False, "error_code": "network_error", "error_message": str(exc)}
        if not isinstance(body, dict):
            return {"ok": False, "error_code": "malformed_response"}
        if "id" in body:
            return {"ok": True}
        return {
            "ok": False,
            "error_code": str(body.get("code", "unknown")),
            "error_message": str(body.get("message", "")),
        }

    async def shutdown(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def send(self, params: dict[str, Any]) -> dict[str, Any]:
        """Send one message via Discord REST API."""
        if self._client is None or not self._bot_token:
            return {"error_code": "not_initialized", "error_message": "connector was not initialized"}

        payload = params.get("payload") or {}
        if not isinstance(payload, dict):
            return {"error_code": "invalid_payload", "error_message": "payload must be an object"}

        channel_id = payload.get("channel_id")
        content = payload.get("content")

        if not isinstance(channel_id, (str, int)):
            return {"error_code": "invalid_payload", "error_message": "channel_id is required"}
        if not isinstance(content, str) or not content.strip():
            return {"error_code": "invalid_payload", "error_message": "content is required"}

        body: dict[str, Any] = {"content": content}
        if payload.get("reply_to_message_id"):
            body["message_reference"] = {"message_id": str(payload["reply_to_message_id"])}

        url = f"{_DISCORD_API_BASE}/channels/{channel_id}/messages"
        try:
            response = await self._client.post(url, json=body)
        except Exception as exc:
            return {"error_code": "network_error", "error_message": str(exc)}

        return self._interpret_send_response(response)

    async def fetch_inbound(self, params: dict[str, Any]) -> dict[str, Any]:
        """Fetch recent messages. Expects `channel_id` in params or connection config."""
        if self._client is None or not self._bot_token:
            return {"messages": [], "offset": self._offset, "error_code": "not_initialized"}
        limit = params.get("limit", _MAX_FETCH_LIMIT)

        # Resolve which channels to drain for this tick: an explicit
        # override in params wins, otherwise fall back to the channels
        # declared on the connection config at initialize time.
        override = params.get("channel_ids") or params.get("channel_id")
        if isinstance(override, str):
            override = [override]
        channels = [str(c).strip() for c in (override or self._watch_channels) if str(c).strip()]
        if not channels:
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "no_watch_channels",
                "error_message": (
                    "set 'channel_ids' in the connection config so the "
                    "poller knows which Discord channels to drain"
                ),
            }

        collected: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for ch in channels:
            cursor = self._channel_offsets.get(ch, 0)
            url = f"{_DISCORD_API_BASE}/channels/{ch}/messages"
            query_params: dict[str, Any] = {"limit": limit}
            if cursor > 0:
                query_params["after"] = str(cursor)
            try:
                response = await self._client.get(url, params=query_params)
            except Exception as exc:
                logger.warning(
                    "discord.fetch_inbound.network_error",
                    extra={"channel_id": ch, "error": str(exc)},
                )
                continue
            try:
                data = response.json()
            except Exception as exc:
                logger.warning(
                    "discord.fetch_inbound.malformed_response",
                    extra={"channel_id": ch, "error": str(exc)},
                )
                continue
            if not isinstance(data, list):
                continue
            for raw_message in data:
                if not isinstance(raw_message, dict):
                    continue
                msg_id = raw_message.get("id")
                if not isinstance(msg_id, str) or msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)
                self._channel_offsets[ch] = max(self._channel_offsets.get(ch, 0), int(msg_id))
                parsed = self._parse_message(raw_message, ch)
                if parsed is not None:
                    collected.append(parsed)

        # Emit oldest-first so the inbox worker persists them in time
        # order. Snowflake ids are monotonic, so numeric sort == chronological.
        collected.sort(key=lambda m: int(m["external_message_id"]))
        self._offset = max(self._channel_offsets.values(), default=self._offset)
        return {"messages": collected, "offset": self._offset}

    def _interpret_send_response(self, response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except Exception as exc:
            return {"error_code": "malformed_response", "error_message": str(exc)}

        if response.status_code in (200, 201):
            message_id = body.get("id")
            return {"external_message_id": str(message_id) if message_id else None}

        return {
            "error_code": str(body.get("code", "discord_error")),
            "error_message": str(body.get("message", "")),
        }

    def _parse_message(self, raw: dict[str, Any], channel_id: str) -> dict[str, Any] | None:
        """Normalize one Discord message into the wire shape.

        Returns ``None`` for messages the connector cannot represent
        (non-text payloads, missing fields) AND for messages sent by
        the bot itself -- ingesting our own replies would create an
        infinite feedback loop (the poller picks up the reply, the
        automation fires again, the bot replies again, ...).
        """
        message_id = raw.get("id")
        author = raw.get("author")
        content = raw.get("content")
        timestamp = raw.get("timestamp")
        if not isinstance(message_id, str) or not isinstance(author, dict) or not isinstance(content, str):
            return None
        # Filter out the bot's own messages. Discord marks bot authors
        # with ``author.bot == True``; we also compare against the
        # resolved bot user id as a belt-and-suspenders check.
        if author.get("bot") is True:
            return None
        if self._bot_user_id and str(author.get("id")) == self._bot_user_id:
            return None
        try:
            received_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).isoformat().replace("+00:00", "Z")
        except (ValueError, TypeError):
            received_at = datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z")

        author_id = author.get("id")
        author_name = author.get("global_name") or author.get("username")
        reference = raw.get("message_reference")
        reply_to_id = reference.get("message_id") if isinstance(reference, dict) else None

        return {
            "external_message_id": str(message_id),
            "sender_external_id": str(author_id),
            "sender_display_name": author_name,
            "content": content,
            "received_at": received_at,
            "reply_to_external_id": str(reply_to_id) if reply_to_id else None,
            "thread_key": str(channel_id),
            "attachments": [],
            "raw_payload": raw,
        }

__all__ = ["DiscordConnector"]
