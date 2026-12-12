# backend/omweb/memory/manager/memory_service_parts/graph_runtime.py
"""
PELDRUN Memory Platform - knowledge graph lifecycle (Phase 6A/6B).

The READ half (graph search) and the WRITE half (indexing) have
different preconditions; both are built here, plus the background
backfill loop and the ordered teardown.
"""
from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("omweb.memory.manager.service")


class GraphRuntimeMixin:
    """Knowledge-graph lifecycle for ``MemoryService``."""

    async def _initialize_graph(self) -> None:
        """Bring up the knowledge-graph subsystem when applicable.
        Two INDEPENDENT halves
        ----------------------
        The graph has a read side and a write side, and they have
        different preconditions:
        * **READ** (graph search, sub-phase 6B) needs only a store
        over an existing v6 database. No LLM, no write
        permission -- searching a graph that was populated
        earlier is perfectly valid on a READ_ONLY deployment.
        * **WRITE** (indexing, sub-phase 6A) needs a writable
        mode, the AI master switch, the indexing flag, and a
        resolvable agentic model.
        Keeping them separate is what makes "search a graph that
        was built yesterday" work without forcing indexing back on.
        Preconditions for the READ half: ``retrieval.graph_search_enabled``
        and ``provider_id == "sqlite_fts"``.
        Boot safety
        -----------
        This method performs NO ``await``. Construction is pure
        Python object building, so it cannot contribute to a
        startup hang. The only background work it starts is the
        backfill loop, which sleeps before its first tick.
        Graceful degradation
        --------------------
        Any failure leaves the corresponding ``_graph_*`` fields at
        ``None``: graph search and/or indexing is simply
        unavailable, writes are unaffected, and retrieval stays on
        FTS/hybrid exactly as before.
        """
        settings = self._lifecycle.settings
        ai = getattr(settings, "ai", None)
        retrieval = getattr(settings, "retrieval", None)
        want_search = bool(
            getattr(retrieval, "graph_search_enabled", False)
        )
        want_index = bool(
            ai is not None
            and getattr(ai, "enabled", False)
            and getattr(ai, "graph_indexing_enabled", False)
        )
        if not want_search and not want_index:
            logger.debug(
                "MemoryService: graph disabled "
                "(graph_search_enabled=%s, graph_indexing_enabled=%s).",
                want_search,
                want_index,
            )
            return
        if settings.provider_id != "sqlite_fts":
            logger.info(
                "MemoryService: graph skipped -- provider %r is "
                "not sqlite_fts (the v6 tables only exist there).",
                settings.provider_id,
            )
            return
        # ---- Store (shared by both halves) ----------------------
        #
        # Lazy imports (consistent with the rest of this file).
        from omweb.memory.storage.graph_store import GraphStore
        from omweb.memory.storage.repository import (
            SqliteMemoryRepository,
        )
        # Reuse the embedding pipeline's repository when it exists:
        # ONE connection pool per process avoids two writers
        # competing on the same WAL file. Fall back to a dedicated
        # repository when embedding is disabled, and remember that
        # we own it so ``_close_graph`` can release it.
        repository = self._memory_repository
        owns_repository = False
        if repository is None:
            db_path = self._outbox_db_path or self._lifecycle.db_path
            try:
                db_path.parent.mkdir(parents=True, exist_ok=True)
                repository = SqliteMemoryRepository(db_path)
            except Exception as exc:
                logger.warning(
                    "MemoryService: could not open a repository for "
                    "the graph (%s: %s); graph disabled.",
                    type(exc).__name__, exc,
                )
                return
            owns_repository = True
        store = GraphStore(repository)
        self._graph_repository = repository
        self._owns_graph_repository = owns_repository
        self._graph_store = store
        # ---- READ half: graph search target ---------------------
        if want_search:
            from peldrun.memory.graph.graph_search import GraphSearch
            self._graph_search = GraphSearch(
                store,
                max_depth=int(
                    getattr(retrieval, "graph_search_max_depth", 2)
                    or 2
                ),
                memories_per_entity=int(
                    getattr(
                        retrieval,
                        "graph_search_memories_per_entity",
                        20,
                    )
                    or 20
                ),
                max_relations_per_entity=int(
                    getattr(
                        retrieval, "graph_search_max_relations", 20
                    )
                    or 20
                ),
                min_query_entities=int(
                    getattr(
                        retrieval,
                        "graph_search_min_query_entities",
                        1,
                    )
                    or 1
                ),
            )
            logger.info(
                "MemoryService: graph SEARCH enabled "
                "(max_depth=%d, memories_per_entity=%d).",
                self._graph_search.max_depth,
                self._graph_search._memories_per_entity
                if hasattr(self._graph_search, "_memories_per_entity")
                else 20,
            )
        # ---- WRITE half: indexing ------------------------------
        if not want_index:
            return
        if not settings.mode.can_write:
            logger.info(
                "MemoryService: graph indexing skipped -- mode %r "
                "does not permit writes (indexing persists graph "
                "rows).",
                settings.mode.value,
            )
            return
        model = self._resolve_agentic_model()
        if model is None:
            logger.info(
                "MemoryService: graph indexing enabled but no "
                "agentic model resolved (set ai.agentic.model_id "
                "in Settings -> Memory -> AI). Indexing stays "
                "inactive until a model is selected."
            )
            return
        provider_id, model_id = model
        from omweb.memory.graph.indexer import GraphIndexer
        from peldrun.memory.graph.entity_extractor import (
            EntityExtractor,
        )
        # ---- Gateway + extractor --------------------------------
        agentic_cfg = getattr(ai, "agentic", None)
        extra_body = dict(
            getattr(agentic_cfg, "extraction_extra_body", {}) or {}
        )
        gateway = self._build_agentic_gateway(extra_body)
        # Extraction tuning is shared with the Phase 1 extractor, so
        # the values are re-clamped here: a 45s per-memory deadline
        # (sensible for a whole conversation) would let a single
        # background indexing task occupy the provider for far too
        # long. 2..20s bounds it.
        raw_timeout = float(
            getattr(agentic_cfg, "timeout_seconds", 5) or 5
        )
        timeout_seconds = max(2.0, min(raw_timeout, 20.0))
        raw_tokens = int(
            getattr(agentic_cfg, "max_output_tokens", 800) or 800
        )
        max_output_tokens = max(128, min(raw_tokens, 4000))
        extractor = EntityExtractor(
            gateway,
            provider_id=provider_id,
            model_id=model_id,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )
        indexer = GraphIndexer(store=store, extractor=extractor)
        # ---- Commit the write half ------------------------------
        self._graph_extractor = extractor
        self._graph_indexer = indexer
        # ---- Background backfill --------------------------------
        interval = int(
            getattr(ai, "graph_backfill_interval_seconds", 900)
            or 900
        )
        self._graph_backfill_task = asyncio.create_task(
            self._graph_backfill_loop(interval),
            name="memory-graph-backfill",
        )
        logger.info(
            "MemoryService: graph INDEXING initialized "
            "(provider=%r, model=%r, timeout=%.1fs, "
            "backfill_interval=%ss, owns_repository=%s).",
            provider_id,
            model_id,
            timeout_seconds,
            interval,
            owns_repository,
        )

    async def _graph_backfill_loop(
        self, interval_seconds: int
    ) -> None:
        """Background loop that indexes un-indexed memories.
        This is what makes graph coverage EVENTUALLY complete for
        writes that bypass ``MemoryWritePipeline``: the
        ``memory_save`` tool, import batches, failed indexing tasks,
        and every memory created before graph indexing was enabled.
        The first tick is delayed (at most 60s) so startup never
        competes with the first burst of user traffic. A failure in
        one tick is logged and the loop continues -- a transient
        provider outage must not stop indexing for the rest of the
        process lifetime.
        """
        try:
            await asyncio.sleep(min(60, max(1, interval_seconds)))
            while True:
                try:
                    await self.run_graph_backfill_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "MemoryService: graph backfill tick failed "
                        "(will retry): %s", exc,
                    )
                await asyncio.sleep(max(1, interval_seconds))
        except asyncio.CancelledError:
            logger.debug("MemoryService: graph backfill loop cancelled.")
            raise

    async def run_graph_backfill_once(self) -> int:
        """Index ONE batch of un-indexed memories.
        Returns the number of memories that produced at least one
        entity. Public so an operator endpoint (or a test) can force
        a tick without waiting for the timer.
        Never raises; ``0`` when graph indexing is inactive.
        """
        store = self._graph_store
        indexer = self._graph_indexer
        if store is None or indexer is None or not indexer.is_active:
            return 0
        ai = self._graph_ai_settings()
        batch = int(
            getattr(ai, "graph_backfill_batch_size", 20) or 20
        )
        try:
            entries = await store.list_unindexed_memories(
                limit=batch
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "MemoryService: graph backfill could not list "
                "un-indexed memories: %s", exc,
            )
            return 0
        indexed = 0
        for entry in entries:
            try:
                produced = await indexer.index_memory(entry)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "MemoryService: graph backfill failed for %r: %s",
                    getattr(entry, "memory_id", None), exc,
                )
                continue
            if produced:
                indexed += 1
        if indexed:
            logger.info(
                "MemoryService: graph backfill indexed %d "
                "memory/memories (batch=%d).",
                indexed, batch,
            )
        return indexed

    async def _close_graph(self) -> None:
        """Tear down graph indexing. Idempotent; never raises.
        Order matters:
        1. Cancel the backfill loop (it holds the longest-lived
        reference to the store).
        2. Drain per-write indexing tasks so no task is left
        writing into a closing repository -- an orphan task
        would log "Task was destroyed but it is pending" and
        leave half-written links.
        3. Close the repository ONLY when this service opened it
        (the embedding pipeline owns the other case).
        """
        task = self._graph_backfill_task
        self._graph_backfill_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            from omweb.memory.manager.write_pipeline import (
                drain_graph_tasks,
            )
            drained = await drain_graph_tasks(5.0)
            if drained:
                logger.debug(
                    "MemoryService: drained %d in-flight graph "
                    "indexing task(s) on shutdown.", drained,
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "MemoryService: graph task drain failed: %s", exc,
            )
        if self._owns_graph_repository and (
            self._graph_repository is not None
        ):
            try:
                self._graph_repository.close_all()
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "MemoryService: graph repository close failed: %s",
                    exc,
                )
        self._graph_repository = None
        self._owns_graph_repository = False
        self._graph_store = None
        self._graph_extractor = None
        self._graph_indexer = None
        self._graph_search = None
