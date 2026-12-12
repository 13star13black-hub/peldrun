# backend/omweb/memory/manager/memory_service_parts/embedding_queue.py
"""
PELDRUN Memory Platform - embedding worker start/stop.

The embedding worker has no "real transport" gate: embeddings always
talk to a real HTTP endpoint, and the worker only exists when the
operator enabled embedding AND configured a model_key.
"""
from __future__ import annotations

import logging

logger = logging.getLogger("omweb.memory.manager.service")


class EmbeddingQueueMixin:
    """Embedding worker control for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Embedding queue (Phase 4)
    # ------------------------------------------------------------------
    async def start_embedding_worker(self) -> bool:
        """Start the embedding worker.
        Unlike ``start_extraction_worker``, no "real transport" gate
        is required: embeddings always talk to a real HTTP endpoint
        (LM Studio, OpenAI, Ollama, etc.). The worker is created
        during ``_initialize_embedding`` ONLY when the operator has
        enabled embedding AND a model_key is configured -- if it
        exists here, it is ready to run.
        Returns
        -------
        bool
        True when the worker is running after this call.
        False when:
        * the embedding pipeline was not initialized
        (embedding disabled, no model_key, mode not
        writable, provider not sqlite_fts, or init
        failed),
        * ``worker.start()`` itself raised (logged at
        ERROR; state is consistent).
        Idempotent: calling on an already-running worker is a
        no-op that returns True.
        Never raises. All failure modes are logged and reported
        as ``False``.
        """
        if self._embedding_worker is None:
            logger.debug(
                "start_embedding_worker: embedding pipeline not "
                "initialized; nothing to start."
            )
            return False
        if self._embedding_worker.is_running:
            logger.debug(
                "start_embedding_worker: worker already running."
            )
            return True
        try:
            await self._embedding_worker.start()
            logger.info(
                "EmbeddingWorker started (worker_id=%s, "
                "models_in_snapshot=%d).",
                self._embedding_worker.worker_id,
                len(self._embedding_resolver)
                if self._embedding_resolver is not None
                else 0,
            )
            return True
        except Exception as exc:
            logger.error(
                "start_embedding_worker: worker.start() failed: %s",
                exc,
                exc_info=True,
            )
            return False

    async def stop_embedding_worker(
        self, *, timeout_seconds: int = 30
    ) -> None:
        """Stop the embedding worker gracefully.
        Idempotent: safe to call when the worker is not running
        or was never created. Never raises -- a shutdown path
        must not throw, because that would skip subsequent
        cleanup steps in the lifespan hook.
        The current in-flight job's row will be recovered by
        ``recover_stale_running`` on the next startup.
        """
        if (
            self._embedding_worker is None
            or not self._embedding_worker.is_running
        ):
            return
        try:
            await self._embedding_worker.stop(
                timeout_seconds=timeout_seconds
            )
            logger.info("EmbeddingWorker stopped.")
        except Exception as exc:
            logger.warning(
                "stop_embedding_worker failed (non-fatal): %s", exc,
            )
