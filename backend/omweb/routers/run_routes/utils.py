"""
Shared helper utilities for the run router submodules.

These helpers were extracted from the original monolithic router to keep the
endpoint modules focused on request handling. They cover three concerns:

* Resolving a chat record from an ambiguous identifier (chat id, job id, or
  a fallback value).
* Computing the list of files created or modified during a specific job,
  based on a pre-execution snapshot.
* Resolving a physical file on disk from a user-supplied relative path,
  with a safe fallback for bare filenames.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse

from omweb.job_manager import job_manager
from omweb.project_manager import project_manager

from .state import JOB_PRE_SNAPSHOTS


def resolve_chat(identifier: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Resolve a chat record and its canonical id from a loose identifier.

    The identifier may be:
        * a chat id (direct hit),
        * a job id that was previously linked to a chat,
        * a job id stored in the chat metadata or in one of its turns,
        * an arbitrary string that will be coerced into a ``chat_*`` id.

    Returns:
        A tuple ``(chat_or_none, resolved_chat_id)``. The chat dictionary is
        ``None`` when no stored chat could be located.
    """
    if not identifier:
        return None, ""

    direct_chat = project_manager.get_chat(identifier)
    if direct_chat:
        return direct_chat, direct_chat.get("id", identifier)

    # Local in-memory mapping populated during job creation.
    from .state import JOB_TO_CHAT_ID

    if identifier in JOB_TO_CHAT_ID:
        cid = JOB_TO_CHAT_ID[identifier]
        return project_manager.get_chat(cid), cid

    # Fallback: the job object may carry a chat_id attribute.
    job = job_manager.get_job(identifier)
    if job and hasattr(job, "chat_id") and getattr(job, "chat_id"):
        cid = getattr(job, "chat_id")
        return project_manager.get_chat(cid), cid

    # Last resort: scan every stored chat looking for a matching job id.
    for c_item in project_manager.list_chats():
        cid = c_item.get("id")
        if not cid:
            continue
        fc = project_manager.get_chat(cid)
        if not fc:
            continue
        if fc.get("job_id") == identifier:
            return fc, cid
        for turn in fc.get("turns", []):
            if turn.get("job_id") == identifier:
                return fc, cid

    fallback_id = identifier if identifier.startswith("chat_") else f"chat_{identifier}"
    return None, fallback_id


def resolve_workspace_root(chat_id: str, project_id: str) -> Path:
    """
    Resolve the physical workspace root that the agent actually writes to
    for a given chat.

    This MUST be the single source of truth for both the pre-execution
    snapshot (``start_run.py``) and the post-execution delta
    (``streaming.py``). Divergence between the two call sites was the
    root cause of "deliverable files are missing for project chats":
    the snapshot walked the chat-scoped ``files/`` directory while the
    agent wrote into the shared project workspace (or the external
    workspace configured by the operator).

    Resolution order (must stay in sync with the attachment-persistence
    block in ``start_run.py``):

      1. External project (``workspace_type == "external"`` with a
         non-empty ``workspace_path``): the operator-configured path
         verbatim.

      2. Internal project (``project_id`` is set and not
         ``"default_project"``): ``<projects_dir>/<project_id>/workspace``.

      3. Legacy standalone chat (``project_id`` is ``"default_project"``
         or empty): ``<chats_dir>/<chat_id>/files`` — the same path the
         pre-fix snapshot walked, so standalone chats observe zero
         behavior change.

    The function is defensive: an unexpected failure in project metadata
    lookup falls back to the legacy chat-files directory so the caller
    never has to branch on the result.
    """
    try:
        pid = (project_id or "default_project").strip()
        if pid and pid != "default_project":
            meta = project_manager.get_project(pid) or {}
            ws_type = (meta.get("workspace_type") or "internal").lower()
            ws_cfg = (meta.get("workspace_path") or "").strip()

            if ws_type == "external" and ws_cfg:
                return Path(ws_cfg).expanduser()

            # Internal project (or external with a missing path, which
            # create_project rejects but update_project could produce):
            # use the shared project workspace.
            return project_manager.projects_dir / pid / "workspace"
    except Exception:
        # Metadata lookup failed — fall through to the legacy
        # chat-scoped directory so the caller always receives a path.
        pass

    return project_manager.get_chat_files_dir(
        chat_id, project_id or "default_project"
    )


# ---------------------------------------------------------------------------
# [FIX-ARTIFACT-OPS] Filesystem walkers used by both the pre-execution
# snapshot (start_run.py) and the post-execution delta (this module).
#
# Three concerns are separated here:
#   * _should_skip_path  — noise suppression (VCS / dependency dirs).
#   * _should_hash       — size + extension gating for SHA-256.
#   * _sha256_of_file    — the actual hashing, with streaming IO.
#
# Centralizing them guarantees that the snapshot and the delta agree on
# which files are visible, and that the same file is never hashed by one
# path and skipped by the other.
# ---------------------------------------------------------------------------

