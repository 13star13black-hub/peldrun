# backend/omweb/services/source_control_facade/_singleton.py
"""
Process-wide singleton accessor for ``SourceControlFacade``.

The public dependency-injection entry point. Extracted verbatim
from the tail of the pre-split ``source_control_facade.py`` module
so that:

    - Importing ``source_control_facade`` from any entry point
      (``backend.omweb...`` or ``omweb...``) yields the SAME
      facade instance.
    - Consumers can still construct their own instance explicitly
      (e.g. in tests) without participating in the singleton.

The singleton is stored on ``builtins`` rather than on a module
global, because Python creates a separate module object for every
distinct import path of the same file. See the inline comment
below for the full rationale — it is preserved verbatim from the
original module.
"""

from __future__ import annotations

import builtins
import os

from ._imports import logger
from .facade import SourceControlFacade


# Global singleton cache for FastAPI dependency injection.
#
# IMPORTANT: the singleton is stored in `builtins` rather than in a
# plain module-level variable. Module-level globals are scoped to a
# SPECIFIC module object, and Python creates a separate module
# object for every distinct import path (`omweb.services.x` and
# `backend.omweb.services.x` are two different modules even when
# they point at the same file). If the app is started with a
# different sys.path prefix in different entry points (terminal
# vs. uvicorn, or two services in the same process), the module-
# level global would be duplicated and the two code paths would
# silently operate on two different facades -- which is exactly
# the desync bug reported in the issue tracker. Storing the
# singleton in `builtins` makes it truly process-global: every
# copy of this module reads and writes the same key, so every
# code path shares the same instance.
_FACADE_SINGLETON_KEY = "source_control_facade"


def get_source_control_facade() -> SourceControlFacade:
    """
    Dependency injection provider yielding the SourceControlFacade singleton.

    The singleton is shared across every import path of this module
    (see the comment above ``_FACADE_SINGLETON_KEY``). Callers that
    construct their own ``SourceControlFacade`` intentionally (e.g.
    tests) can continue to do so; they simply will not participate
    in the process-wide singleton, which is the expected behavior.
    """
    registry = getattr(builtins, "_peldrun_singletons", None)
    if registry is None:
        registry = {}
        builtins._peldrun_singletons = registry

    instance = registry.get(_FACADE_SINGLETON_KEY)
    if instance is not None:
        return instance

    new_instance = SourceControlFacade()
    # `setdefault` is atomic enough under the GIL: if another thread
    # raced us here, the first one to store wins and the loser's
    # instance is discarded. This only happens during startup and
    # is preferable to holding a module-level lock that itself
    # would need to be duplicated in builtins.
    instance = registry.setdefault(_FACADE_SINGLETON_KEY, new_instance)
    logger.info(
        "SourceControlFacade singleton ready "
        "(pid=%d, module=%s, instance_id=%x, newly_created=%s)",
        os.getpid(),
        __name__,
        id(instance),
        instance is new_instance,
    )
    return instance
