# backend/omweb/services/source_control_facade/facade.py
"""
The concrete ``SourceControlFacade`` class.

This module composes every mixin into the single class that the
original monolithic file defined. The composition is MRO-neutral:
no mixin overrides a method that another mixin defines, so the
order below is chosen for readability rather than correctness.

The ``__init__`` method and its inline comments are copied
VERBATIM from the pre-split ``source_control_facade.py``. The class
docstring, the parameter list, the attribute assignments, and the
final ``_load_connections()`` call are byte-for-byte identical.

For the full structural overview and file index, see ``README.md``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

# Re-export the entire import surface of the package so that
# ``__init__`` sees the same names the pre-split file had at its
# top level.
from ._imports import *  # noqa: F401,F403
from ._imports import logger

from ._connection_record import _ConnectionRecord
from .mixins import (
    AuditAndMappingMixin,
    AuditMixin,
    AuthMixin,
    ConnectionRegistryMixin,
    GitHistoryMixin,
    IssuesMixin,
    MergeConflictMixin,
    OperationsApprovalMixin,
    OperationsChangeRequestMixin,
    OperationsPushMixin,
    ProviderOrchestrationMixin,
    PullRequestsMixin,
    RepositoryInspectionMixin,
    ResolveRepoMixin,
    SettingsMixin,
    TagsReleasesMixin,
    WorkspaceDiscoveryBaseMixin,
    WorkspaceDiscoveryRefsMixin,
    WorkspaceLifecycleMixin,
    WorkspaceMaintenanceMixin,
    WorkspaceOperationsMixin,
)


class SourceControlFacade(
    ConnectionRegistryMixin,
    AuthMixin,
    ResolveRepoMixin,
    AuditMixin,
    ProviderOrchestrationMixin,
    RepositoryInspectionMixin,
    WorkspaceDiscoveryBaseMixin,
    WorkspaceDiscoveryRefsMixin,
    WorkspaceLifecycleMixin,
    WorkspaceMaintenanceMixin,
    WorkspaceOperationsMixin,
    OperationsApprovalMixin,
    OperationsPushMixin,
    OperationsChangeRequestMixin,
    AuditAndMappingMixin,
    GitHistoryMixin,
    PullRequestsMixin,
    IssuesMixin,
    MergeConflictMixin,
    TagsReleasesMixin,
    SettingsMixin,
):
    """Orchestration facade coordinating providers, git workspaces, approvals, and operations."""

    def __init__(
        self,
        registry: Optional[ProviderRegistry] = None,
        token_service: Optional[TokenService] = None,
        vault: Optional[CredentialVault] = None,
        policy_engine: Optional[PolicyEngine] = None,
        approval_gate: Optional[ApprovalGate] = None,
        operation_service: Optional[OperationService] = None,
        workspace_manager: Optional[GitWorkspaceManager] = None,
        diff_engine: Optional[GitDiffEngine] = None,
        push_manager: Optional[GitPushManager] = None,
        audit_logger: Optional[AuditLogger] = None,
        oauth_coordinator: Optional[OAuthFlowCoordinator] = None,
        base_workspace_dir: Optional[str | Path] = None,
        log_reader: Optional[GitLogReader] = None,
        branch_manager: Optional[GitBranchManager] = None,
        pr_service: Optional[GitHubPullRequestService] = None,
        reviews_service: Optional[GitHubReviewsService] = None,
        merge_manager: Optional[GitMergeManager] = None,
        conflict_manager: Optional[GitConflictManager] = None,
        tag_manager: Optional[GitTagManager] = None,
        release_service: Optional[GitHubReleaseService] = None,
    ) -> None:
        # Provider registry
        self.registry = (
            registry if registry is not None else get_default_registry()
        )
        register_builtin_providers(registry=self.registry)

        self.vault = vault if vault is not None else get_default_vault()
        self.token_service = (
            token_service
            if token_service is not None
            else get_default_token_service()
        )
        self.policy_engine = (
            policy_engine
            if policy_engine is not None
            else get_default_policy_engine()
        )
        self.approval_gate = (
            approval_gate
            if approval_gate is not None
            else get_default_approval_gate()
        )
        self.audit_logger = (
            audit_logger
            if audit_logger is not None
            else get_default_audit_logger()
        )

        # Centralized data directory for durable configs (keys, connections)
        # This dynamically resolves the root `backend` directory, avoiding `backend/backend`.
        # __file__ is `backend/omweb/services/source_control_facade.py`.
        backend_root = Path(__file__).resolve().parent.parent.parent.parent
        self._data_root = backend_root / "data" / "source_control"
        self._data_root.mkdir(parents=True, exist_ok=True)

        # Operation service (deferred import to avoid circular import)
        #
        # The import is wrapped in a try/except so the module loads
        # correctly under BOTH package layouts:
        #
        #   - `integrations.source_control.*`  (backend/ on sys.path)
        #   - `backend.integrations.source_control.*`  (project root)
        #
        # Every other module in this subsystem follows the same
        # pattern. A direct top-level import here would fail with
        # ModuleNotFoundError in one of the two layouts and prevent
        # the facade from loading at all.
        if operation_service is not None:
            self.operation_service = operation_service
        else:
            try:
                from integrations.source_control.operations.journal import (
                    FileOperationJournal,
                    get_default_operation_journal,
                    set_default_operation_journal,
                )
                from integrations.source_control.operations.service import (
                    get_default_operation_service,
                )
            except ImportError:
                from backend.integrations.source_control.operations.journal import (  # type: ignore[no-redef]
                    FileOperationJournal,
                    get_default_operation_journal,
                    set_default_operation_journal,
                )
                from backend.integrations.source_control.operations.service import (  # type: ignore[no-redef]
                    get_default_operation_service,
                )
            journal_path = self._data_root / "journal"
            journal_path.mkdir(parents=True, exist_ok=True)
            journal = get_default_operation_journal()
            if not isinstance(journal, FileOperationJournal):
                journal = FileOperationJournal(root=journal_path)
                set_default_operation_journal(journal)
            self.operation_service = get_default_operation_service()

        # Workspace root and path policy
        resolved_base = (
            Path(base_workspace_dir or os.getcwd()).resolve()
            / "workspaces"
            / "source_control"
        )
        resolved_base.mkdir(parents=True, exist_ok=True)
        self._workspace_root = resolved_base

        try:
            from integrations.source_control.git.path_policy import (
                WorkspacePathPolicy,
            )
        except ImportError:
            from backend.integrations.source_control.git.path_policy import (  # type: ignore[no-redef]
                WorkspacePathPolicy,
            )
        self._path_policy = WorkspacePathPolicy(root=resolved_base)

        # Git services MUST use the process-wide default managers
        # when no explicit dependency was injected. Otherwise the
        # facade and the agent tools each hold their own registry,
        # so a workspace created by the agent is invisible to the
        # facade (and vice versa). The symptom is a "workspace not
        # found" error on the HTTP endpoints even though the
        # operation exists and the workspace is on disk. The
        # `path_policy` argument on the individual managers is
        # ignored when the defaults are used — they already carry
        # the correct policy (including extra_roots for chat-scoped
        # workspaces).
        if workspace_manager is not None:
            self.workspace_manager = workspace_manager
        else:
            try:
                from integrations.source_control.git.workspace import (
                    get_default_workspace_manager,
                )
            except ImportError:
                from backend.integrations.source_control.git.workspace import (  # type: ignore[no-redef]
                    get_default_workspace_manager,
                )
            self.workspace_manager = get_default_workspace_manager()

        if diff_engine is not None:
            self.diff_engine = diff_engine
        else:
            try:
                from integrations.source_control.git.diff import (
                    get_default_diff_engine,
                )
            except ImportError:
                from backend.integrations.source_control.git.diff import (  # type: ignore[no-redef]
                    get_default_diff_engine,
                )
            self.diff_engine = get_default_diff_engine()

        if push_manager is not None:
            self.push_manager = push_manager
        else:
            try:
                from integrations.source_control.git.push import (
                    get_default_push_manager,
                )
            except ImportError:
                from backend.integrations.source_control.git.push import (  # type: ignore[no-redef]
                    get_default_push_manager,
                )
            self.push_manager = get_default_push_manager()

        # Git history reader. Used by the read-only browser endpoints
        # (commit history, file tree, historical file content). As with
        # the workspace / diff / push managers above, the process-wide
        # default is used when no explicit dependency was injected, so
        # that the facade sees the same workspaces the agent created.
        if log_reader is not None:
            self.log_reader = log_reader
        else:
            self.log_reader = get_default_log_reader()

        # Local branch manager. Used by the checkout endpoint to switch
        # the workspace between existing branches. This is a local-only
        # operation and does not touch the remote.
        if branch_manager is not None:
            self.branch_manager = branch_manager
        else:
            self.branch_manager = get_default_branch_manager()

        # Pull request services. Both are GitHub-only in this phase
        # and are instantiated lazily by `_get_github_pr_service` /
        # `_get_github_reviews_service` on first use, so a deployment
        # that never touches pull requests pays no construction cost.
        # Explicit injection is supported for tests and for custom
        # Enterprise-instance deployments.
        self._pr_service: Optional[GitHubPullRequestService] = pr_service
        self._reviews_service: Optional[GitHubReviewsService] = reviews_service
        self._issue_service: Optional[GitHubIssueService] = None

        # Merge / rebase / conflict-resolution managers. Both are
        # local-only (no remote calls) and use the process-wide
        # defaults so they see the same workspaces the workspace
        # manager and the log reader see.
        self.merge_manager: GitMergeManager = (
            merge_manager
            if merge_manager is not None
            else get_default_merge_manager()
        )
        self.conflict_manager: GitConflictManager = (
            conflict_manager
            if conflict_manager is not None
            else get_default_conflict_manager()
        )

        # Tag manager (local) and release service (GitHub-only).
        # Same lazy-init strategy as the PR / issue services: the
        # release service is only constructed on first use, so a
        # deployment that never touches releases pays no cost.
        self.tag_manager: GitTagManager = (
            tag_manager
            if tag_manager is not None
            else get_default_tag_manager()
        )
        self._release_service: Optional[GitHubReleaseService] = (
            release_service
        )

        # OAuth
        self.oauth_coordinator = oauth_coordinator or OAuthFlowCoordinator()

        # Register OAuth providers for all available adapters
        self._register_default_oauth_providers()

        # Optional reference to the Managed GitHub App + Device Flow
        # orchestrator (`SourceControlAuthService`). When present, the
        # facade uses it to:
        #
        #   - Compute `managed_ready` / `byoa_ready` for
        #     `list_providers`.
        #   - Reject `begin_connection` when the auth subsystem or
        #     the BYOA source is disabled in settings.
        #   - Expose the service to the HTTP router through
        #     `get_auth_service()` so the auth endpoints do not
        #     need a second dependency.
        #
        # It is set explicitly after construction via
        # `set_auth_service(...)` because the auth service itself
        # requires a facade reference (to read/write connections),
        # so a constructor parameter would create an unavoidable
        # cycle. When None, the facade degrades to its historical
        # behavior: `list_providers` reports `managed_ready=False`
        # and `byoa_ready=False`, and `begin_connection` performs
        # only the historical credential check.
        self._auth_service: Optional[Any] = None

        # Facade-private connection registry. This is NOT a secret
        # store: only identifiers and timestamps are kept here.
        self._connections: Dict[str, _ConnectionRecord] = {}
        # Track the file mtime of the on-disk connections index so
        # that `_get_connection` can detect changes written by
        # another process (multi-worker deployment) or by a
        # reloaded module instance (double import). Without this
        # the in-memory dict would silently diverge from disk and
        # the API would report stale connection state forever.
        self._connections_mtime_ns: int = 0
        # Track provider-set combinations already warned about, so
        # that `_default_provider_id` emits its "multiple
        # providers are connected" warning at most once per
        # combination instead of on every call.
        #
        # Without this guard the warning fires on every request
        # that omits `provider` while two or more non-GitHub
        # providers are connected. At production request rates
        # that produces tens of thousands of identical log lines
        # per hour, drowning out real warnings and bloating the
        # log file. See `_default_provider_id` for the full
        # rationale.
        #
        # The accessor in `_default_provider_id` uses
        # `__dict__.setdefault` so instances built via
        # `object.__new__` (as some tests do) work without any
        # extra changes.
        self._warned_provider_sets: set[frozenset[str]] = set()
        self._load_connections()
