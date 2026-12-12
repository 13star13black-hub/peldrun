# backend/omweb/services/source_control_facade/mixins/workspace_discovery_base_mixin.py
"""
Workspace discovery — base path and base-SHA resolution helpers.

Covers the following methods from the pre-split
``source_control_facade.py``:

    - _resolve_workspace_base_sha
    - _resolve_workspace_base_dir
    - _workspace_dir_from_project

These methods decide WHICH directory hosts a chat's or a project's
repository, and WHICH commit the next diff is compared against.
They are consumed by nearly every other workspace operation
(``create_workspace``, ``get_workspace_by_chat``,
``list_workspaces_by_chat``, ``delete_workspace``,
``inspect_workspace_diff``, and the approval flow).

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file. The class wrapper is the only
transformation.

Attributes consumed from the concrete facade's ``__init__``:

    - self._workspace_root
    - self._path_policy
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403


class WorkspaceDiscoveryBaseMixin:
    """Workspace base-path and base-SHA resolution helpers."""

    async def _resolve_workspace_base_sha(
        self, ws_ref: Any
    ) -> Optional[str]:
        """
        Resolve a valid base SHA for a workspace.

        The base SHA is the commit against which a workspace's
        changes are compared. It MUST be a real 40- or 64-character
        commit SHA, never a symbolic reference such as "HEAD".
        Using a symbolic reference silently produces an empty diff
        once the agent has committed its work, which surfaces to the
        user as a misleading "No changes detected" error during
        approval.

        Bug 8 (base_sha unification):
            Previously, `inspect_workspace_diff` used
            `ws_ref.base_sha or None` while `create_operation`
            fell back to `ws_ref.head_sha` when `base_sha` was
            empty. The two values diverged for any workspace whose
            `base_sha` was missing (for example, a workspace
            recovered from disk after a process restart),
            producing a review diff that did NOT match the diff
            hashed into the approval ticket. This helper is now
            the single source of truth for both call sites.

        Resolution order:

            1. The workspace's recorded `base_sha`, when it is a
               valid 40- or 64-character hex SHA.
            2. The `.peldrun/workspace.json` marker on disk
               (survives process restarts).
            3. The current HEAD commit SHA read from Git directly.
            4. `None` when the repository has no commits yet.

        Returns:
            A lowercase 40- or 64-character commit SHA, or `None`
            when no commit exists yet.
        """
        import asyncio as _asyncio
        import subprocess as _subprocess
        import json as _json
        from pathlib import Path as _Path

        def _is_valid_sha(value: Any) -> bool:
            if not value or not isinstance(value, str):
                return False
            normalized = value.strip().lower()
            if len(normalized) not in (40, 64):
                return False
            return all(c in "0123456789abcdef" for c in normalized)

        # 1. Recorded base_sha, when it is a real SHA.
        if _is_valid_sha(getattr(ws_ref, "base_sha", None)):
            return str(ws_ref.base_sha).strip()

        # 2. Marker file on disk.
        try:
            workspace_path = getattr(ws_ref, "workspace_path", None)
            if workspace_path:
                marker = (
                    _Path(workspace_path)
                    / ".peldrun"
                    / "workspace.json"
                )
                if marker.exists():
                    data = _json.loads(
                        marker.read_text(encoding="utf-8")
                    )
                    candidate = data.get("base_sha")
                    if _is_valid_sha(candidate):
                        return str(candidate).strip()
        except Exception:  # noqa: BLE001
            pass

        # 3. Real HEAD SHA read from Git, off the event loop.
        try:
            workspace_path = getattr(ws_ref, "workspace_path", None)
            if workspace_path:
                result = await _asyncio.to_thread(
                    _subprocess.run,
                    ["git", "rev-parse", "HEAD"],
                    cwd=str(workspace_path),
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if result.returncode == 0:
                    sha = result.stdout.strip()
                    if _is_valid_sha(sha):
                        return sha
        except Exception:  # noqa: BLE001
            pass

        return None

    async def _resolve_workspace_base_dir(
        self,
        chat_id: Optional[str],
        explicit_project_id: Optional[str] = None,
    ) -> Path:
        """
        Resolve the base directory inside which a repository subfolder
        will be created.

        The workspace layout follows the entity that OWNS the chat:

            1. Chat inside a project (internal) -> the project's
               workspace directory, i.e.
               ``storage/projects/<project_id>/workspace/``. This is
               the same directory the Agent writes to and the same
               directory the workspace file browser lists. Keeping
               the Git repository here means the Agent edits the
               files Git tracks without any filesystem indirection.

            2. Chat inside a project (external) -> the project's
               configured absolute ``workspace_path``. The user chose
               that directory specifically so their existing files
               (and any repository they already have there) would be
               the working set; placing the Git subfolder elsewhere
               would silently split the working set in two.

            3. Chat NOT bound to a project -> the chat's own
               ``files/`` directory. Standalone chats have no shared
               workspace, so the repository must be scoped to the
               chat itself.

            4. No chat_id -> the facade's generic workspace root.
               This path is only hit by callers that do not have a
               chat context (agent tools in tests, migration
               scripts). It preserves the historical behaviour.

        In every case the returned directory is a CONTAINER: the
        actual repository will be created as a subfolder inside it
        (``<base>/<repository_name>/``). Existing repositories under
        the container are untouched, so a project can host multiple
        repositories side by side.

        This method is the single source of truth for the base
        directory. ``create_workspace``, ``get_workspace_by_chat``,
        and ``delete_workspace`` all route through it, which is the
        only way to guarantee they agree on where a chat's
        workspace lives.
        """
        # Importing here rather than at module scope avoids a
        # circular import: `omweb.project_manager` imports the
        # config layer, which imports nothing from this module, so
        # the import would actually be safe at module scope -- but
        # keeping it local also makes it obvious to any reader
        # that the project manager is a runtime dependency of the
        # path resolution, not a design-time one.
        try:
            from omweb.project_manager import project_manager
        except ImportError:
            # Deployments that package the facade outside the
            # `omweb` namespace (test harnesses, embedded
            # applications) may not have `omweb` on the path. Fall
            # back to the generic workspace root rather than fail
            # outright: callers still get a usable workspace, just
            # not a project-aware one.
            logger.warning(
                "_resolve_workspace_base_dir: omweb.project_manager "
                "is unavailable; falling back to the generic "
                "workspace root."
            )
            return self._workspace_root

        # ---- 1. Explicit project_id wins when provided ----
        #
        # This path is used by callers that already know which
        # project the workspace belongs to (e.g. a future API that
        # creates a workspace outside of a chat context). It also
        # gives tests a deterministic hook that does not require a
        # chat session to exist.
        if explicit_project_id:
            project = project_manager.get_project(explicit_project_id)
            if isinstance(project, dict):
                resolved = self._workspace_dir_from_project(project)
                if resolved is not None:
                    return resolved

        # ---- 2. Chat-bound project (or standalone chat) ----
        if chat_id:
            try:
                chat_meta = project_manager.get_chat(chat_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "_resolve_workspace_base_dir: get_chat(%r) "
                    "failed: %s",
                    chat_id,
                    type(exc).__name__,
                )
                chat_meta = None

            # 2a. Resolve the chat's project_id.
            #
            # `get_chat` reads `session.json`, which is the
            # authoritative source — but it can be missing or
            # incomplete in several legitimate situations:
            #
            #   - The chat was created by a path that did not
            #     persist `project_id` in `session.json`
            #     (older versions of `save_chat_session`).
            #   - The user opened the chat through a route that
            #     provided a `job_id` while the index stores the
            #     canonical `id` (the two are looked up in both
            #     directions by `get_chat`, but a partial index
            #     can still miss the link).
            #   - A previous process crashed between the atomic
            #     write of `session.json` and the update of
            #     `index.json`.
            #
            # A silent fallback to the standalone-chat path in
            # those cases is the wrong behaviour: the user is
            # working inside a project, but the workspace is
            # created/looked up in `chats/<cid>/files/` — which is
            # empty. The fallback below scans the project index
            # directly so that a chat whose `session.json` is
            # missing its `project_id` is still correctly routed
            # to its project's workspace.
            resolved_project_id: Optional[str] = None
            if isinstance(chat_meta, dict):
                candidate = chat_meta.get("project_id")
                if (
                    isinstance(candidate, str)
                    and candidate
                    and candidate != "default_project"
                ):
                    resolved_project_id = candidate

            if resolved_project_id is None:
                # Fallback: scan the index for a chat whose `id`
                # OR `job_id` matches `chat_id`. This is a linear
                # scan over the index, which is small (hundreds
                # of entries at most) and cached by
                # `project_manager._read_index`; the cost is
                # negligible compared to the disk I/O the rest of
                # the call performs.
                try:
                    index = project_manager._read_index()
                    for _entry in index.get("chats", []):
                        if not isinstance(_entry, dict):
                            continue
                        if (
                            str(_entry.get("id", "")) == chat_id
                            or str(_entry.get("job_id", "")) == chat_id
                        ):
                            _candidate = _entry.get("project_id")
                            if (
                                isinstance(_candidate, str)
                                and _candidate
                                and _candidate != "default_project"
                            ):
                                resolved_project_id = _candidate
                            break
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "_resolve_workspace_base_dir: index scan "
                        "for chat %r failed: %s",
                        chat_id,
                        type(exc).__name__,
                    )

            # 2b. If a project_id was resolved, use the project's
            # workspace directory.
            if resolved_project_id is not None:
                project = project_manager.get_project(
                    resolved_project_id
                )
                if isinstance(project, dict):
                    resolved = self._workspace_dir_from_project(
                        project
                    )
                    if resolved is not None:
                        return resolved

            # 2c. Standalone chat (or a project lookup that failed
            # for an unexpected reason): use the chat's own files
            # directory. Passing the resolved_project_id (if any)
            # lets `get_chat_files_dir` build the canonical path
            # even when `session.json` is incomplete.
            try:
                return project_manager.get_chat_files_dir(
                    chat_id,
                    resolved_project_id or "default_project",
                ).resolve()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "_resolve_workspace_base_dir: could not "
                    "resolve chat files dir for %r: %s",
                    chat_id,
                    type(exc).__name__,
                )

        # ---- 3. No usable context: generic workspace root ----
        return self._workspace_root

    def _workspace_dir_from_project(
        self, project: Mapping[str, Any]
    ) -> Optional[Path]:
        """
        Return the base directory for a project's workspace.

        * Internal projects use the canonical
          ``storage/projects/<project_id>/workspace/`` path.
          The path is derived from the project ID rather than the
          project's ``workspace_path`` field because that field is
          intentionally empty for internal projects: treating an
          empty string as a path would produce
          ``storage/projects/<pid>/workspace/""/`` and silently
          point at the wrong directory.
        * External projects use the configured absolute
          ``workspace_path``. An external project without a valid
          path is a misconfiguration, so the method returns None
          and the caller falls back to the chat's own directory
          rather than writing to an arbitrary location.

        Returns None on any resolution failure; the caller treats
        None as "no project-level workspace available" and picks a
        safer fallback.
        """
        project_id = project.get("id")
        if not isinstance(project_id, str) or not project_id:
            return None

        workspace_type = str(
            project.get("workspace_type") or "internal"
        ).strip().lower()

        if workspace_type == "external":
            raw_path = project.get("workspace_path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                logger.warning(
                    "_workspace_dir_from_project: project %r is "
                    "external but has no workspace_path; falling "
                    "back to the chat's own directory.",
                    project_id,
                )
                return None
            try:
                resolved = Path(raw_path).expanduser().resolve()
            except (OSError, RuntimeError) as exc:
                logger.warning(
                    "_workspace_dir_from_project: could not resolve "
                    "external workspace_path %r for project %r: %s",
                    raw_path,
                    project_id,
                    type(exc).__name__,
                )
                return None
            # Verify the directory exists; do not create it here,
            # because creating an external path requires explicit
            # user consent (the project creation flow handles that
            # and returns a clear error if it cannot).
            if not resolved.is_dir():
                logger.warning(
                    "_workspace_dir_from_project: external "
                    "workspace_path %r for project %r does not "
                    "exist or is not a directory; falling back to "
                    "the chat's own directory.",
                    str(resolved),
                    project_id,
                )
                return None
            return resolved

        # Internal (or unknown) -> canonical storage path.
        try:
            from omweb.project_manager import project_manager
            return (
                project_manager.storage_dir
                / "projects"
                / project_id
                / "workspace"
            ).resolve()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "_workspace_dir_from_project: could not resolve "
                "internal workspace for project %r: %s",
                project_id,
                type(exc).__name__,
            )
            return None
