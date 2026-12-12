# backend/integrations/source_control/tools/device_flow.py
"""
Managed GitHub App Device Flow tools.

This module exposes three agent-facing tools for the managed
Device Flow authentication path:

    - ``source_control.start_device_flow``      — start a session.
    - ``source_control.get_device_flow_status`` — poll a session.
    - ``source_control.cancel_device_flow``     — cancel a session.

Design rules:
    - The tools are STATELESS. The Device Flow session state and the
      backend polling task are owned by
      ``SourceControlAuthService``, not by the tool. A tool call only
      reads or mutates that shared state via the service.
    - The tools NEVER expose secrets. ``DeviceFlowSessionView`` does
      not contain ``device_code``, ``access_token``, or
      ``refresh_token``; this module reproduces that guarantee by
      enumerating every returned field explicitly when building the
      response payload.
    - The tools respect the AuthSettings gates. ``begin_managed``
      raises ``AuthSourceDisabledError`` (or ``AuthDisabledError``)
      when the managed source is disabled, and the tools simply
      forward that error to the agent unchanged. There is no second
      gate in the tool layer.
    - The auth service is resolved lazily on each call via
      ``get_default_auth_service()``. This is the same singleton the
      router uses; wiring is therefore shared without an explicit
      dependency injection. Tests can override by passing
      ``auth_service=`` to the constructor.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Mapping, Optional

from ..errors import to_source_control_error
from .base import SourceControlTool, ToolContext, ToolResult

# Resolve the process-wide auth service lazily. The dual-import
# pattern mirrors the one in `list_providers.py` and the router:
# `source_control_auth_service` uses `from ...integrations...`
# internally, so it only imports cleanly under the
# `backend.omweb.services` package root. We try the canonical
# `omweb.*` path first (which works when the app is loaded with
# `backend/` on sys.path and the package root is `backend`), and
# fall back to `backend.omweb.*` otherwise.
try:
    from omweb.services.source_control_auth_service import (
        get_default_auth_service,
    )
except ImportError:  # pragma: no cover - repo layout variant
    try:
        from backend.omweb.services.source_control_auth_service import (  # type: ignore[no-redef]
            get_default_auth_service,
        )
    except ImportError:
        get_default_auth_service = None  # type: ignore[assignment]


__all__ = [
    "StartDeviceFlowTool",
    "GetDeviceFlowStatusTool",
    "CancelDeviceFlowTool",
]


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _resolve_auth_service() -> Any:
    """
    Return the process-wide ``SourceControlAuthService``.

    Raises ``RuntimeError`` when the service is unavailable in this
    runtime. Callers convert that into a failed ``ToolResult`` with
    a stable ``AUTH_SERVICE_UNAVAILABLE`` error code.
    """
    if get_default_auth_service is None:
        raise RuntimeError(
            "Source Control auth service is not importable in this "
            "runtime. The tool must be invoked from an environment "
            "where the omweb services package is on sys.path."
        )
    return get_default_auth_service()


def _view_to_dict(view: Any, provider: str) -> Dict[str, Any]:
    """
    Convert a ``DeviceFlowSessionView`` to a JSON-safe mapping.

    Every field is enumerated explicitly so that a future addition
    to ``DeviceFlowSessionView`` cannot accidentally surface a
    secret through this tool. In particular:

        - ``device_code`` and ``access_token`` are NEVER read.
        - ``refresh_token`` is NEVER read.
        - ``account`` is only populated when the session is
          ``COMPLETED`` and carries only public identifiers.
    """
    status_value = (
        view.status.value
        if hasattr(view.status, "value")
        else str(view.status)
    )

    account = None
    if status_value == "completed" and getattr(view, "account_id", None):
        account = {
            "provider": provider,
            "account_id": getattr(view, "account_id", None),
            "username": getattr(view, "username", None),
        }

    return {
        "session_id": getattr(view, "session_id", None),
        "provider": provider,
        "status": status_value,
        "user_code": getattr(view, "user_code", None),
        "verification_uri": getattr(view, "verification_uri", None),
        "expires_in_seconds": int(
            getattr(view, "expires_in_seconds", 0) or 0
        ),
        "interval_seconds": int(getattr(view, "interval", 0) or 0),
        "error_message": getattr(view, "error_message", None),
        "account": account,
    }


# ---------------------------------------------------------------------------
# Start tool
# ---------------------------------------------------------------------------


class StartDeviceFlowTool(SourceControlTool):
    """Start a Managed GitHub App Device Flow session."""

    def __init__(
        self,
        *,
        audit_logger: Optional[Any] = None,
        auth_service: Optional[Any] = None,
    ) -> None:
        super().__init__(audit_logger=audit_logger)
        # Optional explicit auth service override, used by tests and
        # by embedders that wire a custom service. When None, the
        # process-wide singleton is resolved lazily in `execute`.
        self._explicit_auth_service = auth_service

    @property
    def name(self) -> str:
        return "source_control.start_device_flow"

    @property
    def description(self) -> str:
        return (
            "Start a Managed GitHub App Device Flow session. "
            "Returns a user code and verification URL to display "
            "to the user, plus a session ID for polling."
        )

    @property
    def input_schema(self) -> Mapping[str, Any]:
        return {
            "type": "object",
            "properties": {
                "provider": {
                    "type": "string",
                    "enum": ["github"],
                    "description": (
                        "The provider to authenticate with. "
                        "Currently only 'github' is supported."
                    ),
                    "default": "github",
                },
            },
            "required": [],
            "additionalProperties": False,
        }

    #: ``session_id`` is a short-lived correlation identifier
    #: returned to the caller. The caller MUST send it back to
    #: ``get_device_flow_status`` and ``cancel_device_flow``;
    #: redacting it would make both calls impossible. It is not a
    #: secret — it authorizes nothing on its own and expires with
    #: the Device Flow session.
    _redaction_exempt_keys: frozenset[str] = frozenset({"session_id"})

    def _get_auth_service(self) -> Any:
        if self._explicit_auth_service is not None:
            return self._explicit_auth_service
        return _resolve_auth_service()

    async def execute(
        self, context: ToolContext, **kwargs: Any
    ) -> ToolResult:
        provider = str(
            kwargs.get("provider") or "github"
        ).strip().lower()

        try:
            auth_service = self._get_auth_service()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "start_device_flow: auth service unavailable: %s",
                type(exc).__name__,
            )
            return self.failure_result(
                error_code="AUTH_SERVICE_UNAVAILABLE",
                error_message=(
                    "The Source Control authentication service is "
                    "not available. This is usually a deployment "
                    "issue; ask the user to check the server logs."
                ),
                metadata={"reason": type(exc).__name__},
            )

        try:
            view = await auth_service.begin_managed(provider)
        except Exception as exc:  # noqa: BLE001
            normalized = to_source_control_error(exc)
            return self.failure_result(
                error_code=normalized.code.value,
                error_message=normalized.message,
                metadata={
                    "retryable": normalized.is_retryable,
                    "provider": provider,
                },
            )

        return self.success_result(_view_to_dict(view, provider))


# ---------------------------------------------------------------------------
# Status tool
# ---------------------------------------------------------------------------


class GetDeviceFlowStatusTool(SourceControlTool):
    """Poll the status of a Managed Device Flow session."""

    def __init__(
        self,
        *,
        audit_logger: Optional[Any] = None,
        auth_service: Optional[Any] = None,
    ) -> None:
        super().__init__(audit_logger=audit_logger)
        self._explicit_auth_service = auth_service

    @property
    def name(self) -> str:
        return "source_control.get_device_flow_status"

    @property
    def description(self) -> str:
        return (
            "Return the current state of a Managed Device Flow "
            "session. The agent MUST poll this tool at the "
            "interval returned by start_device_flow until the "
            "status reaches 'completed', 'error', 'expired', or "
            "'cancelled'."
        )

    @property
    def input_schema(self) -> Mapping[str, Any]:
        return {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": (
                        "The session ID returned by "
                        "start_device_flow."
                    ),
                },
                "provider": {
                    "type": "string",
                    "enum": ["github"],
                    "description": (
                        "The provider the session belongs to. "
                        "Used only for display; the session ID "
                        "is authoritative."
                    ),
                    "default": "github",
                },
            },
            "required": ["session_id"],
            "additionalProperties": False,
        }

    #: See ``StartDeviceFlowTool._redaction_exempt_keys`` for the
    #: rationale. ``session_id`` is echoed back in the success
    #: payload and must not be redacted.
    _redaction_exempt_keys: frozenset[str] = frozenset({"session_id"})

    def _get_auth_service(self) -> Any:
        if self._explicit_auth_service is not None:
            return self._explicit_auth_service
        return _resolve_auth_service()

    async def execute(
        self, context: ToolContext, **kwargs: Any
    ) -> ToolResult:
        session_id = str(kwargs.get("session_id") or "").strip()
        if not session_id:
            return self.failure_result(
                error_code="VALIDATION_ERROR",
                error_message="session_id is required.",
            )

        provider = str(
            kwargs.get("provider") or "github"
        ).strip().lower()

        try:
            auth_service = self._get_auth_service()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "get_device_flow_status: auth service unavailable: %s",
                type(exc).__name__,
            )
            return self.failure_result(
                error_code="AUTH_SERVICE_UNAVAILABLE",
                error_message=(
                    "The Source Control authentication service is "
                    "not available."
                ),
                metadata={"reason": type(exc).__name__},
            )

        try:
            view = auth_service.get_device_status(session_id)
        except Exception as exc:  # noqa: BLE001
            normalized = to_source_control_error(exc)
            return self.failure_result(
                error_code=normalized.code.value,
                error_message=normalized.message,
                metadata={
                    "session_id": session_id,
                    "provider": provider,
                },
            )

        return self.success_result(_view_to_dict(view, provider))


# ---------------------------------------------------------------------------
# Cancel tool
# ---------------------------------------------------------------------------


class CancelDeviceFlowTool(SourceControlTool):
    """Cancel a pending Managed Device Flow session."""

    def __init__(
        self,
        *,
        audit_logger: Optional[Any] = None,
        auth_service: Optional[Any] = None,
    ) -> None:
        super().__init__(audit_logger=audit_logger)
        self._explicit_auth_service = auth_service

    @property
    def name(self) -> str:
        return "source_control.cancel_device_flow"

    @property
    def description(self) -> str:
        return (
            "Cancel a pending Managed Device Flow session. "
            "Idempotent: canceling an already-terminal session "
            "returns its terminal state unchanged."
        )

    @property
    def input_schema(self) -> Mapping[str, Any]:
        return {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": (
                        "The session ID returned by "
                        "start_device_flow."
                    ),
                },
                "provider": {
                    "type": "string",
                    "enum": ["github"],
                    "description": (
                        "The provider the session belongs to. "
                        "Used only for display."
                    ),
                    "default": "github",
                },
            },
            "required": ["session_id"],
            "additionalProperties": False,
        }

    #: See ``StartDeviceFlowTool._redaction_exempt_keys`` for the
    #: rationale. ``session_id`` is echoed back in the success
    #: payload and must not be redacted.
    _redaction_exempt_keys: frozenset[str] = frozenset({"session_id"})

    def _get_auth_service(self) -> Any:
        if self._explicit_auth_service is not None:
            return self._explicit_auth_service
        return _resolve_auth_service()

    async def execute(
        self, context: ToolContext, **kwargs: Any
    ) -> ToolResult:
        session_id = str(kwargs.get("session_id") or "").strip()
        if not session_id:
            return self.failure_result(
                error_code="VALIDATION_ERROR",
                error_message="session_id is required.",
            )

        provider = str(
            kwargs.get("provider") or "github"
        ).strip().lower()

        try:
            auth_service = self._get_auth_service()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cancel_device_flow: auth service unavailable: %s",
                type(exc).__name__,
            )
            return self.failure_result(
                error_code="AUTH_SERVICE_UNAVAILABLE",
                error_message=(
                    "The Source Control authentication service is "
                    "not available."
                ),
                metadata={"reason": type(exc).__name__},
            )

        try:
            view = auth_service.cancel_device(session_id)
        except Exception as exc:  # noqa: BLE001
            normalized = to_source_control_error(exc)
            return self.failure_result(
                error_code=normalized.code.value,
                error_message=normalized.message,
                metadata={
                    "session_id": session_id,
                    "provider": provider,
                },
            )

        return self.success_result(_view_to_dict(view, provider))
