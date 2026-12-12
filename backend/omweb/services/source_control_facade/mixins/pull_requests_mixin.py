# backend/omweb/services/source_control_facade/mixins/pull_requests_mixin.py
"""
GitHub pull-request and review operations, plus their mappers.

Covers Sections 11 and 12 of the original module:

    - list_pull_requests
    - get_pull_request
    - create_pull_request
    - merge_pull_request
    - submit_pr_review
    - create_pr_comment
    - list_pr_reviews_and_comments

plus the internal helpers:

    - _get_github_pr_service
    - _get_github_reviews_service
    - _to_pull_request_response
    - _to_review_response
    - _to_review_comment_response
    - _to_issue_comment_response (PR-side, distinct from the
      issue-side mapper in the issues mixin)

Every method body, docstring, and inline comment is copied
verbatim from the pre-split ``source_control_facade.py``.

Attributes consumed from the concrete facade's ``__init__``:

    - self.registry
    - self.policy_engine
    - self._pr_service
    - self._reviews_service
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403

from .._constants import _PR_CAPABLE_PROVIDERS


class PullRequestsMixin:
    """GitHub pull-request and review operations."""

    # ------------------------------------------------------------------
    # 11. Pull request operations (GitHub-only in this phase)
    # ------------------------------------------------------------------
    #
    # These methods delegate to `GitHubPullRequestService` and
    # `GitHubReviewsService`. Only GitHub is currently supported;
    # GitLab and Bitbucket adapters do not expose the same merge /
    # review endpoints through the facade yet. Calls with a
    # non-GitHub provider raise `UnsupportedCapabilityError` so the
    # UI can present a clear message instead of a raw 500.

    async def list_pull_requests(
        self,
        repository_id: str,
        *,
        provider: Optional[str] = None,
        state: Optional[str] = None,
        source_branch: Optional[str] = None,
        target_branch: Optional[str] = None,
        page: int = 1,
        page_size: int = 30,
    ) -> PullRequestListResponse:
        """List pull requests for a repository.

        The `state` filter is passed through to the provider as-is;
        GitHub supports `open`, `closed`, `merged`, and `all`. The
        service applies a client-side filter so the returned set
        matches the requested state exactly, rather than GitHub's
        coarser server-side classification.
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_pr_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        # `all` is a valid filter at the GitHub API level but is NOT
        # a member of `ChangeRequestState` (which only models the
        # states of an individual PR). Map it to `None` so the
        # service falls back to its default `state=all` query and the
        # client-side filter is skipped entirely. Without this
        # special case, `?state=all` — a natural thing for the UI to
        # send when the user clicks the "All" filter — produced a
        # 422 and the request never reached the service.
        state_enum: Optional[ChangeRequestState] = None
        if state and state.strip().lower() != "all":
            try:
                state_enum = ChangeRequestState(state.strip().lower())
            except ValueError:
                raise ValidationError(
                    f"Unknown PR state '{state}'. "
                    "Valid values are: open, closed, merged, draft, all.",
                    details={"state": state},
                )

        prs = await service.list_pull_requests(
            repo=repo,
            token=token,
            state=state_enum,
            source_branch=source_branch,
            target_branch=target_branch,
            page=page,
            page_size=page_size,
        )

        items = [self._to_pull_request_response(pr) for pr in prs]
        # The response echoes back the requested state filter, not
        # the internal enum. When the caller passes `state="all"`,
        # `state_enum` is intentionally None (there is no "all"
        # member in ChangeRequestState), but the response must
        # still say "all" so the UI can display the active filter
        # correctly. Falling back to the raw input also handles the
        # `state=None` case (returns "open", the natural default).
        response_state = (
            state.strip().lower() if state else "open"
        )
        return PullRequestListResponse(
            items=tuple(items),
            total=len(items),
            state=response_state,
        )

    async def get_pull_request(
        self,
        repository_id: str,
        number: str,
        *,
        provider: Optional[str] = None,
    ) -> PullRequestResponse:
        """Fetch a single pull request by its number."""
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_pr_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )
        pr = await service.get_pull_request(
            repo=repo, number_or_iid=number, token=token
        )
        return self._to_pull_request_response(pr)

    async def create_pull_request(
        self,
        payload: CreatePullRequestRequest,
    ) -> PullRequestResponse:
        """Create a new pull request on the remote.

        The policy engine is consulted before the request is sent:
        the `create_change_request` operation kind is subject to a
        per-repository policy, and a denial surfaces here rather
        than after the PR has been created.
        """
        provider_id = (
            ProviderId(payload.provider.strip().lower())
            if payload.provider
            else self._default_provider_id()
        )
        service = self._get_github_pr_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, payload.repository_id, provider_id, token
        )

        policy_ctx = PolicyResolutionContext(
            operation="create_change_request",
            provider=provider_id,
            repository=repo,
            target_branch=payload.target_branch,
            source_branch=payload.source_branch,
            actor="user",
        )
        self.policy_engine.require(policy_ctx)

        pr = await service.create_pull_request(
            repo=repo,
            source_branch=payload.source_branch,
            target_branch=payload.target_branch,
            title=redact_text(payload.title),
            body=redact_text(payload.body or ""),
            draft=payload.draft,
            token=token,
        )

        self._audit(
            AuditEventType.CHANGE_REQUEST_CREATE,
            action="create_pull_request",
            message=f"Created PR #{pr.number_or_iid}.",
            payload={
                "number": pr.number_or_iid,
                "web_url": redact_url(pr.web_url),
                "draft": payload.draft,
            },
            repository_id=payload.repository_id,
            provider=provider_id.value,
            actor="user",
        )

        return self._to_pull_request_response(pr)

    async def merge_pull_request(
        self,
        repository_id: str,
        number: str,
        payload: MergePullRequestRequest,
        *,
        provider: Optional[str] = None,
    ) -> MergePullRequestResponse:
        """Merge an open pull request.

        The policy engine is consulted before the merge is sent:
        merging is a destructive remote write and MUST pass the
        `merge_change_request` policy. A denial surfaces as a
        `PolicyDeniedError` before any state on the remote changes.
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        service = self._get_github_pr_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            number_int = int(str(number).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "PR number must be an integer string.",
                details={"number": number},
            )

        policy_ctx = PolicyResolutionContext(
            operation="merge_change_request",
            provider=provider_id,
            repository=repo,
            actor="user",
        )
        self.policy_engine.require(policy_ctx)

        result = await service.merge_pull_request(
            repo=repo,
            number=number_int,
            merge_method=payload.merge_method,
            commit_title=payload.commit_title,
            commit_message=payload.commit_message,
            delete_source_branch=payload.delete_source_branch,
            expected_head_sha=payload.expected_head_sha,
            token=token,
        )

        self._audit(
            AuditEventType.OTHER,
            action="merge_pull_request",
            message=(
                f"Merged PR #{number_int}."
                if result.merged
                else f"Merge attempt for PR #{number_int} did not succeed."
            ),
            payload={
                "number": number_int,
                "merged": result.merged,
                "sha": result.sha,
                "method": payload.merge_method,
            },
            repository_id=repository_id,
            provider=provider_id.value,
            actor="user",
        )

        return MergePullRequestResponse(
            status="success" if result.merged else "conflict",
            merged=result.merged,
            sha=result.sha,
            message=result.message
            or (
                "Merge applied."
                if result.merged
                else "Merge was not applied."
            ),
        )

    async def submit_pr_review(
        self,
        repository_id: str,
        number: str,
        payload: SubmitPullRequestReviewRequest,
        *,
        provider: Optional[str] = None,
    ) -> PullRequestReviewResponse:
        """Submit a review on a pull request.

        Inline comments are redacted before being forwarded to the
        service, so accidental secrets in a comment body never land
        in the provider payload or in the audit log.
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        reviews_service = self._get_github_reviews_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            number_int = int(str(number).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "PR number must be an integer string.",
                details={"number": number},
            )

        comments_payload = [
            {
                "path": c.path,
                "line": c.line,
                "side": c.side,
                "body": redact_text(c.body),
            }
            for c in payload.comments
        ]

        review = await reviews_service.submit_review(
            repo=repo,
            number=number_int,
            event=payload.event,
            body=redact_text(payload.body) if payload.body else None,
            comments=comments_payload,
            token=token,
        )

        self._audit(
            AuditEventType.OTHER,
            action="submit_pr_review",
            message=(
                f"Submitted review on PR #{number_int} "
                f"({payload.event})."
            ),
            payload={
                "number": number_int,
                "event": payload.event,
                "review_id": review.review_id,
                "inline_comments": len(payload.comments),
            },
            repository_id=repository_id,
            provider=provider_id.value,
            actor="user",
        )

        return self._to_review_response(review)

    async def create_pr_comment(
        self,
        repository_id: str,
        number: str,
        payload: CreatePullRequestCommentRequest,
        *,
        provider: Optional[str] = None,
    ) -> PullRequestCommentResponse:
        """Create a general or inline comment on a pull request.

        Dispatches based on the payload shape:

            - Both `path` and `line` set  -> inline comment on that
              file/line, via `/pulls/{n}/comments`.
            - Otherwise                   -> general comment on the
              conversation, via `/issues/{n}/comments`.

        The two paths return structurally similar but distinct
        resources; both are mapped to `PullRequestCommentResponse`
        so the UI has a single type to render.
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        reviews_service = self._get_github_reviews_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            number_int = int(str(number).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "PR number must be an integer string.",
                details={"number": number},
            )

        is_inline = bool(payload.path and payload.line)

        if is_inline:
            inline = await reviews_service.create_review_comment(
                repo=repo,
                number=number_int,
                body=redact_text(payload.body),
                path=payload.path or "",
                line=payload.line or 0,
                side=payload.side or "RIGHT",
                commit_id=payload.commit_id,
                token=token,
            )
            self._audit(
                AuditEventType.OTHER,
                action="create_pr_inline_comment",
                message=(
                    f"Added inline comment on PR #{number_int} "
                    f"at {payload.path}:{payload.line}."
                ),
                payload={
                    "number": number_int,
                    "comment_id": inline.comment_id,
                    "path": inline.path,
                    "line": inline.line,
                },
                repository_id=repository_id,
                provider=provider_id.value,
                actor="user",
            )
            return self._to_review_comment_response(inline)

        general = await reviews_service.create_issue_comment(
            repo=repo,
            number=number_int,
            body=redact_text(payload.body),
            token=token,
        )
        self._audit(
            AuditEventType.OTHER,
            action="create_pr_comment",
            message=f"Added comment on PR #{number_int}.",
            payload={
                "number": number_int,
                "comment_id": general.comment_id,
            },
            repository_id=repository_id,
            provider=provider_id.value,
            actor="user",
        )
        return self._to_issue_comment_response(general)

    async def list_pr_reviews_and_comments(
        self,
        repository_id: str,
        number: str,
        *,
        provider: Optional[str] = None,
    ) -> Mapping[str, Any]:
        """Return reviews, general comments, and inline comments.

        Returns a plain dict (not a Pydantic model) because the
        response is a composite of three independent collections and
        adding a dedicated schema for it would not buy anything the
        frontend does not already have. The keys and value shapes
        are stable and typed by the Pydantic classes referenced
        below:

            {
                "reviews": PullRequestReviewResponse[],
                "general_comments": PullRequestCommentResponse[],
                "inline_comments": PullRequestCommentResponse[],
            }
        """
        provider_id = (
            ProviderId(provider.strip().lower())
            if provider
            else self._default_provider_id()
        )
        reviews_service = self._get_github_reviews_service(provider_id)
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)
        repo = await self._resolve_repo(
            adapter, repository_id, provider_id, token
        )

        try:
            number_int = int(str(number).strip())
        except (TypeError, ValueError):
            raise ValidationError(
                "PR number must be an integer string.",
                details={"number": number},
            )

        reviews = await reviews_service.list_reviews(
            repo=repo, number=number_int, token=token
        )
        general, inline = await reviews_service.list_comments(
            repo=repo, number=number_int, token=token
        )

        return {
            "reviews": [self._to_review_response(r) for r in reviews],
            "general_comments": [
                self._to_issue_comment_response(c) for c in general
            ],
            "inline_comments": [
                self._to_review_comment_response(c) for c in inline
            ],
        }

    # ------------------------------------------------------------------
    # 12. Internal helpers for pull requests
    # ------------------------------------------------------------------

    def _get_github_pr_service(
        self, provider_id: ProviderId
    ) -> GitHubPullRequestService:
        """Return the PR service for a provider, or raise.

        Only GitHub is wired today. Other providers raise
        `UnsupportedCapabilityError` so the UI can surface a
        capability message instead of a raw 500.
        """
        if provider_id not in _PR_CAPABLE_PROVIDERS:
            raise UnsupportedCapabilityError(
                "Pull request operations are only supported for GitHub.",
                details={"provider": provider_id.value},
            )
        if self._pr_service is None:
            self._pr_service = GitHubPullRequestService()
        return self._pr_service

    def _get_github_reviews_service(
        self, provider_id: ProviderId
    ) -> GitHubReviewsService:
        """Return the reviews service for a provider, or raise."""
        if provider_id not in _PR_CAPABLE_PROVIDERS:
            raise UnsupportedCapabilityError(
                "Review operations are only supported for GitHub.",
                details={"provider": provider_id.value},
            )
        if self._reviews_service is None:
            self._reviews_service = GitHubReviewsService()
        return self._reviews_service

    @staticmethod
    def _to_pull_request_response(
        pr: ChangeRequestRef,
    ) -> PullRequestResponse:
        """Map a `ChangeRequestRef` to a `PullRequestResponse`.

        `author_login` and `body` are currently None because the
        `ChangeRequestRef` dataclass does not carry those fields.
        Extending the dataclass to include them is tracked as a
        separate enhancement; the UI still works without them.
        """
        return PullRequestResponse(
            provider=(
                pr.provider.value
                if isinstance(pr.provider, ProviderId)
                else str(pr.provider)
            ),
            repository_id=pr.repository_id,
            number=str(pr.number_or_iid),
            web_url=redact_url(pr.web_url),
            state=(
                pr.state.value
                if hasattr(pr.state, "value")
                else str(pr.state)
            ),
            source_branch=pr.source_branch,
            target_branch=pr.target_branch,
            title=pr.title,
            is_draft=pr.is_draft,
            created_at=pr.created_at,
            updated_at=pr.updated_at,
            merged_at=pr.merged_at,
        )

    @staticmethod
    def _to_review_response(review: Any) -> PullRequestReviewResponse:
        """Map a `ReviewRef` to a `PullRequestReviewResponse`."""
        return PullRequestReviewResponse(
            review_id=str(review.review_id),
            state=review.state,
            body=review.body,
            author_login=review.author_login,
            submitted_at=review.submitted_at,
        )

    @staticmethod
    def _to_review_comment_response(
        comment: Any,
    ) -> PullRequestCommentResponse:
        """Map a `ReviewCommentRef` to a `PullRequestCommentResponse`."""
        return PullRequestCommentResponse(
            comment_id=str(comment.comment_id),
            body=comment.body,
            author_login=comment.author_login,
            created_at=comment.created_at,
            updated_at=comment.updated_at,
            path=comment.path,
            line=comment.line,
            side=comment.side,
            in_reply_to_id=comment.in_reply_to_id,
        )

    @staticmethod
    def _to_issue_comment_response(
        comment: Any,
    ) -> PullRequestCommentResponse:
        """Map an `IssueCommentRef` to a `PullRequestCommentResponse`.

        General comments have no `path`, `line`, or `side`; those
        fields are explicitly set to None so the response shape is
        identical to the inline case and the frontend can use one
        type for both.

        NOTE: this is the PR-side mapper. The issue-side mapper
        lives in the issues mixin as ``_to_issue_thread_response``
        and returns an ``IssueCommentResponse``.
        """
        return PullRequestCommentResponse(
            comment_id=str(comment.comment_id),
            body=comment.body,
            author_login=comment.author_login,
            created_at=comment.created_at,
            updated_at=comment.updated_at,
            path=None,
            line=None,
            side=None,
            in_reply_to_id=None,
        )
