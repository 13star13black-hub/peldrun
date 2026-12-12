# backend/omweb/memory/manager/memory_service_parts/extraction_queue.py
"""
PELDRUN Memory Platform - extraction hooks, queue entry points, worker.

Owns the trigger-mode reader, the explicit / session-derived enqueue
paths, the dispatcher notifications, startup recovery and the extraction
worker start/stop pair.
"""
from __future__ import annotations

import logging
from typing import Optional

from peldrun.memory.domain.enums import ExtractionTrigger
from peldrun.memory.domain.scope import normalize_project_id

logger = logging.getLogger("omweb.memory.manager.service")


class ExtractionQueueMixin:
    """Extraction queue / hook surface for ``MemoryService``."""

    def get_extraction_trigger(self) -> Optional[str]:
        """Return the current ``extraction_trigger`` mode or ``None``.
        Used by the dispatcher's After-Turn hook (Phase 1-C) to
        decide whether to fire the per-turn trigger. Returns
        ``None`` when extraction is disabled, which the dispatcher
        treats as "do nothing".
        [PHASE 3 FIX] Reads from ``self._lifecycle.settings.ai``
        FIRST, then falls back to ``extraction_settings_provider``.
        Why the primary source is lifecycle
        -----------------------------------
        In production, ``initialize_memory_service`` does NOT pass
        ``extraction_settings_provider`` (the parameter defaults to
        ``None``). The authoritative AI settings live on
        ``self._lifecycle.settings.ai`` after every successful
        ``ainitialize()`` / ``reload_settings()`` call.
        Before this fix, the method consulted ONLY
        ``extraction_settings_provider`` -- which is ``None`` in
        production -- so it always returned ``None``. The dispatcher
        hook then treated extraction as "disabled" and silently
        skipped every turn, producing the "no jobs enqueued"
        symptom users observed even after enabling AI in the UI.
        The fallback path preserves backward compatibility for
        embedders that wire their own settings source explicitly.
        """
        # --- Primary: lifecycle settings (authoritative) -------
        try:
            if self._lifecycle.is_ready:
                ai = getattr(self._lifecycle.settings, "ai", None)
                if ai is not None:
                    if not getattr(ai, "enabled", False):
                        return None
                    if not getattr(ai, "extraction_enabled", False):
                        return None
                    trigger = getattr(ai, "extraction_trigger", None)
                    if trigger in ("after_turn", "after_session", "both"):
                        return trigger
                    return None
        except Exception:
            pass
        # --- Fallback: caller-supplied provider (tests) --------
        if self._extraction_settings_provider is None:
            return None
        try:
            settings = self._extraction_settings_provider()
        except Exception:
            return None
        if settings is None:
            return None
        if not getattr(settings, "enabled", False):
            return None
        if not getattr(settings, "extraction_enabled", False):
            return None
        trigger = getattr(settings, "extraction_trigger", None)
        if trigger in ("after_turn", "after_session", "both"):
            return trigger
        return None

    # ------------------------------------------------------------------
    # Extraction queue (Phase 1-C)
    # ------------------------------------------------------------------
    # backend/omweb/memory/manager/memory_service.py
    async def enqueue_extraction(
        self,
        *,
        trigger_type: ExtractionTrigger,
        chat_id: str,
        project_id: Optional[str],
        start_turn_index: int,
        end_turn_index: int,
    ) -> Optional["MemoryJob"]:
        """Enqueue an extraction job with an EXPLICIT turn range.
        Used by callers that already know exactly which turns need
        processing -- typically the operator's "extract these turns"
        UI action.
        Returns the created ``MemoryJob``, or ``None`` when:
        * extraction is not initialized (disabled in settings,
        non-SQLite provider, or init failed),
        * the project's effective mode forbids writes (G1),
        * the range is empty / invalid,
        * the session file cannot be read,
        * the idempotency key matches an existing job.
        Never raises for expected failure modes. A redundant call is
        a safe no-op.
        Note: this path deliberately does NOT consult
        ``get_extraction_trigger()``. The trigger mode governs the
        AUTOMATIC hooks only; an explicit range is an operator
        request and must not be silently dropped because the
        deployment prefers ``after_session``.
        """
        if self._trigger_router is None:
            logger.debug(
                "enqueue_extraction: extraction disabled; skipping "
                "(chat=%r, trigger=%r).",
                chat_id, trigger_type.value,
            )
            return None
        # [G3] The "default_project" sentinel is not a real project.
        pid = normalize_project_id(project_id)
        # [G1] Stop a doomed job BEFORE it exists. The extraction
        # LLM call runs before WritePipeline can reject the write,
        # so enqueueing here would burn real tokens and consume the
        # daily cost ceiling on a job that can never succeed.
        if pid is not None:
            effective = self._lifecycle.settings.effective_for_project(
                pid
            )
            if not effective.mode.can_write:
                logger.info(
                    "enqueue_extraction: skipping for project %r "
                    "(effective mode=%r forbids writes).",
                    pid,
                    effective.mode.value,
                )
                return None
        jobs = await self._trigger_router.route_explicit(
            chat_id=chat_id,
            project_id=pid,
            trigger_type=trigger_type,
            start_turn_index=start_turn_index,
            end_turn_index=end_turn_index,
        )
        return jobs[0] if jobs else None

    async def enqueue_extraction_from_session(
        self,
        *,
        trigger_type: ExtractionTrigger,
        chat_id: str,
        project_id: Optional[str],
    ) -> Optional["MemoryJob"]:
        """Enqueue an extraction job whose range is derived from the
        session's current state.
        Range derivation depends on the trigger type:
        * ``AFTER_SESSION``: pending tail (cursor+1 .. total-1).
        Skipped if already extracted (cursor is caught up).
        * ``MANUAL``: whole session (0 .. total-1). Used by the
        "Extract from this chat" button, which intentionally
        re-processes the whole chat.
        Returns the created ``MemoryJob`` or ``None``. Same
        non-raising contract as ``enqueue_extraction``, including
        the G1 write-mode gate.
        """
        if self._trigger_router is None:
            logger.debug(
                "enqueue_extraction_from_session: extraction "
                "disabled; skipping (chat=%r, trigger=%r).",
                chat_id, trigger_type.value,
            )
            return None
        # [G3] Normalize before routing.
        pid = normalize_project_id(project_id)
        # [G1] Same cost-saving guard as ``enqueue_extraction``:
        # extraction spends an LLM call before WritePipeline can
        # reject the write, so a non-writable project must be
        # stopped before the job row is created.
        if pid is not None:
            effective = self._lifecycle.settings.effective_for_project(
                pid
            )
            if not effective.mode.can_write:
                logger.info(
                    "enqueue_extraction_from_session: skipping for "
                    "project %r (effective mode=%r forbids writes).",
                    pid,
                    effective.mode.value,
                )
                return None
        if trigger_type == ExtractionTrigger.MANUAL:
            jobs = await self._trigger_router.route_on_demand(
                chat_id=chat_id,
                project_id=pid,
            )
        else:
            jobs = await self._trigger_router.route_after_session(
                chat_id=chat_id,
                project_id=pid,
            )
        return jobs[0] if jobs else None

    async def notify_turn_completed(
        self,
        *,
        chat_id: str,
        project_id: Optional[str],
        current_turn_index: int,
    ) -> None:
        """Fire the After-Turn extraction hook.
        Called by the dispatcher after each successful turn.
        Respects the ``extraction_trigger`` setting:
        * ``after_turn`` / ``both`` -> fire the route,
        * ``after_session``         -> no-op.
        Never raises -- the caller has just completed a user turn
        and cannot afford a memory-subsystem failure to abort it.
        For that reason the settings resolution below lives INSIDE
        the try block: a closed lifecycle must degrade to a warning,
        not an exception.
        """
        if self._trigger_router is None:
            return
        trigger = self.get_extraction_trigger()
        if trigger not in ("after_turn", "both"):
            return
        try:
            # [G3] Prevent jobs from being scheduled against the
            # "default_project" sentinel.
            pid = normalize_project_id(project_id)
            # [G1] A project whose effective mode forbids writes
            # must not schedule extraction: every candidate would
            # fail at WritePipeline's ``_enforce_can_write`` gate
            # after the LLM cost was already spent.
            if pid is not None:
                effective = (
                    self._lifecycle.settings.effective_for_project(pid)
                )
                if not effective.mode.can_write:
                    logger.info(
                        "notify_turn_completed: skipping extraction "
                        "for project %r (effective mode=%r forbids "
                        "writes).",
                        pid,
                        effective.mode.value,
                    )
                    return
            jobs = await self._trigger_router.route_after_turn(
                chat_id=chat_id,
                project_id=pid,
                current_turn_index=current_turn_index,
            )
            if jobs:
                logger.info(
                    "notify_turn_completed: enqueued %d After-Turn "
                    "job(s) for chat=%r at turn %d.",
                    len(jobs), chat_id, current_turn_index,
                )
        except Exception as exc:
            logger.warning(
                "notify_turn_completed failed for chat=%r "
                "(non-fatal): %s",
                chat_id, exc,
            )

    async def notify_session_updated(
        self,
        *,
        chat_id: str,
        project_id: Optional[str] = None,
    ) -> None:
        """Fire the After-Session hook. Called by the dispatcher after
        each turn (in addition to ``notify_turn_completed``) and by
        any code that observes a completed session.
        Delegates to ``SessionStatusWatcher``, which enforces the
        trigger-mode check, the ``status == 'completed'`` check,
        and idempotency. Never raises.
        """
        if self._status_watcher is None:
            return
        try:
            # [G3] Normalize project_id before forwarding.
            normalized_pid = normalize_project_id(project_id)
            await self._status_watcher.notify_session_updated(
                chat_id=chat_id,
                project_id=normalized_pid,
            )
        except Exception as exc:
            logger.warning(
                "notify_session_updated failed for chat=%r "
                "(non-fatal): %s",
                chat_id, exc,
            )

    async def recover_extractions(self) -> int:
        """Re-enqueue completed-but-unprocessed sessions at startup.
        Called once by ``main.py`` lifespan AFTER ``ainitialize``
        succeeds. Returns the number of jobs enqueued (0 when
        extraction is off or nothing needs recovery).
        """
        if self._status_watcher is None:
            return 0
        try:
            return await self._status_watcher.recover()
        except Exception as exc:
            logger.warning(
                "recover_extractions failed (non-fatal): %s", exc,
            )
            return 0

    async def start_extraction_worker(self) -> bool:
        """Start the extraction worker if the transport is real.
        Returns
        -------
        bool
        True when the worker is running after this call.
        False when the worker was NOT started for any of
        these reasons:
        * extraction pipeline was not initialized (settings
        disabled, provider not SQLite, or init failed),
        * no real transport was injected via
        ``transport_provider`` -- the default gateway
        uses a stub transport that raises
        ``NotImplementedError``; starting the worker
        would only produce failed jobs,
        * ``worker.start()`` itself raised (logged at
        ERROR; state is consistent).
        Idempotent: calling on an already-running worker is a
        no-op that returns True.
        Never raises. All failure modes are logged and reported
        as ``False``.
        """
        if self._worker is None:
            logger.debug(
                "start_extraction_worker: extraction pipeline not "
                "initialized; nothing to start."
            )
            return False
        if not self._has_real_transport:
            logger.warning(
                "start_extraction_worker: no real transport "
                "configured (transport_provider is None or it "
                "returned None). The worker will NOT start. Jobs "
                "may still be enqueued and will remain in "
                "'pending' status until a real transport is "
                "wired."
            )
            return False
        if self._worker.is_running:
            logger.debug(
                "start_extraction_worker: worker already running."
            )
            return True
        try:
            await self._worker.start()
            logger.info(
                "MemoryExtractionWorker started (worker_id=%s).",
                self._worker.worker_id,
            )
            return True
        except Exception as exc:
            logger.error(
                "start_extraction_worker: worker.start() failed: %s",
                exc,
                exc_info=True,
            )
            return False

    async def stop_extraction_worker(
        self, *, timeout_seconds: int = 30
    ) -> None:
        """Stop the extraction worker gracefully.
        Idempotent: safe to call when the worker is not running
        or was never created. Never raises -- a shutdown path
        must not throw, because that would skip subsequent
        cleanup steps in the lifespan hook.
        """
        if self._worker is None or not self._worker.is_running:
            return
        try:
            await self._worker.stop(timeout_seconds=timeout_seconds)
            logger.info("MemoryExtractionWorker stopped.")
        except Exception as exc:
            logger.warning(
                "stop_extraction_worker failed (non-fatal): %s", exc,
            )
