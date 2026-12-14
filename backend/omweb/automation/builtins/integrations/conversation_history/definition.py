# backend/omweb/automation/builtins/integrations/conversation_history/definition.py

"""NodeDefinition for the ``conversation.history`` node."""
from __future__ import annotations

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
    output_port,
)


CONVERSATION_HISTORY_DEFINITION = NodeDefinition(
    type_id="conversation.history",
    version=1,
    name="Conversation History",
    category="support tools",
    description=(
        "Read the last N messages of THIS conversation (case or contact) "
        "and return them as a transcript for an agent.run or ai.task "
        "prompt. Scope is derived from the automation (project or global) "
        "and cannot be overridden. Returns an empty transcript when the "
        "run has no conversation (manual or scheduled runs).\n\n"
        "HOW TO USE:\n"
        "  1. Connect the 'success' output to an agent.run (or ai.task) "
        "'input' port.\n"
        "  2. In the downstream prompt, reference the transcript with "
        "{{<this_node_id>.transcript}}.\n"
        "  3. Leave case_id / contact_id / exclude fields EMPTY - the "
        "node reads them automatically from {{trigger.case_id}}, "
        "{{trigger.contact_id}} and {{trigger.external_message_id}}.\n"
        "  4. Fill case_id / contact_id manually ONLY for advanced "
        "cases (e.g. reading a specific case from a scheduled run that "
        "has no trigger).\n"
        "  5. Keep this node inside a PROJECT-scoped automation - "
        "global automations have no support records to read from."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Unused; the node reads from the trigger payload. "
                "Connect the previous node here to control execution order."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "success",
            data_type=DataType.JSON,
            description=(
                "transcript, count, dropped, has_history, scope, case_id."
            ),
        ),
        output_port(
            "error",
            data_type=DataType.JSON,
            description="Missing service or read failure.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "scope": {
                "type": "string",
                "enum": ["case", "contact"],
                "default": "case",
                "description": (
                    "'case' = only this conversation's messages. "
                    "'contact' = all cases of the same contact in "
                    "the same project."
                ),
            },
            "limit": {
                "type": "integer",
                "default": 10,
                "minimum": 1,
                "maximum": 30,
                "description": "How many of the most recent messages to read.",
            },
            "max_chars": {
                "type": "integer",
                "default": 6000,
                "minimum": 500,
                "maximum": 20000,
                "description": (
                    "Character budget for the transcript. Oldest "
                    "messages are dropped first when it overflows."
                ),
            },
            "case_id": {
                "type": "string",
                "default": "{{trigger.case_id}}",
                "description": (
                    "Template that resolves to the case ID. "
                    "Leave empty to use {{trigger.case_id}}."
                ),
                "examples": ["{{trigger.case_id}}"],
            },
            "contact_id": {
                "type": "string",
                "default": "{{trigger.contact_id}}",
                "description": (
                    "Template that resolves to the contact ID "
                    "(used when scope='contact'). Leave empty to "
                    "use {{trigger.contact_id}}."
                ),
                "examples": ["{{trigger.contact_id}}"],
            },
            "exclude_external_message_id": {
                "type": "string",
                "default": "{{trigger.external_message_id}}",
                "description": (
                    "Template that resolves to the external message "
                    "ID to exclude from the transcript (typically the "
                    "current inbound message, so it is not shown "
                    "twice). Leave empty to use "
                    "{{trigger.external_message_id}}."
                ),
                "examples": ["{{trigger.external_message_id}}"],
            },
        },
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "transcript": {"type": "string"},
            "count": {"type": "integer"},
            "dropped": {"type": "integer"},
            "has_history": {"type": "boolean"},
            "scope": {"type": "string"},
            "case_id": {"type": ["string", "null"]},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "scope",
                "type": "select",
                "label": "History scope",
                "options": [
                    {"value": "case", "label": "Case (this conversation)"},
                    {"value": "contact", "label": "Contact (all cases)"},
                ],
                "required": False,
                "description": (
                    "Which conversation to read: only the current "
                    "case (default) or every case of the same "
                    "contact in the same project."
                ),
            },
            {
                "name": "limit",
                "type": "number",
                "label": "Last N messages",
                "required": False,
                "placeholder": "10",
                "description": (
                    "How many recent messages to include "
                    "(1-30). Default 10."
                ),
            },
            {
                "name": "max_chars",
                "type": "number",
                "label": "Max characters",
                "required": False,
                "placeholder": "6000",
                "description": (
                    "Character budget for the transcript. "
                    "Oldest messages are dropped first."
                ),
            },
            {
                "name": "case_id",
                "type": "expression",
                "label": "Case ID template",
                "required": False,
                "placeholder": "{{trigger.case_id}}",
                "description": (
                    "Template that resolves to the case ID. "
                    "Leave EMPTY to use {{trigger.case_id}} "
                    "automatically. Fill only for advanced cases "
                    "(e.g. reading a specific case on a schedule)."
                ),
                "options": [
                    {
                        "value": "{{trigger.case_id}}",
                        "label": "Case ID from trigger (recommended)",
                    },
                ],
                "suggestions": [
                    "{{trigger.case_id}}",
                ],
            },
            {
                "name": "contact_id",
                "type": "expression",
                "label": "Contact ID template",
                "required": False,
                "placeholder": "{{trigger.contact_id}}",
                "description": (
                    "Template that resolves to the contact ID. "
                    "Only used when scope='contact'. Leave EMPTY to "
                    "use {{trigger.contact_id}} automatically."
                ),
                "options": [
                    {
                        "value": "{{trigger.contact_id}}",
                        "label": "Contact ID from trigger (recommended)",
                    },
                ],
                "suggestions": [
                    "{{trigger.contact_id}}",
                ],
            },
            {
                "name": "exclude_external_message_id",
                "type": "expression",
                "label": "Exclude current message ID",
                "required": False,
                "placeholder": "{{trigger.external_message_id}}",
                "description": (
                    "Template that resolves to the external message "
                    "ID to exclude (usually the current inbound "
                    "message). Leave EMPTY to use "
                    "{{trigger.external_message_id}} automatically."
                ),
                "options": [
                    {
                        "value": "{{trigger.external_message_id}}",
                        "label": "Current message ID from trigger (recommended)",
                    },
                ],
                "suggestions": [
                    "{{trigger.external_message_id}}",
                ],
            },
        ],
    },
    executor_key="conversation.history.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)

__all__ = ["CONVERSATION_HISTORY_DEFINITION"]
