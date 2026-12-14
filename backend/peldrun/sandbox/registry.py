# backend/peldrun/sandbox/registry.py
"""
Per-workspace sandbox registry.

The CoreRuntimeExecutor creates a DockerSandbox (or any BaseSandbox)
at run start and registers it here. Shell-like tools
(ShellExecTool, IsolatedShellTool) look up the sandbox at execution
time and delegate command execution to it instead of spawning a
direct host subprocess.

Rationale
---------
Tools are constructed by the Web-layer adapter pipeline BEFORE
``executor.execute()`` runs. Passing a sandbox instance via the
tool's constructor therefore cannot work. A registry lookup is
performed lazily inside ``_arun`` / ``execute`` -- after the
executor has had a chance to register the sandbox.

Lifecycle
---------
- Parent run: creates and registers the sandbox. Owns it.
- Delegated child run (same workspace): finds the parent's
  sandbox in the registry. Reuses it. Does NOT unregister on
  completion.
- Cleanup: only the owner unregisters and calls ``acleanup``.

Key normalization
-----------------
Windows path casing (``C:\\Foo`` == ``c:/foo``) is normalized so
lookups match regardless of how the path was constructed.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Dict, Optional

from peldrun.sandbox.base import BaseSandbox

logger = logging.getLogger("peldrun.sandbox.registry")

# Process-wide registry. Protected by a simple lock -- the map is
# tiny (one entry per active workspace) and access is infrequent.
_lock = threading.Lock()
_registry: Dict[str, BaseSandbox] = {}


def _normalize_key(workspace_root: str | Path) -> str:
    """
    Normalize a workspace path to a stable lookup key.

    Lowercases (Windows paths are case-insensitive) and resolves
    symlinks / relative segments so that ``C:\\Foo\\..\\Bar`` and
    ``c:\\bar`` produce the same key.
    """
    try:
        return str(Path(workspace_root).resolve()).lower()
    except Exception:
        return str(workspace_root).lower()


def register(workspace_root: str | Path, sandbox: BaseSandbox) -> None:
    """
    Register ``sandbox`` as the active sandbox for ``workspace_root``.

    Overwrites any prior sandbox for the same workspace. Logs a
    warning when overwriting a DIFFERENT instance -- this indicates
    either a nested run (usually fine -- parent and child share) or
    a bug (concurrent runs on the same workspace).
    """
    key = _normalize_key(workspace_root)
    with _lock:
        prev = _registry.get(key)
        _registry[key] = sandbox
    if prev is not None and prev is not sandbox:
        logger.warning(
            "Overwriting active sandbox for workspace %s "
            "(was %s, now %s). Concurrent runs on the same "
            "workspace are not supported with per-run sandboxes.",
            key,
            type(prev).__name__,
            type(sandbox).__name__,
        )
    logger.info(
        "Registered sandbox %s for workspace %s",
        type(sandbox).__name__,
        key,
    )


def unregister(workspace_root: str | Path) -> None:
    """Remove any sandbox registered for ``workspace_root``."""
    key = _normalize_key(workspace_root)
    with _lock:
        removed = _registry.pop(key, None)
    if removed is not None:
        logger.info(
            "Unregistered sandbox %s for workspace %s",
            type(removed).__name__,
            key,
        )


def lookup(workspace_root: str | Path) -> Optional[BaseSandbox]:
    """Return the sandbox registered for ``workspace_root``, or None."""
    key = _normalize_key(workspace_root)
    with _lock:
        return _registry.get(key)


def clear_all() -> None:
    """Remove every registered sandbox. Intended for tests only."""
    with _lock:
        _registry.clear()


__all__ = [
    "register",
    "unregister",
    "lookup",
    "clear_all",
]
