# backend/omweb/services/source_control_facade/mixins/workspace_operations_mixin.py
"""
Workspace operations — diff inspection and CI check aggregation.

Covers the following methods from the pre-split
``source_control_facade.py``:

    - inspect_workspace_diff
    - run_checks

``inspect_workspace_diff`` includes a substantial auto-recovery
fallback that re-registers a workspace found on disk even when the
in-memory registry lost it (restart, multi-worker deployment).

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.workspace_manager
    - self.diff_engine
    - self.registry
    - (uses _resolve_workspace_base_sha, _default_provider_id,
       _require_token, _resolve_repo)
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403

from .._constants import _MAX_DIFF_SAMPLE_LINES
from .._helpers import _utc_now


class WorkspaceOperationsMixin:
    """Workspace diff inspection and CI check aggregation."""

    async def inspect_workspace_diff(
        self, workspace_id: str, base_ref: Optional[str] = None
    ) -> DiffSummaryResponse:
        """Compute the diff of a workspace and return a review payload."""
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            # Universal fallback auto-recovery supporting both legacy/new chats & projects storage layouts
            from pathlib import Path
            import os
            possible_path = self._workspace_root / workspace_id

            if not possible_path.exists():
                backend_root = Path(__file__).resolve().parent.parent.parent
                storage_root = backend_root / "storage"

                # 1. Scan storage/chats/
                chats_storage = storage_root / "chats"
                if chats_storage.exists():
                    for chat_dir in chats_storage.iterdir():
                        if chat_dir.is_dir():
                            f_dir = chat_dir / "files"
                            if f_dir.exists() and (workspace_id in chat_dir.name or f_dir.name == workspace_id or workspace_id in f_dir.as_posix()):
                                possible_path = f_dir
                                break

                # 2. Scan storage/projects/*/chats/
                if not possible_path.exists():
                    projects_storage = storage_root / "projects"
                    if projects_storage.exists():
                        for proj_dir in projects_storage.iterdir():
                            if proj_dir.is_dir():
                                p_chats = proj_dir / "chats"
                                if p_chats.exists():
                                    for chat_dir in p_chats.iterdir():
                                        if chat_dir.is_dir():
                                            f_dir = chat_dir / "files"
                                            if f_dir.exists() and (workspace_id in chat_dir.name or f_dir.name == workspace_id or workspace_id in f_dir.as_posix()):
                                                possible_path = f_dir
                                                break
                                    if possible_path.exists():
                                        break

            if not possible_path.exists():
                # Last resort: check if workspace_id itself is an absolute path or relative suffix
                candidate = Path(workspace_id)
                if candidate.exists() and candidate.is_dir():
                    possible_path = candidate

            if possible_path.exists() and hasattr(self.workspace_manager, "register_workspace"):
                from integrations.source_control.domain.models import WorkspaceRef, WorkspaceStatus
                from integrations.source_control.domain.enums import ProviderId
                import asyncio as _asyncio
                import subprocess as _subprocess
                import json as _json
                from pathlib import Path as _Path

                # Bug 8: read real values from the marker file and
                # from Git. The previous recovery path stored the
                # symbolic string "HEAD" as base_sha and "main" as
                # current_branch, which made the review diff and the
                # approval-time diff diverge on the next restart.
                # See `_resolve_workspace_base_sha` for the full
                # rationale.
                _recovered_branch = ""
                _recovered_repo_id = ""
                _recovered_base = ""
                _recovered_head = ""

                try:
                    _marker = (
                        _Path(str(possible_path))
                        / ".peldrun"
                        / "workspace.json"
                    )
                    if _marker.exists():
                        _mdata = _json.loads(
                            _marker.read_text(encoding="utf-8")
                        )
                        _recovered_branch = str(
                            _mdata.get("current_branch") or ""
                        ).strip()
                        _recovered_repo_id = str(
                            _mdata.get("repository_id") or ""
                        ).strip()
                        _recovered_base = str(
                            _mdata.get("base_sha") or ""
                        ).strip()
                        _recovered_head = str(
                            _mdata.get("head_sha") or ""
                        ).strip()
                except Exception:  # noqa: BLE001
                    pass

                # Ask Git for the authoritative current branch.
                try:
                    _head_res = await _asyncio.to_thread(
                        _subprocess.run,
                        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                        cwd=str(possible_path),
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if (
                        _head_res.returncode == 0
                        and _head_res.stdout.strip()
                        and _head_res.stdout.strip() != "HEAD"
                    ):
                        _recovered_branch = _head_res.stdout.strip()
                except Exception:  # noqa: BLE001
                    pass

                # Ask Git for the authoritative HEAD commit SHA.
                try:
                    _sha_res = await _asyncio.to_thread(
                        _subprocess.run,
                        ["git", "rev-parse", "HEAD"],
                        cwd=str(possible_path),
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if _sha_res.returncode == 0:
                        _sha = _sha_res.stdout.strip()
                        if len(_sha) in (40, 64):
                            _recovered_head = _sha
                            # When the marker has no recorded base,
                            # fall back to the real HEAD SHA. This
                            # is not the "original" base, but it is
                            # a real commit SHA, strictly better
                            # than the previous fake "HEAD" string
                            # that produced an empty diff.
                            if not _recovered_base:
                                _recovered_base = _sha
                except Exception:  # noqa: BLE001
                    pass

                if not _recovered_branch:
                    _recovered_branch = "main"

                ws_ref = WorkspaceRef(
                    workspace_id=workspace_id,
                    repository_id=(
                        _recovered_repo_id or "recovered-repository"
                    ),
                    provider=ProviderId.GITHUB,
                    workspace_path=str(possible_path.resolve()),
                    current_branch=_recovered_branch,
                    base_sha=_recovered_base,
                    head_sha=_recovered_head,
                    is_worktree=False,
                    is_clean=True,
                    status=WorkspaceStatus.READY,
                    created_at=_utc_now(),
                    updated_at=_utc_now(),
                    metadata={"auto_recovered": True},
                )
                self.workspace_manager.register_workspace(ws_ref)
                # Persist the recovered state so a future restart
                # observes the same values. This prevents the same
                # divergence from recurring on the next restart.
                try:
                    self.workspace_manager._write_workspace_marker(
                        ws_ref
                    )
                except Exception:  # noqa: BLE001
                    pass

        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        # Bug 8: use the shared helper so that the diff computed
        # for review is byte-for-byte identical to the diff that
        # `create_operation` hashes into the approval ticket. The
        # previous `ws_ref.base_sha or None` diverged from
        # `create_operation`'s `base_sha or head_sha` fallback
        # whenever `base_sha` was empty.
        effective_base = (
            base_ref
            or await self._resolve_workspace_base_sha(ws_ref)
        )

        summary: DiffSummary = await self.diff_engine.compute_diff(
            workspace_id=workspace_id,
            base_sha=effective_base,
            include_patch=True,
            workspace_path=ws_ref.workspace_path,
        )

        file_diffs = [
            FileDiffResponse(
                path=f.path,
                change_type=(
                    f.change_type.value
                    if hasattr(f.change_type, "value")
                    else str(f.change_type)
                ),
                insertions=f.additions,
                deletions=f.deletions,
                old_path=f.old_path,
                is_binary=f.is_binary,
                is_workflow_file=is_workflow_path(f.path),
            )
            for f in summary.files
        ]

        workflow_files = [
            f.path for f in summary.files if is_workflow_path(f.path)
        ]
        touches_workflow = bool(workflow_files)
        has_binary = any(f.is_binary for f in summary.files)

        raw_diff = "\n".join(
            f.patch for f in summary.files if getattr(f, "patch", None)
        )
        clean_diff = redact_text(raw_diff)
        lines = clean_diff.splitlines()
        truncated = False
        if len(lines) > _MAX_DIFF_SAMPLE_LINES:
            clean_diff = (
                "\n".join(lines[:_MAX_DIFF_SAMPLE_LINES])
                + "\n\n... [Diff sample truncated] ..."
            )
            truncated = True

        diff_hash = (
            summary.sha256()
            if hasattr(summary, "sha256")
            else ""
        )

        return DiffSummaryResponse(
            base_sha=summary.base_sha,
            head_sha=summary.head_sha,
            diff_sha256=diff_hash,
            total_files=len(summary.files),
            insertions=summary.total_additions,
            deletions=summary.total_deletions,
            touches_workflow_files=touches_workflow,
            workflow_files=workflow_files,
            has_binary_files=has_binary,
            files=file_diffs,
            diff_sample=clean_diff,
            is_truncated=truncated,
        )

    async def run_checks(
        self, workspace_id: str, payload: RunChecksRequest
    ) -> CheckSummaryResponse:
        """
        Query CI checks for the workspace commit.

        NOTE: the current GitHub adapter exposes `list_checks` but not
        `get_check_summary`. This method therefore calls `list_checks`
        and aggregates the summary locally. A future adapter contract
        may provide `get_check_summary` directly; when it does, this
        method can be simplified to a single call.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        provider_id = ProviderId(
            (getattr(payload, "provider", None) or self._default_provider_id().value)
            .strip()
            .lower()
        )
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)

        # NOTE: `repository_id` is a string, but the current adapter
        # expects a `RepositoryRef`. See the module docstring.
        repo = await self._resolve_repo(
            adapter, ws_ref.repository_id, provider_id, token
        )
        effective_ref = (
            getattr(payload, "ref", None)
            or ws_ref.head_sha
            or ws_ref.current_branch
        )

        # The adapter does not implement `get_check_summary`; use
        # `list_checks` and aggregate locally.
        runs_raw = await adapter.list_checks(
            repo=repo, ref=effective_ref, token=token
        )
        runs_list = list(runs_raw or ())

        total = len(runs_list)
        succeeded = 0
        failed = 0
        pending = 0
        for r in runs_list:
            status_value = getattr(r, "status", "")
            # Some adapters expose status as an enum, others as a
            # string. Normalize before comparing.
            status_str = (
                status_value.value
                if hasattr(status_value, "value")
                else str(status_value)
            ).lower()
            if status_str != "completed":
                pending += 1
                continue
            conclusion = getattr(r, "conclusion", None)
            conclusion_str = (
                conclusion.value
                if hasattr(conclusion, "value")
                else str(conclusion or "")
            ).lower()
            if conclusion_str in {"success", "neutral", "skipped"}:
                succeeded += 1
            else:
                failed += 1

        if failed > 0:
            overall_state = "failure"
        elif pending > 0:
            overall_state = "pending"
        elif total == 0:
            overall_state = "no_checks"
        else:
            overall_state = "success"

        is_passing = overall_state in ("success", "neutral")

        runs = [
            CheckRunResponse(
                name=r.name,
                status=(
                    r.status.value
                    if hasattr(r.status, "value")
                    else str(r.status)
                ),
                conclusion=(
                    r.conclusion.value
                    if hasattr(r.conclusion, "value")
                    else (str(r.conclusion) if r.conclusion else None)
                ),
                web_url=(
                    redact_url(getattr(r, "web_url", "") or "") or None
                ),
                started_at=getattr(r, "started_at", None),
                completed_at=getattr(r, "completed_at", None),
            )
            for r in runs_list
        ]

        return CheckSummaryResponse(
            ref=effective_ref,
            overall_state=overall_state,
            is_passing=is_passing,
            total_count=total,
            success_count=succeeded,
            failure_count=failed,
            pending_count=pending,
            message=f"Overall status: {overall_state.upper()}",
            runs=runs,
        )
