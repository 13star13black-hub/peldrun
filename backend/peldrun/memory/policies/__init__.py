# backend/peldrun/memory/policies/__init__.py
"""
PELDRUN Memory Platform - Application-Layer Policies.

Packages the cross-cutting policy objects that sit between the
pure-domain rules (``peldrun.memory.domain.scope``) and the
concrete consumers (``MemoryService``, API routers, the deletion
coordinator).

Currently exports:

  * ``MemoryScopePolicy``  -- the single entry point for read /
                              write scope resolution.
  * ``ScopeResolution``    -- the bundled write + read decision
                              returned by ``resolve_context``.

The package is intentionally thin. Every security-relevant rule
lives either in ``domain.scope`` (the raw resolution functions)
or in ``policies.scope_policy`` (the application-layer wrapper
that enforces ``mode="context"`` and the "no implicit USER
write" contract). Nothing else belongs here.
"""

from peldrun.memory.policies.scope_policy import (
    MemoryScopePolicy,
    ScopeResolution,
)

__all__ = [
    "MemoryScopePolicy",
    "ScopeResolution",
]