# backend/omweb/memory/manager/memory_service_parts/extraction_runtime.py
"""
PELDRUN Memory Platform - extraction pipeline construction / teardown.

Owns ``_initialize_extraction`` (settings resolution closure, model
config provider, gateway transport modes, orchestrator, worker, batch
service) and ``_close_extraction`` (ordered teardown).
"""
from __future__ import annotations

import logging

logger = logging.getLogger("omweb.memory.manager.service")


class ExtractionRuntimeMixin:
    """Extraction subsystem lifecycle for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Internal: extraction lifecycle
    # ------------------------------------------------------------------
    async def _initialize_extraction(self) -> None:
        """Bring up the extraction subsystem when it is applicable.
        Phase 3 (P1.6 UI) — settings source resolution:
        1. ``self._lifecycle.settings.ai`` is the AUTHORITATIVE
        source. It is populated by ``_lifecycle.ainitialize``
        and refreshed by ``reload_settings``. Reading it here
        (rather than through ``extraction_settings_provider``)
        means PATCH ``/api/memory/settings`` from the UI
        controls extraction without any extra wiring in
        ``main.py``.
        2. ``extraction_settings_provider`` remains supported as
        a BACKWARD-COMPAT fallback (tests, embedders that wire
        their own settings source). When both are available,
        the lifecycle settings win.
        Additional preconditions (unchanged from Phase 1-C):
        3. ``settings.enabled`` AND ``settings.extraction_enabled``
        must both be True (dual-gate).
        4. Memory mode must permit writes (``mode.can_write``).
        5. The provider must be ``sqlite_fts`` -- extraction
        requires the ``memory_jobs`` / ``memory_chat_cursors``
        tables that only exist in the SQLite schema.
        6. A resolvable extraction model must exist (see
        ``_model_config_provider`` below for the null-
        ``provider_id`` fallback path).
        Any failure leaves ``self._outbox`` and friends at ``None``
        -- extraction is simply unavailable, which is the correct
        degradation.
        """
        # Local settings provider -- unified source of truth.
        # Defined as a CLOSURE (not a class method) so that the
        # multiple consumers below (TriggerRouter, SessionStatusWatcher,
        # and the gateway) all see the SAME resolution logic without
        # duplication.
        def _get_ai_settings():
            # Primary: lifecycle settings (authoritative after
            # ainitialize, changes on reload_settings).
            try:
                if self._lifecycle.is_ready:
                    ai = getattr(
                        self._lifecycle.settings, "ai", None
                    )
                    if ai is not None:
                        return ai
            except Exception:
                pass
            # Fallback: caller-supplied provider (backward compat).
            if self._extraction_settings_provider is not None:
                try:
                    return self._extraction_settings_provider()
                except Exception:
                    return None
            return None

        settings = _get_ai_settings()
        if settings is None:
            logger.debug(
                "MemoryService: no AI settings available; "
                "extraction disabled."
            )
            return
        if not getattr(settings, "enabled", False):
            return
        if not getattr(settings, "extraction_enabled", False):
            return
        # [PHASE 1-C FIX — T2] Extraction writes memories, which
        # requires a WRITABLE provider. In DISABLED mode the lifecycle
        # manager installed a NullMemoryProvider whose create/update
        # raise ``MemoryUnavailableError``. In READ_ONLY mode the
        # provider exists but ``MemoryWritePipeline._enforce_can_write``
        # raises on every ``save`` / ``save_many`` call.
        #
        # In BOTH cases the extraction pipeline would enqueue jobs
        # that fail on every persistence attempt -- visible noise in
        # the jobs list with ZERO chance of success. The correct
        # degradation is to skip extraction initialization entirely:
        # no outbox, no worker, no jobs. When the operator later
        # switches to ``read_write`` mode, ``reload_settings`` plus
        # the next ``ainitialize`` cycle will bring extraction up
        # cleanly.
        #
        # Two distinct settings objects gate extraction, and both
        # must pass:
        #
        #   1. ``self._lifecycle.settings``         — the MEMORY
        #      lifecycle settings. Its ``mode`` decides whether
        #      writes are physically possible (``can_write``).
        #
        #   2. ``settings`` (the local variable above) — the AI
        #      extraction settings (``MemoryAISettings``). Its
        #      ``enabled`` / ``extraction_enabled`` flags decide
        #      whether extraction is *wanted*.
        #
        # The check below is the "wanted AND possible" gate.
        if not self._lifecycle.settings.mode.can_write:
            logger.info(
                "MemoryService: extraction skipped -- memory mode "
                "%r does not permit writes (extraction would enqueue "
                "jobs that fail on every persistence attempt).",
                self._lifecycle.settings.mode.value,
            )
            return
        provider_id = self._lifecycle.settings.provider_id
        if provider_id != "sqlite_fts":
            logger.info(
                "Extraction enabled but provider %r is not "
                "sqlite_fts; skipping extraction pipeline init.",
                provider_id,
            )
            return
        # Lazy imports (see module docstring).
        from omweb.memory.extraction.session_scanner import (
            MemorySessionScanner,
        )
        from omweb.memory.extraction.status_watcher import (
            SessionStatusWatcher,
        )
        from omweb.memory.extraction.trigger_router import (
            ExtractionModelConfig,
            TriggerRouter,
        )
        from omweb.memory.jobs.outbox import MemoryOutbox
        # Resolve the outbox DB path (defaults to provider's DB).
        db_path = self._outbox_db_path or self._lifecycle.db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # Open the outbox.
        outbox = MemoryOutbox(db_path)
        await outbox.open()
        # Build the pipeline components.
        scanner = MemorySessionScanner(outbox)

        # Model config provider: converts the extraction settings'
        # ``extraction`` sub-object into an ``ExtractionModelConfig``.
        #
        # [PHASE 3 FIX] Re-reads settings on EVERY call so a PATCH
        # from the UI takes effect for the NEXT job without a
        # restart. Two resolution paths when ``provider_id`` is
        # null:
        #
        #   1. Model is set, provider is null:
        #      Look up the model in the vaults via
        #      ``_resolve_model_provider``. This handles the common
        #      UI flow where the user picks a model from the
        #      "memory-models" dropdown without an explicit
        #      provider association (e.g. LM Studio models,
        #      Ollama models).
        #
        #   2. Neither is set:
        #      Fall back to the FIRST marked-memory model, via
        #      ``_resolve_first_memory_model``. This gives the
        #      extraction pipeline a sensible default when the
        #      user enabled AI but has not yet picked a specific
        #      model.
        #
        # Both paths log at DEBUG when they cannot resolve, so the
        # reason a job was NOT enqueued is diagnosable from the
        # server log.
        def _model_config_provider():
            current = _get_ai_settings()
            if current is None:
                return None
            if not getattr(current, "enabled", False):
                return None
            if not getattr(current, "extraction_enabled", False):
                return None
            extraction = getattr(current, "extraction", None)
            if extraction is None:
                return None
            pid = getattr(extraction, "provider_id", None)
            mid = getattr(extraction, "model_id", None)
            # Path 1: model set, provider null -> infer provider.
            if mid and not pid:
                inferred = self._resolve_model_provider(str(mid))
                if inferred is not None:
                    pid = inferred
                    logger.info(
                        "MemoryService: inferred provider %r for "
                        "model %r (no explicit provider_id in "
                        "settings).",
                        pid, mid,
                    )
            # Path 2: neither set -> first marked memory model.
            if not mid:
                fallback = self._resolve_first_memory_model()
                if fallback is not None:
                    pid, mid = fallback
                    logger.info(
                        "MemoryService: using first marked memory "
                        "model %r::%r (no explicit selection in "
                        "settings).",
                        pid, mid,
                    )
            if not pid or not mid:
                logger.debug(
                    "MemoryService: extraction model not resolved "
                    "(provider=%r, model=%r); no job will be "
                    "created until the user picks a model in "
                    "Settings → Memory → AI.",
                    pid, mid,
                )
                return None
            return ExtractionModelConfig(
                provider_id=str(pid),
                model_id=str(mid),
            )

        # Batching flag (defaults to True per plan §12).
        after_turn_batching = bool(
            getattr(settings, "after_turn_batching", True)
        )
        router = TriggerRouter(
            scanner,
            outbox,
            model_config_provider=_model_config_provider,
            after_turn_batching=after_turn_batching,
        )
        watcher = SessionStatusWatcher(
            scanner,
            router,
            # Re-use the same closure as the router and gateway so
            # all three consumers see the same AI settings source.
            # Passing ``self._extraction_settings_provider`` directly
            # would break when it is ``None`` (the production case
            # with the current ``initialize_memory_service`` wiring).
            settings_provider=_get_ai_settings,
        )
        # ------------------------------------------------------------------
        # Build the extraction orchestrator with a gateway whose transport
        # is either the caller-supplied real transport (via
        # ``transport_provider``) or the default stub. The stub is
        # intentional and safe: ``start_extraction_worker`` checks
        # ``_has_real_transport`` and refuses to launch the worker when
        # the stub is in use. This is the Phase 1-C "graceful degradation"
        # contract -- the pipeline is fully built and inspectable, but
        # it cannot accidentally burn LLM cost or corrupt the cursor
        # without a real transport.
        # ------------------------------------------------------------------
        from omweb.memory.extraction.orchestrator import (
            ExtractionOrchestrator,
        )
        from omweb.memory.extraction.gateway import (
            MemoryModelGateway,
        )
        # ------------------------------------------------------------------
        # Build the extraction gateway. Three configuration modes:
        #
        #   1. ``transport_provider`` supplied AND returns a transport
        #      -> use that transport verbatim (test mock or custom
        #      production wiring). Worker starts.
        #
        #   2. ``transport_provider`` supplied BUT returns None
        #      -> explicit "no transport" signal. Gateway still gets
        #      the real default (so it is constructible), but the
        #      worker is prevented from starting. This is the
        #      operator's opt-out path.
        #
        #   3. ``transport_provider`` NOT supplied
        #      -> Phase 1-C complete: default transport is now REAL
        #      (peldrun.llm-backed, reads models_vault.json). Worker
        #      starts automatically. This is the production path.
        # ------------------------------------------------------------------
        transport = None
        if self._transport_provider is not None:
            try:
                transport = self._transport_provider()
            except Exception as exc:
                logger.warning(
                    "MemoryService: transport_provider raised; "
                    "extraction worker will not start in production "
                    "mode: %s",
                    exc,
                )
                transport = None
        # Resolve extraction_extra_body from the CURRENT settings so
        # that PATCH /api/memory/settings + reload_settings rebuilds
        # the gateway with the operator's preferred payload.
        _extraction_extra_body = dict(
            getattr(
                getattr(settings, "extraction", None),
                "extraction_extra_body",
                {},
            )
            or {}
        )
        if transport is not None:
            gateway = MemoryModelGateway(
                transport=transport,
                force_openai_compat=True,
                extraction_extra_body=_extraction_extra_body,
            )
            self._has_real_transport = True
            logger.info(
                "MemoryService: extraction gateway wired with "
                "caller-supplied transport."
            )
        elif self._transport_provider is not None:
            # Provider supplied but returned None -> explicit opt-out.
            gateway = MemoryModelGateway(
                force_openai_compat=True,
                extraction_extra_body=_extraction_extra_body,
            )
            self._has_real_transport = False
            logger.info(
                "MemoryService: transport_provider returned None -- "
                "worker will not start (explicit opt-out)."
            )
        else:
            # No provider supplied. Default transport is REAL
            # (peldrun.llm-backed). Worker starts.
            gateway = MemoryModelGateway(
                force_openai_compat=True,
                extraction_extra_body=_extraction_extra_body,
            )
            self._has_real_transport = True
            logger.info(
                "MemoryService: extraction gateway using DEFAULT "
                "REAL transport (peldrun.llm-backed, reads "
                "models_vault.json). Worker will start when "
                "start_extraction_worker() is called."
            )
        extraction_cfg = getattr(settings, "extraction", None)
        orchestrator = ExtractionOrchestrator(
            gateway=gateway,
            max_candidates_per_job=int(
                getattr(settings, "max_candidates_per_job", 20)
            ),
            min_confidence=float(
                getattr(settings, "min_confidence", 0.0)
            ),
            max_output_tokens=(
                int(getattr(extraction_cfg, "max_output_tokens", 1200))
                if extraction_cfg is not None
                else 1200
            ),
            timeout_seconds=(
                int(getattr(extraction_cfg, "timeout_seconds", 45))
                if extraction_cfg is not None
                else 45
            ),
        )
        # ------------------------------------------------------------------
        # Build the extraction worker. The write-pipeline provider is a
        # CALLABLE (not a fixed instance) so that a settings reload
        # between jobs is observed automatically -- see
        # ``MemoryExtractionWorker``'s module docstring, invariant #3.
        # ------------------------------------------------------------------
        from omweb.memory.jobs.worker import (
            MemoryExtractionWorker,
        )
        from omweb.memory.manager.write_pipeline import (
            MemoryWritePipeline,
        )

        def _write_pipeline_provider() -> "MemoryWritePipeline":
            # [PHASE 5] Use ``self.provider`` so the write pipeline
            # observes the SAME provider the rest of the service
            # uses. When hybrid is built, this returns the hybrid
            # wrapper (which delegates writes to FTS transparently
            # via __getattr__); otherwise the raw FTS provider.
            #
            # [PHASE 6] ``graph_indexer`` is passed by VALUE at
            # construction time. That is intentional: the provider is
            # rebuilt per job, and a job must observe the indexer
            # that was active when it started. A ``None`` indexer
            # (graph disabled) leaves the write path byte-for-byte
            # identical to Phase 5.
            return MemoryWritePipeline(
                port=self.provider,
                settings=self._lifecycle.settings,
                graph_indexer=self._graph_indexer,
            )

        heartbeat_seconds = float(
            getattr(
                settings,
                "snapshot_heartbeat_interval_seconds",
                5,
            )
        )

        # ------------------------------------------------------------------
        # Build the MemoryScopePolicy that decides each candidate's
        # target scope. The policy implements the 5-gate PERSONAL
        # check (feature enabled, per-chat opt-out, confidence
        # threshold, pattern validation, USER-scope construction).
        # It reads its settings from the CURRENT MemoryAISettings,
        # so PATCH /api/memory/settings + reload_settings takes
        # effect for the NEXT job without a worker restart.
        # ------------------------------------------------------------------
        from omweb.memory.policies.scope_policy import (
            MemoryScopePolicy,
            PolicySettings,
        )

        policy_settings = PolicySettings(
            allow_auto_personal_memory=bool(
                getattr(settings, "allow_auto_personal_memory", True)
            ),
            personal_confidence_threshold=float(
                getattr(settings, "personal_confidence_threshold", 0.85)
            ),
            personal_extraction_pattern_check=bool(
                getattr(settings, "personal_extraction_pattern_check", True)
            ),
            user_scope_in_projects=(
                getattr(
                    self._lifecycle.settings,
                    "user_scope_in_projects",
                    "inherit",
                ) == "inherit"
            ),
        )
        scope_policy = MemoryScopePolicy(settings=policy_settings)

        worker = MemoryExtractionWorker(
            outbox,
            scanner=scanner,
            orchestrator=orchestrator,
            write_pipeline_provider=_write_pipeline_provider,
            scope_policy=scope_policy,
            heartbeat_interval_seconds=heartbeat_seconds,
        )
        # ------------------------------------------------------------------
        # Build the batch service (Phase 3). It composes the same
        # outbox / scanner / trigger router the extraction pipeline
        # already uses; the settings provider is the SAME closure
        # used by the router, so both see the same authoritative
        # settings at all times.
        # ------------------------------------------------------------------
        from omweb.memory.batch.service import MemoryBatchService
        batch_service = MemoryBatchService(
            outbox=outbox,
            scanner=scanner,
            trigger_router=router,
            settings_provider=_get_ai_settings,
        )
        # Commit the subsystem state ONLY after all steps succeed.
        self._outbox = outbox
        self._scanner = scanner
        self._trigger_router = router
        self._status_watcher = watcher
        self._orchestrator = orchestrator
        self._worker = worker  # created but NOT started
        self._batch_service = batch_service
        logger.info(
            "MemoryService: extraction pipeline initialized "
            "(outbox_db=%s, after_turn_batching=%s, "
            "real_transport=%s, heartbeat=%ss, batch_service=up).",
            db_path,
            after_turn_batching,
            self._has_real_transport,
            heartbeat_seconds,
        )

    async def _close_extraction(self) -> None:
        """Tear down the extraction subsystem. Idempotent.
        Shutdown ordering matters here:
        1. Stop the worker FIRST. ``worker.stop()`` waits for the
        current job to finish (up to its own timeout), ensuring
        no job attempts to write to the outbox or the provider
        after this method returns.
        2. Only THEN null out the state fields and close the
        outbox. If we closed the outbox first, a still-running
        worker would hit "outbox is not open" errors on every
        heartbeat / complete() call until its lease expired.
        """
        # --- Step 1: stop the worker ---
        worker = self._worker
        self._worker = None
        if worker is not None and worker.is_running:
            try:
                await worker.stop(timeout_seconds=30)
                logger.info(
                    "MemoryService: extraction worker stopped."
                )
            except Exception as exc:
                logger.warning(
                    "MemoryService: worker stop failed "
                    "(non-fatal): %s", exc,
                )
        # Clear orchestrator + batch service alongside worker --
        # all three depend on outbox + router, and leaving any
        # of them reachable after teardown would produce
        # "RuntimeError: outbox is not open" on the next call.
        self._orchestrator = None
        self._batch_service = None
        self._has_real_transport = False
        # --- Step 2: stop the rest of the pipeline ---
        # Capture and null-out first so a re-entrant call
        # (should never happen, but defense in depth) sees the
        # fields as already-cleared.
        watcher = self._status_watcher
        router = self._trigger_router
        scanner = self._scanner
        outbox = self._outbox
        self._status_watcher = None
        self._trigger_router = None
        self._scanner = None
        self._outbox = None
        # Watcher / router / scanner are stateless; nothing to close.
        # Only the outbox holds a live SQLite connection.
        if outbox is not None:
            try:
                await outbox.close()
                logger.info("MemoryService: extraction outbox closed.")
            except Exception as exc:
                logger.warning(
                    "MemoryService: extraction outbox close "
                    "failed (non-fatal): %s", exc,
                )