# Directories whose contents are noise: they change on every run and
# have no business surfacing in the user-facing deliverables card.
# Paths that merely START with a dot are handled by the frontend filter;
# these are the folders where an incorrect "modified" spam would be
# unavoidable without an explicit skip.
_NOISE_DIRS = frozenset({
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
})

# Extensions for which a SHA-256 is never computed — either because the
# content is binary (hashing is meaningless for move detection) or
# because the files are too frequently huge (archives, videos).
_UNHASHABLE_EXTENSIONS = frozenset({
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svg",
    ".mp3", ".mp4", ".m4a", ".mov", ".avi", ".webm", ".wav", ".flac",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".exe", ".so", ".dll", ".dylib", ".bin", ".o", ".a",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
})

_MAX_HASH_BYTES = 5 * 1024 * 1024  # 5 MB


def _should_skip_path(rel_path: str) -> bool:
    """Return True when ``rel_path`` lives inside a noise directory."""
    if not rel_path:
        return True
    for segment in rel_path.split("/"):
        if segment in _NOISE_DIRS:
            return True
    return False


def _should_hash(p: Path, size: int) -> bool:
    """Return True when computing SHA-256 for this file is worthwhile."""
    if size <= 0 or size > _MAX_HASH_BYTES:
        return False
    if p.suffix.lower() in _UNHASHABLE_EXTENSIONS:
        return False
    return True


