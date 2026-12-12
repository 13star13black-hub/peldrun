# backend/omweb/services/source_control_facade/mixins/audit_mixin.py
"""
Best-effort audit logging.

The single ``_audit`` method is the shared entry point every
mutating operation in the facade uses to record an audit event.
It is deliberately tolerant: any failure to write the event is
logged as a warning and swallowed, because losing an audit line
must never break a user-facing request.

Body is copied verbatim from the pre-split
``source_control_facade.py``.
"""

from __future__ import annotations

# Re-export the entire import surface of the package. This mirrors
# the exact set of names the pre-split monolithic module had at its
# top level (both ``backend.integrations...`` and
# ``integrations...`` fallbacks), so no mixin has to duplicate the
# try/except import blocks that ``.._imports`` already centralises.
from .._imports import *  # noqa: F401,F403


class AuditMixin:
    """Best-effort audit logging."""

    def _audit(
        self,
        event_type: AuditEventType,
        *,
        severity: AuditSeverity = AuditSeverity.INFO,
        action: str = "",
        message: Optional[str] = None,
        payload: Optional[Mapping[str, Any]] = None,
        actor: str = "system",
        **context: Any,
    ) -> None:
        """Best-effort audit logging. Never raises."""
        try:
            self.audit_logger.record(
                event_type,
                severity=severity,
                action=action,
                message=message,
                payload=dict(payload or {}),
                actor=actor,
                **context,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Audit logging failed (%s): %s",
                event_type.value if hasattr(event_type, "value") else event_type,
                type(exc).__name__,
            )
