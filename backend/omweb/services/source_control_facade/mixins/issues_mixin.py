# backend/omweb/services/source_control_facade/mixins/issues_mixin.py
"""
GitHub issue operations, plus their mappers.

Covers Sections 13 and 14 of the original module:

    - list_issues
    - get_issue
    - create_issue
    - update_issue_state
    - list_issue_comments
    - create_issue_comment

plus the internal helpers:

    - _get_github_issue_service
    - _to_issue_response
    - _to_issue_thread_response

Every method body, docstring, and inline comment is copied
verbatim from the pre-split ``source_control_facade.py``.

Attributes consumed from the concrete facade's ``__init__``:

    - self.registry
    - self._issue_service
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403


class IssuesMixin:
    """GitHub issue operations."""

    # ------------------------------------------------------------------
    # 13. Issue operations (GitHub-only in this phase)
    # ------------------------------------------------------------------
    #
    # These methods delegate to `GitHubIssueService`. Only GitHub is
    # wired today; the GitLab and Bitbucket adapters do not expose
    # the issue endpoints through the facade yet. A non-GitHub
    # provider raises `UnsupportedCapabilityError` so the UI can
    # present a clear message instead of a raw 500.
    #
    # Unlike pull requests, issues are NOT policy-gated: creating an
    # issue or commenting on one does not touch code, branches, or
    # the repository's contents. All write operations are still
    # audited (see `_audit` calls below) so an operator can review
    # the trail of what the user did.

    async def list_issues(
        self,
        repository_id: str,
        *,
        provider: Optional[str] = None,
        state: str = "open",
        labels: Optional[Sequence[str]] = None,
        page: int = 1,
        page_size: int = 30,
    ) -> IssueListResponse:
        """List issues for a repository.

        Pull requests are filtered out by the underlying service;
        the response contains only real issues. Pass ``state="all"``
        to include both open and closed issues.

        Args:
            repository_id: Repository identifier (ID or `owner/repo`).
            provider: Optional provider override. Defaults to the
                connected provider, which is GitHub today.
            state: ``"open"``, ``"closed"``, or ``"all"``.
            labels: Optional label filter. Empty/None means no filter.
            page: 1-based page number.
            page_size: Page size, capped by the service at 100.
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_issue_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        issues = await service.list_issues(
            repo=repo,
            token=token,
            state=state,
            labels=labels,
            page=page,
            page_size=page_size,
        )

        items = [
            self._to_issue_response(
                issue,
                provider_id=provider_id,
                repository_id=repository_id,
            )
            for issue in issues
        ]
        return IssueListResponse(
            items=tuple(items),
            total=len(items),
            state=state.lower(),
        )

    async def get_issue(
        self,
        repository_id: str,
        number: str,
        *,
        provider: Optional[str] = None,
    ) -> IssueResponse:
        """Fetch a single issue by its number."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_issue_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            number_int = int(str(number).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "Issue number must be an integer string.",
                details={"number": number},
            )

        issue = await service.get_issue(
            repo=repo, number=number_int, token=token
        )
        return self._to_issue_response(
            issue,
            provider_id=provider_id,
            repository_id=repository_id,
        )

    async def create_issue(
        self,
        payload: CreateIssueRequest,
    ) -> IssueResponse:
        """Create a new issue on the remote.

        The title and body are redacted before the request is sent,
        so a token accidentally pasted into an issue description
        never leaves the process in cleartext.
        """
        provider_id = (
            ProviderId(payload.provider.strip().lower())
            if payload.provider
            else self._default_provider_id()
        )
        service = self._get_github_issue_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, payload.repository_id, provider_id, token
        )

        issue = await service.create_issue(
            repo=repo,
            title=redact_text(payload.title),
            body=redact_text(payload.body or ""),
            labels=payload.labels,
            assignees=payload.assignees,
            token=token,
        )

        self._audit(
            AuditEventType.OTHER,
            action="create_issue",
            message=f"Created issue #{issue.number}.",
            payload={
                "number": issue.number,
                "web_url": redact_url(issue.web_url or ""),
                "labels": list(payload.labels),
            },
            repository_id=payload.repository_id,
            provider=provider_id.value,
            actor="user",
        )

        return self._to_issue_response(
            issue,
            provider_id=provider_id,
            repository_id=payload.repository_id,
        )

    async def update_issue_state(
        self,
        repository_id: str,
        number: str,
        payload: UpdateIssueStateRequest,
        *,
        provider: Optional[str] = None,
    ) -> IssueResponse:
        """Change an issue's state (close or reopen)."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_issue_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            number_int = int(str(number).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "Issue number must be an integer string.",
                details={"number": number},
            )

        issue = await service.update_issue_state(
            repo=repo,
            number=number_int,
            state=payload.state,
            state_reason=payload.state_reason,
            token=token,
        )

        self._audit(
            AuditEventType.OTHER,
            action="update_issue_state",
            message=(
                f"Updated issue #{number_int} state to "
                f"'{payload.state}'."
            ),
            payload={
                "number": number_int,
                "state": payload.state,
                "state_reason": payload.state_reason,
            },
            repository_id=repository_id,
            provider=provider_id.value,
            actor="user",
        )

        return self._to_issue_response(
            issue,
            provider_id=provider_id,
            repository_id=repository_id,
        )

    async def list_issue_comments(
        self,
        repository_id: str,
        number: str,
        *,
        provider: Optional[str] = None,
    ) -> Sequence[IssueCommentResponse]:
        """List the comments on an issue, oldest first."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_issue_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            number_int = int(str(number).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "Issue number must be an integer string.",
                details={"number": number},
            )

        comments = await service.list_comments(
            repo=repo, number=number_int, token=token
        )
        return tuple(
            self._to_issue_thread_response(c) for c in comments
        )

    async def create_issue_comment(
        self,
        repository_id: str,
        number: str,
        payload: CreateIssueCommentRequest,
        *,
        provider: Optional[str] = None,
    ) -> IssueCommentResponse:
        """Add a comment to an existing issue."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_issue_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            number_int = int(str(number).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "Issue number must be an integer string.",
                details={"number": number},
            )

        comment = await service.create_comment(
            repo=repo,
            number=number_int,
            body=redact_text(payload.body),
            token=token,
        )

        self._audit(
            AuditEventType.OTHER,
            action="create_issue_comment",
            message=f"Added comment on issue #{number_int}.",
            payload={
                "number": number_int,
                "comment_id": comment.comment_id,
            },
            repository_id=repository_id,
            provider=provider_id.value,
            actor="user",
        )

        return self._to_issue_thread_response(comment)

    # ------------------------------------------------------------------
    # 14. Internal helpers for issues
    # ------------------------------------------------------------------

    def _get_github_issue_service(
        self, provider_id: ProviderId
    ) -> GitHubIssueService:
        """Return the issue service for a provider, or raise.

        Only GitHub is wired today. Other providers raise
        `UnsupportedCapabilityError` so the UI can surface a
        capability message instead of a raw 500.
        """
        if provider_id != ProviderId.GITHUB:
            raise UnsupportedCapabilityError(
                "Issue operations are only supported for GitHub.",
                details={"provider": provider_id.value},
            )
        if self._issue_service is None:
            self._issue_service = GitHubIssueService()
        return self._issue_service

    @staticmethod
    def _to_issue_response(
        issue: Any,
        *,
        provider_id: ProviderId,
        repository_id: str,
    ) -> IssueResponse:
        """Map an `IssueRef` to an `IssueResponse`.

        The `IssueRef` dataclass does not carry the provider or the
        repository id, so the two are passed in by the caller. The
        `web_url` field is required by the schema (not Optional) but
        the dataclass carries it as Optional; a missing URL becomes
        an empty string rather than a schema violation.
        """
        return IssueResponse(
            provider=(
                provider_id.value
                if isinstance(provider_id, ProviderId)
                else str(provider_id)
            ),
            repository_id=repository_id,
            number=str(issue.number),
            web_url=issue.web_url or "",
            state=issue.state,
            title=issue.title,
            body=issue.body,
            author_login=issue.author_login,
            labels=tuple(issue.labels),
            comments_count=int(issue.comments_count),
            is_pull_request=bool(issue.is_pull_request),
            state_reason=issue.state_reason,
            created_at=issue.created_at,
            updated_at=issue.updated_at,
            closed_at=issue.closed_at,
        )

    @staticmethod
    def _to_issue_thread_response(
        comment: Any,
    ) -> IssueCommentResponse:
        """Map an `IssueCommentRef` (from `issues.py`) to the API response.

        NOTE on naming:
            There is already a `_to_issue_comment_response` method
            on this class that maps the PR-side `IssueCommentRef`
            (from `reviews.py`) to a `PullRequestCommentResponse`.
            The two dataclasses share a name but live in different
            modules and produce different response types. This
            helper is deliberately named `_to_issue_thread_response`
            to avoid collision and to convey that it is the
            issue-side (conversation thread) mapper.
        """
        return IssueCommentResponse(
            comment_id=str(comment.comment_id),
            body=comment.body,
            author_login=comment.author_login,
            created_at=comment.created_at,
            updated_at=comment.updated_at,
        )
