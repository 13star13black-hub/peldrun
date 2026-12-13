"""NodeDefinition for ``discord.sendMessage``."""

from __future__ import annotations

from omweb.automation.domain.nodes.definition import (
    NodeCapability,
    NodeDefinition,
)
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
    output_port,
)

DISCORD_SEND_DEFINITION = NodeDefinition(
    type_id="discord.sendMessage",
    version=1,
    name="Send Discord Message",
    category="communication",
    icon_name="discord",
    brand_color="#5865F2",
    description=(
        "Send a text message via a Discord bot. The bot is "
        "selected by the 'discord' credential slot — its value "
        "must be the id of a configured Discord connection. The "
        "message is enqueued to the outbox and delivered "
        "asynchronously by the existing outbox worker."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description="Optional upstream data. Available for template substitution.",
        ),
    ),
    output_ports=(
        output_port(
            "success",
            data_type=DataType.JSON,
            description="Message accepted for delivery. Contains the outbox item id.",
        ),
        output_port(
            "error",
            data_type=DataType.JSON,
            description="Validation failure, policy denial, or missing services.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "channel_id": {
                "type": "string",
                "description": (
                    "Target Discord channel id. Optional: when left empty "
                    "the node replies to the channel the triggering "
                    "message came from. Supports {{path}} templates."
                ),
            },
            "content": {
                "type": "string",
                "description": "Message body. Supports {{path}} templates.",
            },
        },
        "required": ["content"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "outbox_item_id": {"type": "string"},
            "outbox_status": {"type": "string"},
            "channel_id": {"type": "string"},
            "connection_id": {"type": "string"},
            "reason_code": {"type": "string"},
            "decision_id": {"type": "string"},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "channel_id",
                "type": "expression",
                "label": "Channel ID (optional)",
                "required": False,
                "placeholder": "{{trigger.thread_key}}",
                "description": (
                    "Leave empty to reply in the originating channel. "
                    "Set a fixed id only to always post to one channel."
                ),
            },
            {
                "name": "content",
                "type": "expression",
                "label": "Message",
                "required": True,
                "placeholder": "Hello {{trigger.username}}!",
            },
        ],
    },
    executor_key="discord.sendMessage.executor",
    capabilities=(
        NodeCapability.NETWORK,
        NodeCapability.SIDE_EFFECT,
    ),
    supports_retry=False,
    supports_timeout=True,
    requires_credentials=True,
)

__all__ = ["DISCORD_SEND_DEFINITION"]
