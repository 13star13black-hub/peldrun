# backend/omweb/services/source_control_facade/mixins/workspace_maintenance_mixin.py
"""
Workspace maintenance — deletion, branch redirection, and cleanup.

Covers the following methods from the pre-split
``source_control_facade.py``:

    - delete_workspace
    - ensure_editable_branch
    - cleanup_workspaces
    - cleanup_orphaned_operations

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.workspace_manager
    - self.operation_service
    - self.branch_manager
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403


class WorkspaceMaintenanceMixin:
    """Workspace deletion, branch redirection, and cleanup."""

    async def delete_workspace(
        self, workspace_id: str, *, force_delete_files: bool = False
    ) -> ActionSuccessResponse:
        """
        Delete a workspace from the registry and, when requested,
        remove its files from disk.

        Deletion is ordered so that a filesystem failure leaves the
        workspace intact and recoverable:

            1. Locate the workspace path. If the workspace is not in
               the registry (e.g. after a process restart) the path
               is recovered by scanning `storage/chats/*/files/` for
               a `.peldrun/workspace.json` marker that names this
               workspace_id.

            2. Delete the files (only when ``force_delete_files``).
               On Windows, `.git` internals are frequently marked
               read-only and `shutil.rmtree` fails with a
               `PermissionError`. A retry handler that clears the
               read-only bit is installed before giving up.

            3. Only when the files are gone (or deletion was not
               requested) is the workspace removed from the
               registry. This ordering is essential: if we removed
               the registry entry first and file deletion then
               failed, the chat folder would be left with a `.git`
               directory that `create_workspace` refuses to
               overwrite — and the registry would no longer know
               about it, so the user would be stuck.

        Raises ``ValidationError`` when ``force_delete_files`` was
        requested but the files could not be removed. In that case
        the registry is NOT modified.
        """
        import inspect as _inspect
        import shutil
        import os
        import stat
        import sys
        from pathlib import Path as _Path

        ws_ref = self.workspace_manager.get_workspace(workspace_id)

        # ---- 1. Locate the workspace path ----
        workspace_path: Optional[str] = None
        if ws_ref is not None:
            workspace_path = getattr(ws_ref, "workspace_path", None)

        # Fallback: scan chat folders for a matching marker. This is
        # what allows delete to work after a process restart even
        # when the in-memory registry was lost.
        if not workspace_path:
            # Fallback scan used when the workspace manager's own
            # registry lookup failed. This happens after a process
            # restart (in-memory registry cleared, on-disk marker
            # cache lost) or in a multi-worker deployment where
            # the workspace was created by another worker.
            #
            # All three concrete storage layouts the application
            # can produce are scanned, in this order:
            #
            #   1. Standalone chat:        storage/chats/<cid>/files/
            #   2. Project (internal):     storage/projects/<pid>/workspace/
            #   3. Project (external):     <project.workspace_path>/
            #
            # Within each container, both physical marker layouts
            # are tried: `<container>/.peldrun/workspace.json`
            # (legacy one-workspace-per-chat) and
            # `<container>/<repo>/.peldrun/workspace.json` (modern
            # per-repository subfolder). The manager's own helper
            # is intentionally NOT used here because it needs a
            # live registry, which is exactly what is missing at
            # this point.
            import json as _json

            scan_containers: list[_Path] = []

            # Container set #1: standalone chat directories.
            try:
                from omweb.project_manager import project_manager
                chats_dir = project_manager.chats_dir
                if chats_dir.exists():
                    for chat_dir in chats_dir.iterdir():
                        if chat_dir.is_dir():
                            scan_containers.append(chat_dir / "files")
            except Exception:  # noqa: BLE001
                pass

            # Container set #2: project workspaces (internal AND
            # external). Internal projects use the canonical
            # `storage/projects/<pid>/workspace/` path; external
            # projects use their configured absolute
            # `workspace_path`. Both are enumerated from the
            # project index so a project whose workspace lives
            # outside `storage/` is still discovered.
            try:
                from omweb.project_manager import project_manager
                for _project in project_manager.list_projects():
                    if not isinstance(_project, dict):
                        continue
                    _ws_type = str(
                        _project.get("workspace_type") or "internal"
                    ).strip().lower()
                    if _ws_type == "external":
                        _raw = _project.get("workspace_path")
                        if isinstance(_raw, str) and _raw.strip():
                            try:
                                scan_containers.append(
                                    _Path(_raw).expanduser().resolve()
                                )
                            except (OSError, RuntimeError):
                                continue
                    else:
                        _pid = _project.get("id")
                        if isinstance(_pid, str) and _pid:
                            scan_containers.append(
                                project_manager.storage_dir
                                / "projects"
                                / _pid
                                / "workspace"
                            )
            except Exception:  # noqa: BLE001
                pass

            # Container set #3: legacy backend-relative layout
            # (deployments that predate the project_manager
            # rewrite).
            backend_root = _Path(
                __file__
            ).resolve().parent.parent.parent
            project_root = backend_root.parent
            for _legacy_base in (
                project_root / "storage" / "chats",
                backend_root / "storage" / "chats",
            ):
                if _legacy_base.exists():
                    for chat_dir in _legacy_base.iterdir():
                        if chat_dir.is_dir():
                            scan_containers.append(chat_dir / "files")

            # Deduplicate containers to avoid rescanning the same
            # directory when a deployment mixes storage layouts.
            seen_containers: set[str] = set()
            unique_containers: list[_Path] = []
            for _c in scan_containers:
                try:
                    _key = str(_c.resolve())
                except (OSError, ValueError):
                    _key = str(_c)
                if _key in seen_containers:
                    continue
                seen_containers.add(_key)
                unique_containers.append(_c)

            # For each container, test the legacy marker and every
            # immediate subfolder marker. Both are bounded reads;
            # a workspace is only accepted when its `workspace_id`
            # matches the one being deleted, so unrelated markers
            # (other chats, other repositories) are ignored.
            for container in unique_containers:
                if not container.exists():
                    continue

                candidate_dirs: list[_Path] = [container]
                try:
                    for child in container.iterdir():
                        if (
                            child.is_dir()
                            and not child.name.startswith(".")
                        ):
                            candidate_dirs.append(child)
                except OSError:
                    continue

                for candidate in candidate_dirs:
                    marker = (
                        candidate / ".peldrun" / "workspace.json"
                    )
                    if not marker.exists():
                        continue
                    try:
                        data = _json.loads(
                            marker.read_text(encoding="utf-8")
                        )
                    except (OSError, _json.JSONDecodeError):
                        continue
                    if (
                        isinstance(data, dict)
                        and data.get("workspace_id") == workspace_id
                    ):
                        workspace_path = str(candidate)
                        break

                if workspace_path:
                    break

        if ws_ref is None and not workspace_path:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        # ---- 2. Delete files first (if requested) ----
        deleted_files = False
        if force_delete_files and workspace_path:
            p = _Path(workspace_path)
            if p.exists():
                # Offload `shutil.rmtree` to a worker thread.
                # Removing a large workspace tree (node_modules,
                # .git objects, build artifacts) can take several
                # seconds; running it directly on the event loop
                # froze every other concurrent request for the
                # entire duration of the deletion.
                import asyncio as _asyncio

                def _do_rmtree() -> bool:
                    try:
                        shutil.rmtree(p)
                        return True
                    except (OSError, PermissionError) as exc:
                        # Windows retry: clear read-only bits
                        # and retry.
                        if os.name == "nt":
                            def _retry(func, path, _exc_info):
                                try:
                                    os.chmod(path, stat.S_IWRITE)
                                    func(path)
                                except Exception:
                                    pass
                            try:
                                if sys.version_info >= (3, 12):
                                    shutil.rmtree(p, onexc=_retry)
                                else:
                                    shutil.rmtree(p, onerror=_retry)
                                return True
                            except Exception:
                                pass
                        logger.error(
                            "delete_workspace: could not remove "
                            "files at '%s': %s",
                            workspace_path,
                            type(exc).__name__,
                        )
                        raise ValidationError(
                            f"Could not delete workspace files at "
                            f"'{workspace_path}'. The workspace "
                            f"registry entry was NOT removed, so "
                            f"you can retry. Underlying error: "
                            f"{type(exc).__name__}: {exc}"
                        )

                deleted_files = await _asyncio.to_thread(
                    _do_rmtree
                )

        # ---- 3. Only now remove from the registry ----
        manager_delete = getattr(
            self.workspace_manager, "delete_workspace", None
        )
        if manager_delete is not None:
            try:
                # We pass force_delete_files=False because we already
                # deleted the files above (or the caller did not ask
                # for deletion). The manager is only asked to purge
                # its own registry bookkeeping.
                result = manager_delete(
                    workspace_id, force_delete_files=False
                )
            except TypeError:
                result = manager_delete(workspace_id)
            if _inspect.isawaitable(result):
                await result
        else:
            internal = getattr(
                self.workspace_manager, "_workspaces", None
            )
            if isinstance(internal, dict):
                internal.pop(workspace_id, None)

        self._audit(
            AuditEventType.OTHER,
            action="delete_workspace",
            message=f"Deleted workspace '{workspace_id}'.",
            payload={
                "workspace_id": workspace_id,
                "workspace_path": workspace_path,
                "force_delete_files": force_delete_files,
                "deleted_files": deleted_files,
            },
            workspace_id=workspace_id,
            actor="user",
        )

        return ActionSuccessResponse(
            message=(
                f"Workspace '{workspace_id}' deleted."
                + (" Files removed." if deleted_files else "")
            )
        )

    async def ensure_editable_branch(
        self,
        workspace_id: str,
        *,
        preferred_name: Optional[str] = None,
    ) -> str:
        """
        Ensure the workspace is on a non-protected branch.
        """
        from datetime import datetime as _dt, timezone

        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(f"Workspace '{workspace_id}' was not found.")

        try:
            res = await self.branch_manager._git.run(
                ["rev-parse", "--abbrev-ref", "HEAD"],
                cwd=ws_ref.workspace_path,
                check_returncode=False,
            )
            current = res.stdout.strip() if res.returncode == 0 else ws_ref.current_branch
        except Exception:
            current = ws_ref.current_branch

        if not is_protected_branch(current):
            return current

        # Determine the new branch name.
        new_branch: Optional[str] = None
        if preferred_name:
            clean = validate_branch_name(preferred_name)
            if is_protected_branch(clean):
                raise ValidationError(
                    f"Cannot use '{clean}' as the auto-created feature "
                    f"branch: it is itself a protected branch. "
                    f"Choose a name outside the protected pattern set "
                    f"(e.g. 'feature/{clean.replace('/', '-')}').",
                    details={
                        "preferred_name": preferred_name,
                        "current_branch": current,
                    },
                )
            new_branch = clean

        if not new_branch:
            stamp = _dt.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            new_branch = f"peldrun/manual-{stamp}"

        exists = await self.branch_manager._git.run(
            ["rev-parse", "--verify", "--quiet", f"refs/heads/{new_branch}"],
            cwd=ws_ref.workspace_path,
            check_returncode=False,
        )
        if exists.returncode == 0:
            res = await self.branch_manager._git.run(
                ["checkout", new_branch],
                cwd=ws_ref.workspace_path,
                check_returncode=False,
            )
            if res.returncode != 0:
                raise ValidationError(
                    f"Could not check out existing branch '{new_branch}': "
                    f"{res.stderr.strip()}"
                )
        else:
            res = await self.branch_manager._git.run(
                ["checkout", "-b", new_branch],
                cwd=ws_ref.workspace_path,
                check_returncode=False,
            )
            if res.returncode != 0:
                raise ValidationError(
                    f"Could not create branch '{new_branch}': "
                    f"{res.stderr.strip()}"
                )

        try:
            if hasattr(self.workspace_manager, "set_current_branch"):
                self.workspace_manager.set_current_branch(
                    workspace_id, new_branch
                )
            elif (
                hasattr(self.workspace_manager, "_workspaces")
                and isinstance(self.workspace_manager._workspaces, dict)
                and workspace_id in self.workspace_manager._workspaces
            ):
                from dataclasses import replace as _dc_replace
                _current_ws = self.workspace_manager._workspaces[
                    workspace_id
                ]
                self.workspace_manager._workspaces[workspace_id] = (
                    _dc_replace(_current_ws, current_branch=new_branch)
                )
        except Exception as exc:
            logger.warning(
                "ensure_editable_branch: could not update "
                "workspace.current_branch for %r: %s",
                workspace_id,
                type(exc).__name__,
            )

        self._audit(
            AuditEventType.OTHER,
            action="auto_branch_created",
            message=(
                f"Auto-created branch '{new_branch}' from '{current}'."
                + (" (user-specified name)" if preferred_name else "")
            ),
            payload={
                "workspace_id": workspace_id,
                "from_branch": current,
                "to_branch": new_branch,
                "user_specified": bool(preferred_name),
            },
            actor="user",
        )
        return new_branch

    async def cleanup_workspaces(self) -> dict:
        """
        Prune orphaned workspace entries from the registry.

        A workspace becomes orphaned when its `workspace_path` no
        longer exists on disk. The most common cause is deletion of
        the owning chat or project, which removes the physical
        directory tree under `storage/chats/<chat>/files/` but
        leaves the registry entry behind. This method drops those
        stale entries without touching any surviving workspace.

        Companion of `chat_storage_engine.sweep_orphaned_storage()`,
        which handles the physical storage tree; this method handles
        the source-control workspace registry.
        """
        result = await self.workspace_manager.cleanup_orphans()
        self._audit(
            AuditEventType.OTHER,
            action="cleanup_workspaces",
            message=(
                f"Pruned {result['removed_count']} orphaned "
                f"workspace(s)."
            ),
            payload=result,
            actor="user",
        )
        return result

    async def cleanup_orphaned_operations(
        self,
        dry_run: bool = False,
        limit: int = 10_000,
    ) -> dict:
        """
        Prune journal operations whose bound workspace is gone.

        When a chat is deleted, its `files/` directory (which hosted
        the workspace's Git repository) is removed, but the durable
        operation journal — stored under
        `backend/data/source_control/journal/` — is intentionally
        untouched by the chat-storage layer. Those operations then
        surface in the UI as ghosts:

            - `GET /operations/{id}` returns 200 (the record exists).
            - `GET /workspaces/{id}/diff` returns 404 (the workspace
              no longer exists).

        The user sees a "Waiting for your review" card whose diff
        can never load and whose Approve button can never succeed.
        This method removes those dead operations from the journal
        so the UI can return to a clean state.

        Only operations whose `workspace_id` is set AND whose
        workspace cannot be resolved by the workspace manager are
        pruned. Operations without a workspace (e.g. a pure
        `list_operations` call that never created one) are left
        alone because they hold no orphan state.

        Args:
            dry_run: When True, report what WOULD be removed without
                mutating the journal. Use this from UI previews and
                before destructive sweeps.
            limit: Maximum number of journal records to inspect.
                The default of 10,000 is large enough to cover any
                realistic journal and replaces the previous
                implicit cap of 100 that silently skipped
                orphaned operations once the journal grew past
                that threshold.

        Returns:
            A dict with the following shape::

                {
                    "removed_count": int,
                    "removed_ids": List[str],
                    "removed": List[{
                        "operation_id": str,
                        "workspace_id": str,
                        "status": str,
                    }],
                    "dry_run": bool,
                }
        """
        # Validate the limit before any I/O so a bad caller value
        # fails fast with a clear diagnostic.
        if limit <= 0:
            raise ValidationError(
                "limit must be a positive integer.",
                details={"limit": limit},
            )

        # Discover the operation IDs currently persisted.
        #
        # Bug fix (cleanup cap): the previous implementation called
        # `OperationService.list_operations()` without an argument,
        # which applies its default `limit=100`. Once the journal
        # held more than 100 records, any orphaned operation older
        # than the 100 newest was silently skipped by the sweep and
        # never pruned. The fix reads the journal directly with an
        # explicit `limit` so that a maintenance sweep can see the
        # full set of persisted operations.
        #
        # `OperationService.journal` is the public accessor. The
        # `AttributeError` fallback covers older builds and test
        # doubles that lack that property; it uses the public
        # `list_operations()` method, which is still capped at
        # `MAX_RECORDS_IN_MEMORY` but is at least functional.
        operation_ids: List[str] = []
        try:
            _journal_for_listing = self.operation_service.journal
            listed = await _journal_for_listing.list_records(
                limit=limit
            )
            for record in listed or ():
                op_id = getattr(record, "operation_id", None)
                if isinstance(op_id, str) and op_id:
                    operation_ids.append(op_id)
        except AttributeError:
            listed = await self.operation_service.list_operations()
            for record in listed or ():
                op_id = getattr(record, "operation_id", None)
                if isinstance(op_id, str) and op_id:
                    operation_ids.append(op_id)

        removed: List[dict] = []
        removed_ids: List[str] = []

        for op_id in operation_ids:
            try:
                record = await self.operation_service.try_get_operation(
                    op_id
                )
            except Exception:  # noqa: BLE001
                # A read failure on one entry must not abort the
                # sweep. Treat it as "unknown" and skip.
                continue
            if record is None:
                continue

            ws_id = getattr(record, "workspace_id", None)
            if not ws_id:
                # No workspace bound; nothing to orphan.
                continue

            # Does the workspace still resolve?
            ws_ref = self.workspace_manager.get_workspace(ws_id)
            if ws_ref is not None:
                continue

            status_value = (
                record.status.value
                if hasattr(record.status, "value")
                else str(record.status)
            )
            removed.append(
                {
                    "operation_id": op_id,
                    "workspace_id": ws_id,
                    "status": status_value,
                }
            )
            removed_ids.append(op_id)

        # Apply the deletion unless this is a dry run.
        failures: List[dict] = []
        deleted_ids: List[str] = []
        if not dry_run and removed_ids:
            for op_id in removed_ids:
                try:
                    await self.operation_service.delete_operation(op_id)
                    deleted_ids.append(op_id)
                except AttributeError:
                    # Fallback for older builds and test doubles
                    # that lack `OperationService.delete_operation`.
                    #
                    # Bug fix: the previous fallback called
                    # `journal.delete(op_id)` synchronously, but
                    # `OperationJournal` has no `delete` method
                    # (the actual method is `delete_record` and it
                    # is async), and the `isinstance(...,
                    # FileOperationJournal)` check never matched
                    # the actual in-memory journal used by tests.
                    # The corrected fallback calls
                    # `await journal.delete_record(op_id)`, which
                    # both concrete implementations implement.
                    _journal_for_delete = getattr(
                        self.operation_service, "journal", None
                    ) or getattr(
                        self.operation_service, "_journal", None
                    )
                    if (
                        _journal_for_delete is not None
                        and hasattr(
                            _journal_for_delete, "delete_record"
                        )
                    ):
                        try:
                            await _journal_for_delete.delete_record(
                                op_id
                            )
                            deleted_ids.append(op_id)
                        except Exception as exc:  # noqa: BLE001
                            failures.append(
                                {
                                    "operation_id": op_id,
                                    "error": type(exc).__name__,
                                }
                            )
                    else:
                        failures.append(
                            {
                                "operation_id": op_id,
                                "error": "journal_unavailable",
                            }
                        )
                except Exception as exc:  # noqa: BLE001
                    failures.append(
                        {
                            "operation_id": op_id,
                            "error": type(exc).__name__,
                        }
                    )

            if failures:
                logger.warning(
                    "cleanup_orphaned_operations: %d operation(s) "
                    "could not be deleted: %s",
                    len(failures),
                    failures,
                )

            # Narrow the reported removal set to entries that were
            # actually removed so the caller receives an accurate
            # count. The dry_run branch above still reports the full
            # candidate list.
            removed = [
                item for item in removed
                if item["operation_id"] in set(deleted_ids)
            ]
            removed_ids = deleted_ids

        # Build aggregation breakdowns for the audit log. These give
        # operators a quick visual summary of what was pruned without
        # having to parse the full removal list. Both breakdowns are
        # cheap to compute (O(n) over the already-tiny removed list)
        # and dramatically improve the forensic value of the audit
        # trail: a reviewer can see "10 edits, 3 review_required" at
        # a glance, and can spot a single workspace that produced an
        # unusual number of orphans.
        status_breakdown: Dict[str, int] = {}
        workspace_breakdown: Dict[str, int] = {}
        for item in removed:
            status_key = item.get("status", "unknown")
            status_breakdown[status_key] = (
                status_breakdown.get(status_key, 0) + 1
            )
            ws_key = item.get("workspace_id", "unknown")
            workspace_breakdown[ws_key] = (
                workspace_breakdown.get(ws_key, 0) + 1
            )

        audit_payload: Dict[str, Any] = {
            "removed_count": len(removed_ids),
            "removed_ids": removed_ids,
            "status_breakdown": status_breakdown,
            "workspace_breakdown": workspace_breakdown,
            "dry_run": dry_run,
        }
        # Include the full failure details only for actual
        # (non-dry-run) sweeps: dry runs cannot fail because they do
        # not mutate. Recording an empty `failures` list would
        # pollute the audit trail with a field that carries no
        # information.
        if failures:
            audit_payload["failures"] = failures
        # Attach the full removal list for non-dry-run sweeps so the
        # audit log records exactly which operations were pruned and
        # from which workspaces. Skip it for dry runs to keep the
        # payload compact and avoid recording operations that were
        # only previewed.
        if not dry_run:
            audit_payload["removed"] = removed

        self._audit(
            AuditEventType.OTHER,
            action="cleanup_orphaned_operations",
            message=(
                f"Pruned {len(removed_ids)} orphaned operation(s)"
                + (" (dry run)." if dry_run else ".")
            ),
            payload=audit_payload,
            actor="user",
        )

        return {
            "removed_count": len(removed_ids),
            "removed_ids": removed_ids,
            "removed": removed,
            "failures": failures,
            "dry_run": dry_run,
        }
