# backend/omweb/memory/manager/memory_service_parts/service_lifecycle.py
"""
PELDRUN Memory Platform - MemoryService lifecycle.

Owns ``ainitialize``, ``aclose``, the process-wide LLM concurrency
application, and the ``purge_scope`` admin operation (which the chat /
project deletion flow uses to hard-delete a scope's memories). Boot /
shutdown ORDER is load-bearing; the comments below are the original
ones and describe it.
"""
from __future__ import annotations

import logging

from peldrun.memory.domain.enums import MemoryScope

logger = logging.getLogger("omweb.memory.manager.service")


class ServiceLifecycleMixin:
    """Startup / shutdown orchestration for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def ainitialize(self) -> None:
        """Initialize the underlying lifecycle manager and provider.
        Idempotent. On DISABLED mode, uses ``NullMemoryProvider`` and
        never touches the DB file (see ``MemoryLifecycleManager``).
        Failures during provider open degrade gracefully to a null
        provider -- the service stays "available" (initialized) but
        every ``retrieve`` returns an empty context.
        After the provider is ready, initializes the extraction
        pipeline (Phase 1-C) if the extraction settings say it is
        enabled AND the provider is a SQLite provider. Extraction
        failures are logged but never block startup -- a broken
        extraction subsystem degrades to "no auto-extraction",
        which is safer than failing the whole memory service.
        """
        if self._initialized:
            return
        await self._lifecycle.ainitialize()
        self._initialized = True
        # Phase 1-C: bring up extraction if configured.
        try:
            await self._initialize_extraction()
        except Exception as exc:
            logger.warning(
                "MemoryService: extraction initialization failed "
                "(auto-extraction will be unavailable): %s",
                exc,
                exc_info=True,
            )
        # Phase 4: bring up embedding pipeline if configured.
        #
        # Runs AFTER extraction so that the shared SqliteMemoryRepository
        # schema (memories + FTS) is guaranteed to be applied by the
        # extraction pipeline's first connection. In practice the schema
        # is applied lazily on the first _get_conn() call, but ordering
        # extraction first gives a warm schema for the embedding path.
        try:
            await self._initialize_embedding()
        except Exception as exc:
            logger.warning(
                "MemoryService: embedding initialization failed "
                "(semantic search / reindex will be unavailable "
                "until restart): %s",
                exc,
                exc_info=True,
            )
        # Phase 6: bring up knowledge-graph indexing if configured.
        #
        # Runs AFTER embedding so it can REUSE ``_memory_repository``
        # when the embedding pipeline built one (one connection pool
        # per process beats two competing writers on the same WAL
        # file). It still works with embedding disabled: it opens its
        # own repository in that case.
        #
        # ``_initialize_graph`` performs no await at all, so it cannot
        # contribute to a startup hang.
        try:
            await self._initialize_graph()
        except Exception as exc:
            logger.warning(
                "MemoryService: graph initialization failed "
                "(knowledge-graph indexing will be unavailable "
                "until restart): %s",
                exc,
                exc_info=True,
            )
        # Apply the process-wide LLM concurrency limit BEFORE any
        # background indexing task can start, so the very first batch
        # write is already serialized.
        self._apply_llm_concurrency()
        # Phase 6C: build the agentic pipeline (opt-in).
        #
        # Also await-free, so it cannot delay startup. Gated on
        # ``retrieval.agentic_enabled`` because an agentic run costs
        # several LLM calls; it is never reachable from the
        # dispatcher's per-turn ``retrieve``.
        try:
            await self._initialize_agentic()
        except Exception as exc:
            logger.warning(
                "MemoryService: agentic initialization failed "
                "(agentic retrieval will fall back to the standard "
                "path): %s",
                exc,
                exc_info=True,
            )
        logger.info(
            "MemoryService initialized (mode=%s, provider=%s, "
            "extraction=%s, embedding=%s, graph=%s).",
            self._lifecycle.settings.mode.value,
            self._lifecycle.settings.provider_id,
            "enabled" if self._outbox is not None else "disabled",
            "enabled" if self._embedding_worker is not None else "disabled",
            "enabled" if self._graph_indexer is not None else "disabled",
        )

    async def aclose(self) -> None:
        """Close the provider and reset state. Idempotent.
        Safe to call before ``ainitialize()`` -- FastAPI's lifespan
        hook runs this from a ``finally`` block that may execute
        after a failed startup.
        Closes the extraction subsystem FIRST (outbox, then
        lifecycle) so that no in-flight job can attempt to write
        to a provider being torn down underneath it.
        """
        if not self._initialized and not self._lifecycle.is_ready:
            return
        # Close the GRAPH first: it borrows the repository's
        # connections and dispatches background tasks. Cancelling it
        # before the embedding pipeline tears down that repository
        # is the only safe order -- otherwise a running backfill
        # would issue a query against a closing connection.
        await self._close_agentic()
        await self._close_graph()
        # Stop embedding FIRST -- it only depends on the SQLite
        # repositories and the embedding outbox, both of which are
        # owned exclusively by this pipeline. Stopping it before
        # extraction is a matter of ordering discipline: if a future
        # refactor adds a shared resource, this is the correct
        # dependency direction (embedding -> extraction -> lifecycle).
        await self._close_embedding()
        await self._close_extraction()
        await self._lifecycle.aclose()
        self._initialized = False
        logger.info("MemoryService closed.")

    # ------------------------------------------------------------------
    # Internal: memory-LLM concurrency
    # ------------------------------------------------------------------
    def _apply_llm_concurrency(self) -> None:
        """Push ``ai.llm_max_concurrency`` into the process-wide gate.
        Called on initialize and on every settings reload. The gate
        lives in ``peldrun.memory.llm_contracts`` because it must cover
        entity extraction, query rewriting, gap analysis, AND evidence
        synthesis together: all four are ``/chat/completions`` calls to
        the same model, and a single-slot local runtime interleaves
        overlapping requests into unparseable output.
        Never raises: a malformed setting must not break startup.
        """
        try:
            from peldrun.memory.llm_contracts import (
                configure_llm_concurrency,
            )
            ai_settings = getattr(
                self._lifecycle.settings, "ai", None
            )
            limit = int(
                getattr(ai_settings, "llm_max_concurrency", 1) or 1
            )
            configure_llm_concurrency(limit)
            if limit > 1:
                logger.info(
                    "MemoryService: memory LLM concurrency set to %d "
                    "(safe only for a provider with real concurrency "
                    "headroom; a local runtime serves one at a time).",
                    limit,
                )
            else:
                logger.debug(
                    "MemoryService: memory LLM calls serialized "
                    "(llm_max_concurrency=1)."
                )
        except Exception as exc:  # noqa: BLE001 -- never fatal
            logger.warning(
                "MemoryService: could not apply llm_max_concurrency "
                "(defaulting to serialized calls): %s", exc,
            )

    # ------------------------------------------------------------------
    # Scope purge (admin / deletion-coordinator entry point)
    # ------------------------------------------------------------------
    async def purge_scope(
        self,
        scope_type: MemoryScope,
        scope_id: str,
    ) -> int:
        """Hard-delete every memory entry owned by a scope.

        Used by the chat / project deletion flow
        (``routers/chats.py``) to guarantee that deleting the chat
        also deletes its memories -- the missing step that previously
        left ghost memories behind.

        Delegates to ``self.provider.purge_scope``. The provider is
        the single component that knows whether vector / graph
        backends also need to be purged (SQLite + vector + graph in
        hybrid mode; SQLite only in the default FTS-only mode).

        Parameters
        ----------
        scope_type
            ``MemoryScope.CHAT`` for a chat, ``MemoryScope.PROJECT``
            for a project, ``MemoryScope.USER`` for explicit user-
            scope deletion. Must be one of those members; passing
            ``MemoryScope.AGENT`` is allowed by the type system but
            currently only ``CHAT`` and ``PROJECT`` have live
            callers.
        scope_id
            The concrete scope id (``chat_id``, ``project_id``, or
            ``user_id``). Must be non-empty; the underlying
            repository raises ``MemoryValidationError`` otherwise.

        Returns
        -------
        int
            The number of primary memory rows removed. ``0`` means
            the scope was already empty -- a valid success result,
            not a failure. The caller MUST NOT interpret ``0`` as
            "purge failed": it means "no work to do".

        Raises
        ------
        RuntimeError
            When the service has not been initialized. The caller
            has a programming error (the lifespan hook must call
            ``ainitialize`` first); this is not a runtime failure
            the deletion coordinator should swallow.
        MemoryUnavailableError
            When the underlying provider cannot execute the purge
            (backend down, disk full, provider not open). The
            caller MUST treat a raise as "purge did not complete"
            and NOT proceed with chat / project deletion -- the
            fail-closed policy is the whole point of adding this
            method to the deletion flow.
        """
        if not self._initialized:
            raise RuntimeError(
                "MemoryService is not initialized. Call ainitialize() "
                "before purge_scope()."
            )
        return await self.provider.purge_scope(scope_type, scope_id)
