"""Executor for ``slack.sendMessage``.

Flow (mirrors telegram / max):
1. Resolve the connection from ``credential_refs["slack"]``.
2. Read parameters and substitute ``{{path}}`` templates.
3. Fall back to the triggering conversation when channel is omitted.
4. Authorize through the PolicyBroker.
5. Enqueue delivery via the DeliveryPort; the outbox worker delivers.
"""

from __future__ import annotations

from omweb.automation.application.delivery.enqueue import enqueue_delivery
from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import ExecutionContext, NodeResult
from omweb.automation.ports.policy import ActionRequest
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.shared.signals import RunPausedForApproval


def _trigger_dict(ctx: object) -> dict | None:
    if not isinstance(ctx, dict):
        return None
    trigger = ctx.get("trigger")
    return trigger if isinstance(trigger, dict) else None


def _resolve_trigger_channel(ctx: object) -> str | None:
    """Recover the originating Slack channel from the trigger payload.

    The inbound payload exposes the conversation as ``thread_key`` (see
    ``InboundMessage``). ``channel`` / ``channel_id`` / ``chat_id`` are
    checked for other payload shapes, then the raw Slack event.
    """
    trigger = _trigger_dict(ctx)
    if trigger is None:
        return None
    for key in ("thread_key", "channel", "channel_id", "chat_id"):
        value = trigger.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    raw = trigger.get("raw_payload")
    if isinstance(raw, dict):
        value = raw.get("channel")
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return None


def _resolve_trigger_thread(ctx: object) -> str | None:
    """Reuse the incoming thread only when the message was already in one.

    Auto-threading every reply would restructure busy channels, so a
    top-level message gets a top-level answer.
    """
    trigger = _trigger_dict(ctx)
    if trigger is None:
        return None
    raw = trigger.get("raw_payload")
    if isinstance(raw, dict):
        value = raw.get("thread_ts")
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return None


class SlackSendExecutor:
    """Enqueue a Slack message for the outbox worker."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (slack.sendMessage) requires "
                f"ExecutionServices, but none was provided. Run the graph "
                f"through /api/automation/v2/workflows/{{id}}/test for a "
                f"proper test run.",
                extra={"reason": "missing_services", "node_id": node.id},
            )

        connection_id = (node.credential_refs or {}).get("slack")
        if not connection_id:
            raise ExecutionError(
                f"Node {node.id!r} (slack.sendMessage) requires a 'slack' "
                f"credential slot pointing at a configured Slack "
                f"connection. Select one in the node's Required "
                f"Connection panel.",
                extra={
                    "reason": "missing_credential",
                    "node_id": node.id,
                    "credential_slot": "slack",
                },
            )

        params = node.parameters or {}
        ctx = context.data_context

        # --- channel (optional) ---
        raw_channel = params.get("channel")
        channel = ""
        channel_source = "trigger"
        if isinstance(raw_channel, (str, int)):
            channel = str(substitute(str(raw_channel), ctx)).strip()
            if channel:
                channel_source = "parameter"
        elif raw_channel is not None:
            raise ExecutionError(
                f"Node {node.id!r}: 'channel' must be a string.",
                extra={"reason": "invalid_channel", "node_id": node.id},
            )
        if not channel:
            channel = _resolve_trigger_channel(ctx) or ""
        if not channel:
            raise ExecutionError(
                f"Node {node.id!r}: 'channel' is empty and this run has no "
                "inbound Slack trigger to reply to. Set 'channel' "
                "explicitly, or template it as {{trigger.thread_key}}.",
                extra={"reason": "empty_channel", "node_id": node.id},
            )

        # --- text (required) ---
        raw_text = params.get("text")
        if not isinstance(raw_text, str):
            raise ExecutionError(
                f"Node {node.id!r}: 'text' must be a string.",
                extra={"reason": "invalid_text", "node_id": node.id},
            )
        text = substitute(raw_text, ctx)
        if not isinstance(text, str) or not text.strip():
            raise ExecutionError(
                f"Node {node.id!r}: 'text' resolved to an empty string.",
                extra={"reason": "empty_text", "node_id": node.id},
            )

        payload: dict = {"channel": channel, "text": text}

        # --- thread_ts (optional, auto-detected) ---
        raw_thread = params.get("thread_ts")
        thread_ts = ""
        if isinstance(raw_thread, (str, int)):
            thread_ts = str(substitute(str(raw_thread), ctx)).strip()
        if not thread_ts:
            thread_ts = _resolve_trigger_thread(ctx) or ""
        if thread_ts:
            payload["thread_ts"] = thread_ts

        if params.get("unfurl_links"):
            payload["unfurl_links"] = True

        broker = context.services.require_policy_broker()
        automation_id = context.services.require_automation_id()
        request = ActionRequest(
            run_id=context.run_id,
            automation_id=automation_id,
            project_id=context.services.project_id,
            action_type="slack",
            action_ref=None,
            payload=payload,
        )
        decision = await broker.authorize_action(
            request, now_iso=context.now_iso
        )

        if decision.requires_approval:
            raise RunPausedForApproval(
                approval_id=decision.approval_id or "",
                decision_id=decision.decision_id or "",
                action_type="slack",
                step_id=node.id,
            )

        if not decision.is_allow:
            return NodeResult(
                output={
                    "status": "denied",
                    "reason_code": decision.reason_code,
                    "decision_id": decision.decision_id or "",
                },
                selected_outputs=("error",),
                metadata={
                    "reason": "policy_denied",
                    "decision_id": decision.decision_id,
                },
            )

        delivery_port = context.services.require_delivery_port()
        idempotency_key = f"{context.run_id}:{node.id}"

        _case_id: str | None = None
        trigger = _trigger_dict(ctx)
        if trigger is not None:
            raw_case_id = trigger.get("case_id")
            if isinstance(raw_case_id, str) and raw_case_id.strip():
                _case_id = raw_case_id.strip()

        item = await enqueue_delivery(
            run_id=context.run_id,
            case_id=_case_id,
            connection_id=connection_id,
            channel_kind="slack",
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
                "channel": channel,
                "connection_id": connection_id,
            },
            selected_outputs=("success",),
            metadata={
                "decision_id": decision.decision_id,
                "channel_source": channel_source,
                "threaded": bool(thread_ts),
            },
        )


__all__ = ["SlackSendExecutor"]