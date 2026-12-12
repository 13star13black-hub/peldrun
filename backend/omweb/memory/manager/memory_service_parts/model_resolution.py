# backend/omweb/memory/manager/memory_service_parts/model_resolution.py
"""
PELDRUN Memory Platform - Phase 6 model + gateway resolution.

Shared by the graph indexer and the agentic pipeline. The two
vault-reading static helpers (``_resolve_model_provider`` /
``_resolve_first_memory_model``) live in the facade module because the
first one resolves the vault path relative to ``__file__``; they are
reached here through ``self``.
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger("omweb.memory.manager.service")


class ModelResolutionMixin:
    """Agentic model / gateway resolution for ``MemoryService``."""

    # ------------------------------------------------------------------
    # Internal: knowledge graph lifecycle (Phase 6)
    # ------------------------------------------------------------------
    def _graph_ai_settings(self) -> Optional[object]:
        """Return the current ``ai`` settings block, or ``None``."""
        try:
            if self._lifecycle.is_ready:
                return getattr(self._lifecycle.settings, "ai", None)
        except Exception:
            pass
        return None

    def _resolve_agentic_model(self) -> Optional[tuple]:
        """Resolve ``(provider_id, model_id)`` for the Phase 6 components.
        Resolution order -- each step only uses what the operator
        actually declared, never a guess from a model-name prefix:
        1. ``ai.agentic`` provider + model pair (explicit).
        2. ``ai.agentic.model_id`` alone -> infer the provider from
        ``models_metadata.json`` / ``models_vault.json``.
        3. ``ai.extraction`` pair (the operator already configured
        a memory model; reusing it keeps the UI honest -- one
        model pick drives both subsystems until they diverge).
        4. The first model marked as a memory model.
        Returns ``None`` when nothing resolves. ``EntityExtractor``
        then reports ``is_configured == False`` and every indexing
        call is a cheap no-op -- the documented degradation.
        """
        ai = self._graph_ai_settings()
        if ai is None:
            return None
        agentic = getattr(ai, "agentic", None)
        pid = getattr(agentic, "provider_id", None) if agentic else None
        mid = getattr(agentic, "model_id", None) if agentic else None
        if mid and not pid:
            inferred = self._resolve_model_provider(str(mid))
            if inferred:
                pid = inferred
        if pid and mid:
            return (str(pid).strip(), str(mid).strip())
        extraction = getattr(ai, "extraction", None)
        ep = (
            getattr(extraction, "provider_id", None)
            if extraction
            else None
        )
        em = (
            getattr(extraction, "model_id", None)
            if extraction
            else None
        )
        if em and not ep:
            inferred = self._resolve_model_provider(str(em))
            if inferred:
                ep = inferred
        if ep and em:
            return (str(ep).strip(), str(em).strip())
        return self._resolve_first_memory_model()

    def _build_agentic_gateway(self, extra_body: dict):
        """Build a ``MemoryModelGateway`` for the Phase 6 components.
        Mirrors the transport resolution that
        ``_initialize_extraction`` performs, WITHOUT modifying it:
        that path's three-mode logging is load-bearing for Phase 1-C
        behaviour and its tests, so it is left untouched. The small
        duplication is deliberate; if the transport contract ever
        changes, both call sites are listed here so neither is
        missed.
        """
        from omweb.memory.extraction.gateway import (
            MemoryModelGateway,
        )
        transport = None
        if self._transport_provider is not None:
            try:
                transport = self._transport_provider()
            except Exception as exc:
                logger.warning(
                    "MemoryService: transport_provider raised while "
                    "building the agentic gateway: %s", exc,
                )
                transport = None
        if transport is not None:
            return MemoryModelGateway(
                transport=transport,
                force_openai_compat=True,
                extraction_extra_body=extra_body,
            )
        return MemoryModelGateway(
            force_openai_compat=True,
            extraction_extra_body=extra_body,
        )
