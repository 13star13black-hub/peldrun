# backend/omweb/memory/manager/memory_service_parts/service_properties.py
"""
PELDRUN Memory Platform - MemoryService read-only surface.

Every public property of the facade lives here: lifecycle state, the
live provider, the extraction accessors, the embedding accessors, the
agentic accessors and the graph accessors. ``retrieval_failure_stats``
is a property too, but it lives with the rest of the observability
members in ``observability.py``.
"""
from __future__ import annotations

from typing import Optional

from peldrun.memory.domain import (
    MemoryMode,
    MemoryProvider,
    MemorySettings,
)


class ServicePropertiesMixin:
    """Read-only properties exposed by ``MemoryService``."""

    # ------------------------------------------------------------------
    # Public properties
    # ------------------------------------------------------------------
    @property
    def is_available(self) -> bool:
        """True after ``ainitialize()`` until ``aclose()``.
        Being "available" does NOT guarantee a working provider --
        in degraded states (provider failed to open, mode disabled)
        the service is available but ``retrieve`` returns empty
        contexts. Health checks that need to distinguish these
        cases inspect ``mode`` and ``provider`` directly.
        """
        return self._initialized and self._lifecycle.is_ready

    @property
    def mode(self) -> MemoryMode:
        """Current effective mode. Raises before ``ainitialize()``."""
        return self._lifecycle.settings.mode

    @property
    def settings(self) -> MemorySettings:
        """Full settings snapshot. Raises before ``ainitialize()``."""
        return self._lifecycle.settings

    @property
    def provider(self) -> MemoryProvider:
        """The live provider. Raises before ``ainitialize()``.
        Tools (``memory_save``, ``memory_search``) need both
        ``provider`` and ``settings``. In DISABLED mode ``provider``
        is a ``NullMemoryProvider`` -- every write raises
        ``MemoryUnavailableError`` and every read returns empty,
        which is exactly the semantics DISABLED mode promises.
        [PHASE 5] When the hybrid pipeline is fully initialized
        AND dimensions are known, this returns a
        ``HybridMemoryProvider`` that fuses FTS + vector search
        on every ``search``/``search_ranked`` call. Otherwise it
        returns the raw FTS provider.
        Both providers implement the full ``MemoryProvider``
        contract. Every WRITE method on the hybrid delegates to
        FTS internally -- only the read path gains semantic
        recall, so switching between FTS-only and hybrid does
        not change write semantics.
        """
        if self._hybrid_provider is not None:
            return self._hybrid_provider
        return self._lifecycle.provider

    # ------------------------------------------------------------------
    # Extraction subsystem (Phase 1-C)
    # ------------------------------------------------------------------
    @property
    def extraction_enabled(self) -> bool:
        """True when the extraction pipeline is initialized and running.
        ``False`` when:
        * ``extraction_settings_provider`` was not supplied,
        * extraction is disabled in settings,
        * the provider is not SQLite (extraction requires SQLite),
        * initialization failed.
        """
        return self._outbox is not None

    @property
    def outbox(self) -> Optional["MemoryOutbox"]:
        """The extraction outbox, or ``None`` when extraction is off."""
        return self._outbox

    @property
    def trigger_router(self) -> Optional["TriggerRouter"]:
        """The extraction trigger router, or ``None``."""
        return self._trigger_router

    @property
    def status_watcher(self) -> Optional["SessionStatusWatcher"]:
        """The extraction status watcher, or ``None``."""
        return self._status_watcher

    @property
    def session_scanner(self) -> Optional["MemorySessionScanner"]:
        """The extraction session scanner, or ``None``."""
        return self._scanner

    @property
    def orchestrator(self) -> Optional["ExtractionOrchestrator"]:
        """The extraction orchestrator, or ``None``."""
        return self._orchestrator

    @property
    def worker(self) -> Optional["MemoryExtractionWorker"]:
        """The extraction worker instance, or ``None``.
        The worker is CREATED during ``_initialize_extraction``
        but only STARTED by an explicit ``start_extraction_worker``
        call. This separation gives ``main.py``'s lifespan full
        control over when the worker begins polling -- after
        recovery completes, after every other subsystem is up,
        etc. -- while still exposing the instance for inspection.
        """
        return self._worker

    @property
    def batch_service(self) -> Optional["MemoryBatchService"]:
        """The batch orchestration service, or ``None``.
        Available only when the extraction pipeline is up.
        Callers (the batch HTTP router) must treat ``None`` as
        "AI extraction is not running" and return 503 -- there
        is no meaningful way to run a batch without the outbox,
        scanner, and trigger router that ``_initialize_extraction``
        wires together.
        """
        return self._batch_service

    # ------------------------------------------------------------------
    # Embedding subsystem (Phase 4)
    # ------------------------------------------------------------------
    @property
    def embedding_enabled(self) -> bool:
        """True when the embedding pipeline is initialized.
        ``False`` when:
        * ``settings.embedding.enabled`` is ``False``,
        * no ``model_key`` is configured,
        * the memory mode does not permit writes,
        * the provider is not ``sqlite_fts``,
        * initialization failed.
        Note that ``embedding_enabled == True`` does NOT guarantee
        the worker is RUNNING -- use ``embedding_worker.is_running``
        to check the run-loop state. The worker is created at init
        but only started by ``start_embedding_worker()``.
        """
        return self._embedding_worker is not None

    @property
    def embedding_outbox(self) -> Optional["EmbeddingOutbox"]:
        """The embedding jobs outbox, or ``None`` when disabled."""
        return self._embedding_outbox

    @property
    def embedding_resolver(self) -> Optional["EmbeddingModelResolver"]:
        """The resolver built from the current vault + metadata snapshot.
        Exposed for diagnostics endpoints and tests. Production code
        should not need to look inside -- the worker owns the only
        consumer contract (``list_models()`` for reverse lookup).
        """
        return self._embedding_resolver

    @property
    def embedding_worker(self) -> Optional["EmbeddingWorker"]:
        """The embedding worker instance, or ``None``.
        Created during ``_initialize_embedding`` but only STARTED by
        an explicit ``start_embedding_worker`` call. This separation
        mirrors the extraction worker's design (see ``worker``
        property above) and gives the lifespan hook full control
        over when the worker begins claiming jobs.
        """
        return self._embedding_worker

    @property
    def vec_repository(self) -> Optional["SqliteVecRepository"]:
        """The sqlite-vec repository, or ``None``.
        Exposed so reindex / reembed admin endpoints can call
        ``reindex_namespace`` without needing a live worker.
        """
        return self._vec_repository

    @property
    def last_search_mode(self) -> str:
        """Strategy used by the most recent memory search.
        One of:
        * ``"hybrid"`` -- both FTS and vector contributed and
        their ranked lists were fused via RRF.
        * ``"vector"`` -- vector search produced results but
        FTS returned nothing (or failed).
        * ``"fts"``    -- FTS-only (the default; also the result
        when vector search was skipped for filter reasons,
        returned no results, or raised).
        The property NEVER returns ``"none"`` -- ``"fts"`` is the
        correct honest answer for both "no hybrid exists" and
        "hybrid exists but has not searched yet". A distinct
        ``"none"`` would mislead callers into thinking memory
        search is unconfigured, when in fact pure FTS search may
        be fully operational.
        Read by ``POST /api/memory/search`` to include a
        ``search_mode`` field in its response, so the operator
        can verify whether semantic recall actually contributed
        to the results they are looking at. Also useful for
        diagnostics dashboards that want to confirm hybrid is
        wired correctly.
        The property is safe to call at any time -- when hybrid
        is not initialized (embedding disabled, no model selected,
        or startup failed), it returns ``"fts"`` without raising,
        which is the correct answer: pure FTS was the only
        available strategy.
        """
        if self._hybrid_provider is None:
            # No hybrid pipeline -- by definition, the effective
            # search strategy is FTS-only. Do NOT return "none"
            # here: "none" is for "the service hasn't searched
            # yet", which is different from "no hybrid exists".
            # The caller of this property is typically building a
            # response right after a search, and "fts" is a
            # meaningful, accurate value.
            return "fts"
        mode = self._hybrid_provider.last_search_mode
        # ``last_search_mode`` on the hybrid is None only BEFORE
        # its first search. After a search, it is one of
        # "hybrid" / "vector" / "fts". Callers reach this
        # property post-search, so None is practically impossible
        # -- but default to "fts" defensively.
        return mode if mode is not None else "fts"

    @property
    def agentic_enabled(self) -> bool:
        """True when agentic retrieval can run.
        ``False`` means ``retrieve_agentic`` returns the standard
        ``retrieve`` context instead of a synthesized answer.
        """
        return (
            self._agentic_orchestrator is not None
            or self._agentic_retriever is not None
        )

    @property
    def agentic_graph_enabled(self) -> bool:
        """True when the agentic pipeline will consult the graph.
        Requires BOTH agentic retrieval and graph search to be
        enabled: the orchestrator receives ``_graph_search``, which
        only exists when ``retrieval.graph_search_enabled`` is on.
        """
        orchestrator = self._agentic_orchestrator
        if orchestrator is None:
            return False
        return bool(getattr(orchestrator, "graph_enabled", False))

    @property
    def agentic_retriever(self) -> Optional["MultiHopRetriever"]:
        """The agentic multi-hop retriever, or ``None``."""
        return self._agentic_retriever

    @property
    def agentic_orchestrator(
        self,
    ) -> Optional["AgenticRAGOrchestrator"]:
        """The agentic orchestrator, or ``None`` (sub-phase 6D)."""
        return self._agentic_orchestrator

    @property
    def graph_search(self) -> Optional["GraphSearch"]:
        """The live graph searcher, or ``None``.
        ``None`` means graph search will contribute nothing: either
        ``retrieval.graph_search_enabled`` is off, or the graph was
        never initialized. Exposed for diagnostics and for the
        ``/api/memory/search`` response's ``search_mode`` reporting.
        """
        return self._graph_search

    @property
    def graph_enabled(self) -> bool:
        """True when knowledge-graph INDEXING is initialized."""
        return self._graph_indexer is not None

    @property
    def graph_store(self) -> Optional["GraphStore"]:
        """The graph store, or ``None`` when indexing is off."""
        return self._graph_store

    @property
    def graph_indexer(self) -> Optional["GraphIndexer"]:
        """The graph indexer, or ``None`` when indexing is off."""
        return self._graph_indexer
