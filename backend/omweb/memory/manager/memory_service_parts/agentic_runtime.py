# backend/omweb/memory/manager/memory_service_parts/agentic_runtime.py
"""
PELDRUN Memory Platform - agentic RAG pipeline lifecycle (Phase 6C/6D).

Construction is await-free (stateless components), so it can never hang
startup. Teardown only drops references: the components own no
connections and no tasks.
"""
from __future__ import annotations

import logging

logger = logging.getLogger("omweb.memory.manager.service")


class AgenticRuntimeMixin:
    """Agentic RAG lifecycle for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Internal: agentic RAG lifecycle (Phase 6C/6D)
    # ------------------------------------------------------------------
    async def _initialize_agentic(self) -> None:
        """Build the agentic pipeline when the operator opted in.
        Preconditions:
        1. ``retrieval.agentic_enabled`` is True.
        2. ``ai.enabled`` is True (the LLM master switch).
        3. An agentic model resolves (``_resolve_agentic_model``).
        Missing preconditions leave every ``_agentic_*`` field at
        ``None``, which makes ``retrieve_agentic`` fall back to the
        standard path -- the documented degradation.
        Boot safety
        -----------
        NO ``await``: object construction only. The three components
        are stateless, so building them costs microseconds and can
        never hang startup.
        Why the rewriter and synthesizer get different timeouts
        ------------------------------------------------------
        Both share one gateway and one model, but their deadlines
        reflect their role: a rewrite blocks the entire run, while
        the synthesis is the answer the user actually reads. The
        run-wide ceiling (``agentic_timeout_seconds``) is applied by
        ``retrieve_agentic`` on top of both.
        """
        settings = self._lifecycle.settings
        retrieval = getattr(settings, "retrieval", None)
        if not getattr(retrieval, "agentic_enabled", False):
            logger.debug(
                "MemoryService: retrieval.agentic_enabled=False; "
                "agentic retrieval inactive."
            )
            return
        ai = getattr(settings, "ai", None)
        if ai is None or not getattr(ai, "enabled", False):
            logger.info(
                "MemoryService: agentic_enabled=True but "
                "ai.enabled=False; agentic retrieval inactive "
                "(agentic runs need an LLM)."
            )
            return
        model = self._resolve_agentic_model()
        if model is None:
            logger.info(
                "MemoryService: agentic_enabled=True but no agentic "
                "model resolved (set ai.agentic.model_id in "
                "Settings -> Memory -> AI). Agentic retrieval will "
                "fall back to the standard path."
            )
            return
        provider_id, model_id = model
        from peldrun.memory.agentic.evidence_synthesizer import (
            EvidenceSynthesizer,
        )
        from peldrun.memory.agentic.multi_hop_retriever import (
            MultiHopRetriever,
        )
        from peldrun.memory.agentic.orchestrator import (
            AgenticRAGOrchestrator,
        )
        from peldrun.memory.agentic.query_rewriter import (
            QueryRewriter,
        )
        agentic_cfg = getattr(ai, "agentic", None)
        extra_body = dict(
            getattr(agentic_cfg, "extraction_extra_body", {}) or {}
        )
        gateway = self._build_agentic_gateway(extra_body)
        base_tokens = int(
            getattr(agentic_cfg, "max_output_tokens", 1200) or 1200
        )
        base_timeout = float(
            getattr(agentic_cfg, "timeout_seconds", 20) or 20
        )
        rewriter = QueryRewriter(
            gateway,
            provider_id=provider_id,
            model_id=model_id,
            max_output_tokens=max(128, min(base_tokens, 400)),
            # The rewrite blocks every hop; keep it tight.
            timeout_seconds=max(2.0, min(base_timeout, 10.0)),
        )
        synthesizer = EvidenceSynthesizer(
            gateway,
            provider_id=provider_id,
            model_id=model_id,
            max_output_tokens=max(256, min(base_tokens, 1500)),
            # The synthesis IS the answer; allow more room than the
            # rewrite but stay under the run-wide ceiling.
            timeout_seconds=max(3.0, min(base_timeout, 25.0)),
        )
        max_hops = int(
            getattr(retrieval, "agentic_max_hops", 3) or 3
        )
        retriever = MultiHopRetriever(
            rewriter,
            synthesizer,
            max_hops=max_hops,
        )
        # Phase 6D: the orchestrator adds the graph seed.
        #
        # ``_initialize_graph`` runs BEFORE this method, so when
        # ``retrieval.graph_search_enabled`` is on the searcher is
        # already built and is injected here. When it is off, the
        # orchestrator degrades to "the retriever plus a no-op
        # graph phase".
        run_timeout = float(
            getattr(retrieval, "agentic_timeout_seconds", 30.0)
            or 30.0
        )
        orchestrator = AgenticRAGOrchestrator(
            rewriter,
            retriever,
            synthesizer,
            self._graph_search,
            max_hops=max_hops,
            timeout_seconds=run_timeout,
        )
        self._agentic_rewriter = rewriter
        self._agentic_synthesizer = synthesizer
        self._agentic_retriever = retriever
        self._agentic_orchestrator = orchestrator
        logger.info(
            "MemoryService: agentic retrieval ENABLED "
            "(provider=%r, model=%r, max_hops=%d, "
            "run_timeout=%.0fs, graph=%s). Reachable only via "
            "retrieve_agentic / POST /api/memory/search/agentic.",
            provider_id,
            model_id,
            max_hops,
            run_timeout,
            "on" if orchestrator.graph_enabled else "off",
        )

    async def _close_agentic(self) -> None:
        """Tear down the agentic components. Idempotent; never raises.
        They hold no resources (no connections, no tasks) -- the
        gateway is shared and owned by the callers that built it --
        so dropping the references is the whole teardown. Present as
        a method so the shutdown sequence reads uniformly and a
        future component with a real lifecycle has an obvious home.
        """
        self._agentic_orchestrator = None
        self._agentic_retriever = None
        self._agentic_synthesizer = None
        self._agentic_rewriter = None
