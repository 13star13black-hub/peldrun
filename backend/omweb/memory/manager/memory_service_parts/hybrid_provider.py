# backend/omweb/memory/manager/memory_service_parts/hybrid_provider.py
"""
PELDRUN Memory Platform - hybrid (FTS + vector) provider build.

Owns ``_build_hybrid_provider`` and its background wrapper. The build is
best-effort: any failure leaves retrieval on FTS while the embedding
worker keeps writing vectors.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from omweb.memory.manager.memory_service_parts.lazy_graph_search import (
    _LazyGraphSearch,
)

logger = logging.getLogger("omweb.memory.manager.service")


class HybridProviderMixin:
    """Hybrid retrieval construction for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Internal: hybrid retrieval build (Phase 5)
    # ------------------------------------------------------------------
    async def _build_hybrid_provider(
        self,
        *,
        resolver: "EmbeddingModelResolver",
        model_key: str,
        mem_repo: "SqliteMemoryRepository",
        vec_repo: "SqliteVecRepository",
        db_path: Path,
    ) -> bool:
        """Build the hybrid retrieval pipeline. Returns True on success.
        Steps (each may fail -- the whole method is best-effort):
        1. Resolve the model in the resolver (should never fail
        given ``_initialize_embedding`` already validated
        that the model_key is in the snapshot, but a
        race-free resolver can still raise).
        2. Determine the vector dimension:
        a. ``resolved.known_dimensions`` (from metadata),
        b. ``vec_repo.vec0_dimension`` (in-session cache --
        set if the worker already ran this process),
        c. read from disk via ``sqlite_master`` (persistent
        cache across boots),
        d. probe the model endpoint (slow, only on first
        boot with embedding enabled).
        3. Build the embedder, hydration adapter,
        ``SqliteVecProvider``, and ``HybridMemoryProvider``.
        4. Commit ``self._vec_provider`` and
        ``self._hybrid_provider``.
        On any failure: log a warning, null out both fields (so
        the ``provider`` property falls through to FTS), and
        return ``False``. The caller (``_initialize_embedding``)
        continues normally -- the worker still writes embeddings;
        only the read path stays on FTS until the operator fixes
        the underlying issue and restarts.
        See also
        --------
        * ``HybridMemoryProvider`` (``omweb.memory.manager.hybrid_provider``)
        * ``SqliteVecProvider``   (``peldrun.memory.retrieval.vector_search``)
        * ``SqliteVectorHydration`` (``omweb.memory.storage.vector_hydration``)
        """
        # ---- 1. Resolve the model in the resolver ------------
        try:
            resolved = resolver.resolve(model_key)
        except Exception as exc:
            logger.warning(
                "MemoryService._build_hybrid_provider: resolver "
                "cannot resolve model_key %r: %s",
                model_key,
                exc,
            )
            return False
        # ---- 2. Determine dimensions -------------------------
        dimensions = await self._resolve_embedding_dimensions(
            resolved=resolved,
            vec_repo=vec_repo,
            db_path=db_path,
        )
        if dimensions is None or dimensions <= 0:
            logger.info(
                "MemoryService: hybrid retrieval DISABLED -- "
                "vector dimensions for model %r could not be "
                "resolved (probe failed or model unreachable). "
                "Retrieval will remain FTS-only until the next "
                "restart succeeds in probing. The embedding "
                "worker still runs and writes vectors -- this "
                "only affects the READ path.",
                model_key,
            )
            return False
        # ---- 2b. Ensure vec0 schema + auto-reindex -----------
        #
        # Two things happen here:
        #
        #   1. ``ensure_vec0_table(dimensions)`` guarantees the
        #      table is at the correct dimension AND uses cosine
        #      metric. If either check fails -- dimension drift
        #      after a model switch, or a legacy L2 table from
        #      before the FIX-VEC0-COSINE patch -- the table is
        #      dropped and recreated. This is safe: the source
        #      of truth is ``memory_embeddings``, and vec0 is a
        #      pure index.
        #
        #   2. If the vec0 table is EMPTY after the ensure call
        #      (the state right after a fresh rebuild, OR on a
        #      brand-new deployment), reindex from
        #      ``memory_embeddings`` for the ACTIVE model. This
        #      is what turns an empty index back into a
        #      populated one WITHOUT requiring the operator to
        #      click Reindex manually. Typical cost: <1s for
        #      thousands of rows.
        #
        # Both steps are best-effort: a failure here logs a
        # warning but does NOT abort the hybrid build (search
        # would degrade to FTS-only, which is still better than
        # no search at all).
        try:
            await vec_repo.ensure_vec0_table(dimensions)
            existing_count = await vec_repo.count_vec0_rows()
            if existing_count == 0:
                logger.info(
                    "MemoryService: vec0 is empty after schema "
                    "check (fresh build or cosine migration); "
                    "reindexing from memory_embeddings for "
                    "model %r/%r at dim %d.",
                    resolved.model_id,
                    resolved.model_version,
                    dimensions,
                )
                indexed = await vec_repo.reindex_namespace(
                    model_id=resolved.model_id,
                    model_version=resolved.model_version,
                    dimension=dimensions,
                )
                logger.info(
                    "MemoryService: auto-reindex wrote %d "
                    "vector(s) into vec0.",
                    indexed,
                )
            else:
                logger.debug(
                    "MemoryService: vec0 already populated "
                    "(%d rows); skipping auto-reindex.",
                    existing_count,
                )
        except Exception as reindex_err:
            logger.warning(
                "MemoryService: vec0 schema check / auto-reindex "
                "failed (search will be FTS-only until manual "
                "reindex): %s",
                reindex_err,
                exc_info=True,
            )
        # ---- 3. Build the collaborator chain -----------------
        embedder = None
        try:
            from omweb.memory.storage.vector_hydration import (
                SqliteVectorHydration,
            )
            from peldrun.memory.retrieval.vector_search import (
                SqliteVecProvider,
            )
            from peldrun.memory.embeddings.provider import (
                OpenAICompatEmbeddingProvider,
            )
            from omweb.memory.manager.hybrid_provider import (
                HybridMemoryProvider,
            )
            # Hydration: converts vector-search ids into full
            # MemoryEntry instances, filtering by scope. Reuses
            # the SAME SqliteMemoryRepository instance the
            # embedding worker holds -- no second connection
            # stack, no duplicated schema setup.
            hydration = SqliteVectorHydration(mem_repo)
            # Long-lived embedder for the READ path. The worker
            # creates its own short-lived embedder per job (see
            # its invariant #1); this one lives for the lifetime
            # of the pipeline and is closed in
            # ``_close_embedding`` when ``_vec_provider`` is
            # nulled.
            embedder = OpenAICompatEmbeddingProvider(
                base_url=resolved.base_url,
                api_key=resolved.api_key,
                model_id=resolved.model_id,
                model_version=resolved.model_version,
                dimensions=dimensions,
                extra_headers=resolved.extra_headers or None,
            )
            # Vector search provider: composes embedder +
            # backend + hydration. Implements the ``search``
            # surface HybridMemoryProvider consumes.
            vec_provider = SqliteVecProvider(
                embedding_provider=embedder,
                vector_backend=vec_repo,
                hydration_backend=hydration,
                model_id=resolved.model_id,
                model_version=resolved.model_version,
                dimensions=dimensions,
            )
            # Phase 5A: build the optional LLM reranker.
            #
            # Returns None ONLY when no LLM model is resolvable
            # at all (no extraction model AND no fallback marked
            # memory model). When a model IS configured, the
            # reranker is ALWAYS built -- the runtime gate for
            # ``retrieval.rerank_enabled`` happens INSIDE
            # ``CrossEncoderReranker.rerank()`` via
            # ``rerank_enabled_provider``. This is why
            # ``reload_settings`` toggling the flag takes effect
            # on the NEXT search WITHOUT a rebuild: the reranker
            # instance already exists; only the runtime gate
            # needs to flip. See ``_build_reranker_if_configured``
            # for the full rationale.
            reranker = self._build_reranker_if_configured()
            # Hybrid: wraps the FTS provider (from lifecycle)
            # and the vector provider. Delegates ALL non-search
            # methods to FTS via ``__getattr__``.
            hybrid = HybridMemoryProvider(
                fts_provider=self._lifecycle.provider,
                vec_provider=vec_provider,
                reranker=reranker,
                # Phase 6B: a LATE-BINDING proxy, not the searcher
                # itself -- see ``_LazyGraphSearch`` for why the
                # graph is not yet built at this point and why the
                # flag must be re-read on every search.
                graph_search=_LazyGraphSearch(self),
                # R4/C2: wire strategy + thresholds from settings so they
                # have a real effect on the live hybrid path.
                rrf_k=self._lifecycle.settings.retrieval.rrf_k,
                min_vector_similarity=(
                    self._lifecycle.settings.retrieval.min_vector_similarity
                ),
                mode=self._lifecycle.settings.retrieval.mode,
            )
            # ---- 4. Commit state -------------------------
            self._vec_provider = vec_provider
            self._hybrid_provider = hybrid
            if reranker is not None:
                rerank_status = (
                    "ON"
                    if reranker.is_active
                    else "NO-OP (model unresolved)"
                )
                rerank_suffix = " and rerank via LLM"
            else:
                rerank_status = "off (no model configured)"
                rerank_suffix = ""
            logger.info(
                "MemoryService: hybrid retrieval ENABLED "
                "(dimensions=%d, model=%r, rrf_k=%d, "
                "reranker=%s). Search will fuse FTS (BM25) with "
                "vector similarity%s.",
                dimensions,
                resolved.model_id,
                hybrid.rrf_k,
                rerank_status,
                rerank_suffix,
            )
            return True
        except Exception as exc:
            logger.warning(
                "MemoryService: hybrid provider construction "
                "failed -- retrieval will remain FTS-only: %s",
                exc,
                exc_info=True,
            )
            self._hybrid_provider = None
            self._vec_provider = None
            # Best-effort cleanup of the orphaned embedder
            # (its HTTP client should be released explicitly;
            # relying on GC is fragile when the process keeps
            # running for a long time).
            if embedder is not None:
                try:
                    await embedder.close()
                except Exception:
                    pass
            return False

    async def _build_hybrid_provider_in_background(
        self,
        *,
        resolver: "EmbeddingModelResolver",
        model_key: str,
        mem_repo: "SqliteMemoryRepository",
        vec_repo: "SqliteVecRepository",
        db_path: Path,
    ) -> None:
        """Background wrapper around ``_build_hybrid_provider``.
        [FIX-BOOT-HANG] Why this exists as a separate method:
        * ``_build_hybrid_provider`` itself is unchanged --
        it still contains the full build logic and its own
        try/except. This method only wraps it in a
        background task with clear log prefixes.
        * ``asyncio.CancelledError`` is caught and re-raised
        so shutdown (which cancels the task) does not log
        as a failure -- the operator sees "cancelled
        (server shutting down)" not "raised unexpectedly".
        * All log lines start with ``[hybrid-build]`` so an
        operator grepping the boot log can see exactly
        when the background task started, succeeded, or
        failed, separately from the synchronous startup
        messages.
        Never raises. ``asyncio.create_task`` has no exception
        handler attached, so this method MUST absorb everything
        except CancelledError (which must propagate for
        correct task cleanup).
        """
        try:
            logger.info(
                "[hybrid-build] Starting background hybrid build "
                "(model_key=%r). Server startup is NOT blocked; "
                "retrieval uses FTS-only until this completes.",
                model_key,
            )
            success = await self._build_hybrid_provider(
                resolver=resolver,
                model_key=model_key,
                mem_repo=mem_repo,
                vec_repo=vec_repo,
                db_path=db_path,
            )
            if success:
                logger.info(
                    "[hybrid-build] Hybrid provider READY. All "
                    "subsequent searches use FTS + Vector fusion."
                )
            else:
                logger.warning(
                    "[hybrid-build] Hybrid build returned False "
                    "(probe failed or pipeline unavailable). "
                    "Retrieval remains FTS-only until the next "
                    "successful boot."
                )
        except asyncio.CancelledError:
            logger.info(
                "[hybrid-build] Background build cancelled "
                "(server shutting down)."
            )
            raise
        except Exception as exc:
            logger.error(
                "[hybrid-build] Background build raised "
                "unexpectedly: %s. Retrieval remains FTS-only.",
                exc,
                exc_info=True,
            )
