# backend/omweb/services/source_control_facade/_imports.py
"""
Import surface for the Source Control facade package.

This module centralises every external import that the original
monolithic ``source_control_facade.py`` performed at module load
time. Each consumer module (``facade.py`` and every mixin) does
``from .._imports import *`` to obtain the exact same set of names
that the original module exposed at its top level.

The dual-path ``try/except ImportError`` blocks are preserved
verbatim so that the package loads correctly under BOTH deployment
layouts that the original supported:

    - ``integrations.source_control.*``  (backend/ on sys.path)
    - ``backend.integrations.source_control.*``  (project root)

The logger object is bound to the ORIGINAL module path (the parent
package of this file) rather than to this file's own ``__name__``.
Doing so preserves the exact logger name that the pre-split module
would have produced, so existing logging configuration — filters,
handlers, and levels keyed on ``...source_control_facade`` — keeps
applying unchanged.
"""

from __future__ import annotations

import builtins
import json
import logging
import os
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence

# Resilient imports for source control integration components
try:
    from integrations.source_control import (
        ApprovalGate,
        ApprovalTicket,
        AuditLogger,
        BranchRef,
        ChangeRequestRef,
        CheckSummaryRef,
        CredentialVault,
        DiffSummary,
        FileDiff,
        GitDiffEngine,
        GitPushManager,
        GitWorkspaceManager,
        OperationRecord,
        OperationService,
        OperationStatus,
        PolicyEngine,
        ProviderAccount,
        ProviderCapabilities,
        ProviderId,
        ProviderRegistry,
        PushResult,
        RepositoryRef,
        SourceControlError,
        TokenService,
        get_default_approval_gate,
        get_default_audit_logger,
        get_default_policy_engine,
        get_default_registry,
        get_default_token_service,
        get_default_vault,
        is_protected_branch,
        is_workflow_path,
        redact_text,
        redact_url,
        register_builtin_providers,
        validate_branch_name,
    )
    from integrations.source_control.errors import (
        AuthDisabledError,
        AuthRequiredError,
        AuthSourceDisabledError,
        NotFoundError,
        PermissionDeniedError,
        RemoteStateChangedError,
        ValidationError,
    )
    from integrations.source_control.security.audit import (
        AuditEventType,
        AuditSeverity,
    )
    from integrations.source_control.security.oauth_flow import (
        OAuthFlowCoordinator,
        OAuthProviderCallbacks,
    )
    from integrations.source_control.security.policy_engine import (
        PolicyResolutionContext,
    )
    from integrations.source_control.schemas import (
        ActionSuccessResponse,
        ApprovalTicketResponse,
        ApproveOperationRequest,
        AuditLogEntryResponse,
        BranchResponse,
        ChangeRequestResponse,
        CheckRunResponse,
        CheckSummaryResponse,
        ConnectBeginRequest,
        ConnectBeginResponse,
        ConnectionStatusResponse,
        CreateBranchRequest,
        CreateChangeRequestPayload,
        CreateOperationRequest,
        CreateWorkspaceRequest,
        DiffSummaryResponse,
        DisconnectRequest,
        FileDiffResponse,
        FileReadResponse,
        OperationEventResponse,
        OperationResponse,
        ProviderCapabilitiesResponse,
        ProviderDescriptorResponse,
        PushBranchRequest,
        PushBranchResponse,
        RejectOperationRequest,
        RepositoryResponse,
        RunChecksRequest,
        SaveProviderConfigRequest,
        ValidateConnectionRequest,
        WorkspaceResponse,
    )
