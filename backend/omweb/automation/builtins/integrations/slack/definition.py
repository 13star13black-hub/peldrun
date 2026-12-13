"""NodeDefinition for ``slack.sendMessage``."""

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

SLACK_SEND_DEFINITION = NodeDefinition(
    type_id="slack.sendMessage",
    version=1,
    name="Send Slack Message",
    category="communication",
    icon_name="slack",
    brand_color="#4A154B",
    description=(
        "Send a message via a Slack bot. The bot is selected by the "
        "'slack' credential slot -- its value must be the id of a "
        "configured Slack connection. Channel and thread are optional: "
        "when omitted the node replies to the conversation the "
        "triggering message came from. The message is enqueued to the "
        "outbox and delivered asynchronously by the outbox worker; the "
        "node returns as soon as the item is queued. Long text is split "
        "into a single thread by the connector."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Optional upstream data. Available for template "
                "substitution as {{<node_id>.<field>}}."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "success",
            data_type=DataType.JSON,
            description=(
                "Message accepted for delivery. Contains the outbox item id."
            ),
        ),
        output_port(
            "error",
            data_type=DataType.JSON,
            description=(
                "Validation failure, policy denial, or missing services."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "channel": {
                "type": "string",
                "description": (
                    "Target channel id (C.../G.../D...). Optional: leave "
                    "empty to reply to the originating conversation. "
                    "Supports {{path}} templates."
                ),
            },
            "text": {
                "type": "string",
                "description": (
                    "Message body. Slack mrkdwn is enabled. Supports "
                    "{{path}} templates."
                ),
            },
            "thread_ts": {
                "type": "string",
                "description": (
                    "Parent message ts to reply under. Optional: when the "
                    "triggering message was already in a thread the node "
                    "reuses it automatically. Supports {{path}} templates."
                ),
            },
            "unfurl_links": {
                "type": "boolean",
                "default": False,
                "description": "Expand link previews in the posted message.",
            },
        },
        "required": ["text"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "outbox_item_id": {"type": "string"},
            "outbox_status": {"type": "string"},
            "channel": {"type": "string"},
            "connection_id": {"type": "string"},
            "reason_code": {"type": "string"},
            "decision_id": {"type": "string"},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "channel",
                "type": "expression",
                "label": "Channel (optional)",
                "required": False,
                "placeholder": "{{trigger.thread_key}}",
                "description": (
                    "Leave empty to reply in the originating channel."
                ),
            },
            {
                "name": "text",
                "type": "expression",
                "label": "Message",
                "required": True,
                "placeholder": "Hello {{trigger.sender_display_name}}!",
            },
            {
                "name": "thread_ts",
                "type": "expression",
                "label": "Thread ts (optional)",
                "required": False,
                "placeholder": "{{trigger.raw_payload.thread_ts}}",
                "description": (
                    "Leave empty to auto-detect the incoming thread."
                ),
            },
            {
                "name": "unfurl_links",
                "type": "boolean",
                "label": "Expand link previews",
                "required": False,
            },
        ],
    },
    executor_key="slack.sendMessage.executor",
    capabilities=(
        NodeCapability.NETWORK,
        NodeCapability.SIDE_EFFECT,
    ),
    # Posting is not idempotent at the API level: retrying a successful
    # send produces a second message.
    supports_retry=False,
    supports_timeout=True,
    requires_credentials=True,
)

__all__ = ["SLACK_SEND_DEFINITION"]