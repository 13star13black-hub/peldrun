# backend/omweb/automation/builtins/integrations/conversation_history/executor.py

"""Executor for the ``conversation.history`` node.

Three security invariants:
  1. The project scope comes ONLY from ExecutionServices.project_id
     (never from parameters or a template).
  2. The rendered transcript is wrapped with ``wrap_untrusted``
     before it leaves this executor -- the template layer only
     wraps trigger.* paths, not arbitrary node outputs.
  3. Absence of a conversation (manual / scheduled runs) is NOT an
     error: the node emits an empty transcript and succeeds.
"""
from __future__ import annotations

from typing import Any

from omweb.automation.application.context.transcript import (
    format_transcript,
)
from omweb.automation.application.triggers.event_intake import (
    GLOBAL_SCOPE_ID,
)
from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.conversation_history import HistoryQuery
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.shared.security.untrusted import wrap_untrusted


def _clamp(raw: Any, default: int, lo: int, hi: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


def _param(
    node: GraphNode,
    ctx: ExecutionContext,
    name: str,
    default: str,
) -> str | None:
    raw = (node.parameters or {}).get(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = default
    if not isinstance(raw, str):
        return None
    out = str(substitute(raw, ctx.data_context)).strip()
    # missing path / unresolved placeholder -> treat as absent
    return None if not out or "{{" in out else out


class ConversationHistoryExecutor:
    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        services = context.services
        if services is None:
            raise ExecutionError(
                f"Node {node.id!r} (conversation.history) requires "
                "ExecutionServices.",
                extra={"reason": "missing_services", "node_id": node.id},
            )
        try:
            port = services.require_conversation_history()
        except Exception as exc:
            raise ExecutionError(
                f"Node {node.id!r} (conversation.history) requires a "
                "history reader.",
                extra={
                    "reason": "missing_conversation_history",
                    "node_id": node.id,
                },
            ) from exc

        params = node.parameters or {}
        raw_scope = params.get("scope")
        scope = (
            str(raw_scope).strip().lower()
            if raw_scope is not None
            else ""
        )
        if not scope:
            scope = "case"
        if scope not in ("case", "contact"):
            raise ExecutionError(
                f"Node {node.id!r}: scope must be 'case' or 'contact'.",
                extra={"reason": "invalid_scope", "node_id": node.id},
            )
        limit = _clamp(params.get("limit"), 10, 1, 30)
        max_chars = _clamp(params.get("max_chars"), 6000, 500, 20000)

        # Scope comes ONLY from the automation, never from parameters/templates.
        pid = (services.project_id or "").strip()
        project_scope = pid if pid else GLOBAL_SCOPE_ID

        case_id = _param(
            node, context, "case_id", "{{trigger.case_id}}",
        )
        contact_id = _param(
            node, context, "contact_id", "{{trigger.contact_id}}",
        )
        exclude = _param(
            node,
            context,
            "exclude_external_message_id",
            "{{trigger.external_message_id}}",
        )

        key = case_id if scope == "case" else contact_id
        if key is None:
            return NodeResult(
                output={
                    "transcript": "",
                    "count": 0,
                    "dropped": 0,
                    "has_history": False,
                    "scope": scope,
                    "case_id": case_id,
                },
                selected_outputs=("success",),
                metadata={"reason": "no_conversation"},
            )

        query = HistoryQuery(
            project_scope=project_scope,
            scope=scope,  # type: ignore[arg-type]
            case_id=case_id if scope == "case" else None,
            contact_id=contact_id if scope == "contact" else None,
            limit=limit,
            exclude_external_message_id=exclude,
        )
        try:
            messages = await port.recent(query)
        except Exception as exc:
            return NodeResult(
                output={
                    "transcript": "",
                    "count": 0,
                    "dropped": 0,
                    "has_history": False,
                    "scope": scope,
                    "case_id": case_id,
                    "error": {
                        "code": "conversation_history_failed",
                        "message": str(exc),
                        "type": type(exc).__name__,
                    },
                },
                selected_outputs=("success",),
                metadata={"reason": "read_exception"},
            )

        t = format_transcript(messages, max_chars=max_chars)
        text = (
            wrap_untrusted(
                t.text,
                source="conversation.history",
                run_id=context.run_id,
            )
            if t.included
            else ""
        )
        return NodeResult(
            output={
                "transcript": text,
                "count": t.included,
                "dropped": t.dropped,
                "has_history": t.included > 0,
                "scope": scope,
                "case_id": case_id,
            },
            selected_outputs=("success",),
            metadata={"project_scope": project_scope},
        )


__all__ = ["ConversationHistoryExecutor"]
