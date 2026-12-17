# backend/omweb/automation/ports/conversation_history.py

"""Port: read recent chat messages of ONE conversation.

No imports from adapters/ or builtins/. The query carries the
scope; the adapter must filter by it in SQL.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

HistoryScope = Literal["case", "contact"]


@dataclass(frozen=True, slots=True)
class HistoryMessage:
    message_id: str
    role: Literal["user", "assistant"]
    text: str
    created_at: str  # ISO 8601 UTC
    channel: str


@dataclass(frozen=True, slots=True)
class HistoryQuery:
    project_scope: str            # project id or GLOBAL_SCOPE_ID; NEVER from a template
    scope: HistoryScope           # "case" | "contact"
    case_id: str | None
    contact_id: str | None
    limit: int
    exclude_external_message_id: str | None = None


class ConversationHistoryPort(Protocol):
    async def recent(self, query: HistoryQuery) -> list[HistoryMessage]:
        """Oldest first. Empty list when nothing matches."""
        ...


__all__ = [
    "ConversationHistoryPort",
    "HistoryMessage",
    "HistoryQuery",
    "HistoryScope",
]
