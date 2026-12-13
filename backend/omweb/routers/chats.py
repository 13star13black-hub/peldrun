"""
backend/omweb/routers/chats.py

Chats & Project Router - Integrated with ChatStorageEngine for disk governance.
All static routes (/projects, /storage, /all) are strictly declared before /{chat_id}
to avoid FastAPI path parameter shadowing and 404 collisions.
Enhanced with resilient session log discovery and synthesized replay.
"""

import os
import logging
import mimetypes
from pathlib import Path
from fastapi import APIRouter, HTTPException, Query, Depends
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any

from omweb.project_manager import project_manager
from omweb.chat_storage_engine import chat_storage_engine
from omweb.services.source_control_facade import (
    SourceControlFacade,
    get_source_control_facade,
)
from omweb.projects.project_prompting import MAX_INSTRUCTIONS_CHARS

logger = logging.getLogger(__name__)

router = APIRouter()


# ============================================================================
# Memory Purge Helpers
#
# The chat deletion flow MUST also delete the chat's memories. Without
# this, memories extracted from a deleted chat become "ghosts" -- still
# stored under ``chat:<id>`` scope and readable if a future chat reuses
# the same id (rare but possible). The helper below does the purge in a
# FAIL-CLOSED way:
#
#   * If memory is disabled (NullProvider) -> skip; nothing to purge.
#   * If memory is enabled but purge raises -> abort the chat deletion
#     (raise HTTP 500); the user retries later. This is stricter than
#     "best effort" because orphaned memories are a correctness bug,
#     not a UX nicety.
#   * If memory is enabled and purge succeeds -> return the row count
#     for logging; the caller proceeds with the file deletion.
# ============================================================================


def _get_memory_service():
    """Return the live ``MemoryService`` singleton, or ``None``.

    The service is created by the application lifespan hook. The
    canonical accessor lives in ``omweb.memory.__init__`` (NOT in
    ``omweb.memory.manager.memory_service``, which only exposes the
    ``MemoryService`` class itself).

    Returning ``None`` is treated by callers as "memory is not
    wired in this deployment" -- they log and continue with the
    file deletion. Returning a live service lets them try the
    purge and observe its success / failure explicitly.
    """
    try:
        from omweb.memory import get_memory_service
        svc = get_memory_service()
        if svc is not None:
            return svc
    except (ImportError, RuntimeError, AttributeError):
        pass

    return None


async def _purge_project_memory(project_id: str) -> None:
    """Purge project-scoped memory before deleting the project files.

    Called from ``delete_project``. Mirrors ``_purge_chat_memory``'s
    fail-closed contract: when the provider is open but the purge
    raises, the project deletion is aborted so that no orphaned
    ``project:<id>`` memories survive.
    """
    from peldrun.memory.domain.enums import MemoryScope
    from peldrun.memory.domain.errors import MemoryUnavailableError

    mem_svc = _get_memory_service()
    if mem_svc is None:
        logger.debug(
            "Project delete: memory service not wired; skipping "
            "project-scoped memory purge for project %r.",
            project_id,
        )
        return

    try:
        provider_open = await mem_svc.provider.is_open()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Project delete: could not inspect provider state for "
            "project %r; skipping purge. Reason: %s",
            project_id, exc,
        )
        return

    if not provider_open:
        logger.debug(
            "Project delete: provider not open; skipping purge "
            "for project %r.",
            project_id,
        )
        return

    try:
        purged = await mem_svc.purge_scope(
            MemoryScope.PROJECT, project_id,
        )
        logger.info(
            "Project delete: purged %d memory ent(ies) for "
            "project %r.",
            purged, project_id,
        )
    except MemoryUnavailableError as exc:
        logger.error(
            "Project delete: memory purge failed for project "
            "%r; aborting project deletion. Cause: %s",
            project_id, exc, exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=(
                f"Failed to purge memory for project "
                f"'{project_id}'. The project was NOT deleted to "
                f"prevent orphaned memories. Please retry."
            ),
        ) from exc


