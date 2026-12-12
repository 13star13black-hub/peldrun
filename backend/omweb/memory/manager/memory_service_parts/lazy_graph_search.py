# backend/omweb/memory/manager/memory_service_parts/lazy_graph_search.py
"""
PELDRUN Memory Platform - late-binding graph search proxy.

Extracted verbatim from ``memory_service.py``. Consumed by
``HybridProviderMixin`` when it builds ``HybridMemoryProvider``.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, List, Optional

if TYPE_CHECKING:  # pragma: no cover - typing-only reference
    from omweb.memory.manager.memory_service import MemoryService

logger = logging.getLogger("omweb.memory.manager.service")


class _LazyGraphSearch:
    """Late-binding proxy that lets the hybrid see the live graph searcher.
    Why a proxy
    -----------
    ``MemoryService.ainitialize`` builds the HYBRID provider inside
    ``_initialize_embedding`` and the graph inside
    ``_initialize_graph`` afterwards. Passing ``self._graph_search``
    directly to the hybrid would therefore always pass ``None``.
    Reordering the two would fix the boot path but not the runtime
    one: ``reload_settings`` can enable graph search without
    rebuilding the hybrid (no embedding-model change), and the hybrid
    would keep its stale ``None``.
    A proxy resolves BOTH problems with one mechanism -- it looks up
    the live searcher on every call. It also re-reads
    ``retrieval.graph_search_enabled`` each time, so turning the
    feature OFF takes effect on the very next search, with no
    pipeline rebuild and no window where stale graph results leak.
    Failure isolation
    -----------------
    Every failure returns ``[]`` with a WARNING. The graph is an
    ADDITIONAL recall source; a graph problem must never turn into a
    failed search.
    """
    __slots__ = ("_service",)

    def __init__(self, service: "MemoryService") -> None:
        self._service = service

    async def find_related_for_query(
        self,
        query: str,
        *,
        scope_refs: Optional[List[str]] = None,
        limit: int = 20,
    ) -> List[Any]:
        """Delegate to the live ``GraphSearch``, or return ``[]``.
        Mirrors the signature ``HybridMemoryProvider`` expects:
        ``find_related_for_query(query, scope_refs=..., limit=...)``.
        """
        service = self._service
        try:
            retrieval = getattr(
                service._lifecycle.settings, "retrieval", None
            )
            enabled = bool(
                getattr(retrieval, "graph_search_enabled", False)
            )
        except Exception:
            # Service not initialized (or being torn down).
            enabled = False
        if not enabled:
            return []
        searcher = getattr(service, "_graph_search", None)
        if searcher is None:
            return []
        try:
            return await searcher.find_related_for_query(
                query,
                scope_refs=scope_refs,
                limit=limit,
            )
        except Exception as exc:  # noqa: BLE001 -- degrade only
            logger.warning(
                "MemoryService: graph search failed (%s: %s); "
                "continuing without the graph source.",
                type(exc).__name__,
                exc,
            )
            return []

    @property
    def is_available(self) -> bool:
        """True when a live searcher is currently installed."""
        return getattr(self._service, "_graph_search", None) is not None

    def __repr__(self) -> str:
        state = (
            "active" if self.is_available else "inactive"
        )
        return f"_LazyGraphSearch({state})"
