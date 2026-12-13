# backend/omweb/memory/manager/memory_service.py
"""
PELDRUN Memory Platform - Memory Service Facade.
The single entry point every consumer of the memory subsystem
talks to (P1.7 task 1.7.3). Wraps the lifecycle manager and the
P1.4 retrieval pipeline in a façade with:
* a clean public API (``retrieve``, ``reload_settings``),
* mode enforcement (DISABLED -> always empty result),
* read-only properties that expose the underlying provider and
settings to trusted consumers (memory_save/memory_search tools),
* a ``_record_usage`` stub the P1.9 monitoring subsystem will
replace with the real ``MemoryUsageTracker``.
Design invariants
-----------------
1. **``retrieve`` always returns a ``MemoryContext``.**
Never ``None``. Never raises for expected failure modes
(disabled mode, empty query, no scopes, provider unavailable).
Downstream consumers treat "empty context" and "no memories"
identically -- the difference is only in the diagnostic
fields (``router_decision``, ``dropped_for_budget``).
The consequence for the dispatcher is a smaller try/except:
the only exception ``retrieve`` can raise is a programmer
error (``RuntimeError`` from accessing an uninitialized
service), and that path should NEVER occur in production
because FastAPI's lifespan initializes the service before
serving requests.
2. **Write operations are deferred to P1.6.**
The ``memory_save`` tool writes DIRECTLY to ``provider`` +
``settings`` -- it does not go through ``MemoryService``.
This is deliberate: ``WritePipeline`` (the SKIP / SUPERSEDE /
REACTIVATE decision layer, P1.7 task 1.7.3 / P1.6) has not
landed yet, so a ``save()`` method here would be either
incomplete or a duplicate of the eventual pipeline. Tools
use the already-validated ``decide_write_action`` + provider
primitives, which P1.6 will wrap without changing the tool's
external contract.
3. **``_record_usage`` is a stub today, a real tracker tomorrow.**
P1.9 introduces ``MemoryUsageTracker`` and a persistent
``memory_usage_ledger``. Until then, ``_record_usage`` logs
the usage at INFO level so operators can see per-run token
spend in the server log. P1.9 will replace the body without
changing the method signature or any call site.
4. **Singleton enforcement lives in ``omweb.memory.__init__``.**
This file exposes the CLASS. Process-wide singleton access
(``get_memory_service()``, ``initialize_memory_service()``,
``shutdown_memory_service()``) lives in the package
``__init__.py`` so that tests can construct their own
``MemoryService`` instances with isolated settings + DB
paths without touching the global.
5. **No FastAPI imports.**
The service is a plain async class. Any lifespan wiring lives
in ``omweb/main.py`` (deferred to the P1.7 lifespan task).
This keeps the service unit-testable in isolation.

=====================================================================
FILE MAP / MAINTENANCE INDEX (facade split)
=====================================================================
This module is the PUBLIC ENTRY POINT and the INDEX of the split.
Every behavioural member of ``MemoryService`` lives in the sibling
package ``memory_service_parts/`` and is composed back here through
mixins. Nothing was rewritten during the split: every method body,
docstring, inline comment, log message and lazy import was moved
VERBATIM. The public import path is unchanged:

    from omweb.memory.manager.memory_service import MemoryService

Package layout
--------------
backend/omweb/memory/manager/memory_service_parts/

    __init__.py
        Package index; re-exports every mixin plus ``_LazyGraphSearch``.

    lazy_graph_search.py
        ``_LazyGraphSearch`` -- late-binding proxy that lets the hybrid
        provider see the live graph searcher (and re-read the
        ``retrieval.graph_search_enabled`` flag on every call).

    service_state.py                 -> ServiceStateMixin
        ``__init__`` and every instance attribute declaration
        (extraction / transport / batch / embedding / hybrid / graph /
        agentic / observability state fields).

    service_lifecycle.py             -> ServiceLifecycleMixin
        ``ainitialize``, ``aclose``, ``_apply_llm_concurrency``.

    service_properties.py            -> ServicePropertiesMixin
        All read-only properties: ``is_available``, ``mode``,
        ``settings``, ``provider``, the extraction accessors, the
        embedding accessors, ``last_search_mode``, the agentic
        accessors and the graph accessors.

    retrieval.py                     -> RetrievalMixin
        ``retrieve`` (the per-turn entry point).

    agentic_retrieval.py             -> AgenticRetrievalMixin
        ``retrieve_agentic``, ``_run_agentic_pipeline``,
        ``_agentic_fallback``.

    settings_reload.py               -> SettingsReloadMixin
        ``reload_settings`` (extraction / embedding / graph / agentic
        re-evaluation blocks).

    extraction_queue.py              -> ExtractionQueueMixin
        ``get_extraction_trigger``, ``enqueue_extraction``,
        ``enqueue_extraction_from_session``, ``notify_turn_completed``,
        ``notify_session_updated``, ``recover_extractions``,
        ``start_extraction_worker``, ``stop_extraction_worker``.

    embedding_queue.py               -> EmbeddingQueueMixin
        ``start_embedding_worker``, ``stop_embedding_worker``.

    extraction_runtime.py            -> ExtractionRuntimeMixin
        ``_initialize_extraction``, ``_close_extraction``.

    embedding_runtime.py             -> EmbeddingRuntimeMixin
        ``_initialize_embedding``, ``_close_embedding``.

    hybrid_provider.py               -> HybridProviderMixin
        ``_build_hybrid_provider``,
        ``_build_hybrid_provider_in_background``.

    hybrid_reranker.py               -> HybridRerankerMixin
        ``_build_reranker_if_configured``.

    embedding_dimensions.py          -> EmbeddingDimensionsMixin
        ``_resolve_embedding_dimensions``, ``_probe_existing_dimension``.

    graph_runtime.py                 -> GraphRuntimeMixin
        ``_initialize_graph``, ``_graph_backfill_loop``,
        ``run_graph_backfill_once``, ``_close_graph``.

    agentic_runtime.py               -> AgenticRuntimeMixin
        ``_initialize_agentic``, ``_close_agentic``.

    model_resolution.py              -> ModelResolutionMixin
        ``_graph_ai_settings``, ``_resolve_agentic_model``,
        ``_build_agentic_gateway``.

    observability.py                 -> ObservabilityMixin
        ``record_retrieval_failure``, ``retrieval_failure_stats``,
        ``_record_usage``.

Members intentionally kept in THIS file
---------------------------------------
``_resolve_model_provider`` and ``_resolve_first_memory_model`` are
kept here verbatim, inside the composed class:

* ``_resolve_model_provider`` locates ``models_vault.json`` through
  ``Path(__file__).resolve().parents[3]`` -- a resolution that is
  relative to THIS file's directory depth
  (``manager`` -> ``memory`` -> ``omweb`` -> ``backend``).
  Moving it into the deeper package would resolve a different
  directory, so the statement stays anchored to this path.
* ``_resolve_first_memory_model`` calls
  ``MemoryService._resolve_model_provider(...)`` BY NAME, so it lives
  in the same module as the class it names.

Shared conventions across every part module
-------------------------------------------
* Logger identity is preserved: each part uses
  ``logging.getLogger("omweb.memory.manager.service")`` -- the exact
  logger name used before the split, so log output is byte-identical.
* Each part starts with ``from __future__ import annotations``, matching
  the original module and keeping the string forward references
  (``"MemoryOutbox"``, ``"GraphSearch"``, ``"MemoryJob"``, ...)
  unevaluated at runtime.
* Lazy (function-local) imports were kept exactly where they were; the
  module-level import surface of this facade is also unchanged.
* The mixins declare DISJOINT member sets, so the MRO order below is
  behaviour-neutral; it only mirrors the reading order of the original
  file.
=====================================================================
"""
from __future__ import annotations
import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Callable, List, Optional
from peldrun.memory.domain import (
    MemoryContext,
    MemoryMode,
    MemoryProvider,
    MemoryScope,
    MemorySettings,
    default_settings,
)
from peldrun.memory.domain.enums import ExtractionTrigger
from peldrun.memory.domain.scope import (
    DEFAULT_PROJECT_ID,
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
from omweb.memory.manager.memory_lifecycle import (
    MemoryLifecycleManager,
)
from omweb.memory.manager.memory_settings_manager import (
    MemorySettingsManager,
)
from omweb.memory.manager.memory_service_parts import (
    AgenticRetrievalMixin,
    AgenticRuntimeMixin,
    EmbeddingDimensionsMixin,
    EmbeddingQueueMixin,
    EmbeddingRuntimeMixin,
    ExtractionQueueMixin,
    ExtractionRuntimeMixin,
    GraphRuntimeMixin,
    HybridProviderMixin,
    HybridRerankerMixin,
    ModelResolutionMixin,
    ObservabilityMixin,
    RetrievalMixin,
    ServiceLifecycleMixin,
    ServicePropertiesMixin,
    ServiceStateMixin,
    SettingsReloadMixin,
    _LazyGraphSearch,
)
logger = logging.getLogger("omweb.memory.manager.service")
# ---------------------------------------------------------------------------
# Extraction subsystem: forward-declared imports
# ---------------------------------------------------------------------------
#
# The extraction subsystem (Phase 1-C) is imported LAZILY inside the
# lifecycle methods (see `_initialize_extraction` / `_close_extraction`)
# rather than at module level. Rationale:
#
#   * `MemoryService` is imported by the P1 regression test suite,
#     which does NOT need the extraction pipeline. Deferring the
#     imports keeps that test path free of extraction-related
#     transitive imports (faster, fewer failure surfaces).
#   * A future refactor that decouples extraction into its own
#     optional package must not break `MemoryService`'s import.
#
# The type hints below are declared as strings (`"MemoryOutbox"`,
# etc.) so mypy still resolves them without the runtime import.
class MemoryService(
    ServiceStateMixin,
    ServiceLifecycleMixin,
    ServicePropertiesMixin,
    RetrievalMixin,
    AgenticRetrievalMixin,
    SettingsReloadMixin,
    ExtractionQueueMixin,
    EmbeddingQueueMixin,
    ExtractionRuntimeMixin,
    ModelResolutionMixin,
    EmbeddingRuntimeMixin,
    HybridProviderMixin,
    HybridRerankerMixin,
    EmbeddingDimensionsMixin,
    GraphRuntimeMixin,
    AgenticRuntimeMixin,
    ObservabilityMixin,
):
    """Façade for the memory subsystem.
    See the module docstring for the design rationale, the write
    deferral decision, and the ``_record_usage`` stub plan.
    """
    # ------------------------------------------------------------------
    # Internal: extraction model resolution (Phase 3 / P1.6 UI)
    # ------------------------------------------------------------------
    @staticmethod
    def _resolve_model_provider(model_id: str) -> Optional[str]:
        """Infer provider id for a model from AUTHORITATIVE sources ONLY.
        Design contract -- no hard-coded knowledge anywhere:
        * NO provider-name constants (``"openai"``, ``"ollama"``,
        ``"lmstudio"``, ``"anthropic"``, ...). Provider ids are
        always READ from a data source, never embedded in this
        module.
        * NO URL substrings (ports, domains, path segments). The
        module never inspects a base_url to guess a provider.
        * NO model-name prefixes (``gpt-``, ``claude-``, ...).
        A model called "custom-gpt-xyz" is a legitimate custom
        deployment; it must not be silently routed to OpenAI.
        When nothing authoritative resolves the model, this method
        returns ``None``. ``_model_config_provider`` upstream treats
        ``None`` as "no job enqueue" and logs the reason. That is
        the CORRECT behavior: an unresolved model means the operator
        has not declared which provider owns it, and guessing would
        produce a job that fails on the first LLM call.
        Resolution order -- each step reads ONLY from what its
        source declares:
        1. ``models_metadata.json[model_id].provider``
        Explicit assignment written by /api/config/fetch-models.
        If present, it is the answer -- no further probing.
        2. ``models_vault.json`` per-entry assignment:
        a. ``cloud_vault[*].savedModels``      -> entry["id"]
        b. ``cloud_vault[*].popularModels``    -> entry["id"]
        c. ``lmstudio_vault.savedModels``      -> lmstudio_vault["provider"]
        d. ``ollama_vault.savedModels``        -> ollama_vault["provider"]
        e. ``provider_package_models[pkg_id]`` -> pkg_id (the dict key)
        Vault entry contract
        --------------------
        A vault entry MUST carry a ``provider`` field (or the
        cloud-vault's ``id`` field) to be resolvable. Entries
        without one -- e.g. an ``ollama_vault`` missing
        ``"provider": "ollama"`` -- return ``None``. Operators who
        need the model to be routable add the field; the UI's
        Save action writes it automatically for new entries.
        Vault file location resolution (unchanged from Phase 1-C):
        1. ``PELDRUN_MODELS_VAULT_PATH`` env var (tests).
        2. ``<backend>/data/models_vault.json``.
        3. ``<backend>/data/models_vault copy.json``.
        """
        import json
        import os
        from pathlib import Path
        if not model_id:
            return None
        # ------------------------------------------------------------------
        # Step 1 -- explicit provider in models_metadata.json
        # ------------------------------------------------------------------
        try:
            from peldrun.storage_paths import get_storage_root
            meta_path = get_storage_root() / "models_metadata.json"
            if meta_path.is_file():
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                entry = meta.get(model_id) or meta.get(
                    model_id.lower()
                )
                if isinstance(entry, dict):
                    explicit = entry.get("provider")
                    if (
                        isinstance(explicit, str)
                        and explicit.strip()
                    ):
                        return explicit.strip()
        except Exception as exc:
            logger.debug(
                "MemoryService._resolve_model_provider: metadata "
                "read failed for %r: %s", model_id, exc,
            )
        # ------------------------------------------------------------------
        # Step 2 -- models_vault.json per-entry assignment
        # ------------------------------------------------------------------
        try:
            env_override = os.environ.get(
                "PELDRUN_MODELS_VAULT_PATH", ""
            ).strip()
            vault_path: Optional[Path] = None
            if env_override:
                vault_path = Path(env_override).expanduser()
            else:
                backend_dir = Path(__file__).resolve().parents[3]
                for candidate in (
                    backend_dir / "data" / "models_vault.json",
                    backend_dir / "data" / "models_vault copy.json",
                ):
                    if candidate.is_file():
                        vault_path = candidate
                        break
            if vault_path is None or not vault_path.is_file():
                return None
            with open(vault_path, "r", encoding="utf-8") as f:
                vault = json.load(f)
            # 2a -- cloud_vault: entry["id"] IS the provider id.
            # Try savedModels first (authoritative -- user saved
            # the model under this provider explicitly), then
            # popularModels (provider-curated suggestions).
            for list_key in ("savedModels", "popularModels"):
                cloud_vault = vault.get("cloud_vault") or []
                if not isinstance(cloud_vault, list):
                    continue
                for entry in cloud_vault:
                    if not isinstance(entry, dict):
                        continue
                    models = entry.get(list_key) or []
                    if not isinstance(models, list):
                        continue
                    if model_id in models:
                        pid = entry.get("id")
                        if isinstance(pid, str) and pid.strip():
                            return pid.strip()
            # 2b + 2c -- local vaults: entry["provider"] IS the
            # provider id. The vault key (``lmstudio_vault``,
            # ``ollama_vault``, ...) is NOT used as a fallback
            # because that would re-introduce hard-coded provider
            # names. Entries without ``provider`` are unresolvable
            # by contract.
            for vault_key in (
                "lmstudio_vault",
                "ollama_vault",
            ):
                local_entry = vault.get(vault_key)
                if not isinstance(local_entry, dict):
                    continue
                saved = local_entry.get("savedModels") or []
                if not isinstance(saved, list):
                    continue
                if model_id not in saved:
                    continue
                pid = local_entry.get("provider")
                if isinstance(pid, str) and pid.strip():
                    return pid.strip()
                # Entry lacks ``provider``. Skip -- the next vault
                # (if any) might match, otherwise return None.
            # 2d -- provider_package_models: the DICT KEY is the
            # package id (which doubles as the provider id when
            # dispatching through provider_factory).
            pkg_models = vault.get("provider_package_models")
            if isinstance(pkg_models, dict):
                for pkg_id, pkg_data in pkg_models.items():
                    if not isinstance(pkg_data, dict):
                        continue
                    saved = pkg_data.get("savedModels") or []
                    if not isinstance(saved, list):
                        continue
                    if model_id in saved:
                        pid = str(pkg_id).strip()
                        if pid:
                            return pid
            # 2e -- custom_endpoints: user-added OpenAI-compatible
            # endpoints. Each entry carries ``providerId`` (the
            # canonical id passed to ``provider_factory``) and
            # ``savedModels``. The read-only contract is identical
            # to the other vault containers: we NEVER invent a
            # provider id -- we only return what the entry declares.
            custom = vault.get("custom_endpoints")
            if isinstance(custom, list):
                for entry in custom:
                    if not isinstance(entry, dict):
                        continue
                    saved = entry.get("savedModels") or []
                    if not isinstance(saved, list):
                        continue
                    if model_id not in saved:
                        continue
                    pid = entry.get("providerId") or entry.get("id")
                    if isinstance(pid, str) and pid.strip():
                        return pid.strip()
        except Exception as exc:
            logger.debug(
                "MemoryService._resolve_model_provider: vault lookup "
                "failed for %r: %s", model_id, exc,
            )
        return None

    @staticmethod
    def _resolve_first_memory_model() -> Optional[tuple]:
        """Return ``(provider_id, model_id)`` for the first marked model.
        Calls ``config_rtr.get_memory_models()`` -- the same function
        behind ``GET /api/config/memory-models``. It returns a list
        of STRINGS, each being either:
        * ``"provider_id::model_id"`` -- when the model has an
        explicit provider association, OR
        * ``"model_id"`` alone -- when the model is a local
        deployment (LM Studio / Ollama) without an explicit
        provider entry.
        In the second case, provider is inferred via
        ``_resolve_model_provider`` before returning.
        Returns ``None`` when no model is marked as memory, or
        when the function itself raises (the router is a critical
        startup dependency -- a broken config_rtr must NOT break
        extraction).
        """
        try:
            from omweb.routers.config_rtr import (
                get_memory_models,
            )
            marked = get_memory_models()
        except Exception as exc:
            logger.debug(
                "MemoryService._resolve_first_memory_model: "
                "get_memory_models() failed: %s", exc,
            )
            return None
        if not isinstance(marked, list) or not marked:
            return None
        first = marked[0]
        if not isinstance(first, str) or not first.strip():
            return None
        if "::" in first:
            pid, mid = first.split("::", 1)
            pid = pid.strip()
            mid = mid.strip()
            if pid and mid:
                return (pid, mid)
            return None
        # No explicit provider -- infer from vaults.
        mid = first.strip()
        pid = MemoryService._resolve_model_provider(mid)
        if pid is None:
            return None
        return (pid, mid)

    # ------------------------------------------------------------------
    # Purge operations
    # ------------------------------------------------------------------

    async def purge_scope(
        self,
        scope_type: "MemoryScope",
        scope_id: str,
    ) -> int:
        """Permanently delete all memories in the given scope.

        Used by deletion endpoints:
          - ``delete_single_chat`` -> purge_scope(CHAT, chat_id)
          - ``delete_project``     -> purge_scope(PROJECT, project_id)
          - admin cleanup          -> purge_scope(...)

        Returns
        -------
        int
            Number of rows deleted. Zero when the provider is
            Null (memory disabled) or the scope had no memories.

        Raises
        ------
        RuntimeError
            When the service is not initialized.
        MemoryUnavailableError
            When the provider is open but the SQL delete fails.
            The caller is expected to abort the surrounding
            file deletion so memory stays consistent with disk
            state (fail-closed).
        """
        if not self._initialized:
            raise RuntimeError(
                "MemoryService is not initialized; cannot purge "
                "scope."
            )
        if not self._lifecycle.is_ready:
            return 0

        provider = self.provider
        if provider is None:
            return 0

        purge_method = getattr(provider, "purge_scope", None)
        if purge_method is None:
            logger.warning(
                "MemoryService.purge_scope: provider %r does not "
                "implement purge_scope; returning 0 without "
                "purging.",
                type(provider).__name__,
            )
            return 0

        deleted = await purge_method(scope_type, scope_id)
        logger.info(
            "MemoryService.purge_scope: deleted %d ent(ies) from "
            "%s:%s.",
            deleted, scope_type.value, scope_id,
        )
        return int(deleted)


__all__ = ["MemoryService"]