async def _purge_chat_memory(chat_id: str) -> None:
    """Purge chat-scoped memory before deleting the chat files.

    Called from ``delete_single_chat`` BEFORE
    ``chat_storage_engine.deep_delete_chat``. See the module-level
    comment block above for the fail-closed rationale.

    Raises
    ------
    HTTPException
        ``500`` when the memory subsystem is ENABLED (provider is
        open) but the purge itself raises. This aborts the chat
        deletion so that the user can retry -- better than leaving
        orphaned memories behind.
    """
    # Local imports keep the module importable even when the
    # memory subsystem is not installed (test harnesses, headless
    # CLI tools).
    from peldrun.memory.domain.enums import MemoryScope
    from peldrun.memory.domain.errors import MemoryUnavailableError

    mem_svc = _get_memory_service()
    if mem_svc is None:
        logger.debug(
            "Chat delete: memory service is not wired in this "
            "deployment; skipping chat-scoped memory purge for "
            "chat %r.",
            chat_id,
        )
        return

    # ---- Check whether memory is actually enabled ----------------
    # A NullProvider's is_open() returns False, meaning no memory
    # exists to purge. Any exception during this check means the
    # provider state is unknown -- log and proceed with the
    # deletion (fail-open on check-only failure; the actual purge
    # still fails-closed below if enabled).
    try:
        provider_open = await mem_svc.provider.is_open()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Chat delete: could not inspect memory provider state "
            "for chat %r; skipping memory purge. Reason: %s",
            chat_id,
            exc,
        )
        return

    if not provider_open:
        logger.debug(
            "Chat delete: memory provider is not open; skipping "
            "purge for chat %r.",
            chat_id,
        )
        return

    # ---- Provider is enabled: purge and fail-closed on error -----
    try:
        purged = await mem_svc.purge_scope(MemoryScope.CHAT, chat_id)
        logger.info(
            "Chat delete: purged %d memory ent(ies) for chat %r.",
            purged,
            chat_id,
        )
    except MemoryUnavailableError as exc:
        # Provider was open but the purge failed at the backend
        # level (disk full, DB locked, etc). Abort the deletion
        # so that we do not orphan the memories.
        logger.error(
            "Chat delete: memory purge failed for chat %r; "
            "aborting chat deletion to keep state consistent. "
            "Cause: %s",
            chat_id,
            exc,
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=(
                f"Failed to purge memory for chat '{chat_id}'. "
                f"The chat was NOT deleted to prevent orphaned "
                f"memories. Please retry the deletion."
            ),
        ) from exc


class ChatCreateRequest(BaseModel):
    project_id: Optional[str] = "default_project"
    title: Optional[str] = "New Session"
    job_id: Optional[str] = ""
    prompt: Optional[str] = ""
    agent_id: Optional[str] = "peldrun"


class ChatRenameRequest(BaseModel):
    title: str = Field(..., min_length=1)


class ProjectCreateRequest(BaseModel):
    name: str = Field(..., min_length=1)
    description: Optional[str] = ""
    workspace_path: Optional[str] = ""
    workspace_type: Optional[str] = "internal"


class ProjectUpdateRequest(BaseModel):
    """Partial-update payload for PATCH /projects/{project_id}.

    All fields optional. Only fields present in the request body are
    applied; ``name`` still requires at least one character when provided.

    ``project_instructions`` and ``project_instructions_enabled``
    control the user-authored instruction block that gets appended to
    the system prompt. Empty string clears the text; ``False``
    disables injection without discarding the text. ``max_length``
    mirrors MAX_INSTRUCTIONS_CHARS from
    ``omweb.projects.project_prompting`` so oversized payloads are
    rejected with HTTP 422 at the API boundary.
    """
    name: Optional[str] = Field(default=None, min_length=1)
    description: Optional[str] = None
    workspace_path: Optional[str] = None
    workspace_type: Optional[str] = None
    project_instructions: Optional[str] = Field(
        default=None, max_length=MAX_INSTRUCTIONS_CHARS
    )
    project_instructions_enabled: Optional[bool] = None


# ============================================================================
# Active Run Guards
#
# Deletion endpoints must never remove a workspace while an agent is
# still writing to it. The checks below inspect the run registry that is
# populated by ``start_run.py`` when a job is scheduled and cleared by the
# ``done_callback`` when the task finishes.
#
# A run is considered "active" when:
#   * its job_id (or chat_id alias) is registered in ``ACTIVE_JOB_TASKS``, AND
#   * the corresponding task is not yet done.
#
# The second condition filters out the brief window between task
# completion and the done_callback cleanup, during which a stale entry
# may still be present in the registry.
#
# See ``docs/state-contracts.md`` §7 for the full deletion policy.
# ============================================================================

