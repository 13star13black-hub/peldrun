# backend/omweb/memory/manager/memory_service_parts/embedding_dimensions.py
"""
PELDRUN Memory Platform - vector dimension resolution.

Cheapest-first chain: metadata -> in-session cache -> on-disk vec0 schema
-> HTTP probe (hard-capped). Each step fails soft into the next one.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger("omweb.memory.manager.service")


class EmbeddingDimensionsMixin:
    """Vector dimension resolution for ``MemoryService``."""

    async def _resolve_embedding_dimensions(
        self,
        *,
        resolved,
        vec_repo: "SqliteVecRepository",
        db_path: Path,
    ) -> Optional[int]:
        """Return the vector dimension for the active model, or ``None``.
        Resolution order (fastest / cheapest first):
        1. ``resolved.known_dimensions`` -- persisted in
        ``models_metadata.json`` by a previous successful
        probe (future optimisation -- currently ``None``
        because the worker does not persist, but the
        plumbing is there).
        2. ``vec_repo.vec0_dimension`` -- in-session cache. Set
        if the worker already ran in THIS process (e.g.
        ``reload_settings`` triggered a rebuild after the
        worker processed jobs).
        3. Read from disk via ``sqlite_master`` -- survives
        process restarts. Skips the probe entirely on
        subsequent boots after the table has been created.
        4. Probe the model endpoint (HTTP call). SLOW path,
        used only on truly first boot with embedding enabled
        AND no prior vec0 table.
        Every step is wrapped in its own try/except -- a failure
        in one step falls through to the next, never aborts the
        chain with an exception.
        """
        if resolved.known_dimensions is not None:
            return resolved.known_dimensions
        try:
            if vec_repo.vec0_dimension > 0:
                return vec_repo.vec0_dimension
        except Exception:
            pass
        try:
            existing = await asyncio.to_thread(
                self._probe_existing_dimension, db_path,
            )
            if existing > 0:
                return existing
        except Exception:
            pass
        if resolved.base_url is None:
            logger.debug(
                "MemoryService._resolve_embedding_dimensions: no "
                "base_url for %r; cannot probe.",
                resolved.model_id,
            )
            return None
        from peldrun.memory.embeddings.provider import (
            OpenAICompatEmbeddingProvider,
        )
        # [FIX-PROBE-TIMEOUT] Hard 3-second cap on the probe.
        #
        # Without this cap, an unreachable provider (LM Studio
        # not yet started, network down, wrong base_url) can
        # block the probe for the provider's default socket
        # timeout -- commonly 30s or more. Even though the
        # hybrid build now runs in a background task (see
        # ``_build_hybrid_provider_in_background``), a long
        # hang there keeps ``service.provider`` on FTS-only
        # for the whole duration, which is confusing when the
        # provider is genuinely just slow to warm up.
        #
        # 3 seconds is the right cap:
        #   * sufficient for a healthy embedding endpoint on
        #     a local network to respond (typical: 50-300ms),
        #   * short enough that an unreachable endpoint does
        #     NOT appear as a freeze -- the operator sees
        #     "[hybrid-build] Hybrid build returned False"
        #     within seconds,
        #   * does not prevent recovery -- once LM Studio
        #     starts, the operator restarts PELDRUN and the
        #     probe succeeds normally.
        #
        # ``asyncio.wait_for`` raises ``asyncio.TimeoutError``
        # on expiry; caught by the explicit branch below so the
        # log message is precise ("timed out") rather than the
        # generic "failed: " message.
        _PROBE_TIMEOUT_SECONDS = 3.0
        try:
            probed = await asyncio.wait_for(
                OpenAICompatEmbeddingProvider.probe_dimensions(
                    base_url=resolved.base_url,
                    api_key=resolved.api_key,
                    model_id=resolved.model_id,
                ),
                timeout=_PROBE_TIMEOUT_SECONDS,
            )
            if isinstance(probed, int) and probed > 0:
                logger.info(
                    "MemoryService: probed %r dimensions = %d "
                    "(first boot with embedding enabled).",
                    resolved.model_id,
                    probed,
                )
                return probed
            logger.warning(
                "MemoryService: probe_dimensions for %r returned "
                "an invalid value: %r",
                resolved.model_id,
                probed,
            )
            return None
        except asyncio.TimeoutError:
            logger.warning(
                "MemoryService: probe_dimensions for %r timed out "
                "after %.1fs -- model provider is unreachable. "
                "Hybrid retrieval remains FTS-only. Once the "
                "provider is available, restart the server to "
                "enable hybrid.",
                resolved.model_id,
                _PROBE_TIMEOUT_SECONDS,
            )
            return None
        except Exception as exc:
            logger.warning(
                "MemoryService: probe_dimensions for %r failed: %s",
                resolved.model_id,
                exc,
            )
            return None

    @staticmethod
    def _probe_existing_dimension(db_path: Path) -> int:
        """Read the vec0 dimension from disk, if the table exists.
        Opens a short-lived connection, reads ``sqlite_master.sql``
        for ``memory_vectors``, parses ``FLOAT[N]``. Does NOT load
        the sqlite-vec extension (not needed -- ``sqlite_master``
        is plain SQLite).
        Returns 0 when the file, the table, or the parse fails.
        Callers (``_resolve_embedding_dimensions``) treat 0 as
        "no cached dimension" and move to the probe step.
        """
        import sqlite3
        from omweb.memory.storage.vector_repository import (
            SqliteVecRepository,
        )
        if not db_path.exists():
            return 0
        try:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            try:
                return SqliteVecRepository._read_existing_vec0_dimension(
                    conn
                )
            finally:
                conn.close()
        except Exception:
            return 0
