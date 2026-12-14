# backend/omweb/automation/builtins/integrations/conversation_history/__init__.py

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.conversation_history.definition import (
    CONVERSATION_HISTORY_DEFINITION,
)
from omweb.automation.builtins.integrations.conversation_history.executor import (
    ConversationHistoryExecutor,
)


def register_conversation_history_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=CONVERSATION_HISTORY_DEFINITION,
        executor=ConversationHistoryExecutor(),
    )


__all__ = ["register_conversation_history_nodes"]
