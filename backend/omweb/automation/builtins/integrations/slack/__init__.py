"""Slack integration node -- sends messages via the Web API.

Exposes ``register_slack_nodes()``, called from the automation bootstrap
in ``main_components/lifespan_startup.py``.

The executor never calls Slack directly: it authorizes through the
PolicyBroker and enqueues a delivery item, exactly like Telegram and MAX.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.slack.definition import (
    SLACK_SEND_DEFINITION,
)
from omweb.automation.builtins.integrations.slack.executor import (
    SlackSendExecutor,
)


def register_slack_nodes(catalog: NodeCatalog) -> None:
    """Register all Slack integration nodes on ``catalog``."""
    register_node(
        catalog,
        definition=SLACK_SEND_DEFINITION,
        executor=SlackSendExecutor(),
    )


__all__ = ["register_slack_nodes"]