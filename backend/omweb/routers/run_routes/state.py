"""
Shared runtime state for the run router.

This module centralizes every mutable module-level dictionary used by the
run endpoints. By isolating the state in a dedicated module we ensure that
all split submodules operate on the exact same dictionary instances, which
is essential for the task registry, event buffers, and artifact tracking.

Note:
    These containers are intentionally mutated in place (never reassigned)
    so that any `from .state import X` binding continues to observe updates
    performed by other submodules.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Tuple


# ---------------------------------------------------------------------------
# Job / chat correlation
# ---------------------------------------------------------------------------

# Maps a job identifier to the chat identifier that owns it.
JOB_TO_CHAT_ID: Dict[str, str] = {}


# ---------------------------------------------------------------------------
# Active execution registry
# ---------------------------------------------------------------------------

# Currently running asyncio tasks, keyed by job id (and mirrored by chat id).
ACTIVE_JOB_TASKS: Dict[str, asyncio.Task] = {}


# ---------------------------------------------------------------------------
# Live event buffers
# ---------------------------------------------------------------------------

# Accumulated live events per job, mirrored by chat id when available.
ACTIVE_JOB_EVENTS: Dict[str, List[Dict[str, Any]]] = {}


# ---------------------------------------------------------------------------
# Filesystem snapshot tracking
# ---------------------------------------------------------------------------

# Pre-execution snapshot of the workspace root.
#
# Shape: job_id -> { relative_path -> { mtime, size, sha256 } }
#
# ``sha256`` is ``None`` for files that were too large or had a binary
# extension at snapshot time. ``compute_job_delta_files`` treats both
# the dict shape and the legacy ``(mtime, size)`` tuple shape, so this
# annotation is intentionally loose — the runtime only relies on the
# key existing and being iterable by the same walker.
JOB_PRE_SNAPSHOTS: Dict[str, Dict[str, Any]] = {}

# Post-execution delta artifacts derived from the pre-execution snapshot.
#
# Shape: job_id -> [
#   {
#     id, action, name, path, size, timestamp,
#     previous_path (only for moves),
#     status (backward-compat with the old produced_files shape)
#   },
#   ...
# ]
JOB_DELTA_ARTIFACTS: Dict[str, List[Dict[str, Any]]] = {}
