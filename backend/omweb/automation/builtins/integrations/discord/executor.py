"""Executor for ``discord.sendMessage``.

Flow
----
1. Read ``credential_refs["discord"]`` → connection id.
2. Read ``parameters`` (channel_id, content, ...).
3. Substitute ``{{path}}`` templates against ``context.data_context``.
4. Build an ``ActionRequest`` and ask the ``PolicyBroker``.
5. On allow: enqueue delivery via ``DeliveryPort``. Return success.
6. On deny: return error with the policy decision.
"""

from __future__ import annotations

from omweb.automation.application.delivery.enqueue import (
    enqueue_delivery,
)
from omweb.automation.application.workflows.template import substitute
from omweb.automation.builtins.integrations.discord.definition import (
    DISCORD_SEND_DEFINITION,
)
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.ports.policy import ActionRequest
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.shared.signals import RunPausedForApproval

def _resolve_trigger_channel(ctx: object) -> str | None:
    """Recover the originating Discord channel id from the trigger.

    The inbound payload has no top-level ``channel_id``: the connector
    normalizes it into ``thread_key`` (see ``InboundMessage``). The
    explicit ``channel_id`` / ``chat_id`` keys and the raw provider body
    are checked as fallbacks so the node keeps working across payload
    revisions and other channel kinds.
    """
    if not isinstance(ctx, dict):
        return None
    trigger = ctx.get("trigger")
    if not isinstance(trigger, dict):
        return None
    for key in ("channel_id", "thread_key", "chat_id"):
        value = trigger.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    raw = trigger.get("raw_payload")
    if isinstance(raw, dict):
        value = raw.get("channel_id")
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return None


class DiscordSendExecutor:
    """Enqueue a Discord message for the outbox worker."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (discord.sendMessage) requires "
                f"ExecutionServices, but none was provided.",
                extra={"reason": "missing_services", "node_id": node.id},
            )

        connection_id = (node.credential_refs or {}).get("discord")
        if not connection_id:
            raise ExecutionError(
                f"Node {node.id!r} (discord.sendMessage) requires "
                f"a 'discord' credential slot pointing at a "
                f"configured Discord connection.",
                extra={"reason": "missing_credential", "node_id": node.id, "credential_slot": "discord"},
            )

        params = node.parameters or {}
        ctx = context.data_context

        # channel_id is optional. An explicit value wins; otherwise we
        # reply to the channel the triggering message arrived on, which
        # is the natural behaviour for a conversational bot.
        raw_channel_id = params.get("channel_id")
        channel_id = ""
        channel_source = "trigger"
        if isinstance(raw_channel_id, (str, int)):
            channel_id = str(substitute(str(raw_channel_id), ctx)).strip()
            if channel_id:
                channel_source = "parameter"
        elif raw_channel_id is not None:
            raise ExecutionError(
                f"Node {node.id!r}: 'channel_id' must be a string or "
                f"number.",
                extra={"reason": "invalid_channel_id", "node_id": node.id},
            )
        if not channel_id:
            channel_id = _resolve_trigger_channel(ctx) or ""
        if not channel_id:
            raise ExecutionError(
                f"Node {node.id!r}: 'channel_id' is empty and this run "
                "has no inbound Discord trigger to reply to. Set "
                "'channel_id' explicitly, or template it as "
                "{{trigger.thread_key}}.",
                extra={"reason": "empty_channel_id", "node_id": node.id},
            )

        raw_content = params.get("content")
        if not isinstance(raw_content, str):
            raise ExecutionError(f"Node {node.id!r}: 'content' must be a string.", extra={"reason": "invalid_content", "node_id": node.id})
        content = substitute(raw_content, ctx)
        if not isinstance(content, str) or not content.strip():
            raise ExecutionError(f"Node {node.id!r}: 'content' resolved to an empty string.", extra={"reason": "empty_content", "node_id": node.id})

        payload: dict = {"channel_id": channel_id, "content": content}
        if params.get("reply_to_message_id"):
            payload["reply_to_message_id"] = str(params["reply_to_message_id"])

        broker = context.services.require_policy_broker()
        automation_id = context.services.require_automation_id()
        request = ActionRequest(
            run_id=context.run_id,
            automation_id=automation_id,
            project_id=context.services.project_id,
            action_type="discord",
            action_ref=None,
            payload=payload,
        )
        decision = await broker.authorize_action(request, now_iso=context.now_iso)

        if decision.requires_approval:
            raise RunPausedForApproval(
                approval_id=decision.approval_id or "",
                decision_id=decision.decision_id or "",
                action_type="discord",
                step_id=node.id,
            )

        if not decision.is_allow:
            return NodeResult(
                output={"status": "denied", "reason_code": decision.reason_code, "decision_id": decision.decision_id or ""},
                selected_outputs=("error",),
                metadata={"reason": "policy_denied", "decision_id": decision.decision_id},
            )

        delivery_port = context.services.require_delivery_port()
        idempotency_key = f"{context.run_id}:{node.id}"

        _case_id: str | None = None
        if isinstance(ctx, dict):
            _trigger = ctx.get("trigger")
            if isinstance(_trigger, dict):
                _raw_case_id = _trigger.get("case_id")
                if isinstance(_raw_case_id, str) and _raw_case_id.strip():
                    _case_id = _raw_case_id.strip()

        item = await enqueue_delivery(
            run_id=context.run_id,
            case_id=_case_id,
            connection_id=connection_id,
            channel_kind="discord",
            payload=payload,
            idempotency_key=idempotency_key,
            delivery_port=delivery_port,
            now_iso=context.now_iso,
            create_case_message=True,
        )

        return NodeResult(
            output={
                "status": "queued",
                "outbox_item_id": item.id,
                "outbox_status": item.status,
                "channel_id": channel_id,
                "connection_id": connection_id,
            },
            selected_outputs=("success",),
            metadata={
                "decision_id": decision.decision_id,
                "channel_source": channel_source,
            },
        )

__all__ = ["DiscordSendExecutor"]
