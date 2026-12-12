# backend/omweb/services/source_control_facade/__init__.py
"""
Source Control Integration facade package.

This package is a mechanical decomposition of the former monolithic
``backend/omweb/services/source_control_facade.py``. It preserves:

    - The exact same public API surface (``SourceControlFacade``,
      ``get_source_control_facade``, all sub-schemas, all sub-errors).
    - The exact same behaviour (every method body was copied
      verbatim, including all docstrings and inline comments).
    - The exact same logger name (``_imports`` binds ``logger`` to
      the parent package name via ``__name__.rsplit(".", 1)[0]``,
      so existing logging configuration keyed on the original
      module name keeps applying unchanged).
    - The exact same import-path fallbacks (``integrations.*`` vs
      ``backend.integrations.*``), including the self-contained
      ``try/except`` blocks per feature phase.

For a full structural overview and file index, see ``README.md``
in this directory.

Backward compatibility
----------------------
Any module that previously did::

    from backend.omweb.services.source_control_facade import (
        SourceControlFacade,
        get_source_control_facade,
        # any of the schemas / errors / helpers below
        ProviderId,
        NotFoundError,
        ...
    )

will still work, because this ``__init__`` re-exports the full
import surface of ``._imports`` plus the specific names that the
pre-split module defined at module scope.
"""

# Re-export the entire external import surface. This mirrors the
# exact set of names the pre-split monolithic module had at its
# top level (both ``backend.integrations...`` and
# ``integrations...`` fallbacks), so external callers that imported
# e.g. ``ProviderId`` from this module keep working unchanged.
from ._imports import *  # noqa: F401,F403

from ._connection_record import _ConnectionRecord
from ._constants import (
    _CONNECTIONS_FILE_NAME,
    _DEFAULT_OAUTH_REDIRECT,
    _MAX_DIFF_SAMPLE_LINES,
    _MAX_FILE_CONTENT_BYTES,
    _PR_CAPABLE_PROVIDERS,
    _PROVIDER_CONFIG_FILE_NAME,
)
from ._helpers import _truncate_to_byte_budget, _utc_now
from ._singleton import get_source_control_facade
from .facade import SourceControlFacade


__all__ = [
    # Public API
    "SourceControlFacade",
    "get_source_control_facade",
    # Preserved module-level names (for tests and embedded deployments)
    "_ConnectionRecord",
    "_CONNECTIONS_FILE_NAME",
    "_DEFAULT_OAUTH_REDIRECT",
    "_MAX_DIFF_SAMPLE_LINES",
    "_MAX_FILE_CONTENT_BYTES",
    "_PR_CAPABLE_PROVIDERS",
    "_PROVIDER_CONFIG_FILE_NAME",
    "_truncate_to_byte_budget",
    "_utc_now",
]