except ImportError:
    # Fallback for the case where the package is imported via the
    # absolute `backend.integrations...` path instead of the relative
    # one. Every import below MUST use the `backend.integrations`
    # prefix; the previous version of this block repeated the
    # `integrations.source_control` prefix from the try block, which
    # made the fallback fail with the SAME ModuleNotFoundError that
    # the try block had just raised. Any deployment that does not
    # add `backend/` to `sys.path` (the common case) would then
    # crash at startup because the facade module could not load.
    from backend.integrations.source_control import (
        ApprovalGate,
        ApprovalTicket,
        AuditLogger,
        BranchRef,
        ChangeRequestRef,
        CheckSummaryRef,
        CredentialVault,
        DiffSummary,
        FileDiff,
        GitDiffEngine,
        GitPushManager,
        GitWorkspaceManager,
        OperationRecord,
        OperationService,
        OperationStatus,
        PolicyEngine,
        ProviderAccount,
        ProviderCapabilities,
        ProviderId,
        ProviderRegistry,
        PushResult,
        RepositoryRef,
        SourceControlError,
        TokenService,
        get_default_approval_gate,
        get_default_audit_logger,
        get_default_policy_engine,
        get_default_registry,
        get_default_token_service,
        get_default_vault,
        is_protected_branch,
        is_workflow_path,
        redact_text,
        redact_url,
        register_builtin_providers,
        validate_branch_name,
    )
    from backend.integrations.source_control.errors import (
        AuthDisabledError,
        AuthRequiredError,
        AuthSourceDisabledError,
        NotFoundError,
        PermissionDeniedError,
        RemoteStateChangedError,
        UnsupportedCapabilityError,
        ValidationError,
    )
    from backend.integrations.source_control.providers.github.pull_requests import (
        GitHubPullRequestService,
    )
    from backend.integrations.source_control.providers.github.reviews import (
        GitHubReviewsService,
    )
    from backend.integrations.source_control.security.audit import (
        AuditEventType,
        AuditSeverity,
    )
    from backend.integrations.source_control.security.oauth_flow import (
        OAuthFlowCoordinator,
        OAuthProviderCallbacks,
    )
    from backend.integrations.source_control.security.policy_engine import (
        PolicyResolutionContext,
    )
    from backend.integrations.source_control.schemas import (
        ActionSuccessResponse,
        ApprovalTicketResponse,
        ApproveOperationRequest,
        AuditLogEntryResponse,
        BranchResponse,
        ChangeRequestResponse,
        CheckRunResponse,
        CheckSummaryResponse,
        ConnectBeginRequest,
        ConnectBeginResponse,
        ConnectionStatusResponse,
        CreateBranchRequest,
        CreateChangeRequestPayload,
        CreateOperationRequest,
        CreateWorkspaceRequest,
        DiffSummaryResponse,
        DisconnectRequest,
        FileDiffResponse,
        FileReadResponse,
        OperationEventResponse,
        OperationResponse,
        ProviderCapabilitiesResponse,
        ProviderDescriptorResponse,
        PushBranchRequest,
        PushBranchResponse,
        RejectOperationRequest,
        RepositoryResponse,
        RunChecksRequest,
        SaveProviderConfigRequest,
        ValidateConnectionRequest,
        WorkspaceResponse,
    )


# Git history reader + branch manager + the response schemas they
# need. Imported defensively because the Git history feature is
# rolled out incrementally: older deployments may not yet have the
# modules below, and a hard top-level import would prevent the
# facade from loading at all. The fallback path mirrors the
# `backend.integrations.*` prefix used by other modules in the
# subsystem.
try:
    from integrations.source_control.git.log import (
        GitLogReader,
        get_default_log_reader,
    )
    from integrations.source_control.git.branch import (
        GitBranchManager,
        get_default_branch_manager,
    )
    from integrations.source_control.schemas.requests import (
        CheckoutBranchRequest,
    )
    from integrations.source_control.schemas.responses import (
        CommitEntryResponse,
        CommitWithStatsResponse,
        FileContentAtRefResponse,
        TreeNodeResponse,
    )
except ImportError:
    from backend.integrations.source_control.git.log import (  # type: ignore[no-redef]
        GitLogReader,
        get_default_log_reader,
    )
    from backend.integrations.source_control.git.branch import (  # type: ignore[no-redef]
        GitBranchManager,
        get_default_branch_manager,
    )
    from backend.integrations.source_control.schemas.requests import (  # type: ignore[no-redef]
        CheckoutBranchRequest,
    )
    from backend.integrations.source_control.schemas.responses import (  # type: ignore[no-redef]
        CommitEntryResponse,
        CommitWithStatsResponse,
        FileContentAtRefResponse,
        TreeNodeResponse,
    )


# Pull request schemas and services — Phase 2 additions.
#
# Why a separate try/except block and not a modification of the
# existing imports above:
#
#   The main imports at the top of the module have two paths (a
#   relative `from integrations...` try and an absolute
#   `from backend.integrations...` fallback). Depending on how the
#   module is imported, EITHER path may succeed. If we added the
#   new PR imports into only one of them, the other path would
#   silently shadow them and produce `NameError: GitHubPullRequestService`
#   at the first PR call. By adding a self-contained try/except
#   block that is independent of the earlier ones, the new names
#   are guaranteed to resolve on every code path — regardless of
#   which of the earlier blocks succeeded.
try:
    from integrations.source_control.domain.enums import (
        ChangeRequestState,
    )
    from integrations.source_control.errors import (
        UnsupportedCapabilityError,
    )
    from integrations.source_control.providers.github.pull_requests import (
        GitHubPullRequestService,
    )
    from integrations.source_control.providers.github.reviews import (
        GitHubReviewsService,
    )
    from integrations.source_control.schemas import (
        CreatePullRequestCommentRequest,
        CreatePullRequestRequest,
        MergePullRequestRequest,
        MergePullRequestResponse,
        PullRequestCommentResponse,
        PullRequestListResponse,
        PullRequestResponse,
        PullRequestReviewResponse,
        SubmitPullRequestReviewRequest,
    )