def _sha256_of_file(p: Path) -> Optional[str]:
    """Compute the SHA-256 hex digest of a file. Returns None on any error."""
    try:
        import hashlib
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def _build_operation(
    action: str,
    rel_path: str,
    size: int,
    *,
    previous_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a single operation record in the canonical shape."""
    import time
    import uuid as _uuid
    op: Dict[str, Any] = {
        "id": f"op_{_uuid.uuid4().hex[:12]}",
        "action": action,
        "name": Path(rel_path).name,
        "path": rel_path,
        "size": size,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        # Kept for backward compatibility with the pre-artifact_operations
        # ``produced_files`` schema, which is still consumed by older
        # frontend builds.
        "status": action,
    }
    if previous_path:
        op["previous_path"] = previous_path
    return op


def compute_job_delta_files(job_id: str, files_dir: Path) -> List[Dict[str, Any]]:
    """
    Detect the file operations performed by a job.

    Returns a list of operation records covering the four supported
    actions:

      * ``created`` — present now, absent from the pre-execution snapshot.
      * ``modified`` — present in both, but content changed (SHA-256
        mismatch, or size change when SHA is unavailable).
      * ``moved``    — a deleted + created pair with identical SHA-256
        (unambiguous only: multi-file collisions are reported as
        separate ``deleted`` / ``created`` records, per the plan's
        conservative evidence policy).
      * ``deleted``  — present in the snapshot, absent now.

    Backward compatibility
    ----------------------
    ``JOB_PRE_SNAPSHOTS`` entries written before this fix are plain
    ``(mtime, size)`` tuples. Both shapes are accepted here so that a
    hot-reloaded process that still holds old snapshots in memory does
    not crash. New entries (written by start_run.py after this fix) are
    dicts with ``mtime`` / ``size`` / ``sha256``.
    """
    pre_snap = JOB_PRE_SNAPSHOTS.get(job_id, {}) or {}
    if not files_dir.exists():
        return []

    # ------------------------------------------------------------------
    # Phase 1: walk the current tree and build a live snapshot.
    # ------------------------------------------------------------------
    curr_snap: Dict[str, Dict[str, Any]] = {}
    for root, _dirs, f_names in os.walk(files_dir):
        for f in f_names:
            p = Path(root) / f
            try:
                rel = str(p.relative_to(files_dir)).replace("\\", "/")
                if _should_skip_path(rel):
                    continue
                st = p.stat()
                curr_sha = (
                    _sha256_of_file(p)
                    if _should_hash(p, st.st_size)
                    else None
                )
                curr_snap[rel] = {
                    "mtime": st.st_mtime,
                    "size": st.st_size,
                    "sha256": curr_sha,
                }
            except Exception:
                # Files that vanish mid-walk, or that we cannot stat, are
                # skipped — they will simply not appear as operations.
                pass

    # ------------------------------------------------------------------
    # Phase 2: classify created / modified against the snapshot.
    # ------------------------------------------------------------------
    created_ops: List[Dict[str, Any]] = []
    modified_ops: List[Dict[str, Any]] = []
    created_by_sha: Dict[str, List[str]] = {}

    for rel, cur in curr_snap.items():
        prev = pre_snap.get(rel)
        if prev is None:
            created_ops.append(
                _build_operation("created", rel, cur["size"])
            )
            sha = cur.get("sha256")
            if sha:
                created_by_sha.setdefault(sha, []).append(rel)
            continue

        # Normalize the snapshot entry shape (tuple = legacy).
        if isinstance(prev, tuple):
            prev_mtime = prev[0] if len(prev) > 0 else 0
            prev_size = prev[1] if len(prev) > 1 else 0
            prev_sha: Optional[str] = None
        else:
            prev_mtime = prev.get("mtime", 0)
            prev_size = prev.get("size", 0)
            prev_sha = prev.get("sha256")

        cur_sha = cur.get("sha256")

        # Same mtime + same size → almost certainly unchanged. The only
        # way to prove otherwise is a SHA mismatch, which we check when
        # both sides have hashes available.
        if cur["size"] == prev_size and cur["mtime"] == prev_mtime:
            if prev_sha and cur_sha and prev_sha != cur_sha:
                modified_ops.append(
                    _build_operation("modified", rel, cur["size"])
                )
            continue

        # mtime or size differs — decide based on SHA when possible.
        if prev_sha and cur_sha:
            if prev_sha != cur_sha:
                modified_ops.append(
                    _build_operation("modified", rel, cur["size"])
                )
            # else: mtime touched but content identical — not modified.
        elif cur["size"] != prev_size:
            # Size changed — definitely modified.
            modified_ops.append(
                _build_operation("modified", rel, cur["size"])
            )
        else:
            # Size unchanged, mtime changed, no SHA available (large
            # or binary file). Conservative choice: report as modified.
            # This can produce a false positive if the file was only
            # touched, but silent false negatives would hide real
            # edits — the plan prefers over-reporting to under-reporting.
            modified_ops.append(
                _build_operation("modified", rel, cur["size"])
            )

    # ------------------------------------------------------------------
    # Phase 3: classify deleted against the snapshot.
    # ------------------------------------------------------------------
    deleted_ops: List[Dict[str, Any]] = []
    deleted_by_sha: Dict[str, List[str]] = {}

    for rel, prev in pre_snap.items():
        if rel in curr_snap:
            continue
        if isinstance(prev, tuple):
            prev_size = prev[1] if len(prev) > 1 else 0
            prev_sha: Optional[str] = None
        else:
            prev_size = prev.get("size", 0)
            prev_sha = prev.get("sha256")

        deleted_ops.append(
            _build_operation("deleted", rel, prev_size)
        )
        if prev_sha:
            deleted_by_sha.setdefault(prev_sha, []).append(rel)

    # ------------------------------------------------------------------
    # Phase 4: prove moves. A pair (prev_path, new_path) is a move ONLY
    # when:
    #   * both sides have a SHA-256
    #   * the two hashes match
    #   * no other deleted or created file shares that hash
    #
    # Anything else is left as separate deleted + created records — the
    # plan explicitly forbids claiming a move without sufficient evidence.
    # ------------------------------------------------------------------
    moved_ops: List[Dict[str, Any]] = []
    consumed_deleted: set = set()
    consumed_created: set = set()

    for sha, deleted_paths in deleted_by_sha.items():
        created_paths = created_by_sha.get(sha, [])
        if len(deleted_paths) != 1 or len(created_paths) != 1:
            continue
        prev_path = deleted_paths[0]
        new_path = created_paths[0]
        if prev_path in consumed_deleted or new_path in consumed_created:
            continue
        consumed_deleted.add(prev_path)
        consumed_created.add(new_path)
        moved_ops.append(
            _build_operation(
                "moved",
                new_path,
                curr_snap[new_path]["size"],
                previous_path=prev_path,
            )
        )

    deleted_ops = [
        d for d in deleted_ops if d["path"] not in consumed_deleted
    ]
    created_ops = [
        c for c in created_ops if c["path"] not in consumed_created
    ]

    # ------------------------------------------------------------------
    # Phase 5: sort and return. Non-empty files first, then alpha.
    # ------------------------------------------------------------------
    result = created_ops + modified_ops + moved_ops + deleted_ops
    result.sort(
        key=lambda x: (
            0 if x.get("size", 0) > 0 else 1,
            x["path"],
        )
    )
    return result


def resolve_physical_file(files_dir: Path, requested_path: str) -> Optional[Path]:
    """
    Resolve a physical file from a user-supplied relative path.

    The resolver defends against path traversal by requiring the resolved
    target to remain inside ``files_dir``. When the request contains only a
    bare filename (no directory component) and no direct match exists, the
    resolver performs a recursive lookup for a non-empty file with that name.

    Returns:
        The resolved :class:`Path` if a safe, existing file was found,
        otherwise ``None``.
    """
    decoded = urllib.parse.unquote(requested_path)
    clean_rel = decoded.lstrip("/\\").replace("\\", "/")

    # Normalize paths that were provided with a leading "files/" segment.
    if "files/" in clean_rel:
        clean_rel = clean_rel.split("files/", 1)[1]

    direct_target = (files_dir / clean_rel).resolve()
    try:
        direct_target.relative_to(files_dir.resolve())
        if direct_target.is_file():
            return direct_target
    except ValueError:
        # Path escaped the workspace; ignore and fall through to the search.
        pass

    # Fallback: search by filename ONLY when no directory component was given.
    target_name = Path(clean_rel).name
    if "/" not in clean_rel:
        for sub_file in files_dir.rglob(target_name):
            if sub_file.is_file() and sub_file.stat().st_size > 0:
                return sub_file

    return None
