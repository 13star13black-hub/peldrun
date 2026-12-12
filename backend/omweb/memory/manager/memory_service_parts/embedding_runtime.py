# backend/omweb/memory/manager/memory_service_parts/embedding_runtime.py
"""
PELDRUN Memory Platform - embedding pipeline construction / teardown.

Owns ``_initialize_embedding`` (gates, sqlite-vec probe, snapshot +
resolver, outbox, repositories, worker, background hybrid build) and
``_close_embedding`` (ordered teardown).
"""
from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("omweb.memory.manager.service")


class EmbeddingRuntimeMixin:
    """Embedding subsystem lifecycle for ``MemoryService``."""

    async def _initialize_embedding(self) -> None:
        """Bring up the embedding pipeline when it is applicable.
        Preconditions (all must pass, otherwise return early with a
        DEBUG/INFO log explaining why):
        1. ``settings.embedding`` exists and is a dict/object.
        2. ``settings.embedding.enabled`` is True.
        3. ``settings.embedding.model_key`` is a non-empty string.
        4. ``mode.can_write`` is True -- the worker writes
        embeddings (vectors) to ``memory_embeddings`` and
        ``memory_vectors``. Read-only or disabled mode cannot
        support that.
        5. ``provider_id == "sqlite_fts"`` -- the only provider
        that exposes the ``memory_embeddings`` / ``memory_vectors``
        tables this pipeline depends on.
        Construction order (matches the worker's dependency graph):
        1. ``build_embedding_model_snapshot`` -- read vault +
        metadata, produce the typed snapshot. Fail-soft.
        2. ``EmbeddingModelResolver(snapshot)`` -- typed registry.
        This WILL raise ``ValueError`` if the snapshot contains
        any key/model_key mismatch, which is why the
        ``snapshot_builder`` module must never register the
        same instance under a second (bare) key.
        3. ``EmbeddingOutbox(db_path).open()`` -- durable job
        queue for embedding work (separate from extraction).
        4. ``SqliteMemoryRepository(db_path)`` -- reads memories'
        content for embedding. Lazy connection (no open()
        needed).
        5. ``SqliteVecRepository(db_path)`` -- writes vectors into
        ``memory_embeddings`` + the vec0 index. Lazy connection
        (no open() needed).
        6. ``EmbeddingWorker(...)`` -- created but NOT started.
        The worker is intentionally NOT started here. ``main.py``'s
        lifespan hook calls ``start_embedding_worker()`` after this
        returns, which gives the shutdown hook the same explicit
        ordering control that the extraction worker already has.
        Any exception during construction is logged at WARNING and
        leaves every ``self._embedding_*`` field at ``None`` --
        embedding is simply unavailable, and the memory subsystem
        continues to serve retrieval / extraction normally. This is
        the correct degradation: a broken embedding pipeline must
        never block startup.
        """
        # ---- 1. Settings gate --------------------------------
        settings = self._lifecycle.settings
        embedding_cfg = getattr(settings, "embedding", None)
        if embedding_cfg is None:
            logger.debug(
                "MemoryService: no embedding settings; embedding "
                "pipeline disabled."
            )
            return
        if not getattr(embedding_cfg, "enabled", False):
            logger.debug(
                "MemoryService: embedding.enabled=False; "
                "embedding pipeline disabled."
            )
            return
        model_key = getattr(embedding_cfg, "model_key", None)
        if not isinstance(model_key, str) or not model_key.strip():
            logger.info(
                "MemoryService: embedding.enabled=True but no "
                "model_key configured. Embedding pipeline will "
                "NOT start until the operator selects a model "
                "via PATCH /api/memory/settings."
            )
            return
        # ---- 2. Mode + provider gate -------------------------
        if not settings.mode.can_write:
            logger.info(
                "MemoryService: embedding skipped -- memory mode "
                "%r does not permit writes (embedding writes "
                "vectors to the DB).",
                settings.mode.value,
            )
            return
        if settings.provider_id != "sqlite_fts":
            logger.info(
                "MemoryService: embedding skipped -- provider %r "
                "is not sqlite_fts.",
                settings.provider_id,
            )
            return
        # ---- 2b. Verify sqlite-vec is available -------------
        #
        # [TASK 4.12a-2] Fail FAST before the worker is built.
        #
        # Without this gate, a deployment with
        # ``embedding.enabled=True`` but missing the
        # ``sqlite-vec`` package would build the worker, let it
        # claim jobs, call the embedding provider N times, and
        # only THEN fail with ``Vec0UnavailableError`` on the
        # first vec0 write attempt -- retrying until each job's
        # ``max_attempts`` is exhausted.
        #
        # The check costs one :memory: connection (<20 ms). The
        # alternative costs one wasted API call per memory per
        # reindex attempt. Cheap insurance against a
        # configuration mistake that would otherwise be invisible
        # in the boot log.
        #
        # Failure mode: log at ERROR and return WITHOUT building
        # the pipeline. The embedding worker is not created, so
        # no jobs are ever claimed. The outbox remains on disk
        # with any existing ``pending`` jobs -- they survive the
        # restart and can be processed once the operator installs
        # the missing package. Memory retrieval continues to
        # operate on FTS (no semantic recall) during this
        # degraded state, which is the correct behavior.
        from omweb.memory.storage.vector_repository import (
            SqliteVecRepository,
        )
        if not SqliteVecRepository.probe_availability():
            logger.error(
                "MemoryService: embedding.enabled=True but "
                "sqlite-vec cannot be loaded on this Python "
                "installation. The embedding pipeline CANNOT "
                "start. Jobs already in the outbox will remain "
                "'pending' until sqlite-vec is installed. "
                "Install with:  pip install sqlite-vec  "
                "(a precompiled wheel exists for CPython 3.11+ "
                "on Windows, macOS, and Linux). Then restart "
                "the server. Memory retrieval will continue to "
                "serve results via FTS (keyword-only, no "
                "semantic recall) during this degraded state."
            )
            return
        # ---- 3. Lazy imports --------------------------------
        from omweb.memory.jobs.embedding_worker import (
            EmbeddingWorker,
        )
        from omweb.memory.jobs.outbox import EmbeddingOutbox
        from omweb.memory.manager.snapshot_builder import (
            build_embedding_model_snapshot,
        )
        from omweb.memory.storage.repository import (
            SqliteMemoryRepository,
        )
        from omweb.memory.storage.vector_repository import (
            SqliteVecRepository,
        )
        from peldrun.memory.embeddings.model_resolver import (
            EmbeddingModelResolver,
        )
        # ---- 4. Snapshot + resolver -------------------------
        try:
            snapshot = build_embedding_model_snapshot()
        except Exception as exc:
            logger.warning(
                "MemoryService: build_embedding_model_snapshot() "
                "raised; embedding pipeline will not start: %s",
                exc,
                exc_info=True,
            )
            return
        if not snapshot:
            logger.info(
                "MemoryService: embedding snapshot is EMPTY "
                "(no embedding models marked in metadata or in "
                "the vault's embedding_models index). Pipeline "
                "will not start until at least one model is "
                "configured. model_key=%r",
                model_key,
            )
            return
        if model_key not in snapshot:
            # Configured model_key does not resolve. This is NOT a
            # fatal error -- the operator may simply have hit
            # PATCH before running Scan Models on the provider.
            # Jobs enqueued by /reindex will fail with
            # MODEL_NOT_CONFIGURED at claim time, which is
            # diagnosable from the jobs table.
            logger.warning(
                "MemoryService: embedding model_key %r does not "
                "resolve in the snapshot (known keys: %s). The "
                "worker will start but every job for this model "
                "will fail with MODEL_NOT_CONFIGURED until the "
                "model is re-scanned and re-selected.",
                model_key,
                list(snapshot.keys())[:5],
            )
        try:
            resolver = EmbeddingModelResolver(snapshot)
        except Exception as exc:
            # This is the exact failure mode our snapshot_builder
            # fix prevents. If it fires, the snapshot_builder still
            # has a key/model_key mismatch bug -- log loudly.
            logger.error(
                "MemoryService: EmbeddingModelResolver "
                "construction failed -- the snapshot contains a "
                "key/model_key mismatch. See snapshot_builder.py "
                "for the key invariant. Cause: %s",
                exc,
                exc_info=True,
            )
            return
        # ---- 5. Open outbox --------------------------------
        db_path = self._outbox_db_path or self._lifecycle.db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            embedding_outbox = EmbeddingOutbox(db_path)
            await embedding_outbox.open()
        except Exception as exc:
            logger.warning(
                "MemoryService: EmbeddingOutbox open failed; "
                "embedding pipeline will not start: %s",
                exc,
                exc_info=True,
            )
            return
        # ---- 6. Repositories (lazy, no await) -------------
        try:
            mem_repo = SqliteMemoryRepository(db_path)
            vec_repo = SqliteVecRepository(db_path)
        except Exception as exc:
            logger.warning(
                "MemoryService: repository construction failed; "
                "embedding pipeline will not start: %s",
                exc,
                exc_info=True,
            )
            try:
                await embedding_outbox.close()
            except Exception:
                pass
            return
        # ---- 7. Worker (created, NOT started) --------------
        try:
            worker = EmbeddingWorker(
                outbox=embedding_outbox,
                resolver=resolver,
                vector_repository=vec_repo,
                memory_repository=mem_repo,
            )
        except Exception as exc:
            logger.warning(
                "MemoryService: EmbeddingWorker construction "
                "failed; embedding pipeline will not start: %s",
                exc,
                exc_info=True,
            )
            try:
                await embedding_outbox.close()
            except Exception:
                pass
            return
        # ---- 8. Commit worker + repos FIRST --------------
        #
        # Commit these BEFORE attempting the hybrid build so
        # that a hybrid failure (e.g. LM Studio unreachable at
        # boot) does NOT prevent the worker from writing
        # embeddings. Hybrid is a retrieval enhancement -- it
        # must never disable the write path.
        self._embedding_outbox = embedding_outbox
        self._embedding_resolver = resolver
        self._embedding_worker = worker
        self._vec_repository = vec_repo
        self._memory_repository = mem_repo
        self._embedding_active_model_key = model_key.strip()
        # ---- 9. Attempt hybrid retrieval build (BACKGROUND) ----
        #
        # [FIX-BOOT-HANG] The hybrid build includes an HTTP
        # ``probe_dimensions`` call to the model provider (LM
        # Studio, OpenAI, ...) on the very first boot with
        # embedding enabled and no cached vec0 table. If the
        # provider is UNREACHABLE (LM Studio not started yet,
        # network down, credentials wrong), that HTTP call can
        # take 30+ seconds to time out. Running it synchronously
        # blocks the ENTIRE FastAPI startup -- the server does
        # not accept requests until the probe returns or fails.
        # That is the user-visible freeze observed at boot.
        #
        # Fix: run the entire hybrid build in a BACKGROUND TASK.
        # Startup returns immediately; ``service.provider`` falls
        # through to FTS until the task succeeds (typically
        # milliseconds when the provider is up, or up to 3
        # seconds when it is down thanks to the probe timeout
        # added in ``_resolve_embedding_dimensions``). Once the
        # task completes, ``_hybrid_provider`` is populated and
        # every subsequent search uses hybrid automatically --
        # no restart needed.
        #
        # Cancellation: if a PREVIOUS hybrid build task is still
        # running (only possible via ``reload_settings`` calling
        # ``_initialize_embedding`` again before the previous
        # task finished), cancel it first. Otherwise the previous
        # task could complete AFTER the new one and set
        # ``_hybrid_provider`` to a stale model's provider.
        _old_task = self._hybrid_build_task
        self._hybrid_build_task = None
        if _old_task is not None and not _old_task.done():
            try:
                _old_task.cancel()
                await _old_task
            except (asyncio.CancelledError, Exception):
                pass
        self._hybrid_build_task = asyncio.create_task(
            self._build_hybrid_provider_in_background(
                resolver=resolver,
                model_key=model_key.strip(),
                mem_repo=mem_repo,
                vec_repo=vec_repo,
                db_path=db_path,
            ),
            name="memory-hybrid-build",
        )
        logger.info(
            "MemoryService: embedding pipeline initialized "
            "(model_key=%r, models_in_snapshot=%d, outbox_db=%s, "
            "worker_id=%s, hybrid=%s). Worker will start when "
            "start_embedding_worker() is called.",
            self._embedding_active_model_key,
            len(resolver),
            db_path,
            worker.worker_id,
            "enabled"
            if self._hybrid_provider is not None
            else "disabled",
        )

    async def _close_embedding(self) -> None:
        """Tear down the embedding pipeline. Idempotent.
        Shutdown ordering mirrors ``_close_extraction``:
        1. Stop the worker FIRST (waits for the current job).
        2. Close the outbox (the worker's transition methods --
        complete/fail/retry -- require the outbox to remain
        open until after the worker stops).
        3. Close the SQLite repositories. Their ``close_all()``
        is synchronous; failure here is logged and swallowed
        so that a broken repository cannot prevent the
        lifecycle provider from closing.
        Repositories are closed LAST because other pipelines may
        share the same DB file (WAL permits concurrent access), but
        nothing else owns references to these specific instances.
        """
        # ---- 0a. Cancel in-flight hybrid build task ------
        #
        # [FIX-BOOT-HANG] If a hybrid build is still running
        # when shutdown starts (the operator quit the server
        # before the background probe finished), cancel it.
        # Waiting is unnecessary -- the task's only side effect
        # is setting ``_hybrid_provider``, which we are about
        # to null anyway. Cancelling first (before nulling in
        # 0b) prevents a race where the in-flight task sets
        # ``_hybrid_provider`` back to a value AFTER we null it.
        task = self._hybrid_build_task
        self._hybrid_build_task = None
        if task is not None and not task.done():
            try:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            except Exception:
                pass
        # ---- 0b. Hybrid + vec provider --------------------
        #
        # Null the hybrid wrapper BEFORE tearing down the rest
        # of the chain. The hybrid holds references to BOTH
        # ``self._lifecycle.provider`` (FTS) and
        # ``self._vec_provider``. If a concurrent caller reads
        # ``self.provider`` mid-teardown, they would otherwise
        # see a hybrid whose vec side is already closing. Nulling
        # the wrapper first makes the caller fall through to the
        # FTS provider, which remains open until lifecycle
        # shutdown runs (after this method).
        self._hybrid_provider = None
        self._vec_provider = None
        # ---- 1. Worker ------------------------------------
        worker = self._embedding_worker
        self._embedding_worker = None
        if worker is not None and worker.is_running:
            try:
                await worker.stop(timeout_seconds=30)
                logger.info("MemoryService: embedding worker stopped.")
            except Exception as exc:
                logger.warning(
                    "MemoryService: embedding worker stop "
                    "failed (non-fatal): %s", exc,
                )
        # ---- 2. Resolver + active model key ---------------
        self._embedding_resolver = None
        self._embedding_active_model_key = None
        # ---- 3. Outbox ------------------------------------
        outbox = self._embedding_outbox
        self._embedding_outbox = None
        if outbox is not None:
            try:
                await outbox.close()
                logger.info(
                    "MemoryService: embedding outbox closed."
                )
            except Exception as exc:
                logger.warning(
                    "MemoryService: embedding outbox close "
                    "failed (non-fatal): %s", exc,
                )
        # ---- 4. Repositories (sync close) -----------------
        vec_repo = self._vec_repository
        self._vec_repository = None
        if vec_repo is not None:
            try:
                vec_repo.close_all()
            except Exception as exc:
                logger.warning(
                    "MemoryService: vec repository close "
                    "failed (non-fatal): %s", exc,
                )
        mem_repo = self._memory_repository
        self._memory_repository = None
        if mem_repo is not None:
            try:
                mem_repo.close_all()
            except Exception as exc:
                logger.warning(
                    "MemoryService: memory repository close "
                    "failed (non-fatal): %s", exc,
                )
