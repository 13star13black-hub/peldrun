# backend/omweb/memory/manager/memory_service_parts/agentic_retrieval.py
"""
PELDRUN Memory Platform - opt-in agentic retrieval (Phase 6C/6D).

Owns ``retrieve_agentic`` and its two helpers. This path is NEVER used by
the per-turn dispatcher; it is reachable only through the explicit
agentic endpoint / tool mode.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, List, Optional

from peldrun.memory.domain.scope import (
    normalize_project_id,
    resolve_scope_refs,
)

logger = logging.getLogger("omweb.memory.manager.service")


class AgenticRetrievalMixin:
    """Agentic (multi-hop) retrieval for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Agentic retrieval (Phase 6)
    # ------------------------------------------------------------------
    async def retrieve_agentic(
        self,
        *,
        query: str,
        chat_id: Optional[str],
        project_id: Optional[str],
        user_id: Optional[str] = None,
        max_hops: Optional[int] = None,
        run_id: Optional[str] = None,
    ) -> "AgenticRetrievalResult":
        """Agentic retrieval for a COMPLEX question.
        **This method does NOT replace ``retrieve``.** ``retrieve`` is
        called by the dispatcher on every turn and must stay in the
        hundreds-of-milliseconds range; an agentic run issues several
        LLM calls (rewrite + up to N gap analyses + synthesis) and
        belongs on an explicit, opt-in path:
        * ``POST /api/memory/search/agentic``,
        * a future ``memory_search`` tool mode for agents.
        The two methods share ONLY the read-only helpers
        (``settings``, ``provider``, scope resolution). ``retrieve``'s
        behaviour is unchanged by anything in this method.
        Behaviour
        ---------
        1. Not initialized / disabled / misconfigured -> return a
        result with ``is_available=False`` carrying the standard
        ``retrieve()`` context as ``fallback_context``. No
        exception, no 5xx.
        2. Empty query or unresolvable scope -> same fallback.
        3. Otherwise run the agentic pipeline under the configured
        ``agentic_timeout_seconds`` budget. On timeout the
        partial evidence gathered so far is returned.
        4. Any unexpected failure -> log + fall back to
        ``retrieve()`` and report ``error="failed"``.
        Parameters
        ----------
        query, chat_id, project_id, user_id
        Identical semantics to ``retrieve``.
        max_hops
        Optional override for ``retrieval.agentic_max_hops``.
        run_id
        Forwarded to ``_record_usage`` for the FALLBACK context
        only (an agentic run is metered by the LLM gateway, not
        by the memory usage ledger).
        Returns
        -------
        AgenticRetrievalResult
        Always well-formed; see
        ``peldrun.memory.agentic.contracts``.
        """
        from peldrun.memory.agentic.contracts import (
            AgenticRetrievalResult,
        )
        started = time.monotonic()

        def _fallback(reason: str) -> "AgenticRetrievalResult":
            return AgenticRetrievalResult(
                is_available=False,
                query=query if isinstance(query, str) else "",
                search_mode="agentic+fallback",
                error=reason,
                elapsed_ms=int(
                    (time.monotonic() - started) * 1000.0
                ),
            )

        if not self._initialized:
            raise RuntimeError(
                "MemoryService is not initialized. Call "
                "initialize_memory_service() in FastAPI lifespan "
                "before serving requests."
            )
        retriever = self._agentic_retriever
        orchestrator = self._agentic_orchestrator
        pipeline = orchestrator if orchestrator is not None else retriever
        if pipeline is None:
            # Agentic is off (or failed to initialize). Degrade to
            # the standard path so the caller still gets an answer.
            fallback_context = await self.retrieve(
                query=query,
                chat_id=chat_id,
                project_id=project_id,
                user_id=user_id,
                run_id=run_id,
            )
            result = _fallback("disabled")
            return AgenticRetrievalResult(
                is_available=result.is_available,
                query=result.query,
                search_mode=result.search_mode,
                error=result.error,
                elapsed_ms=result.elapsed_ms,
                fallback_context=fallback_context,
            )
        if not isinstance(query, str) or not query.strip():
            return await self._agentic_fallback(
                query=query,
                chat_id=chat_id,
                project_id=project_id,
                user_id=user_id,
                run_id=run_id,
                reason="empty_query",
                started=started,
            )
        # [G1/G2] Mirror ``retrieve``: honor the project's effective
        # settings and exclude the user scope for ``isolated`` projects.
        # Skipping this here would open a bypass -- an isolated project
        # could read user-scope memories through the agentic endpoint.
        agentic_pid = normalize_project_id(project_id)
        agentic_settings = (
            self._lifecycle.settings.effective_for_project(agentic_pid)
            if agentic_pid is not None
            else self._lifecycle.settings
        )
        try:
            scope_refs = resolve_scope_refs(
                chat_id=chat_id,
                project_id=project_id,
                user_id=user_id,
                include_user=not (
                    agentic_pid is not None
                    and agentic_settings.user_scope_in_projects
                    == "isolated"
                ),
                # [PARITY-FIX] Mirror ``retrieve``'s ``mode="context"``
                # so both retrieval paths observe the SAME scope set.
                # Without this, the agentic path falls back to
                # ``resolve_scope_refs``'s default mode, which includes
                # the current ``chat:`` scope even when a project is
                # active. That asymmetry contradicts the
                # ``memory_agentic.py`` module docstring's promise that
                # ``retrieve_agentic`` "resolves scope exactly like
                # ``retrieve``" and would silently widen the agentic
                # search surface if ``mode="context"`` semantics ever
                # change. Fail-closed stays unchanged -- the isolation
                # rule on ``user:default`` is orthogonal to this mode.
                mode="context",
            )
        except Exception as exc:
            logger.warning(
                "MemoryService.retrieve_agentic: scope resolution "
                "failed (chat_id=%r, project_id=%r): %s",
                chat_id,
                project_id,
                exc,
            )
            return await self._agentic_fallback(
                query=query,
                chat_id=chat_id,
                project_id=project_id,
                user_id=user_id,
                run_id=run_id,
                reason="invalid_scope",
                started=started,
            )
        # [G1] Read the agentic tuning fields from the PROJECT's
        # effective settings so a project-level override of the
        # timeout / hop budget / confidence threshold is honored.
        settings = agentic_settings
        timeout_seconds = float(
            getattr(
                settings.retrieval, "agentic_timeout_seconds", 30.0
            )
            or 30.0
        )
        threshold = float(
            getattr(
                settings.retrieval,
                "agentic_confidence_threshold",
                0.6,
            )
            or 0.0
        )
        try:
            # The orchestrator owns the documented run budget and
            # returns PARTIAL evidence when it expires. This outer
            # wait_for is a looser backstop (budget + slack) that
            # only fires if the pipeline ignores its own deadline --
            # so the partial-result path normally wins the race.
            backstop = max(1.0, timeout_seconds) + 5.0
            multi_hop = await asyncio.wait_for(
                self._run_agentic_pipeline(
                    pipeline=pipeline,
                    query=query,
                    scope_refs=scope_refs,
                    max_hops=max_hops,
                ),
                timeout=backstop,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            logger.warning(
                "MemoryService.retrieve_agentic: timed out after "
                "%.1fs (query=%r, hops<=%r).",
                timeout_seconds,
                query[:60],
                max_hops,
            )
            return await self._agentic_fallback(
                query=query,
                chat_id=chat_id,
                project_id=project_id,
                user_id=user_id,
                run_id=run_id,
                reason="timeout",
                started=started,
            )
        except Exception as exc:  # noqa: BLE001 -- documented
            logger.warning(
                "MemoryService.retrieve_agentic: pipeline failed "
                "(%s: %s); falling back to standard retrieval.",
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            return await self._agentic_fallback(
                query=query,
                chat_id=chat_id,
                project_id=project_id,
                user_id=user_id,
                run_id=run_id,
                reason="failed",
                started=started,
            )
        answer = multi_hop.synthesized_answer
        confidence = (
            answer.confidence if answer is not None else 0.0
        )
        return AgenticRetrievalResult(
            is_available=True,
            query=query,
            evidence=tuple(multi_hop.evidence),
            synthesized_answer=answer,
            hops_used=multi_hop.hops_used,
            sub_queries_used=tuple(multi_hop.sub_queries_used),
            search_mode="agentic",
            error=None,
            fallback_context=None,
            confidence_threshold_met=(
                answer is not None
                and answer.is_substantive
                and confidence >= threshold
            ),
            elapsed_ms=int((time.monotonic() - started) * 1000.0),
        )

    async def _run_agentic_pipeline(
        self,
        *,
        pipeline: Any,
        query: str,
        scope_refs: List[str],
        max_hops: Optional[int],
    ) -> Any:
        """Invoke the agentic pipeline with the current provider.
        Both the orchestrator (6D) and a bare ``MultiHopRetriever``
        (6C) accept the SAME ``retrieve(query, scope_refs,
        backend=..., max_hops=...)`` shape, so no branching is
        needed here. ``max_hops`` is a per-call argument rather than
        an instance mutation, because the shared pipeline serves
        concurrent requests.
        """
        return await pipeline.retrieve(
            query,
            scope_refs,
            backend=self.provider,
            max_hops=max_hops,
        )

    async def _agentic_fallback(
        self,
        *,
        query: str,
        chat_id: Optional[str],
        project_id: Optional[str],
        user_id: Optional[str],
        run_id: Optional[str],
        reason: str,
        started: float,
    ) -> "AgenticRetrievalResult":
        """Build an ``is_available=False`` result backed by ``retrieve``."""
        from peldrun.memory.agentic.contracts import (
            AgenticRetrievalResult,
        )
        fallback_context = await self.retrieve(
            query=query,
            chat_id=chat_id,
            project_id=project_id,
            user_id=user_id,
            run_id=run_id,
        )
        return AgenticRetrievalResult(
            is_available=False,
            query=query if isinstance(query, str) else "",
            search_mode="agentic+fallback",
            error=reason,
            fallback_context=fallback_context,
            elapsed_ms=int((time.monotonic() - started) * 1000.0),
        )