def _is_task_alive(task: Any) -> bool:
    """
    Return True when a registry entry represents a live task.

    ``None`` entries are never alive. Completed tasks are never alive.
    The registry is populated with ``asyncio.Task`` instances by
    ``start_run.py``; this helper avoids assuming the concrete type so
    test doubles also work, and treats an unexpected ``done()`` failure
    as "alive" so the caller fails safe (blocks the deletion).
    """
    if task is None:
        return False
    is_done = getattr(task, "done", None)
    if callable(is_done):
        try:
            return not is_done()
        except Exception:
            return True
    return True


def _find_active_run_for_chat(
    chat: Optional[Dict[str, Any]],
    chat_id: str,
    active_jobs: Dict[str, Any],
) -> Optional[str]:
    """
    Return the identifier of an active run for ``chat``, or None.

    Both the canonical ``chat_id`` and the chat's current ``job_id`` are
    checked, because the run registry mirrors entries under both keys
    (see ``start_run.py`` ``ACTIVE_JOB_TASKS[actual_job_id] = exec_task``
    and ``ACTIVE_JOB_TASKS[chat_id] = exec_task``).
    """
    if not chat:
        return None
    candidates: set[str] = set()
    if chat_id:
        candidates.add(chat_id)
    job_id = chat.get("job_id")
    if isinstance(job_id, str) and job_id:
        candidates.add(job_id)
    for key in candidates:
        if key and _is_task_alive(active_jobs.get(key)):
            return key
    return None


def _find_active_run_for_project(
    project_id: str,
    active_jobs: Dict[str, Any],
) -> Optional[str]:
    """
    Return the identifier of the first active run in ``project_id``,
    or None when no chat under that project has a live run.
    """
    for c in project_manager.list_chats(project_id=project_id):
        if not isinstance(c, dict):
            continue
        cid = c.get("id") or ""
        job_id = c.get("job_id") or ""
        for key in (cid, job_id):
            if key and _is_task_alive(active_jobs.get(key)):
                return key
    return None


# ============================================================================
# 1. STATIC ROUTES (MUST BE DECLARED BEFORE ANY /{chat_id} PARAMETER ROUTE)
# ============================================================================

# Projects Endpoints
@router.get("/projects")
async def list_projects():
    """List all projects from storage index."""
    return {"projects": project_manager.list_projects()}


@router.post("/projects")
async def create_project(req: ProjectCreateRequest):
    """Create a new project with an explicit workspace configuration.

    Returns ``{status, project}``. A validation error from the manager
    (invalid workspace type, un-creatable external path) is surfaced as
    HTTP 400 with a readable detail so the frontend can display it in a
    toast without needing to inspect the raw exception.
    """
    try:
        proj = project_manager.create_project(
            name=req.name,
            description=req.description or "",
            workspace_path=req.workspace_path or "",
            workspace_type=req.workspace_type or "internal",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok", "project": proj}


@router.get("/projects/{project_id}")
async def get_project_detail(project_id: str):
    proj = project_manager.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    chats = project_manager.list_chats(project_id=project_id)
    return {"status": "ok", "project": proj, "chats": chats}


@router.patch("/projects/{project_id}")
async def update_project(project_id: str, req: ProjectUpdateRequest):
    """Apply a partial update to a project's metadata.

    Returns ``{status, project}`` so callers can merge the authoritative
    record into their local store in one step.
    """
    if not project_manager.get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found")

    updates = {
        k: v for k, v in req.model_dump().items() if v is not None
    }
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    updated = project_manager.update_project(project_id, **updates)
    if updated is None:
        raise HTTPException(
            status_code=500, detail="Failed to persist project update"
        )
    return {"status": "ok", "project": updated}


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str):
    """
    Delete a project workspace.

    Rejects with HTTP 409 when any chat under this project has an active
    run — the deletion would remove a workspace that the agent is still
    writing into, producing corrupt or lost deliverables. The operator
    must stop the run (or wait for it to finish) before retrying.

    Lazy import of ``ACTIVE_JOB_TASKS`` avoids a module-load cycle
    between ``omweb.routers.chats`` and ``omweb.routers.run_routes``.
    """
    from omweb.routers.run_routes.state import ACTIVE_JOB_TASKS

    active_run_id = _find_active_run_for_project(project_id, ACTIVE_JOB_TASKS)
    if active_run_id:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot delete project '{project_id}': "
                f"run '{active_run_id}' is still active. "
                f"Stop the run or wait for it to complete before deleting."
            ),
        )

    # Purge project-scoped memory BEFORE removing the project
    # files. Fail-closed: if the purge fails while memory is
    # enabled, the deletion is aborted so no orphaned
    # ``project:<id>`` memories survive.
    await _purge_project_memory(project_id)

    project_manager.delete_project(project_id)
    return {"status": "ok", "message": f"Project {project_id} deleted"}


