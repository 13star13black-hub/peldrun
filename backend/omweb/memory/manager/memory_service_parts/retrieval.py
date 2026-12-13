# backend/omweb/memory/manager/memory_service_parts/retrieval.py
"""
PELDRUN Memory Platform - per-turn retrieval entry point.

Owns ``retrieve``: the ONLY path used by the dispatcher on every turn.
Scope isolation (G1/G2/G3) and the always-retrieve gate live here.
"""
from __future__ import annotations

import logging
from typing import Optional

from peldrun.memory.domain import MemoryContext
from peldrun.memory.domain.scope import (
    normalize_project_id,
    resolve_scope_refs,
)
from peldrun.memory.services import (
    Route,
    RouteDecision,
    build_empty_context,
    build_memory_context,
    classify_route,
)

logger = logging.getLogger("omweb.memory.manager.service")


class RetrievalMixin:
    """Standard (per-turn) retrieval for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------
    async def retrieve(
        self,
        *,
        query: str,
        chat_id: Optional[str],
        project_id: Optional[str],
        user_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> MemoryContext:
        """Retrieve memory context for a turn.
        This is THE retrieval entry point. Every consumer of the
        memory subsystem -- ``dispatcher.run_instrumented``,
        ``dispatcher.run_direct_chat``, the ``memory_search`` tool,
        future API endpoints -- goes through this method.
        Parameters
        ----------
        query
        The user's prompt (or the tool's search query). May be
        empty; the pipeline falls back to a recency listing in
        that case.
        chat_id
        Current chat id, if any. Used to build chat-scope refs.
        project_id
        Current project id, if any. Used for project-scope refs
        and to gate the PRECISE router path.
        user_id
        Optional explicit user id. Defaults to ``"user:default"``
        in single-user deployments.
        run_id
        Optional run id, forwarded to ``_record_usage`` for
        P1.9 attribution. When ``None`` (early bootstrap calls,
        tests), the usage log entry uses ``"<unknown>"``.
        Returns
        -------
        MemoryContext
        Always returns a context, never ``None``. The result
        ``is_empty`` is True in every failure / no-match /
        disabled case.
        Raises
        ------
        RuntimeError
        When the service has not been initialized. This is a
        programmer error (the lifespan hook must call
        ``ainitialize`` first); the internal fast paths below
        do NOT swallow it, so a missing initialization is
        immediately visible.
        """
        if not self._initialized:
            raise RuntimeError(
                "MemoryService is not initialized. Call "
                "initialize_memory_service() in FastAPI lifespan "
                "before serving requests."
            )
        # ------------------------------------------------------------------
        # Fast path 1: DISABLED mode
        # ------------------------------------------------------------------
        #
        # Return an empty context without touching the provider. The
        # lifecycle manager installed a NullMemoryProvider for
        # DISABLED mode, so even if we fell through to
        # build_memory_context, it would return [] -- but the fast
        # path avoids the pipeline overhead and produces a cleaner
        # diagnostic (router_decision="no_need" is honest about why
        # nothing was retrieved).
        # [G1] Resolve the PROJECT's effective settings, not the global
        # ones. A project whose override sets mode=disabled must not
        # inject memories even when the global mode permits reads --
        # that is the whole point of a per-project override.
        # ``effective_for_project`` returns ``self`` unchanged when the
        # project has no override, so the common path allocates nothing.
        global_settings = self._lifecycle.settings
        pid = normalize_project_id(project_id)
        settings = (
            global_settings.effective_for_project(pid)
            if pid is not None
            else global_settings
        )
        if not settings.mode.can_read:
            logger.debug(
                "MemoryService.retrieve: mode=%s disallows reads, "
                "returning empty context (project=%r, query=%r).",
                settings.mode.value,
                pid,
                query[:60],
            )
            empty = build_empty_context(
                query=query,
                scope_refs=[],
                settings=settings,
                router_decision="no_need",
            )
            await self._record_usage(
                run_id=run_id,
                context=empty,
                chat_id=chat_id,
                project_id=project_id,
            )
            return empty
        # ------------------------------------------------------------------
        # Resolve scopes
        # ------------------------------------------------------------------
        try:
            # [G2] An ``isolated`` project must not see user-scope
            # memories. The narrowing applies ONLY when a real project
            # is active -- a chat without a project always keeps the
            # user scope, otherwise there would be nothing to read.
            scope_refs = resolve_scope_refs(
                chat_id=chat_id,
                project_id=project_id,
                user_id=user_id,
                include_user=not (
                    pid is not None
                    and settings.user_scope_in_projects == "isolated"
                ),
                # [G4] Per-turn retrieval is "context" mode: a
                # project chat reads its PROJECT scope (plus user
                # scope per policy) and NEVER its own chat: scope.
                # ``mode="all"`` is reserved for admin/diagnostics.
                mode="context",
            )
        except Exception as exc:
            # ``resolve_scope_refs`` raises only on invalid inputs
            # (a ``:`` inside an id, a control character, an empty
            # scope id). All are caller bugs. Log and return empty
            # rather than propagating -- a scope-resolution error
            # must not abort a run.
            logger.warning(
                "MemoryService.retrieve: scope resolution failed "
                "(chat_id=%r, project_id=%r): %s",
                chat_id,
                project_id,
                exc,
            )
            empty = build_empty_context(
                query=query,
                scope_refs=[],
                settings=settings,
                router_decision="no_need",
            )
            await self._record_usage(
                run_id=run_id,
                context=empty,
                chat_id=chat_id,
                project_id=project_id,
            )
            return empty
        # ------------------------------------------------------------------
        # Classify route (deterministic -- never raises)
        # ------------------------------------------------------------------
        #
        # [ALWAYS-RETRIEVE MODE]
        #
        # ``classify_route`` is a HEURISTIC gate: unless the query looks
        # like an explicit recall request ("what did we decide…",
        # "remember…") it returns NO_NEED, and ``build_memory_context``
        # then returns an empty context WITHOUT searching. The patterns
        # are English-centric, so in an Arabic deployment almost every
        # real question classified as NO_NEED and the model never saw a
        # single stored fact -- the memories existed, the search worked,
        # and the user still got an amnesiac assistant.
        #
        # ``retrieval.always_retrieve`` (default True) turns the gate
        # off: every non-empty turn retrieves from the user's memories,
        # in BOTH exec modes. The route is labelled DIRECTED -- "use the
        # query as-is" -- rather than DURING_EXECUTION, which is the
        # tool path and would misattribute the decision in diagnostics.
        #
        # Scope is unchanged: ``resolve_scope_refs`` still yields
        # ``user:<id>`` unconditionally plus project/chat when known, so
        # this widens WHEN we search, not WHAT is visible. Scope
        # isolation is a security boundary and is not touched here.
        always_retrieve = bool(
            getattr(settings.retrieval, "always_retrieve", False)
        )
        if always_retrieve and (query or "").strip():
            route = Route(
                decision=RouteDecision.DIRECTED,
                reason="always_retrieve_setting",
            )
        else:
            # [G3] ``pid`` was normalized at the top of this method:
            # "default_project" is NOT a real project and must not
            # activate the project route.
            route = classify_route(
                query,
                has_active_project=pid is not None,
            )
        # ------------------------------------------------------------------
        # Build context via the P1.4 pipeline
        # ------------------------------------------------------------------
        #
        # ``build_memory_context`` already handles NO_NEED routes,
        # empty scope_refs, zero budgets, and provider exceptions
        # internally -- every failure path returns a well-formed
        # context. The try/except here is defense in depth against
        # a bug in the pipeline itself.
        try:
            # [PHASE 5] Use ``self.provider`` rather than the raw
            # ``self._lifecycle.provider`` so the dispatcher's
            # auto-retrieval observes hybrid recall when available
            # (falls through to FTS otherwise). Consistent with
            # the /api/memory/search endpoint which also calls
            # ``service.provider``.
            context = await build_memory_context(
                query=query,
                scope_refs=scope_refs,
                route=route,
                provider=self.provider,
                settings=settings,
                # [ALWAYS-RETRIEVE MODE] With the intent gate off,
                # EVERY non-empty turn routes as DIRECTED, and
                # DIRECTED normally enables the recency fallback when
                # FTS finds no keyword match.
                #
                # We DISABLE it here. The fallback was switched on
                # temporarily because FTS could not match natural
                # questions (implicit AND plus unfiltered Arabic
                # prefixes), so relevance-only injection showed
                # nothing. That has since been fixed properly -- the
                # "any" mode ORs prefix-wildcarded content words -- so
                # the fallback is no longer needed and is now harmful:
                #
                #   "thank you"                    -> 0 keyword hits
                #   "ok i will see you next time"  -> farewell
                #
                # With the fallback on, both injected the most recent
                # memories and the agentic layer then answered "I
                # really enjoy drinking black coffee and black tea" to
                # a thank-you. That is the "the memories have nothing
                # to do with the context" complaint: unrelated turns
                # received confident, irrelevant context.
                #
                # `False` = search always runs, injection only on a
                # real keyword match. `None` (gate still on) keeps the
                # historical behaviour verbatim.
                allow_recency_fallback=(
                    False if always_retrieve else None
                ),
                # FTS operator: "any" for chat turns (recall over a
                # natural-language question), "all" (strict AND) for
                # the gate-on path so a deployment that keeps the
                # heuristic gets exactly the old behaviour.
                match_any=always_retrieve,
            )
        except Exception as exc:
            logger.warning(
                "MemoryService.retrieve: pipeline failed "
                "(query=%r, scopes=%r): %s. Returning empty context.",
                query[:60],
                scope_refs,
                exc,
            )
            context = build_empty_context(
                query=query,
                scope_refs=scope_refs,
                settings=settings,
                router_decision=route.decision.value,
            )
        await self._record_usage(
            run_id=run_id,
            context=context,
            chat_id=chat_id,
            project_id=project_id,
        )
        return context
