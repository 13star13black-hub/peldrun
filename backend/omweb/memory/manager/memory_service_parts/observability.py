# backend/omweb/memory/manager/memory_service_parts/observability.py
"""
PELDRUN Memory Platform - retrieval observability and usage ledger.

Owns the retrieval failure counter (audit R5) and ``_record_usage``
(INFO log line + best-effort persistent ledger write through the
accounting bridge).
"""
from __future__ import annotations

import logging
from typing import Optional

from peldrun.memory.domain import MemoryContext

logger = logging.getLogger("omweb.memory.manager.service")


class ObservabilityMixin:
    """Usage / failure observability for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Retrieval failure observability (audit R5)
    # ------------------------------------------------------------------
    def record_retrieval_failure(self, exc: Exception) -> None:
        """Record a retrieval failure for diagnostics (audit R5).
        Called by the dispatcher's retrieval hook when ``retrieve``
        raises. Never raises itself: observability must not create a
        new failure path. The counter and last error are exposed via
        ``retrieval_failure_stats`` for the diagnostics endpoint.
        """
        try:
            self._retrieval_failure_count += 1
            self._last_retrieval_error = f"{type(exc).__name__}: {exc}"
        except Exception:  # noqa: BLE001 -- observability is best-effort
            pass

    @property
    def retrieval_failure_stats(self) -> dict:
        """Retrieval failure counter and last error (for diagnostics)."""
        return {
            "retrieval_failure_count": getattr(
                self, "_retrieval_failure_count", 0
            ),
            "last_retrieval_error": getattr(
                self, "_last_retrieval_error", None
            ),
        }

    # ------------------------------------------------------------------
    # Internal: usage recording
    # ------------------------------------------------------------------
    async def _record_usage(
        self,
        *,
        run_id: Optional[str],
        context: MemoryContext,
        chat_id: Optional[str] = None,
        project_id: Optional[str] = None,
        actual_tokens: Optional[int] = None,
    ) -> None:
        """Record one retrieval's usage to the persistent ledger.
        Logs the usage at INFO level (operators rely on it for
        real-time visibility) AND writes a row to
        ``memory_usage_ledger`` via ``MemoryUsageTracker``. The
        persistent write is best-effort: any failure (DB locked,
        disk full, tracker import error) is logged at WARNING and
        swallowed -- memory is an ENHANCEMENT, not a critical path,
        and a monitoring write failure must never abort the run.
        Parameters
        ----------
        run_id
        The run this retrieval belongs to. May be ``None`` in
        early-bootstrap / test scenarios; when ``None`` the
        persistent write is SKIPPED (the ledger's
        ``UNIQUE(run_id)`` constraint requires a non-empty id).
        context
        The ``MemoryContext`` produced by the pipeline.
        chat_id, project_id
        Copied from ``retrieve``'s arguments so the ledger can
        filter by chat or project without a join.
        actual_tokens
        Reserved for the future token-accounting bridge
        (``MemoryAccountingBridge``). Currently unused -- the
        tracker computes ``context_tokens`` from the context.
        """
        # Always emit the log line first -- operators rely on it
        # even when the persistent write below is skipped or fails.
        try:
            mode_value = self._lifecycle.settings.mode.value
        except RuntimeError:
            mode_value = "<closed>"
        logger.info(
            "Memory retrieval: run_id=%s, entries=%d, used_tokens=%d, "
            "dropped=%d, mode=%s, router=%s",
            run_id or "<unknown>",
            len(context.memories),
            context.used_tokens,
            context.dropped_for_budget,
            mode_value,
            context.router_decision,
        )
        # Persistent write. Requires a non-empty run_id (the
        # ledger's UNIQUE constraint is on run_id, and an empty
        # string would collide across runs).
        if not run_id or not run_id.strip():
            return
        try:
            from omweb.memory.monitoring import (
                get_memory_accounting_bridge,
            )
            # Use the bridge (NOT the tracker) so that the
            # memory token count is BOTH written to the
            # memory_usage_ledger AND registered as a
            # one-shot pending value for the next
            # LLMInvocationRecord (see
            # ``MemoryAccountingBridge.record_retrieval``).
            #
            # Using ``tracker.record()`` directly would write
            # the ledger row but leave
            # ``LLMInvocationRecord.memory_tokens_used`` at
            # ``None`` for every run -- which defeats the
            # per-invocation memory attribution that Phase 2
            # task 2.3 requires.
            bridge = get_memory_accounting_bridge()
            await bridge.record_retrieval(
                run_id=run_id.strip(),
                context=context,
                chat_id=chat_id,
                project_id=project_id,
            )
        except Exception as exc:
            # Best-effort. Log at WARNING (not ERROR) so that
            # missing/disabled tracking does not pollute the
            # error stream of an otherwise healthy run.
            logger.warning(
                "Memory usage ledger write skipped for run %r: %s",
                run_id,
                exc,
            )
