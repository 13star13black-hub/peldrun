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

        raw_channel_id = params.get("channel_id")
        if not isinstance(raw_channel_id, (str, int)):
            raise ExecutionError(f"Node {node.id!r}: 'channel_id' must be a string or number.", extra={"reason": "invalid_channel_id", "node_id": node.id})
        channel_id = str(substitute(str(raw_channel_id), ctx)).strip()
        if not channel_id:
            raise ExecutionError(f"Node {node.id!r}: 'channel_id' resolved to an empty string.", extra={"reason": "empty_channel_id", "node_id": node.id})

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
            metadata={"decision_id": decision.decision_id},
        )

__all__ = ["DiscordSendExecutor"]