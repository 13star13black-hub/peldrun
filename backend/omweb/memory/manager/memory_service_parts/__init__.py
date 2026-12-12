# backend/omweb/memory/manager/memory_service_parts/__init__.py
"""
PELDRUN Memory Platform - MemoryService part package.

This package holds the behavioural halves of ``MemoryService``. The
public class is assembled in
``backend/omweb/memory/manager/memory_service.py`` (the facade and the
maintenance index). Nothing here is imported by consumers directly;
the facade re-exports ``MemoryService`` under its historical path.

Split contract
--------------
* Each module owns a DISJOINT set of members -- no method is defined
  twice, so the mixin MRO order in the facade is behaviour-neutral.
* Every module logs through
  ``logging.getLogger("omweb.memory.manager.service")`` (the original
  logger name), keeping log output identical to the pre-split file.
* Every module keeps ``from __future__ import annotations`` so the
  string forward references used by the original code stay unevaluated.
* All lazy (function-local) imports remained at their original place.

Module index
------------
    lazy_graph_search.py     _LazyGraphSearch
    service_state.py         ServiceStateMixin        (__init__ / state)
    service_lifecycle.py     ServiceLifecycleMixin    (ainitialize / aclose)
    service_properties.py    ServicePropertiesMixin   (read-only surface)
    retrieval.py             RetrievalMixin           (retrieve)
    agentic_retrieval.py     AgenticRetrievalMixin    (retrieve_agentic)
    settings_reload.py       SettingsReloadMixin      (reload_settings)
    extraction_queue.py      ExtractionQueueMixin     (hooks / workers)
    embedding_queue.py       EmbeddingQueueMixin      (worker start/stop)
    extraction_runtime.py    ExtractionRuntimeMixin   (init / close)
    embedding_runtime.py     EmbeddingRuntimeMixin    (init / close)
    hybrid_provider.py       HybridProviderMixin      (hybrid build)
    hybrid_reranker.py       HybridRerankerMixin      (LLM reranker build)
    embedding_dimensions.py  EmbeddingDimensionsMixin (dimension probing)
    graph_runtime.py         GraphRuntimeMixin        (graph init / close)
    agentic_runtime.py       AgenticRuntimeMixin      (agentic init / close)
    model_resolution.py      ModelResolutionMixin     (model + gateway)
    observability.py         ObservabilityMixin       (usage / failures)
"""
from __future__ import annotations

from omweb.memory.manager.memory_service_parts.lazy_graph_search import (
    _LazyGraphSearch,
)
from omweb.memory.manager.memory_service_parts.service_state import (
    ServiceStateMixin,
)
from omweb.memory.manager.memory_service_parts.service_lifecycle import (
    ServiceLifecycleMixin,
)
from omweb.memory.manager.memory_service_parts.service_properties import (
    ServicePropertiesMixin,
)
from omweb.memory.manager.memory_service_parts.retrieval import (
    RetrievalMixin,
)
from omweb.memory.manager.memory_service_parts.agentic_retrieval import (
    AgenticRetrievalMixin,
)
from omweb.memory.manager.memory_service_parts.settings_reload import (
    SettingsReloadMixin,
)
from omweb.memory.manager.memory_service_parts.extraction_queue import (
    ExtractionQueueMixin,
)
from omweb.memory.manager.memory_service_parts.embedding_queue import (
    EmbeddingQueueMixin,
)
from omweb.memory.manager.memory_service_parts.extraction_runtime import (
    ExtractionRuntimeMixin,
)
from omweb.memory.manager.memory_service_parts.embedding_runtime import (
    EmbeddingRuntimeMixin,
)
from omweb.memory.manager.memory_service_parts.hybrid_provider import (
    HybridProviderMixin,
)
from omweb.memory.manager.memory_service_parts.hybrid_reranker import (
    HybridRerankerMixin,
)
from omweb.memory.manager.memory_service_parts.embedding_dimensions import (
    EmbeddingDimensionsMixin,
)
from omweb.memory.manager.memory_service_parts.graph_runtime import (
    GraphRuntimeMixin,
)
from omweb.memory.manager.memory_service_parts.agentic_runtime import (
    AgenticRuntimeMixin,
)
from omweb.memory.manager.memory_service_parts.model_resolution import (
    ModelResolutionMixin,
)
from omweb.memory.manager.memory_service_parts.observability import (
    ObservabilityMixin,
)

__all__ = [
    "_LazyGraphSearch",
    "ServiceStateMixin",
    "ServiceLifecycleMixin",
    "ServicePropertiesMixin",
    "RetrievalMixin",
    "AgenticRetrievalMixin",
    "SettingsReloadMixin",
    "ExtractionQueueMixin",
    "EmbeddingQueueMixin",
    "ExtractionRuntimeMixin",
    "EmbeddingRuntimeMixin",
    "HybridProviderMixin",
    "HybridRerankerMixin",
    "EmbeddingDimensionsMixin",
    "GraphRuntimeMixin",
    "AgenticRuntimeMixin",
    "ModelResolutionMixin",
    "ObservabilityMixin",
]
