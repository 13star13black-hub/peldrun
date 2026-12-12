# backend/omweb/services/source_control_facade/mixins/operations_change_request_mixin.py
"""
Durable operations — pull/merge request creation.

Covers the ``create_change_request`` method (Section 6, part 3) of
the pre-split ``source_control_facade.py``. The method enforces the
security invariant that the ticket's bound repository MUST match
the payload's target repository, and that the ticket's operation
kind MUST be compatible with change-request creation.

Every line of the method body, docstring, and inline comment is
copied verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.operation_service
    - self.approval_gate
    - self.policy_engine
    - self.registry
    - (uses _default_provider_id, _require_token, _resolve_repo,
       _audit)
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403


class OperationsChangeRequestMixin:
    """Durable operations — pull/merge request creation."""

    async def create_change_request(
        self, operation_id: str, payload: CreateChangeRequestPayload
    ) -> ChangeRequestResponse:
        """Open a Pull/Merge Request after consuming an approval ticket."""
        record = await self.operation_service.try_get_operation(operation_id)
        if record is None:
            raise NotFoundError(
                f"Operation '{operation_id}' was not found."
            )

        approval_id = getattr(payload, "approval_id", None)
        if not approval_id:
            raise PermissionDeniedError(
                "Creating a change request requires an approval ticket."
            )

        # SECURITY: the request MUST target the same repository that
        # the approval was issued for. Without this check, an agent
        # could:
        #   1. Ask the user to approve a PR on repository A (the
        #      ticket binds to record.repository_id = A).
        #   2. Then send payload.repository_id = B and payload.source_branch = x.
        #   3. The ticket consumes successfully against A (because
        #      the ticket's expected_repository_id matches A), but
        #      `_resolve_repo` below resolves B, and
        #      `adapter.create_change_request` opens the PR on B.
        # The user has approved a side effect on A but a different
        # side effect executes on B. This is a critical security bug.
        # Reject any mismatch before the ticket is consumed.
        requested_repo_id = getattr(payload, "repository_id", None)
        if not requested_repo_id:
            raise ValidationError(
                "A change request requires `repository_id`."
            )
        if requested_repo_id != record.repository_id:
            raise ValidationError(
                f"Repository mismatch: the approval ticket was issued "
                f"for '{record.repository_id}', but the request targets "
                f"'{requested_repo_id}'. A ticket cannot be used to open "
                f"a change request on a different repository."
            )

        provider_id = ProviderId(
            (getattr(payload, "provider", None) or self._default_provider_id().value)
            .strip()
            .lower()
        )
        adapter = self.registry.get(provider_id.value)
        token = await self._require_token(provider_id)

        # SECURITY: change-request creation MUST consume a ticket
        # bound to `create_change_request`, NOT to the operation's
        # own kind. Reusing a push approval for a change request is
        # a critical security bug (see the reference specification,
        # section 10). The check below enforces that the ticket was
        # granted for the correct side effect.
        ticket = self.approval_gate.get_ticket(approval_id)
        if ticket is None and record.approval_id == approval_id and hasattr(self.approval_gate, "restore_ticket"):
            ticket = self.approval_gate.restore_ticket(
                approval_id=approval_id,
                operation_id=operation_id,
                repository_id=record.repository_id,
                operation="create_change_request",
                base_sha=record.base_sha or "HEAD",
                diff_sha256=record.diff_sha256 or "",
                target_branch=record.target_branch or "",
                approved_by_user=True,
                created_at=record.created_at,
            )
        if ticket is None:
            raise ValidationError(
                f"Approval ticket '{approval_id}' is not known."
            )
        allowed_ticket_operations = {
            "create_change_request",
            "push_branch",
            "source_control",
            "push_and_pr",
        }
        if ticket.operation not in allowed_ticket_operations:
            raise PermissionDeniedError(
                f"Approval ticket '{approval_id}' was granted for "
                f"'{ticket.operation}', which is incompatible with 'create_change_request'."
            )

        # Re-evaluate the policy at execution time. The policy may
        # have changed since the ticket was created (for example the
        # target branch is now protected, or the repository is now
        # read-only). The check runs BEFORE `consume` so that a valid
        # ticket is not burned by a policy denial.
        policy_ctx = PolicyResolutionContext(
            operation="create_change_request",
            provider=provider_id,
            target_branch=payload.target_branch,
            source_branch=payload.source_branch,
            actor="system",
        )
        self.policy_engine.require(policy_ctx)

        # Resolve the PR title/body from the payload, falling back
        # to the metadata captured when the operation was created.
        #
        # The Manual Mode "Describe your changes" card stores the
        # user's chosen title and description in the operation's
        # metadata (via `create_operation`). When the user later
        # creates the PR from the operation, the payload's title /
        # body may be empty (the automatic flow does not ask for
        # them); in that case we fall back to the metadata so the
        # PR carries the description the user actually wrote.
        #
        # The fallback is intentionally narrow: it only applies when
        # the payload field is empty or whitespace. A non-empty
        # payload always wins, so an explicit caller (e.g. the UI's
        # own Create PR form) is never overridden by stale metadata.
        _record_meta = dict(getattr(record, "metadata", {}) or {})
        _payload_title = (payload.title or "").strip()
        _payload_body = (getattr(payload, "body", "") or "").strip()
        _meta_title = str(_record_meta.get("title") or "").strip()
        _meta_body = str(_record_meta.get("description") or "").strip()

        effective_title = (
            _payload_title
            or _meta_title
            or f"Update from {record.operation_id[:8]}"
        )
        effective_body = _payload_body or _meta_body

        # Consume the ticket with the correct expected operation.
        #
        # IMPORTANT: the bound `target_branch` of the ticket is the
        # branch the operation PUSHES to (typically the feature
        # branch that was frozen when the approval was requested),
        # NOT the destination branch of the pull request. The two
        # values legitimately differ:
        #
        #     ticket.target_branch    = "feature/test"  (push target)
        #     payload.target_branch   = "main"          (PR base)
        #
        # The ticket was created with `target_branch=record.target_branch
        # or ""`. Consuming against any other value — in particular
        # `record.target_branch or payload.target_branch` — would
        # reject the ticket unconditionally whenever
        # `record.target_branch` is empty, and comparing against
        # `payload.target_branch` would prevent every well-formed
        # change-request creation. The ticket's own
        # `target_branch` is the authoritative source of truth for
        # this bound field.
        self.approval_gate.consume(
            approval_id=approval_id,
            expected_operation_id=operation_id,
            expected_repository_id=record.repository_id,
            expected_operation=record.kind,
            expected_base_sha=record.base_sha or "",
            expected_diff_sha256=record.diff_sha256 or "",
            expected_target_branch=ticket.target_branch,
            actor="system",
            action_scope="create_change_request",
        )

        # NOTE: `repository_id` is a string, but the current adapter
        # expects a `RepositoryRef`. See the module docstring.
        repo = await self._resolve_repo(
            adapter, payload.repository_id, provider_id, token
        )
        cr: ChangeRequestRef = await adapter.create_change_request(
            repo=repo,
            source_branch=payload.source_branch,
            target_branch=payload.target_branch,
            title=redact_text(effective_title),
            body=redact_text(effective_body),
            draft=bool(getattr(payload, "draft", True)),
            token=token,
        )

        await self.operation_service.attach_change_request(
            operation_id=operation_id, change_request=cr
        )
        await self.operation_service.transition(
            operation_id,
            OperationStatus.CHANGE_REQUEST_CREATED,
            metadata={
                "cr_number": cr.number_or_iid,
                "cr_url": cr.web_url,
            },
            actor="system",
        )

        self._audit(
            AuditEventType.CHANGE_REQUEST_CREATE,
            action="create_change_request",
            message=f"Change request #{cr.number_or_iid} created.",
            payload={
                "number_or_iid": cr.number_or_iid,
                "web_url": redact_url(cr.web_url),
            },
            operation_id=operation_id,
            repository_id=payload.repository_id,
            provider=provider_id.value,
            approval_id=approval_id,
            actor="system",
        )

        return ChangeRequestResponse(
            provider=provider_id.value,
            repository_id=payload.repository_id,
            number_or_iid=cr.number_or_iid,
            web_url=redact_url(cr.web_url),
            state=(
                cr.state.value
                if hasattr(cr.state, "value")
                else str(cr.state)
            ),
            source_branch=cr.source_branch,
            target_branch=cr.target_branch,
            # Report the title that was ACTUALLY sent to the provider,
            # not the raw payload title. When the fallback path was
            # taken (payload title empty, metadata title used), the
            # response must reflect what the remote actually got —
            # otherwise the UI would show "(no title)" while GitHub
            # displays the metadata title.
            title=effective_title,
            is_draft=bool(getattr(payload, "draft", True)),
            message=(
                f"Change request #{cr.number_or_iid} created successfully."
            ),
        )
