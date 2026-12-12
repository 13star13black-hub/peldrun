# backend/omweb/services/source_control_facade/mixins/git_history_mixin.py
"""
Git read-only operations and their internal response mappers.

Covers the read-only "repository browser" surface:

    - read_workspace_log        (paginated commit history)
    - read_workspace_commit     (single commit with stats)
    - list_workspace_tree       (file tree at a ref)
    - read_file_at_ref          (historical file content)
    - checkout_workspace_branch (switch local branch, writes
                                 workspace registry, so it belongs
                                 here next to the other workspace-*
                                 operations in the original layout)

Plus the mappers used only by these methods:

    - _to_commit_entry_response
    - _to_commit_with_stats_response
    - _to_tree_node_response

Every method body, docstring, and inline comment is copied
verbatim from the pre-split ``source_control_facade.py``.

Attributes consumed from the concrete facade's ``__init__``:

    - self.workspace_manager
    - self.log_reader
    - self.branch_manager
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403


class GitHistoryMixin:
    """Git read-only operations (history, tree, historical content)."""

    # ------------------------------------------------------------------
    # 9. Git read-only operations (history, tree, historical content)
    # ------------------------------------------------------------------
    #
    # These operations are read-only. They are exposed for the
    # Repository Browser and Commit History views, which need access
    # to the committed history rather than the editable working tree.
    # Every method resolves the workspace through the shared
    # `workspace_manager`, so a workspace created by the agent is
    # visible here without extra plumbing.

    async def read_workspace_log(
        self,
        workspace_id: str,
        *,
        limit: int = 50,
        skip: int = 0,
        ref: Optional[str] = None,
        path: Optional[str] = None,
        author: Optional[str] = None,
    ) -> Sequence[CommitEntryResponse]:
        """
        Return a page of commits for the given workspace.

        Pagination is stable: two calls with non-overlapping `skip`
        values return non-overlapping pages, provided the underlying
        history is unchanged. An empty sequence is a valid result
        (empty repository, or all commits filtered out).

        Args:
            workspace_id: Workspace identifier.
            limit: Maximum number of commits to return per page.
            skip: Number of commits to skip from the tip of `ref`.
            ref: Branch, tag, or SHA. Defaults to `HEAD`.
            path: Optional path filter.
            author: Optional author name/email filter.

        Raises:
            NotFoundError: If the workspace or `ref` does not exist.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        commits = await self.log_reader.read_log(
            workspace_id,
            workspace_path=ws_ref.workspace_path,
            limit=limit,
            skip=skip,
            ref=ref,
            path=path,
            author=author,
        )
        return tuple(
            self._to_commit_entry_response(commit) for commit in commits
        )

    async def read_workspace_commit(
        self,
        workspace_id: str,
        *,
        sha: str,
    ) -> CommitWithStatsResponse:
        """
        Return a single commit with aggregate file-change statistics.

        Unlike `read_workspace_log`, this method makes an additional
        `git show --numstat` invocation to compute the stats. The
        extra cost is justified because the caller explicitly asked
        for one commit, not a page.

        Args:
            workspace_id: Workspace identifier.
            sha: Full or abbreviated commit SHA.

        Raises:
            NotFoundError: If the workspace or commit does not exist.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        commit = await self.log_reader.read_commit(
            workspace_id,
            workspace_path=ws_ref.workspace_path,
            sha=sha,
        )
        return self._to_commit_with_stats_response(commit)

    async def list_workspace_tree(
        self,
        workspace_id: str,
        *,
        ref: Optional[str] = None,
    ) -> Sequence[TreeNodeResponse]:
        """
        Return the hierarchical file tree at `ref`.

        The tree reflects COMMITTED content, not the working tree.
        When the caller wants to browse the working tree, they
        should use the workspace status / diff endpoints instead.

        Args:
            workspace_id: Workspace identifier.
            ref: Branch, tag, or SHA. Defaults to `HEAD`.

        Raises:
            NotFoundError: If the workspace or ref does not exist.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        tree = await self.log_reader.list_tree(
            workspace_id,
            workspace_path=ws_ref.workspace_path,
            ref=ref,
        )
        return tuple(
            self._to_tree_node_response(node) for node in tree
        )

    async def read_file_at_ref(
        self,
        workspace_id: str,
        *,
        ref: str,
        path: str,
    ) -> FileContentAtRefResponse:
        """
        Return the content of a file at a specific committed ref.

        Unlike the workspace-diff endpoint, which reads the working
        tree, this method reads the COMMITTED content via
        `git show <ref>:<path>`. It is the correct API for browsing
        historical files in the Repository Browser: a user who
        selects a commit from the history view expects to see the
        file as it was at that commit.

        Binary detection:
            The current implementation reports `is_binary=False`
            unconditionally. `GitExecutable` decodes the `git show`
            output as UTF-8 with replacement, which erases the NUL
            bytes that would otherwise signal binary content. A
            dedicated binary-detection pass will be added to
            `GitLogReader` in a later revision; when it lands, this
            method will forward its result. Callers that need
            binary detection today should rely on the size / content
            inspection of the frontend.

        Args:
            workspace_id: Workspace identifier.
            ref: Branch, tag, or commit SHA.
            path: File path relative to the repository root.

        Raises:
            NotFoundError: If the workspace, ref, or file does not
                exist at that ref.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        content = await self.log_reader.read_file_at_ref(
            workspace_id,
            workspace_path=ws_ref.workspace_path,
            ref=ref,
            path=path,
        )
        # Detect truncation by matching the marker appended by
        # `GitLogReader.read_file_at_ref`. This is intentionally
        # conservative: the marker is highly unlikely to appear
        # verbatim inside real content, and the worst case (a false
        # positive) merely sets `is_truncated=True` on a file that
        # happens to end with the marker.
        truncated_marker = "... [content truncated] ..."
        is_truncated = content.endswith(truncated_marker)

        return FileContentAtRefResponse(
            workspace_id=workspace_id,
            ref=ref,
            path=path,
            # TODO: forward `is_binary` from `GitLogReader` once
            # binary detection lands in that module.
            is_binary=False,
            size_bytes=len(content.encode("utf-8")),
            is_truncated=is_truncated,
            content=content,
        )

    async def checkout_workspace_branch(
        self,
        workspace_id: str,
        payload: CheckoutBranchRequest,
    ) -> WorkspaceResponse:
        """
        Check out an existing local branch in the workspace.

        This is a local-only operation: it does not touch the
        remote. Three modes are supported by the underlying branch
        manager, in priority order:

            1. ``commit_message`` in the payload: any pending changes
               are committed with that message FIRST, then the branch
               switch proceeds. This preserves user work across the
               switch — used by Manual Mode's "change branch" flow.
            2. ``force=True``: uncommitted changes are discarded via
               ``git checkout -f``. Destructive; the caller MUST
               obtain explicit user consent.
            3. Default (``force=False``, no ``commit_message``): the
               checkout is refused when the workspace is dirty, so
               user work is never silently discarded.

        After a successful checkout, the workspace is refreshed and
        its updated state is returned.

        Args:
            workspace_id: Workspace identifier.
            payload: The checkout request (`branch_name`, `force`,
                optional `commit_message`).

        Raises:
            NotFoundError: If the workspace or the branch does not
                exist.
            ConflictError: If the workspace is dirty and neither
                `force` nor `commit_message` was provided.
        """
        ws_ref = self.workspace_manager.get_workspace(workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Workspace '{workspace_id}' was not found."
            )

        # `commit_message` is Optional in the schema. Use `getattr`
        # with a safe default so this facade remains compatible with
        # older schema revisions where the field is absent (a
        # deployment scenario in which the backend package and the
        # schema package are updated at different moments).
        commit_message = getattr(payload, "commit_message", None)

        await self.branch_manager.checkout_branch(
            workspace_id,
            branch_name=payload.branch_name,
            workspace_path=ws_ref.workspace_path,
            force=payload.force,
            commit_message=commit_message,
        )

        refreshed = await self.workspace_manager.refresh_workspace_status(
            workspace_id
        )

        self._audit(
            AuditEventType.OTHER,
            action="checkout_workspace_branch",
            message=(
                f"Checked out branch '{payload.branch_name}' in "
                f"workspace '{workspace_id}'."
                + (
                    " Pending changes were committed first."
                    if commit_message
                    else ""
                )
            ),
            payload={
                "workspace_id": workspace_id,
                "branch_name": payload.branch_name,
                "force": payload.force,
                "committed_pending_changes": bool(commit_message),
            },
            workspace_id=workspace_id,
            actor="user",
        )

        return WorkspaceResponse(
            workspace_id=refreshed.workspace_id,
            repository_id=refreshed.repository_id,
            current_branch=refreshed.current_branch,
            base_sha=refreshed.base_sha,
            head_sha=refreshed.head_sha,
            is_dirty=not refreshed.is_clean,
            created_at=refreshed.created_at,
        )

    # ------------------------------------------------------------------
    # 10. Internal response mappers (Git read-only operations)
    # ------------------------------------------------------------------

    @staticmethod
    def _to_commit_entry_response(
        commit: Any,
    ) -> CommitEntryResponse:
        """
        Map a `CommitRef` (or `CommitWithStats`) to the API response.

        The input is typed as `Any` rather than `CommitRef` to avoid
        an extra import in the facade's hot path. The attributes
        accessed here are stable members of `CommitRef` and are
        guaranteed to be present on every subclass.
        """
        return CommitEntryResponse(
            sha=commit.sha,
            message=commit.message,
            author_name=commit.author_name,
            author_email=commit.author_email,
            committed_at=commit.committed_at,
            parent_shas=tuple(commit.parent_shas),
        )

    @staticmethod
    def _to_commit_with_stats_response(
        commit: Any,
    ) -> CommitWithStatsResponse:
        """
        Map a `CommitWithStats` to the API response.

        See `_to_commit_entry_response` for the rationale behind the
        `Any` annotation.
        """
        return CommitWithStatsResponse(
            sha=commit.sha,
            message=commit.message,
            author_name=commit.author_name,
            author_email=commit.author_email,
            committed_at=commit.committed_at,
            parent_shas=tuple(commit.parent_shas),
            files_changed=int(getattr(commit, "files_changed", 0)),
            insertions=int(getattr(commit, "insertions", 0)),
            deletions=int(getattr(commit, "deletions", 0)),
        )

    @classmethod
    def _to_tree_node_response(
        cls,
        node: Any,
    ) -> TreeNodeResponse:
        """
        Recursively map a `TreeNode` to the API response.

        The recursion mirrors the structure of the input tree. The
        conversion is cheap because `TreeNode` is a frozen
        dataclass whose attributes are stable.
        """
        return TreeNodeResponse(
            name=node.name,
            path=node.path,
            type=node.type,
            size=node.size,
            children=tuple(
                cls._to_tree_node_response(child)
                for child in node.children
            ),
        )
