# backend/omweb/services/source_control_facade/mixins/audit_and_mapping_mixin.py
"""
Security audit trail reader and operation-response mapper.

Covers Sections 7 and 8 of the pre-split
``source_control_facade.py``:

    - list_audit_events       (Section 7)
    - _map_operation_response (Section 8)

These two methods are grouped together because ``_map_operation_response``
is only ever called from the operations mixins, and both methods are
read-only projections of internal state into public response schemas.

Every method body, docstring, and inline comment is copied
verbatim from the pre-split file.

Attributes consumed from the concrete facade's ``__init__``:

    - self.audit_logger
    - self.operation_service
"""

from __future__ import annotations

# Re-export the entire import surface of the package.
from .._imports import *  # noqa: F401,F403

from .._helpers import _utc_now


class AuditAndMappingMixin:
    """Security audit trail reader and operation-response mapper."""

    # ------------------------------------------------------------------
    # 7. Security Audit Trail
    # ------------------------------------------------------------------

    async def list_audit_events(
        self, limit: int = 100, operation_id: Optional[str] = None
    ) -> Sequence[AuditLogEntryResponse]:
        """Retrieve the append-only audit log."""
        events = self.audit_logger.query(
            operation_id=operation_id,
            limit=limit,
        )
        return [
            AuditLogEntryResponse(
                event_id=getattr(e, "event_id", ""),
                timestamp=e.timestamp,
                event_type=(
                    e.event_type.value
                    if hasattr(e.event_type, "value")
                    else str(e.event_type)
                ),
                user_id=getattr(e, "actor", None),
                provider=getattr(e, "provider", None),
                repository=getattr(e, "repository_id", None),
                operation_id=getattr(e, "operation_id", None),
                details=dict(getattr(e, "payload", {}) or {}),
            )
            for e in events
        ]

    # ------------------------------------------------------------------
    # 8. Internal response mapping
    # ------------------------------------------------------------------

    async def _map_operation_response(
        self, record: OperationRecord
    ) -> OperationResponse:
        """
        Map an OperationRecord to the API response, fetching events
        separately (OperationRecord does not embed its event list).
        """
        events = await self.operation_service.list_events(record.operation_id)
        event_responses = []
        for ev in events:
            payload = dict(getattr(ev, "payload", {}) or {})
            event_responses.append(
                OperationEventResponse(
                    event_id=str(getattr(ev, "sequence", "")),
                    from_state=str(payload.get("from_status", "")),
                    to_state=str(payload.get("to_status", "")),
                    timestamp=getattr(ev, "occurred_at", _utc_now()),
                    metadata=payload,
                )
            )

        provider_value = (
            record.provider.value
            if isinstance(record.provider, ProviderId)
            else str(record.provider)
        )

        return OperationResponse(
            operation_id=record.operation_id,
            operation_type=record.kind,
            provider=provider_value,
            repository_id=record.repository_id,
            target_branch=record.target_branch or "",
            current_state=record.status.value,
            workspace_id=record.workspace_id,
            approval_id=record.approval_id,
            change_request_url=(
                record.change_request.web_url
                if record.change_request is not None
                else None
            ),
            error_code=record.error_code,
            error_message=record.error_message,
            created_at=record.created_at,
            updated_at=record.updated_at,
            events=event_responses,
            # `record.metadata` is already redacted at write time
            # (create_operation redacts `title` / `description`), and
            # the auto-branch annotations written by create_operation
            # (Task 1.2) contain only branch names and a fixed reason
            # string. Passing it through verbatim is therefore safe.
            # The UI relies on `metadata.auto_created_branch` to
            # display the actual branch the commit landed on, and on
            # `metadata.original_target_branch` to explain why.
            metadata=dict(record.metadata or {}),
        )
