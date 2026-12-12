# backend/omweb/memory/manager/memory_service_parts/settings_reload.py
"""
PELDRUN Memory Platform - hot settings reload.

Owns ``reload_settings``: the lifecycle reload plus the four subsystem
re-evaluation blocks (extraction, embedding, graph, agentic). Every block
is best-effort; a failure never breaks PATCH /api/memory/settings.
"""
from __future__ import annotations

import logging

from peldrun.memory.domain import MemorySettings

logger = logging.getLogger("omweb.memory.manager.service")


class SettingsReloadMixin:
    """Settings reload orchestration for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Settings reload
    # ------------------------------------------------------------------
    async def reload_settings(self) -> MemorySettings:
        """Re-read settings from disk and apply them.
        Delegates to ``MemoryLifecycleManager.reload_settings``,
        which performs the surgical rebuild logic (rebuild the
        provider only when ``provider_id`` or the DISABLED boundary
        changed; otherwise just swap the settings reference).
        [PHASE 3 FIX] After the lifecycle reload, this method ALSO
        re-evaluates the extraction pipeline. This is what makes
        the "user enables AI in the UI, extraction starts
        immediately" flow work without a server restart:
        * settings flipped from disabled -> enabled:
        ``_close_extraction()`` then ``_initialize_extraction()``
        -- the pipeline is rebuilt with fresh settings.
        * settings flipped from enabled -> disabled:
        ``_close_extraction()`` -- the pipeline is torn down.
        * settings unchanged (enabled state same):
        no-op. The running pipeline stays as-is.
        The extraction re-init is best-effort: any failure is
        logged at WARNING and swallowed, so a broken settings file
        or a transport init error never breaks the caller (which
        is typically the ``PATCH /api/memory/settings`` endpoint).
        The caller receives the successfully-reloaded settings
        regardless of extraction state.
        Used by ``PATCH /api/memory/settings`` (P1.8) and by the
        ``main.py`` lifespan if a reload-on-SIGHUP hook is added
        later.
        Raises
        ------
        RuntimeError
        When called before ``ainitialize()``.
        """
        new_settings = await self._lifecycle.reload_settings()
        logger.info(
            "MemoryService settings reloaded (mode=%s, provider=%s).",
            new_settings.mode.value,
            new_settings.provider_id,
        )
        # --- Phase 3: re-evaluate extraction pipeline -------------
        try:
            ai = getattr(new_settings, "ai", None)
            want_enabled = (
                ai is not None
                and getattr(ai, "enabled", False)
                and getattr(ai, "extraction_enabled", False)
                and new_settings.mode.can_write
                and new_settings.provider_id == "sqlite_fts"
            )
            have_enabled = self._outbox is not None
            if want_enabled and not have_enabled:
                # Pipeline off -> on. Build a fresh pipeline.
                logger.info(
                    "MemoryService: AI extraction enabled via "
                    "settings reload; initializing pipeline."
                )
                try:
                    await self._initialize_extraction()
                    logger.info(
                        "MemoryService: extraction pipeline started "
                        "via reload."
                    )
                except Exception as init_err:
                    logger.warning(
                        "MemoryService: extraction reload failed "
                        "(non-fatal): %s", init_err,
                    )
            elif not want_enabled and have_enabled:
                # Pipeline on -> off. Tear down.
                logger.info(
                    "MemoryService: AI extraction disabled via "
                    "settings reload; stopping pipeline."
                )
                try:
                    await self._close_extraction()
                    logger.info(
                        "MemoryService: extraction pipeline stopped "
                        "via reload."
                    )
                except Exception as close_err:
                    logger.warning(
                        "MemoryService: extraction close during "
                        "reload failed (non-fatal): %s", close_err,
                    )
            # else: state unchanged -> nothing to do.
        except Exception as reload_err:
            logger.warning(
                "MemoryService: extraction reload check failed "
                "(non-fatal): %s", reload_err,
            )
        # --- Phase 4: re-evaluate embedding pipeline --------------
        #
        # Three cases drive action:
        #
        #   1. off -> on:  initialize fresh pipeline.
        #   2. on  -> off: tear down pipeline.
        #   3. on  -> on WITH model_key change: full rebuild --
        #      the resolver must be reconstructed against the new
        #      model so that _resolve_model() finds jobs whose
        #      model_id matches the newly-selected model.
        #
        # The "on -> on with no change" case is a no-op. Changing
        # unrelated settings (batch size, min relevance, etc.)
        # does not require rebuilding the embedding pipeline.
        #
        # All failure paths are logged and swallowed -- a broken
        # embedding reload must not prevent the caller (PATCH
        # /api/memory/settings) from returning the successfully-
        # reloaded settings.
        try:
            emb = getattr(new_settings, "embedding", None)
            want_embedding_enabled = (
                emb is not None
                and getattr(emb, "enabled", False)
                and isinstance(
                    getattr(emb, "model_key", None), str
                )
                and bool(getattr(emb, "model_key", "").strip())
                and new_settings.mode.can_write
                and new_settings.provider_id == "sqlite_fts"
            )
            have_embedding_enabled = (
                self._embedding_worker is not None
            )
            new_model_key = (
                getattr(emb, "model_key", None) if emb else None
            )
            new_model_key_clean = (
                new_model_key.strip()
                if isinstance(new_model_key, str)
                else None
            )
            model_key_changed = (
                have_embedding_enabled
                and new_model_key_clean
                != self._embedding_active_model_key
            )
            if want_embedding_enabled and not have_embedding_enabled:
                logger.info(
                    "MemoryService: embedding enabled via "
                    "settings reload; initializing pipeline."
                )
                try:
                    await self._initialize_embedding()
                    logger.info(
                        "MemoryService: embedding pipeline "
                        "started via reload."
                    )
                except Exception as init_err:
                    logger.warning(
                        "MemoryService: embedding init during "
                        "reload failed (non-fatal): %s",
                        init_err,
                    )
            elif (
                not want_embedding_enabled
                and have_embedding_enabled
            ):
                logger.info(
                    "MemoryService: embedding disabled via "
                    "settings reload; stopping pipeline."
                )
                try:
                    await self._close_embedding()
                    logger.info(
                        "MemoryService: embedding pipeline "
                        "stopped via reload."
                    )
                except Exception as close_err:
                    logger.warning(
                        "MemoryService: embedding close during "
                        "reload failed (non-fatal): %s",
                        close_err,
                    )
            elif (
                want_embedding_enabled
                and have_embedding_enabled
                and model_key_changed
            ):
                logger.info(
                    "MemoryService: embedding model_key changed "
                    "(%r -> %r) via settings reload; rebuilding "
                    "pipeline.",
                    self._embedding_active_model_key,
                    new_model_key_clean,
                )
                try:
                    await self._close_embedding()
                    await self._initialize_embedding()
                except Exception as rebuild_err:
                    logger.warning(
                        "MemoryService: embedding rebuild during "
                        "reload failed (non-fatal): %s",
                        rebuild_err,
                    )
            # else: state unchanged -> nothing to do.
        except Exception as emb_reload_err:
            logger.warning(
                "MemoryService: embedding reload check failed "
                "(non-fatal): %s", emb_reload_err,
            )
        # --- Phase 6: re-evaluate graph indexing ------------------
        #
        # Three cases drive action, mirroring the embedding block:
        #
        #   1. off -> on: initialize.
        #   2. on  -> off: tear down (stopping the backfill loop and
        #      draining in-flight tasks).
        #   3. on  -> on WITH a model change: rebuild, because the
        #      extractor captured the old provider/model pair at
        #      construction and would keep calling it otherwise.
        #
        # The "on -> on, no change" case is a no-op: changing
        # backfill interval or batch size is read from settings on
        # every tick, so it needs no rebuild.
        try:
            ai_cfg = getattr(new_settings, "ai", None)
            retrieval_cfg = getattr(new_settings, "retrieval", None)
            want_search = bool(
                getattr(
                    retrieval_cfg, "graph_search_enabled", False
                )
            )
            want_index = (
                ai_cfg is not None
                and getattr(ai_cfg, "enabled", False)
                and getattr(ai_cfg, "graph_indexing_enabled", False)
                and new_settings.mode.can_write
                and new_settings.provider_id == "sqlite_fts"
            )
            want_graph = want_search or want_index
            have_graph = (
                self._graph_indexer is not None
                or self._graph_search is not None
            )
            resolved = self._resolve_agentic_model() if want_index else None
            new_model_key = (
                f"{resolved[0]}::{resolved[1]}" if resolved else None
            )
            current_model_key = None
            if self._graph_extractor is not None:
                current_model_key = (
                    f"{self._graph_extractor.provider_id}"
                    f"::{self._graph_extractor.model_id}"
                )
            model_changed = (
                self._graph_extractor is not None
                and new_model_key is not None
                and new_model_key != current_model_key
            )
            if want_graph and not have_graph:
                logger.info(
                    "MemoryService: graph enabled via settings "
                    "reload; initializing."
                )
                await self._initialize_graph()
            elif not want_graph and have_graph:
                logger.info(
                    "MemoryService: graph disabled via settings "
                    "reload; stopping."
                )
                await self._close_graph()
            elif model_changed:
                logger.info(
                    "MemoryService: agentic model changed "
                    "(%r -> %r) via settings reload; rebuilding "
                    "graph pipeline.",
                    current_model_key,
                    new_model_key,
                )
                await self._close_graph()
                await self._initialize_graph()
            elif want_search and self._graph_search is None:
                # Search was on but the store failed to build at
                # boot (transient). Retry now that settings were
                # reloaded -- the operator's explicit action is a
                # reasonable trigger.
                await self._initialize_graph()
        except Exception as graph_reload_err:
            logger.warning(
                "MemoryService: graph reload check failed "
                "(non-fatal): %s", graph_reload_err,
            )
        # Re-apply the LLM concurrency limit: the operator may have
        # widened it for a hosted provider (or narrowed it back to 1
        # for a local model).
        self._apply_llm_concurrency()
        # --- Phase 6: re-evaluate agentic retrieval ---------------
        #
        # [FIX] This block was MISSING. ``_initialize_agentic`` ran
        # only from ``ainitialize``, so enabling agentic in the UI
        # (which persists through PATCH /settings -> reload_settings)
        # left ``_agentic_orchestrator`` at ``None`` until a server
        # RESTART. The observable symptom was exactly:
        #
        #   "Agentic search is enabled on the server but no model
        #    resolved. Save a model above to activate it."
        #
        # ...repeatedly, after the model HAD been saved, because
        # ``/agentic/status`` reports ``configured`` from the live
        # pipeline object, not from the stored settings.
        #
        # Four cases drive action, mirroring the graph block:
        #
        #   1. off -> on:  build the pipeline.
        #   2. on  -> off: tear it down.
        #   3. on  -> on WITH a model change: rebuild, because the
        #      rewriter/synthesizer captured the old provider/model
        #      pair at construction.
        #   4. on, unchanged, but the pipeline is missing: build it.
        #      Covers a boot-time failure (no network, provider
        #      down) recovering on the operator's next save.
        try:
            retrieval_now = getattr(
                new_settings, "retrieval", None
            )
            ai_now = getattr(new_settings, "ai", None)
            want_agentic = bool(
                getattr(retrieval_now, "agentic_enabled", False)
                and ai_now is not None
                and getattr(ai_now, "enabled", False)
            )
            # "have" is derived from the PIPELINE, not from the
            # stored flag -- that is the whole point of this fix.
            have_agentic = (
                self._agentic_orchestrator is not None
                or self._agentic_retriever is not None
            )
            resolved_agentic = (
                self._resolve_agentic_model()
                if want_agentic
                else None
            )
            new_agentic_key = (
                f"{resolved_agentic[0]}::{resolved_agentic[1]}"
                if resolved_agentic
                else None
            )
            current_agentic_key = None
            if self._agentic_synthesizer is not None:
                # `getattr` rather than direct attribute access: this
                # whole block is wrapped in a broad `except`, so a
                # missing attribute would abort the ENTIRE reload
                # (including the enable/disable transitions) and be
                # reported as a benign warning. That is exactly how
                # the first version of this fix failed.
                current_agentic_key = (
                    f"{getattr(self._agentic_synthesizer, 'provider_id', '')}"
                    f"::{getattr(self._agentic_synthesizer, 'model_id', '')}"
                )
            agentic_model_changed = (
                have_agentic
                and new_agentic_key is not None
                and new_agentic_key != current_agentic_key
            )
            if want_agentic and not have_agentic:
                logger.info(
                    "MemoryService: agentic retrieval enabled via "
                    "settings reload; initializing."
                )
                await self._initialize_agentic()
            elif not want_agentic and have_agentic:
                logger.info(
                    "MemoryService: agentic retrieval disabled via "
                    "settings reload; stopping."
                )
                await self._close_agentic()
            elif agentic_model_changed:
                logger.info(
                    "MemoryService: agentic model changed "
                    "(%r -> %r) via settings reload; rebuilding.",
                    current_agentic_key,
                    new_agentic_key,
                )
                await self._close_agentic()
                await self._initialize_agentic()
            elif want_agentic and not have_agentic:
                # Unreachable given the branch above; kept explicit
                # so a future reordering cannot silently skip the
                # build path.
                await self._initialize_agentic()
            # Report honestly: if the operator turned it on but no
            # model resolved, say so at WARNING -- the UI shows this
            # as "configured: false" and the user needs the log line
            # to know the backend agrees.
            if want_agentic and not (
                self._agentic_orchestrator is not None
                or self._agentic_retriever is not None
            ):
                logger.warning(
                    "MemoryService: agentic requested but the "
                    "pipeline could not be built (no resolvable "
                    "model, or ai.enabled is off). /agentic/status "
                    "will report configured=false until a model is "
                    "selected and saved."
                )
        except Exception as agentic_reload_err:
            logger.warning(
                "MemoryService: agentic reload check failed "
                "(non-fatal): %s", agentic_reload_err,
            )
        return new_settings