# Storage Metrics & Orphan Sweep Endpoints
@router.get("/storage/stats")
async def get_storage_stats():
    return {"status": "ok", "stats": chat_storage_engine.get_storage_metrics()}


@router.post("/storage/sweep")
async def sweep_orphans():
    report = chat_storage_engine.sweep_orphaned_storage()
    return {"status": "ok", "report": report}


# Bulk Delete & Purge All Endpoint
#
# WARNING — SCOPE NOTE (deferred):
# ---------------------------------
# This endpoint deletes EVERY chat and project workspace. It currently
# does NOT check ``ACTIVE_JOB_TASKS``, so a bulk delete triggered while
# any run is active will corrupt that run's workspace (identical risk
# to the single-chat and project cases fixed above).
#
# The current version leaves this gap intentionally to preserve the
# existing emergency-cleanup workflow used during local development and
# test teardown. Any user-facing UI path that calls this endpoint MUST
# present a confirmation that explicitly warns about the active-run risk.
#
# If the safety gap needs to be closed in a future revision, add the
# same guard used in ``delete_project`` / ``delete_single_chat``: iterate
# every entry in ``ACTIVE_JOB_TASKS`` and return 409 when any task is
# still alive.
@router.delete("/all")
async def delete_all_chats():
    report = chat_storage_engine.delete_all_chats()
    return {"status": "ok", "report": report}


# ============================================================================
# 2. ROOT CHAT LIST & CREATION ENDPOINTS
# ============================================================================

@router.get("")
@router.get("/")
async def list_chats(
    project_id: Optional[str] = None,
    include_archived: bool = Query(False),
    pinned_only: bool = Query(False),
    archived_only: bool = Query(False),
    search: Optional[str] = Query(None),
    time_range: Optional[str] = Query(
        None,
        description=(
            "Time bucket filter. One of: today, yesterday, "
            "last_7_days, last_30_days, older. Omit for all time."
        ),
    ),
    limit: Optional[int] = Query(
        None,
        ge=1,
        le=200,
        description=(
            "Maximum number of chats to return. Omit to fetch every "
            "matching chat (backward-compatible behavior)."
        ),
    ),
    cursor: Optional[str] = Query(
        None,
        description=(
            "Opaque cursor returned as `next_cursor` by a previous call. "
            "Takes precedence over `offset`."
        ),
    ),
    offset: Optional[int] = Query(
        None,
        ge=0,
        description=(
            "Zero-based offset. Ignored when `cursor` is provided. "
            "Provided for callers that cannot persist a cursor."
        ),
    ),
):
    """List chats with optional cursor-based pagination.

    Response shape is strictly additive relative to the legacy version:

        {
            "chats":       [...],   # same as before
            "total":       int,     # new: total matching items
            "next_cursor": str|None,# new: opaque cursor for next page
            "has_more":    bool,    # new: whether more pages exist
        }

    Existing clients that only read `data.chats` are unaffected.
    """
    result = chat_storage_engine.list_chats_paginated(
        project_id=project_id,
        include_archived=include_archived,
        pinned_only=pinned_only,
        archived_only=archived_only,
        search=search,
        time_range=time_range,
        limit=limit,
        cursor=cursor,
        offset=offset,
    )
    return {
        "chats": result["items"],
        "total": result["total"],
        "next_cursor": result["next_cursor"],
        "has_more": result["has_more"],
    }


@router.post("")
@router.post("/")
async def create_chat(req: ChatCreateRequest):
    import uuid
    chat_id = f"chat_{uuid.uuid4().hex[:10]}"
    chat = project_manager.save_chat_session(
        chat_id=chat_id,
        project_id=req.project_id or "default_project",
        title=req.title,
        job_id=req.job_id or "",
        prompt=req.prompt or "",
        events=[],
        result="",
        status="active",
        agent_id=req.agent_id or "peldrun"
    )
    return {"status": "ok", "chat": chat}


# ============================================================================
# 3. CHAT ACTIONS & SUB-RESOURCE ENDPOINTS
# ============================================================================

