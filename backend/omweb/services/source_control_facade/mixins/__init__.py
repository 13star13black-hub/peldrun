# backend/omweb/services/source_control_facade/mixins/__init__.py
"""
Mixin classes that compose ``SourceControlFacade``.

Each mixin owns a coherent slice of the original monolithic class:
methods in one module share the same design concerns (for example
"connection registry", "audit", "Git read-only operations"). The
concrete class in ``..facade`` simply inherits from all of them in
the correct order.

This split is purely mechanical: every method body, docstring, and
inline comment is copied verbatim from the original file. No
behaviour is changed, added, or removed by the split.

Import surface contract
-----------------------
Every mixin re-exports the full import surface of ``.._imports``
via ``from .._imports import *``. This is the same set of names
that the pre-split monolithic module had at its top level (both
``backend.integrations...`` and ``integrations...`` layout
fallbacks are preserved by ``_imports``). Because every mixin sees
the exact same names, no mixin has to duplicate the try/except
import blocks that ``_imports`` already centralises.

Order of composition
--------------------
The order in which ``SourceControlFacade`` inherits from these
mixins is chosen so that no method is shadowed. Since the original
class had no name collisions between its own methods, any order
preserves the original behaviour; ``..facade`` picks a stable,
readable order and documents it there.
"""

from .audit_and_mapping_mixin import AuditAndMappingMixin
from .audit_mixin import AuditMixin
from .auth_mixin import AuthMixin
from .connection_registry_mixin import ConnectionRegistryMixin
from .git_history_mixin import GitHistoryMixin
from .issues_mixin import IssuesMixin
from .merge_conflict_mixin import MergeConflictMixin
from .operations_approval_mixin import OperationsApprovalMixin
from .operations_change_request_mixin import OperationsChangeRequestMixin
from .operations_push_mixin import OperationsPushMixin
from .provider_orchestration_mixin import ProviderOrchestrationMixin
from .pull_requests_mixin import PullRequestsMixin
from .repository_inspection_mixin import RepositoryInspectionMixin
from .resolve_repo_mixin import ResolveRepoMixin
from .settings_mixin import SettingsMixin
from .tags_releases_mixin import TagsReleasesMixin
from .workspace_discovery_base_mixin import WorkspaceDiscoveryBaseMixin
from .workspace_discovery_refs_mixin import WorkspaceDiscoveryRefsMixin
from .workspace_lifecycle_mixin import WorkspaceLifecycleMixin
from .workspace_maintenance_mixin import WorkspaceMaintenanceMixin
from .workspace_operations_mixin import WorkspaceOperationsMixin

__all__ = [
    "AuditAndMappingMixin",
    "AuditMixin",
    "AuthMixin",
    "ConnectionRegistryMixin",
    "GitHistoryMixin",
    "IssuesMixin",
    "MergeConflictMixin",
    "OperationsApprovalMixin",
    "OperationsChangeRequestMixin",
    "OperationsPushMixin",
    "ProviderOrchestrationMixin",
    "PullRequestsMixin",
    "RepositoryInspectionMixin",
    "ResolveRepoMixin",
    "SettingsMixin",
    "TagsReleasesMixin",
    "WorkspaceDiscoveryBaseMixin",
    "WorkspaceDiscoveryRefsMixin",
    "WorkspaceLifecycleMixin",
    "WorkspaceMaintenanceMixin",
    "WorkspaceOperationsMixin",
]
