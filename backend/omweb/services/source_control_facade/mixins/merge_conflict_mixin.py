# backend/omweb/services/source_control_facade/mixins/merge_conflict_mixin.py
"""
Local merge / rebase / conflict-resolution operations.

Covers Sections 15 and 16 of the pre-split
``source_control_facade.py``:

    - merge_workspace_branches
    - rebase_workspace_branch
    - finalize_workspace_operation
    - abort_workspace_operation
    - list_workspace_conflicts
    - resolve_workspace_conflicts

plus the internal helpers:

    - _to_conflict_file_response
    - _to_merge_operation_response

All operations in this mixin are local-only: no remote calls, no
tokens, no provider dispatch. They are audited but NOT policy-gated
(policy in this subsystem gates REMOTE side effects).

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.workspace_manager
    - self.merge_manager
    - self.conflict_manager
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403


class MergeConflictMixin:
    """Local merge / rebase / conflict-resolution operations."""

    # ------------------------------------------------------------------
    # 15. Merge / rebase / conflict resolution (local workspace)
    # ------------------------------------------------------------------
    #
    # These operations run entirely inside the workspace: no remote
    # calls, no tokens, no provider dispatch. They are audited for
    # the same reason every other mutating operation is audited —
    # so an operator can review what the user changed — but they are
    # NOT policy-gated: policy in this subsystem gates REMOTE side
    # effects (push, PR merge, branch delete on the remote). A local
    # merge is an editor action, not a remote write.

    async def merge_workspace_branches(
        self,
        workspace_id: str,
        payload: MergeBranchesRequest,
    ) -> MergeOperationResponse:
        """Merge one local branch into another inside the workspace.

        On a clean merge, returns ``kind="clean"``. On a conflicted
        merge, returns ``kind="conflicted"`` with the current
        conflict list; the caller then drives the conflict
        resolution workflow and finally calls
        `finalize_workspace_operation`.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        outcome = await self.merge_manager.merge_branch(
            workspace_id,
            source_branch=payload.source_branch,
            target_branch=payload.target_branch,
            strategy=payload.strategy,
            commit_message=payload.commit_message,
            workspace_path=ws_ref.workspace_path,
        )

        self._audit(
            AuditEventType.OTHER,
            action="merge_workspace_branches",
            message=(
                f"Merged '{payload.source_branch}' into "
                f"'{payload.target_branch}' "
                f"(outcome: {outcome.kind})."
            ),
            payload={
                "source_branch": payload.source_branch,
                "target_branch": payload.target_branch,
                "strategy": payload.strategy,
                "kind": outcome.kind,
                "conflicts": len(outcome.conflicts),
            },
            workspace_id=workspace_id,
            repository_id=ws_ref.repository_id,
            actor="user",
        )

        return self._to_merge_operation_response(
            workspace_id=workspace_id, outcome=outcome
        )

    async def rebase_workspace_branch(
        self,
        workspace_id: str,
        payload: RebaseBranchRequest,
    ) -> MergeOperationResponse:
        """Rebase one local branch onto another inside the workspace."""
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        outcome = await self.merge_manager.rebase_branch(
            workspace_id,
            branch=payload.branch,
            onto=payload.onto,
            workspace_path=ws_ref.workspace_path,
        )

        self._audit(
            AuditEventType.OTHER,
            action="rebase_workspace_branch",
            message=(
                f"Rebased '{payload.branch}' onto '{payload.onto}' "
                f"(outcome: {outcome.kind})."
            ),
            payload={
                "branch": payload.branch,
                "onto": payload.onto,
                "kind": outcome.kind,
                "conflicts": len(outcome.conflicts),
            },
            workspace_id=workspace_id,
            repository_id=ws_ref.repository_id,
            actor="user",
        )

        return self._to_merge_operation_response(
            workspace_id=workspace_id, outcome=outcome
        )

    async def finalize_workspace_operation(
        self,
        workspace_id: str,
    ) -> MergeOperationResponse:
        """Finalize whichever operation (merge or rebase) is in progress.

        Dispatches on the current Git state. The caller is expected
        to have resolved and staged all conflicts before calling
        this; the underlying managers refuse to commit when
        unresolved conflicts remain.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        state = await self.conflict_manager.detect_operation_state(
            workspace_id, workspace_path=ws_ref.workspace_path
        )

        if state == OperationState.MERGING:
            outcome = await self.merge_manager.finalize_merge(
                workspace_id,
                workspace_path=ws_ref.workspace_path,
            )
            action = "finalize_merge"
        elif state == OperationState.REBASING:
            outcome = await self.merge_manager.finalize_rebase(
                workspace_id,
                workspace_path=ws_ref.workspace_path,
            )
            action = "finalize_rebase"
        else:
            raise ConflictError(
                f"Cannot finalize: current state is '{state.value}', "
                "not 'merging' or 'rebasing'.",
                details={"state": state.value},
            )

        self._audit(
            AuditEventType.OTHER,
            action=action,
            message=(
                f"Finalized in-progress {state.value} operation "
                f"(outcome: {outcome.kind})."
            ),
            payload={
                "state": state.value,
                "kind": outcome.kind,
                "head_sha": outcome.head_sha,
            },
            workspace_id=workspace_id,
            repository_id=ws_ref.repository_id,
            actor="user",
        )

        return self._to_merge_operation_response(
            workspace_id=workspace_id, outcome=outcome
        )

    async def abort_workspace_operation(
        self,
        workspace_id: str,
    ) -> ConflictListResponse:
        """Abort whichever operation (merge / rebase / cherry-pick /
        revert) is in progress and return the resulting state.

        Returns a `ConflictListResponse` with `operation_state="none"`
        and an empty file list on success. The `message` field
        echoes which operation was aborted.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        aborted_state = await self.merge_manager.abort_operation(
            workspace_id,
            workspace_path=ws_ref.workspace_path,
        )

        self._audit(
            AuditEventType.OTHER,
            action="abort_workspace_operation",
            message=(
                f"Aborted in-progress operation "
                f"(was: {aborted_state.value})."
            ),
            payload={"aborted_state": aborted_state.value},
            workspace_id=workspace_id,
            repository_id=ws_ref.repository_id,
            actor="user",
        )

        return ConflictListResponse(
            workspace_id=workspace_id,
            operation_state=OperationState.NONE.value,
            files=(),
            total=0,
        )

    async def list_workspace_conflicts(
        self,
        workspace_id: str,
    ) -> ConflictListResponse:
        """Return the current operation state and conflicted files.

        Safe to call at any time; returns ``operation_state="none"``
        and an empty file list when no operation is in progress.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        state = await self.conflict_manager.detect_operation_state(
            workspace_id, workspace_path=ws_ref.workspace_path
        )
        files: Sequence[ConflictEntry] = ()
        if state != OperationState.NONE:
            files = await self.conflict_manager.list_conflicts(
                workspace_id, workspace_path=ws_ref.workspace_path
            )

        return ConflictListResponse(
            workspace_id=workspace_id,
            operation_state=state.value,
            files=tuple(
                self._to_conflict_file_response(entry) for entry in files
            ),
            total=len(files),
        )

    async def resolve_workspace_conflicts(
        self,
        workspace_id: str,
        payload: ResolveConflictsRequest,
    ) -> ResolveConflictsResponse:
        """Resolve conflicted files by taking a side, or by staging
        files the caller has edited manually.

        Resolution strategies:

            - ``"ours"``    : run ``git checkout --ours`` on each
                              requested path. When ``paths`` is empty,
                              every currently-conflicted file is
                              resolved.
            - ``"theirs"``  : same, but ``--theirs``.
            - ``"manual"``  : the caller has already edited the
                              files in the workspace; run ``git add``
                              on each path. ``paths`` is required.

        Requested paths are validated against the CURRENT conflict
        set. A path that is not (or no longer) conflicted is
        rejected: resolving a non-conflicted path with
        ``--ours/--theirs`` produces surprising results in Git, and
        silently ignoring the path leaves the caller with a wrong
        mental model of what happened.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        state = await self.conflict_manager.detect_operation_state(
            workspace_id, workspace_path=ws_ref.workspace_path
        )
        if state == OperationState.NONE:
            raise ConflictError(
                "No merge or rebase is in progress.",
                details={"state": state.value},
            )

        current = await self.conflict_manager.list_conflicts(
            workspace_id, workspace_path=ws_ref.workspace_path
        )
        current_paths = {entry.path for entry in current}

        # Determine the target paths.
        requested = list(payload.paths)
        if payload.strategy == "manual" and not requested:
            raise ValidationError(
                "The 'manual' strategy requires an explicit list of "
                "paths to mark resolved.",
            )

        if not requested:
            target_paths = sorted(current_paths)
        else:
            # Reject any path that is not (or no longer) conflicted.
            unknown = [p for p in requested if p not in current_paths]
            if unknown:
                raise ValidationError(
                    "One or more paths are not currently conflicted.",
                    details={"unknown_paths": unknown},
                )
            target_paths = requested

        if not target_paths:
            return ResolveConflictsResponse(
                workspace_id=workspace_id,
                operation_state=state.value,
                resolved_count=0,
                remaining=tuple(
                    self._to_conflict_file_response(e)
                    for e in current
                ),
                message="No conflicts to resolve.",
            )

        resolved_count = 0
        if payload.strategy == "ours":
            resolved_count = await self.conflict_manager.resolve_using_ours(
                workspace_id,
                paths=target_paths,
                workspace_path=ws_ref.workspace_path,
            )
        elif payload.strategy == "theirs":
            resolved_count = (
                await self.conflict_manager.resolve_using_theirs(
                    workspace_id,
                    paths=target_paths,
                    workspace_path=ws_ref.workspace_path,
                )
            )
        else:  # manual
            await self.conflict_manager.mark_resolved(
                workspace_id,
                paths=target_paths,
                workspace_path=ws_ref.workspace_path,
            )
            resolved_count = len(target_paths)

        # Recompute remaining conflicts and state after resolution.
        remaining = await self.conflict_manager.list_conflicts(
            workspace_id, workspace_path=ws_ref.workspace_path
        )
        new_state = await self.conflict_manager.detect_operation_state(
            workspace_id, workspace_path=ws_ref.workspace_path
        )

        self._audit(
            AuditEventType.OTHER,
            action="resolve_workspace_conflicts",
            message=(
                f"Resolved {resolved_count} conflicted file(s) "
                f"using strategy '{payload.strategy}'."
            ),
            payload={
                "strategy": payload.strategy,
                "resolved_count": resolved_count,
                "remaining": len(remaining),
                "state": new_state.value,
            },
            workspace_id=workspace_id,
            repository_id=ws_ref.repository_id,
            actor="user",
        )

        return ResolveConflictsResponse(
            workspace_id=workspace_id,
            operation_state=new_state.value,
            resolved_count=resolved_count,
            remaining=tuple(
                self._to_conflict_file_response(e) for e in remaining
            ),
            message=(
                f"Resolved {resolved_count} file(s); "
                f"{len(remaining)} remain."
            ),
        )

    # ------------------------------------------------------------------
    # 16. Internal helpers for merge / conflict responses
    # ------------------------------------------------------------------

    @staticmethod
    def _to_conflict_file_response(
        entry: Any,
    ) -> ConflictFileResponse:
        """Map a `ConflictEntry` to a `ConflictFileResponse`.

        The `is_delete_modify` and `is_add_add` flags are derived
        properties on `ConflictEntry`; they are read here rather
        than reconstructed so that the two views can never drift.
        """
        return ConflictFileResponse(
            path=entry.path,
            has_base=bool(entry.has_base),
            has_ours=bool(entry.has_ours),
            has_theirs=bool(entry.has_theirs),
            is_delete_modify=bool(entry.is_delete_modify),
            is_add_add=bool(entry.is_add_add),
        )

    @classmethod
    def _to_merge_operation_response(
        cls,
        *,
        workspace_id: str,
        outcome: MergeOutcome,
    ) -> MergeOperationResponse:
        """Map a `MergeOutcome` to a `MergeOperationResponse`."""
        return MergeOperationResponse(
            workspace_id=workspace_id,
            kind=outcome.kind,
            operation_state=(
                outcome.operation_state.value
                if hasattr(outcome.operation_state, "value")
                else str(outcome.operation_state)
            ),
            conflicts=tuple(
                cls._to_conflict_file_response(entry)
                for entry in outcome.conflicts
            ),
            head_sha=outcome.head_sha,
            message=outcome.message or "",
        )