@router.patch("/{chat_id}/rename")
@router.put("/{chat_id}/title")
async def rename_chat(chat_id: str, req: ChatRenameRequest):
    updated = chat_storage_engine.rename_chat(chat_id, req.title)
    if not updated:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"status": "ok", "chat": updated}


@router.post("/{chat_id}/pin")
async def toggle_pin_chat(chat_id: str):
    updated = chat_storage_engine.toggle_pin(chat_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"status": "ok", "chat": updated}


@router.post("/{chat_id}/archive")
async def toggle_archive_chat(chat_id: str):
    updated = chat_storage_engine.toggle_archive(chat_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"status": "ok", "chat": updated}


@router.get("/{chat_id}/files")
async def get_chat_files(chat_id: str):
    chat = project_manager.get_chat(chat_id)
    project_id = chat.get("project_id", "default_project") if chat else "default_project"
    files_dir = project_manager.get_chat_files_dir(chat_id, project_id)

    if not files_dir.exists():
        return {"chat_id": chat_id, "files": []}

    chat_files = []
    for root, dirs, files in os.walk(files_dir):
        for f in files:
            p = Path(root) / f
            rel = p.relative_to(files_dir)
            rel_str = str(rel).replace("\\", "/")
            stat = p.stat()
            chat_files.append({
                "name": f,
                "path": rel_str,
                "size": stat.st_size,
                "modified": int(stat.st_mtime)
            })
    return {"chat_id": chat_id, "files": chat_files}


@router.get("/{chat_id}/raw/{filepath:path}")
async def get_chat_raw_file(chat_id: str, filepath: str):
    chat = project_manager.get_chat(chat_id)
    project_id = chat.get("project_id", "default_project") if chat else "default_project"
    files_dir = project_manager.get_chat_files_dir(chat_id, project_id)

    clean_rel = filepath.lstrip("/\\")
    target = (files_dir / clean_rel).resolve()
    if not target.is_relative_to(files_dir) or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found in chat deliverables")

    content_type, _ = mimetypes.guess_type(str(target))
    return FileResponse(target, media_type=content_type or "application/octet-stream")


@router.get("/{chat_id}/log")
async def get_chat_log(chat_id: str):
    """Retrieve execution log file or synthesize from session records."""
    try:
        chat = project_manager.get_chat(chat_id)
        project_id = chat.get("project_id", "default_project") if chat else "default_project"
        chat_dir = project_manager.get_chat_dir(chat_id, project_id)

        candidate_paths = [
            chat_dir / "chat.log",
            chat_storage_engine.chats_dir / chat_id / "chat.log",
        ]
        if chat and chat.get("id"):
            candidate_paths.append(chat_storage_engine.chats_dir / str(chat["id"]) / "chat.log")
            candidate_paths.append(project_manager.get_chat_dir(str(chat["id"]), project_id) / "chat.log")
        if chat and chat.get("job_id"):
            candidate_paths.append(chat_storage_engine.chats_dir / str(chat["job_id"]) / "chat.log")

        for p in candidate_paths:
            if p.exists() and p.is_file():
                return {"chat_id": chat_id, "log": p.read_text(encoding="utf-8", errors="replace")}

        # Fallback: Synthesize log lines from session records if log file not yet flushed
        if chat:
            synthesized_lines: List[str] = []
            turns = chat.get("turns", [])
            for t in turns:
                t_ts = t.get("timestamp") or ""
                p_text = t.get("prompt") or t.get("user") or ""
                if p_text:
                    synthesized_lines.append(f"[{t_ts}] [SYSTEM] User Prompt: {p_text}")
                for ev in (t.get("steps") or t.get("events") or []):
                    ev_type = str(ev.get("type", "step")).upper()
                    ev_content = ev.get("content") or ev.get("thought") or ev.get("output") or ev.get("data") or ""
                    if ev_content:
                        synthesized_lines.append(f"[{ev.get('timestamp') or t_ts}] [{ev_type}] {ev_content}")
                res = t.get("result") or t.get("assistant") or ""
                if res:
                    synthesized_lines.append(f"[{t_ts}] [FINAL] {res}")

            if synthesized_lines:
                return {"chat_id": chat_id, "log": "\n".join(synthesized_lines)}

        return {"chat_id": chat_id, "log": ""}
    except Exception as e:
        return {"chat_id": chat_id, "log": f"[Error reading session log: {str(e)}]"}


