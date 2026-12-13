"""Discord integration node — sends messages via Discord API.

Exposes a single ``register_discord_nodes()`` function called from
``lifespan_startup.py``.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.discord.definition import (
    DISCORD_SEND_DEFINITION,
)
from omweb.automation.builtins.integrations.discord.executor import (
    DiscordSendExecutor,
)

def register_discord_nodes(catalog: NodeCatalog) -> None:
    """Register all Discord integration nodes on ``catalog``."""
    register_node(
        catalog,
        definition=DISCORD_SEND_DEFINITION,
        executor=DiscordSendExecutor(),
    )

__all__ = ["register_discord_nodes"]