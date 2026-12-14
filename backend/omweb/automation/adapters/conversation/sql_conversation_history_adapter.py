# backend/omweb/automation/adapters/conversation/sql_conversation_history_adapter.py

"""SQL-backed ConversationHistoryPort.

Opens a short-lived read session via the automation DB
``session_factory`` so it never overlaps the run's own transaction.
Past messages are immutable once a run has completed, so no race.
"""
from __future__ import annotations

from typing import Any

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.domain.automation.status import MessageDirection
from omweb.automation.ports.conversation_history import (
    HistoryMessage,
    HistoryQuery,
)


class SqlConversationHistoryAdapter:
    def __init__(self, session_factory: Any) -> None:
        self._session_factory = session_factory

    async def recent(self, query: HistoryQuery) -> list[HistoryMessage]:
        by_case = query.scope == "case"
        async with self._session_factory() as session:
            rows = await SqlSupportRepository(session).list_recent_messages(
                project_id=query.project_scope,
                case_id=query.case_id if by_case else None,
                contact_id=None if by_case else query.contact_id,
                limit=query.limit,
                exclude_external_message_id=query.exclude_external_message_id,
            )
        return [
            HistoryMessage(
                message_id=r.id,
                role=(
                    "user"
                    if r.direction is MessageDirection.INBOUND
                    else "assistant"
                ),
                text=r.content_text,
                created_at=r.created_at,
                channel=r.channel,
            )
            for r in rows
        ]


__all__ = ["SqlConversationHistoryAdapter"]