@router.get("/{chat_id}/log/download")
async def download_chat_log(chat_id: str):
    """Download session log file directly as plain text."""
    chat = project_manager.get_chat(chat_id)
    project_id = chat.get("project_id", "default_project") if chat else "default_project"
    chat_dir = project_manager.get_chat_dir(chat_id, project_id)

    candidate_paths = [
        chat_dir / "chat.log",
        chat_storage_engine.chats_dir / chat_id / "chat.log",
    ]
    if chat and chat.get("id"):
        candidate_paths.append(chat_storage_engine.chats_dir / str(chat["id"]) / "chat.log")
        candidate_paths.append(project_manager.get_chat_dir(str(chat["id"]), project_id) / "chat.log")

    for log_file in candidate_paths:
        if log_file.exists() and log_file.is_file():
            return FileResponse(
                path=log_file,
                filename=f"chat_{chat_id}.log",
                media_type="text/plain; charset=utf-8"
            )

    # Fallback to synthesized log download
    log_detail = await get_chat_log(chat_id)
    log_text = log_detail.get("log", "")
    if log_text:
        return Response(
            content=log_text,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename=chat_{chat_id}.log"}
        )

    return PlainTextResponse(f"No log file found for chat {chat_id}", status_code=404)


# ============================================================================
# 4. SINGLE CHAT PARAMETERIZED ENDPOINTS (DECLARED LAST)
# ============================================================================

@router.get("/{chat_id}")
async def get_chat_detail(chat_id: str):
    chat = project_manager.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"status": "ok", "chat": chat}


@router.delete("/{chat_id}")
async def delete_single_chat(
    chat_id: str,
    facade: SourceControlFacade = Depends(get_source_control_facade),
):
    """
    Delete a chat session and its on-disk artifacts.

    After the physical chat directory is removed, this endpoint
    automatically prunes any source-control state that referred to
    the deleted workspace:

        1. `cleanup_workspaces()` removes the orphaned entry from
           the persistent workspace registry.
        2. `cleanup_orphaned_operations()` removes any operation
           from the journal whose workspace no longer exists.

    This prevents "ghost" review cards from lingering in the UI
    after the user deletes the chat that produced them. Both
    cleanup calls are best-effort: a failure is logged and ignored
    so that the primary deletion still reports success.
    """
    # Reject the deletion when a run for this chat is still active.
    # The check is authoritative: ``deep_delete_chat`` removes the
    # physical workspace directory, which would corrupt any in-flight
    # agent that is still writing files there.
    #
    # Lazy import of ``ACTIVE_JOB_TASKS`` avoids a module-load cycle
    # between ``omweb.routers.chats`` and ``omweb.routers.run_routes``.
    from omweb.routers.run_routes.state import ACTIVE_JOB_TASKS

    chat = project_manager.get_chat(chat_id)
    active_run_id = _find_active_run_for_chat(chat, chat_id, ACTIVE_JOB_TASKS)
    if active_run_id:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot delete chat '{chat_id}': "
                f"run '{active_run_id}' is still active. "
                f"Stop the run or wait for it to complete before deleting."
            ),
        )

    # ---- Purge chat-scoped memory BEFORE deleting the files ----
    # Fail-closed: if the memory subsystem is enabled but the
    # purge fails, we must NOT delete the chat files -- otherwise
    # the memories become orphans under ``chat:<id>`` scope and
    # survive the deletion. See ``_purge_chat_memory`` for the
    # full rationale.
    await _purge_chat_memory(chat_id)

    res = chat_storage_engine.deep_delete_chat(chat_id)

    # Auto-cleanup source-control state. Both calls are
    # best-effort; a failure here must not prevent the user from
    # seeing the "chat deleted" confirmation.
    try:
        workspace_report = await facade.cleanup_workspaces()
        logger.info(
            "Auto-cleanup after chat delete '%s': workspaces "
            "removed=%s, remaining=%s",
            chat_id,
            workspace_report.get("removed_count"),
            workspace_report.get("remaining_count"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Auto-cleanup of workspaces failed after chat delete "
            "'%s': %s",
            chat_id,
            type(exc).__name__,
        )

    try:
        operation_report = await facade.cleanup_orphaned_operations()
        logger.info(
            "Auto-cleanup after chat delete '%s': operations "
            "removed=%s",
            chat_id,
            operation_report.get("removed_count"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Auto-cleanup of operations failed after chat delete "
            "'%s': %s",
            chat_id,
            type(exc).__name__,
        )

    return {"status": "ok", "report": res}
