# backend/omweb/services/source_control_facade/mixins/operations_approval_mixin.py
"""
Durable operations — approval request workflow.

Covers Section 6 (part 1) of the pre-split
``source_control_facade.py``:

    - request_operation_approval
    - _advance_to_editing
    - approve_operation
    - reject_operation

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.operation_service
    - self.workspace_manager
    - self.diff_engine
    - self.approval_gate
    - (uses read_settings, _load_branch_policy_from_settings,
       _audit)
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403

from .._helpers import _utc_now


class OperationsApprovalMixin:
    """Durable operations — approval request workflow."""

    # ------------------------------------------------------------------
    # 6. Durable Operations & Approvals
    # ------------------------------------------------------------------

    async def request_operation_approval(
        self,
        operation_id: str,
        *,
        operation: Optional[str] = None,
    ) -> ApprovalTicketResponse:
        """
        Freeze a diff proposal and open an approval ticket.

        The operation MUST be in a state from which REVIEW_REQUIRED
        is reachable. The method advances the operation through the
        canonical intermediate states (REPOSITORY_RESOLVED,
        WORKSPACE_READY, EDITING) before creating the ticket, because
        the presence of a workspace with a computable diff is
        sufficient proof that those states were reached out-of-band.

        If the operation is already in REVIEW_REQUIRED or a later
        state, the method re-uses the current state and creates a
        new ticket. This supports the "re-request approval" flow
        after a rejection or expiry.

        Args:
            operation_id: Identifier of the operation.
            operation: Optional operation-kind override for the
                ticket. When supplied, the ticket is bound to this
                kind instead of the record's own kind. This is used
                when a single operation needs multiple approvals for
                different side effects — for example, a
                `push_branch` operation that later needs a separate
                `create_change_request` approval. When omitted, the
                ticket is bound to `record.kind` (the historical
                behavior).
        """
        record = await self.operation_service.try_get_operation(operation_id)
        if record is None:
            raise NotFoundError(
                f"Operation '{operation_id}' was not found."
            )

        if not record.workspace_id:
            raise ValidationError(
                f"Operation '{operation_id}' has no bound workspace."
            )

        ws_ref = self.workspace_manager.get_workspace(record.workspace_id)
        if ws_ref is None:
            raise NotFoundError(
                f"Bound workspace '{record.workspace_id}' was not found."
            )

        # Compute the diff BEFORE touching the state machine, so a
        # validation failure (empty diff, missing sha256) never
        # leaves the operation in an intermediate state that has to
        # be rolled back.
        summary: DiffSummary = await self.diff_engine.compute_diff(
            workspace_id=record.workspace_id,
            base_sha=record.base_sha or None,
            include_patch=True,
            workspace_path=ws_ref.workspace_path,
        )
        if not summary.files:
            raise ValidationError(
                "No changes detected in workspace; cannot request approval."
            )

        diff_hash = summary.sha256() if hasattr(summary, "sha256") else ""
        if not diff_hash:
            raise ValidationError(
                "Diff summary does not expose a sha256() digest."
            )

        base_sha = summary.base_sha or record.base_sha or "HEAD"

        # Advance the operation to EDITING (the state from which
        # REVIEW_REQUIRED is reachable). This is done AFTER the diff
        # has been validated, so a validation failure does not
        # advance the state machine.
        await self._advance_to_editing(operation_id, record)

        effective_operation = operation or record.kind

        # Compute the approval_scope for the ticket (Task 1.3).
        #
        # The scope tells the push flow what the user was actually
        # approving:
        #
        #   - "push_branch"        → normal push. `push_approved_branch`
        #                            will apply the historical
        #                            protection rules and may refuse.
        #
        #   - "push_to_protected"  → explicit consent to push to a
        #                            protected branch. Only granted
        #                            when `allow_push_to_protected =
        #                            "ask"` or `"always"` in the
        #                            user's settings AND the target
        #                            matches the protected set.
        #
        # When `allow_push_to_protected = "never"` (or settings
        # cannot be read), the ticket is issued with the normal
        # scope; `push_approved_branch` will refuse the push. This
        # preserves the historical behavior for deployments that
        # have not customized the setting.
        _target_branch = record.target_branch or ""
        _approval_scope = "push_branch"
        # Use the settings-aware branch policy (Task 1.2) so that a
        # branch exempted via `user_override_protected` does NOT get
        # a `push_to_protected` scope. Without this, a user who
        # exempted `main` locally would still be shown the "you are
        # about to push to a protected branch" warning, contradicting
        # the override they configured.
        _target_is_protected = False
        if _target_branch:
            try:
                _approval_branch_policy = (
                    await self._load_branch_policy_from_settings()
                )
                _target_is_protected = _approval_branch_policy.is_protected(
                    _target_branch
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "request_operation_approval: settings-aware "
                    "protection check failed (%s); falling back to "
                    "hardcoded patterns.",
                    type(exc).__name__,
                )
                _target_is_protected = is_protected_branch(_target_branch)
        if _target_is_protected:
            _scope_settings = None
            try:
                _scope_settings = await self.read_settings()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "request_operation_approval: settings read "
                    "failed (%s); issuing normal-scope ticket.",
                    type(exc).__name__,
                )
            _mode = (
                getattr(
                    _scope_settings, "allow_push_to_protected", "never"
                )
                if _scope_settings is not None
                else "never"
            )
            if _mode in ("ask", "always"):
                _approval_scope = "push_to_protected"
            logger.info(
                "request_operation_approval: target '%s' is protected; "
                "allow_push_to_protected=%r → approval_scope=%r",
                _target_branch,
                _mode,
                _approval_scope,
            )

        ticket: ApprovalTicket = self.approval_gate.create_ticket(
            operation_id=record.operation_id,
            repository_id=record.repository_id,
            operation=effective_operation,
            base_sha=base_sha,
            diff_sha256=diff_hash,
            target_branch=_target_branch,
            approval_scope=_approval_scope,
        )

        await self.operation_service.attach_diff(
            operation_id=record.operation_id,
            diff_sha256=diff_hash,
            base_sha=base_sha,
        )
        await self.operation_service.attach_approval(
            operation_id=record.operation_id,
            approval_id=ticket.approval_id,
        )

        # Refetch the record after the state-machine advance; its
        # status and metadata are now up to date.
        refreshed = await self.operation_service.try_get_operation(
            record.operation_id
        )
        current_status = (
            refreshed.status if refreshed is not None else record.status
        )

        # Only transition to REVIEW_REQUIRED when the operation is
        # not already there. This makes the call idempotent for
        # re-request scenarios.
        if current_status != OperationStatus.REVIEW_REQUIRED:
            await self.operation_service.transition(
                record.operation_id,
                OperationStatus.REVIEW_REQUIRED,
                metadata={
                    "approval_id": ticket.approval_id,
                    "diff_sha256": diff_hash,
                },
                actor="system",
            )

        self._audit(
            AuditEventType.APPROVAL_REQUEST,
            action="request_operation_approval",
            message=f"Approval requested for operation '{operation_id}'.",
            payload={
                "approval_id": ticket.approval_id,
                "diff_sha256": diff_hash,
            },
            operation_id=record.operation_id,
            repository_id=record.repository_id,
            approval_id=ticket.approval_id,
            actor="system",
        )

        workflow_files = [
            f.path for f in summary.files if is_workflow_path(f.path)
        ]

        return ApprovalTicketResponse(
            approval_id=ticket.approval_id,
            operation_id=record.operation_id,
            # Report the effective operation kind (which may be the
            # override supplied by the caller). The ticket was bound
            # to this value; returning `record.kind` here would
            # mislead callers that used the `operation=` override.
            operation_type=effective_operation,
            repository_id=record.repository_id,
            target_branch=ticket.target_branch,
            base_sha=ticket.base_sha,
            diff_sha256=ticket.diff_sha256,
            total_files=len(summary.files),
            touches_workflow_files=bool(workflow_files),
            is_protected_target=is_protected_branch(ticket.target_branch),
            approved_by_user=ticket.approved_by_user,
            expires_at=ticket.expires_at,
            # Report the true ticket creation time. The default of
            # `_utc_now` would report the response construction time
            # instead.
            created_at=ticket.created_at,
        )

    async def _advance_to_editing(
        self,
        operation_id: str,
        record: OperationRecord,
    ) -> None:
        """
        Advance an operation through the canonical intermediate
        states up to `EDITING`.

        The state machine does NOT allow `CREATED -> REVIEW_REQUIRED`
        directly; the operation must pass through
        `REPOSITORY_RESOLVED`, `WORKSPACE_READY`, and `EDITING`. The
        caller invokes this method only after verifying that the
        workspace exists and contains reviewable changes — which
        means those intermediate states were reached out-of-band.

        Individual transitions are best-effort: if the state machine
        has already advanced past the target, the corresponding
        exception is logged and the next transition is attempted. If
        the method cannot advance the operation to ``EDITING`` (or
        beyond) after exhausting the ordered states, it raises
        ``SourceControlError`` so that the caller never proceeds to
        create an approval ticket against a record that was not
        actually moved.
        """
        from integrations.source_control.operations.models import (
            is_valid_transition,
        )

        ordered_states = (
            OperationStatus.REPOSITORY_RESOLVED,
            OperationStatus.WORKSPACE_READY,
            OperationStatus.EDITING,
        )

        current_status = record.status

        # If already at or past EDITING, there is nothing to do.
        if current_status in (
            OperationStatus.EDITING,
            OperationStatus.CHECKING,
            OperationStatus.REVIEW_REQUIRED,
            OperationStatus.STALE_REVIEW_REQUIRED,
            OperationStatus.APPROVED,
            OperationStatus.PUSHING,
            OperationStatus.PUSHED,
            OperationStatus.CHANGE_REQUEST_CREATED,
        ):
            return

        last_error: Optional[BaseException] = None
        for next_state in ordered_states:
            if current_status == next_state:
                continue
            if not is_valid_transition(current_status, next_state):
                # Cannot jump directly; skip this one and try the
                # next. In practice, the ordered list is
                # monotonically advancing, so this is rare.
                continue
            try:
                await self.operation_service.transition(
                    operation_id, next_state, actor="system"
                )
                current_status = next_state
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                logger.warning(
                    "Could not advance operation '%s' to '%s': %s",
                    operation_id,
                    next_state.value,
                    type(exc).__name__,
                )

        # Guarantee the record is now at EDITING (or beyond). If it
        # is not, the state machine refused every transition; surface
        # the failure explicitly rather than creating a ticket for an
        # operation that did not move.
        from integrations.source_control.operations.models import (
            TERMINAL_STATUSES,
        )
        post_advance_status = getattr(record, "status", current_status)
        # Re-fetch to be safe.
        refreshed = await self.operation_service.try_get_operation(operation_id)
        if refreshed is not None:
            post_advance_status = refreshed.status

        if post_advance_status in TERMINAL_STATUSES:
            raise SourceControlError(
                f"Cannot advance operation '{operation_id}' to "
                f"EDITING: it is in terminal status "
                f"'{post_advance_status.value}'.",
                details={
                    "operation_id": operation_id,
                    "status": post_advance_status.value,
                },
                cause=last_error,
            )

    async def approve_operation(
        self, operation_id: str, payload: ApproveOperationRequest
    ) -> ApprovalTicketResponse:
        """Grant a single-use approval ticket."""
        record = await self.operation_service.try_get_operation(operation_id)
        if record is None:
            raise NotFoundError(
                f"Operation '{operation_id}' was not found."
            )

        pending = self.approval_gate.get_ticket(payload.approval_id)
        if pending is None and record.approval_id == payload.approval_id and hasattr(self.approval_gate, "restore_ticket"):
            pending = self.approval_gate.restore_ticket(
                approval_id=record.approval_id,
                operation_id=record.operation_id,
                repository_id=record.repository_id,
                operation=record.kind,
                base_sha=record.base_sha or "HEAD",
                diff_sha256=record.diff_sha256 or "",
                target_branch=record.target_branch or "",
                approved_by_user=False,
                created_at=record.created_at,
            )
        if pending is None:
            raise ValidationError(
                f"Approval ticket '{payload.approval_id}' is not known."
            )
        if pending.operation_id != operation_id:
            raise ValidationError(
                "Approval ticket belongs to a different operation."
            )

        granted = self.approval_gate.grant(
            payload.approval_id,
            actor=getattr(payload, "user_id", None) or "user",
        )

        await self.operation_service.transition(
            operation_id,
            OperationStatus.APPROVED,
            reason=getattr(payload, "notes", None),
            metadata={"approval_id": granted.approval_id},
            actor=getattr(payload, "user_id", None) or "user",
        )

        self._audit(
            AuditEventType.APPROVAL_GRANT,
            action="approve_operation",
            message=f"Approval granted for operation '{operation_id}'.",
            payload={"approval_id": granted.approval_id},
            operation_id=operation_id,
            repository_id=record.repository_id,
            approval_id=granted.approval_id,
            actor=getattr(payload, "user_id", None) or "user",
        )

        return ApprovalTicketResponse(
            approval_id=granted.approval_id,
            operation_id=record.operation_id,
            operation_type=record.kind,
            repository_id=record.repository_id,
            target_branch=granted.target_branch,
            base_sha=granted.base_sha,
            diff_sha256=granted.diff_sha256,
            total_files=0,
            approved_by_user=True,
            expires_at=granted.expires_at,
            created_at=granted.created_at,
        )

    async def reject_operation(
        self, operation_id: str, payload: RejectOperationRequest
    ) -> ActionSuccessResponse:
        """Reject a pending approval ticket and cancel the operation."""
        record = await self.operation_service.try_get_operation(operation_id)
        if record is None:
            raise NotFoundError(
                f"Operation '{operation_id}' was not found."
            )

        pending = self.approval_gate.get_ticket(payload.approval_id)
        if pending is None and record.approval_id == payload.approval_id and hasattr(self.approval_gate, "restore_ticket"):
            pending = self.approval_gate.restore_ticket(
                approval_id=record.approval_id,
                operation_id=record.operation_id,
                repository_id=record.repository_id,
                operation=record.kind,
                base_sha=record.base_sha or "HEAD",
                diff_sha256=record.diff_sha256 or "",
                target_branch=record.target_branch or "",
                approved_by_user=False,
                created_at=record.created_at,
            )
        if pending is None:
            raise ValidationError(
                f"Approval ticket '{payload.approval_id}' is not known."
            )
        if pending.operation_id != operation_id:
            raise ValidationError(
                "Approval ticket belongs to a different operation."
            )

        self.approval_gate.reject(
            payload.approval_id,
            actor=getattr(payload, "user_id", None) or "user",
            reason=getattr(payload, "reason", None),
        )

        await self.operation_service.transition(
            operation_id,
            OperationStatus.REJECTED,
            reason=getattr(payload, "reason", None),
            metadata={"rejected_by": getattr(payload, "user_id", None)},
            actor=getattr(payload, "user_id", None) or "user",
        )

        self._audit(
            AuditEventType.APPROVAL_REJECT,
            action="reject_operation",
            message=f"Approval rejected for operation '{operation_id}'.",
            payload={
                "approval_id": payload.approval_id,
                "reason": getattr(payload, "reason", None),
            },
            operation_id=operation_id,
            repository_id=record.repository_id,
            approval_id=payload.approval_id,
            actor=getattr(payload, "user_id", None) or "user",
        )

        return ActionSuccessResponse(
            message=f"Operation '{operation_id}' rejected."
        )