except ImportError:
    from backend.integrations.source_control.domain.enums import (  # type: ignore[no-redef]
        ChangeRequestState,
    )
    from backend.integrations.source_control.errors import (  # type: ignore[no-redef]
        UnsupportedCapabilityError,
    )
    from backend.integrations.source_control.providers.github.pull_requests import (  # type: ignore[no-redef]
        GitHubPullRequestService,
    )
    from backend.integrations.source_control.providers.github.reviews import (  # type: ignore[no-redef]
        GitHubReviewsService,
    )
    from backend.integrations.source_control.schemas import (  # type: ignore[no-redef]
        CreatePullRequestCommentRequest,
        CreatePullRequestRequest,
        MergePullRequestRequest,
        MergePullRequestResponse,
        PullRequestCommentResponse,
        PullRequestListResponse,
        PullRequestResponse,
        PullRequestReviewResponse,
        SubmitPullRequestReviewRequest,
    )


# Issue schemas and service — Phase 3 additions. Self-contained
# try/except for the same reason the PR block above is: the module
# has two import paths, and adding the names to only one would
# break the other with NameError at the first issue call.
try:
    from integrations.source_control.providers.github.issues import (
        GitHubIssueService,
    )
    from integrations.source_control.schemas import (
        CreateIssueCommentRequest,
        CreateIssueRequest,
        IssueCommentResponse,
        IssueListResponse,
        IssueResponse,
        UpdateIssueStateRequest,
    )
except ImportError:
    from backend.integrations.source_control.providers.github.issues import (  # type: ignore[no-redef]
        GitHubIssueService,
    )
    from backend.integrations.source_control.schemas import (  # type: ignore[no-redef]
        CreateIssueCommentRequest,
        CreateIssueRequest,
        IssueCommentResponse,
        IssueListResponse,
        IssueResponse,
        UpdateIssueStateRequest,
    )


# Merge / rebase / conflict-resolution services and schemas — Phase 4
# additions. Self-contained try/except for the same reason the earlier
# blocks are: the module has two import paths, and adding the names to
# only one would break the other with NameError at the first call.
try:
    from integrations.source_control.git.merge import (
        GitMergeManager,
        MergeOutcome,
        get_default_merge_manager,
    )
    from integrations.source_control.git.conflict import (
        ConflictEntry,
        GitConflictManager,
        OperationState,
        get_default_conflict_manager,
    )
    from integrations.source_control.schemas import (
        ConflictFileResponse,
        ConflictListResponse,
        MergeBranchesRequest,
        MergeOperationResponse,
        RebaseBranchRequest,
        ResolveConflictsRequest,
        ResolveConflictsResponse,
    )
except ImportError:
    from backend.integrations.source_control.git.merge import (  # type: ignore[no-redef]
        GitMergeManager,
        MergeOutcome,
        get_default_merge_manager,
    )
    from backend.integrations.source_control.git.conflict import (  # type: ignore[no-redef]
        ConflictEntry,
        GitConflictManager,
        OperationState,
        get_default_conflict_manager,
    )
    from backend.integrations.source_control.schemas import (  # type: ignore[no-redef]
        ConflictFileResponse,
        ConflictListResponse,
        MergeBranchesRequest,
        MergeOperationResponse,
        RebaseBranchRequest,
        ResolveConflictsRequest,
        ResolveConflictsResponse,
    )


# Tag manager, release service, and their schemas — Phase 5 additions.
# Self-contained try/except for the same reason all the earlier blocks
# are: the module has two import paths, and adding the names to only
# one would break the other with NameError at the first tag call.
try:
    from integrations.source_control.git.tag import (
        GitTagManager,
        TagRef,
        get_default_tag_manager,
    )
    from integrations.source_control.providers.github.releases import (
        GitHubReleaseService,
        ReleaseRef,
    )
    from integrations.source_control.schemas import (
        CreateReleaseRequest,
        CreateTagRequest,
        ReleaseListResponse,
        ReleaseResponse,
        SourceControlSettingsResponse,
        TagListResponse,
        TagResponse,
        UpdateSourceControlSettingsRequest,
    )
except ImportError:
    from backend.integrations.source_control.git.tag import (  # type: ignore[no-redef]
        GitTagManager,
        TagRef,
        get_default_tag_manager,
    )
    from backend.integrations.source_control.providers.github.releases import (  # type: ignore[no-redef]
        GitHubReleaseService,
        ReleaseRef,
    )
    from backend.integrations.source_control.schemas import (  # type: ignore[no-redef]
        CreateReleaseRequest,
        CreateTagRequest,
        ReleaseListResponse,
        ReleaseResponse,
        SourceControlSettingsResponse,
        TagListResponse,
        TagResponse,
        UpdateSourceControlSettingsRequest,
    )


# The logger name is derived from the parent package rather than
# this module's own ``__name__``. The pre-split module called
# ``logging.getLogger(__name__)`` from
# ``.../source_control_facade.py``, producing a logger named after
# the parent package; doing the same here preserves that exact
# logger name so existing logging configuration continues to apply
# without any deployment-side changes.
logger = logging.getLogger(__name__.rsplit(".", 1)[0])
