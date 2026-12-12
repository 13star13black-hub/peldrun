# backend/omweb/memory/manager/memory_service_parts/service_state.py
"""
PELDRUN Memory Platform - MemoryService construction and state fields.

Owns ``__init__`` and every instance attribute declaration. No behaviour
beyond construction lives here. Composed into ``MemoryService`` by
``backend/omweb/memory/manager/memory_service.py``.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

from omweb.memory.manager.memory_lifecycle import (
    MemoryLifecycleManager,
)
from omweb.memory.manager.memory_settings_manager import (
    MemorySettingsManager,
)


class ServiceStateMixin:
    """Constructor + instance state for ``MemoryService``."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        settings_path: Optional[Path] = None,
        *,
        outbox_db_path: Optional[Path] = None,
        extraction_settings_provider: Optional[
            Callable[[], Optional[object]]
        ] = None,
        transport_provider: Optional[
            Callable[[], Optional[object]]
        ] = None,
    ) -> None:
        """Construct an uninitialized ``MemoryService``.
        The service is NOT usable until ``ainitialize()`` completes.
        Properties that need an open provider raise
        ``RuntimeError`` before then -- see the lifecycle manager's
        module docstring for the rationale on fail-fast access.
        Parameters
        ----------
        db_path
        Override for the SQLite database file. ``None`` uses
        ``<storage_root>/memory.db``. Tests pass a temp path.
        settings_path
        Override for the settings JSON file. ``None`` uses
        ``<storage_root>/memory_settings.json``. Tests pass a
        temp path.
        outbox_db_path
        Override for the extraction outbox's SQLite file.
        ``None`` (default) reuses ``db_path`` -- the outbox
        and the memory repository share ONE database file
        (the schema for both was created by
        ``migrations.apply_schema``). Only override this in
        tests that need physically separated DBs.
        extraction_settings_provider
        Callable returning the extraction settings object
        (typically ``MemoryAISettings`` from Phase 3), or
        ``None`` when the extraction pipeline is not
        configured. The returned object is duck-typed: it
        MUST expose ``enabled``, ``extraction_enabled``,
        ``extraction_trigger``, and an ``extraction``
        attribute with ``provider_id`` and ``model_id``.
        When this parameter is ``None`` (the backward-
        compatible default), extraction is entirely disabled
        -- no outbox, no worker, no session watcher. Every
        extraction-related method on the service returns
        ``None`` immediately.
        transport_provider
        Optional callable returning a real LLM transport
        function (the same callable ``MemoryModelGateway``
        accepts as its ``transport=`` argument). This is
        the production injection point through which the
        ``peldrun.llm`` wiring supplies the real transport.
        When ``None`` (the default), the extraction pipeline
        is still BUILT -- outbox, scanner, router, watcher,
        orchestrator, and worker instances all exist and are
        accessible via their public properties -- but
        ``start_extraction_worker()`` REFUSES to start the
        worker. This preserves the safe default: jobs can be
        enqueued and inspected (for Batch UI, tests, and
        diagnostics), but no LLM call is ever attempted with
        the default stub transport.
        Tests inject a mock transport through this parameter
        to exercise the full extraction pipeline end-to-end.
        """
        self._settings_manager = MemorySettingsManager(path=settings_path)
        self._lifecycle = MemoryLifecycleManager(
            settings_manager=self._settings_manager,
            db_path=db_path,
        )
        self._initialized = False
        # --- Extraction subsystem (Phase 1-C) ---
        # All references are ``None`` until ``_initialize_extraction``
        # succeeds. Every public extraction entry point must check for
        # ``None`` before delegating.
        self._outbox_db_path: Optional[Path] = outbox_db_path
        self._extraction_settings_provider: Optional[
            Callable[[], Optional[object]]
        ] = extraction_settings_provider
        self._outbox: Optional["MemoryOutbox"] = None
        self._scanner: Optional["MemorySessionScanner"] = None
        self._trigger_router: Optional["TriggerRouter"] = None
        self._status_watcher: Optional["SessionStatusWatcher"] = None
        self._orchestrator: Optional["ExtractionOrchestrator"] = None
        self._worker: Optional["MemoryExtractionWorker"] = None
        # --- Transport (production LLM wiring) ---
        # ``_has_real_transport`` becomes True only when the caller
        # supplied a ``transport_provider`` AND it returned a non-None
        # object. ``start_extraction_worker`` uses this to refuse
        # starting the worker in "no real LLM" configurations --
        # which prevents queued jobs from failing repeatedly with
        # ``NotImplementedError`` from the default stub transport.
        self._transport_provider: Optional[
            Callable[[], Optional[object]]
        ] = transport_provider
        self._has_real_transport: bool = False
        # --- Batch subsystem (Phase 3) ---
        # Constructed lazily inside ``_initialize_extraction``
        # (only when extraction is enabled) and cleared in
        # ``_close_extraction``. None until then.
        self._batch_service: Optional["MemoryBatchService"] = None
        # --- Embedding subsystem (Phase 4) ---
        # All references are ``None`` until ``_initialize_embedding``
        # succeeds. Every public embedding entry point must check for
        # ``None`` before delegating.
        #
        # Unlike extraction, the embedding pipeline DOES NOT depend on
        # a real transport being injected -- embeddings always talk to
        # a real HTTP endpoint (LM Studio, OpenAI, Ollama, etc.). The
        # gate is instead "user has enabled embedding in settings AND
        # a model_key is configured".
        #
        # ``_embedding_active_model_key`` records the model_key used
        # to build the current resolver. ``reload_settings`` compares
        # it against the freshly loaded model_key to decide whether a
        # full pipeline rebuild is required.
        self._embedding_outbox: Optional["EmbeddingOutbox"] = None
        self._embedding_resolver: Optional["EmbeddingModelResolver"] = None
        self._embedding_worker: Optional["EmbeddingWorker"] = None
        self._vec_repository: Optional["SqliteVecRepository"] = None
        self._memory_repository: Optional["SqliteMemoryRepository"] = None
        self._embedding_active_model_key: Optional[str] = None
        # --- Hybrid retrieval (Phase 5) ---
        #
        # ``_vec_provider`` wraps the vector backend with a
        # long-lived embedder and the hydration adapter. It
        # implements the ``search`` surface the hybrid wrapper
        # consumes. Closed in ``_close_embedding`` alongside the
        # vec repository.
        #
        # ``_hybrid_provider`` wraps ``lifecycle.provider`` (the
        # FTS provider) and ``_vec_provider``. When both are
        # available, ``provider`` (see the property below)
        # returns the hybrid; otherwise it falls through to the
        # raw FTS provider.
        #
        # Both fields are ``None`` until ``_initialize_embedding``
        # succeeds AND dimensions are resolvable. Any failure in
        # that chain leaves them at ``None`` -- the memory
        # subsystem continues to serve retrieval via FTS exactly
        # as it did before hybrid was introduced.
        self._vec_provider: Optional["SqliteVecProvider"] = None
        self._hybrid_provider: Optional["HybridMemoryProvider"] = None
        # [FIX-BOOT-HANG] Background task that builds the hybrid
        # provider without blocking FastAPI startup. The build
        # involves an HTTP ``probe_dimensions`` call to the model
        # provider, which can hang for 30+ seconds when the
        # provider is unreachable. Running it in a background
        # task makes startup instant; ``service.provider`` falls
        # through to FTS until the task succeeds.
        self._hybrid_build_task: Optional[asyncio.Task] = None
        # --- Knowledge graph (Phase 6) ---
        #
        # The graph pipeline is INDEPENDENT of the embedding pipeline
        # in principle (it needs a repository + an LLM, not a vector
        # index), so it may run with embedding disabled. It reuses
        # ``_memory_repository`` when embedding built one, and
        # otherwise opens its own repository
        # (``_owns_graph_repository`` records which case applies so
        # ``_close_graph`` only closes what it opened).
        #
        # Every field is ``None`` until ``_initialize_graph``
        # succeeds. ``_write_pipeline_provider`` passes
        # ``_graph_indexer`` to the write pipeline, so a ``None``
        # indexer means "writes do not touch the graph" -- exactly
        # the pre-Phase-6 behavior.
        self._graph_repository: Optional[
            "SqliteMemoryRepository"
        ] = None
        self._owns_graph_repository: bool = False
        self._graph_store: Optional["GraphStore"] = None
        self._graph_extractor: Optional["EntityExtractor"] = None
        self._graph_indexer: Optional["GraphIndexer"] = None
        #: Phase 6B: the live graph search target. ``None`` when
        #: ``retrieval.graph_search_enabled`` is off or the graph has
        #: not been initialized. ``HybridMemoryProvider`` receives a
        #: ``_LazyGraphSearch`` wrapper (below) rather than this
        #: object directly, because the hybrid is built inside
        #: ``_initialize_embedding`` -- BEFORE ``_initialize_graph``
        #: runs. The wrapper resolves the live value on every search,
        #: so the ordering no longer matters and enabling the flag
        #: later does not require rebuilding the hybrid.
        self._graph_search: Optional["GraphSearch"] = None
        # Background backfill loop. Started only when the extractor
        # is actually configured; cancelled in ``_close_graph``.
        self._graph_backfill_task: Optional[asyncio.Task] = None
        # --- Agentic RAG (Phase 6, sub-phases 6C/6D) ---
        #
        # These components are reachable ONLY through
        # ``retrieve_agentic``. They are never consulted by
        # ``retrieve``, which must stay inside the dispatcher's
        # per-turn latency budget -- an agentic run costs several
        # LLM calls by design.
        #
        # All ``None`` until ``_initialize_agentic`` succeeds. That
        # initializer performs NO await, so it cannot hang startup;
        # a failure simply makes ``retrieve_agentic`` fall back to
        # the standard path.
        self._agentic_rewriter: Optional[
            "QueryRewriter"
        ] = None
        self._agentic_synthesizer: Optional[
            "EvidenceSynthesizer"
        ] = None
        self._agentic_retriever: Optional[
            "MultiHopRetriever"
        ] = None
        self._agentic_orchestrator: Optional[
            "AgenticRAGOrchestrator"
        ] = None
        # --- Retrieval failure observability (audit R5) ---
        # Incremented by the dispatcher when retrieve() raises. The
        # count and last error are surfaced via retrieval_failure_stats
        # so a retrieval failure is never silently invisible.
        self._retrieval_failure_count: int = 0
        self._last_retrieval_error: Optional[str] = None
