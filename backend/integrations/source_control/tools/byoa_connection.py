# backend/integrations/source_control/tools/byoa_connection.py
"""
BYOA (Bring Your Own App) OAuth 2.0 PKCE connection tool.

This module exposes ONE agent-facing tool for the BYOA
authentication path:

    - ``source_control.start_byoa_connection``

The BYOA path uses the classic browser-redirect OAuth 2.0 PKCE
flow. It is fundamentally different from the managed Device Flow:

    - The user has registered their own OAuth App on GitHub and
      stored the Client ID (in JSON) + Client Secret (in the
      vault) via the Integrations UI.

    - The tool returns an ``authorization_url`` the user MUST open
      in a browser. The backend cannot complete this flow on its
      own; the redirect target is the running PELDRUN server, and
      the OAuth callback carries the authorization code.

    - To verify completion, the agent polls ``list_providers``
      (which now reports ``is_connected`` and ``connection``) or
      ``list_connections`` until ``is_connected`` becomes True.

Design rules:
    - The tool NEVER accepts a client secret as a parameter. The
      secret lives in the vault and is read by the facade. A
      tool-level secret would leak into the agent's context and
      into the audit log.
    - The tool respects the BYOA readiness gate. When the BYOA
      source is disabled (``is_byoa_ready`` returns False) or the
      user has not configured the OAuth App credentials, the
      facade raises ``AuthSourceDisabledError`` or
      ``ValidationError``; the tool forwards that error unchanged
      so the agent can act on it.
    - The returned payload NEVER contains the ``code``, the
      ``access_token``, the ``refresh_token``, or the
      ``client_secret``. Only the URL, the state, and the
      expiration are returned.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Mapping, Optional

from ..errors import to_source_control_error
from .base import SourceControlTool, ToolContext, ToolResult

# Resolve the facade lazily. The dual-import pattern mirrors the
# rest of the codebase: `source_control_facade` is importable as
# `omweb.services.*` when the app is loaded with `backend/` on
# sys.path, and as `backend.omweb.services.*` otherwise.
try:
    from omweb.services.source_control_facade import (
        get_source_control_facade,
    )
except ImportError:  # pragma: no cover - repo layout variant
    try:
        from backend.omweb.services.source_control_facade import (  # type: ignore[no-redef]
            get_source_control_facade,
        )
    except ImportError:
        get_source_control_facade = None  # type: ignore[assignment]

# ConnectBeginRequest is defined in the shared schemas module. It
# is the same payload the HTTP router builds from the request
# context. We construct it directly with the redirect_uri resolved
# here (see `_resolve_redirect_uri`).
try:
    from ..schemas import ConnectBeginRequest
except ImportError:  # pragma: no cover - repo layout variant
    from backend.integrations.source_control.schemas import (  # type: ignore[no-redef]
        ConnectBeginRequest,
    )


__all__ = ["StartByoaConnectionTool"]


logger = logging.getLogger(__name__)


#: Environment variable that carries the base URL of the running
#: PELDRUN backend. Used to construct the OAuth callback URI when
#: the caller does not supply one explicitly. The value MUST be
#: reachable by the user's browser (typically
#: ``http://127.0.0.1:8088`` for a local-first install).
ENV_BACKEND_BASE_URL = "PELDRUN_BACKEND_BASE_URL"


#: Fallback base URL when the environment variable is not set.
#: Matches the default Uvicorn binding used by `start-backend`.
DEFAULT_BACKEND_BASE_URL = "http://127.0.0.1:8088"


#: Path template appended to the base URL to build the OAuth
#: callback URI. MUST match the route declared in
#: ``omweb/routers/source_control.py``.
OAUTH_CALLBACK_PATH = "/api/source-control/oauth/callback/{provider}"


def _resolve_backend_base_url() -> str:
    """
    Return the base URL of the running PELDRUN backend.

    Priority:
        1. ``PELDRUN_BACKEND_BASE_URL`` environment variable.
        2. ``http://127.0.0.1:8088`` (the default ``start-backend``
           binding).

    The value is stripped of any trailing slash so the callback
    URI is never doubled-slash. ``localhost`` is replaced with
    ``127.0.0.1`` for the same reason the router does it: some
    OAuth providers (GitHub included) treat the two as distinct
    registrable URIs and the OAuth App must be registered with a
    single canonical form.
    """
    base = os.environ.get(ENV_BACKEND_BASE_URL, "").strip()
    if not base:
        base = DEFAULT_BACKEND_BASE_URL
    base = base.rstrip("/")
    if "localhost" in base:
        base = base.replace("localhost", "127.0.0.1")
    return base


def _resolve_redirect_uri(
    provider: str,
    explicit_redirect_uri: Optional[str],
    explicit_origin: Optional[str],
) -> str:
    """
    Return the OAuth redirect URI for ``provider``.

    Priority:
        1. ``explicit_redirect_uri`` when the caller supplied one.
           This is the safest option because the caller knows
           exactly which URI was registered with the OAuth App.
        2. ``explicit_origin`` when the caller supplied one. The
           callback path is appended to it.
        3. ``PELDRUN_BACKEND_BASE_URL`` (or the default
           ``http://127.0.0.1:8088``) plus the standard callback
           path.

    The value is normalized so that ``localhost`` never appears:
    the router's ``begin_connection`` endpoint already does this
    for the HTTP path, and the two MUST agree on the URI the
    OAuth App was registered with.
    """
    if explicit_redirect_uri:
        redirect = explicit_redirect_uri.strip()
    elif explicit_origin:
        origin = explicit_origin.strip().rstrip("/")
        redirect = (
            origin + OAUTH_CALLBACK_PATH.format(provider=provider)
        )
    else:
        redirect = (
            _resolve_backend_base_url()
            + OAUTH_CALLBACK_PATH.format(provider=provider)
        )
    if "localhost" in redirect:
        redirect = redirect.replace("localhost", "127.0.0.1")
    return redirect


def _resolve_facade() -> Any:
    """
    Return the process-wide ``SourceControlFacade`` singleton.

    Raises ``RuntimeError`` when the singleton is unavailable in
    this runtime. Callers convert that into a failed
    ``ToolResult`` with a stable ``FACADE_UNAVAILABLE`` error code.
    """
    if get_source_control_facade is None:
        raise RuntimeError(
            "SourceControlFacade is not importable in this runtime."
        )
    return get_source_control_facade()


# ---------------------------------------------------------------------------
# Tool
# ---------------------------------------------------------------------------


class StartByoaConnectionTool(SourceControlTool):
    """Start a BYOA OAuth 2.0 PKCE authorization flow."""

    #: ``authorization_url`` is a public URL the user must open in
    #: a browser; redacting it would make the tool useless. It
    #: contains only the OAuth App's public ``client_id``, the
    #: requested scopes, and the CSRF ``state``.
    #:
    #: ``state`` is echoed back in the response and consumed by the
    #: OAuth callback; it is a CSRF token, not a bearer credential,
    #: and it expires with the flow. Exempting it from redaction
    #: lets the agent log or surface the state for debugging
    #: without breaking the flow.
    _redaction_exempt_keys: frozenset[str] = frozenset(
        {"authorization_url", "state"}
    )

    def __init__(
        self,
        *,
        audit_logger: Optional[Any] = None,
        facade: Optional[Any] = None,
    ) -> None:
        super().__init__(audit_logger=audit_logger)
        self._explicit_facade = facade

    # --- Metadata -------------------------------------------------------

    @property
    def name(self) -> str:
        return "source_control.start_byoa_connection"

    @property
    def description(self) -> str:
        return (
            "Start a BYOA OAuth 2.0 PKCE authorization flow. "
            "Returns a URL that the USER must open in a browser "
            "to authorize PELDRUN against their own OAuth App."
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
                "redirect_uri": {
                    "type": "string",
                    "description": (
                        "The OAuth redirect URI to use. MUST match "
                        "the value registered in the provider's "
                        "OAuth App settings EXACTLY. When omitted, "
                        "the value is derived from "
                        "`PELDRUN_BACKEND_BASE_URL` (or "
                        "http://127.0.0.1:8088)."
                    ),
                },
                "origin": {
                    "type": "string",
                    "description": (
                        "Alternative to `redirect_uri`: the base "
                        "origin of the running backend (for "
                        "example 'http://127.0.0.1:8088'). The "
                        "standard callback path is appended."
                    ),
                },
                "scopes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional OAuth scopes to request. When "
                        "omitted, the provider adapter's default "
                        "scopes are used."
                    ),
                },
            },
            "required": [],
            "additionalProperties": False,
        }

    # --- Execution ------------------------------------------------------

    def _get_facade(self) -> Any:
        if self._explicit_facade is not None:
            return self._explicit_facade
        return _resolve_facade()

    async def execute(
        self, context: ToolContext, **kwargs: Any
    ) -> ToolResult:
        provider = str(
            kwargs.get("provider") or "github"
        ).strip().lower()

        explicit_redirect_uri = kwargs.get("redirect_uri")
        explicit_origin = kwargs.get("origin")
        raw_scopes = kwargs.get("scopes")

        # Coerce scopes: accept a list of strings; reject anything
        # else so a malformed payload surfaces as VALIDATION_ERROR
        # rather than a Python type error deep in the facade.
        scopes: Optional[list[str]] = None
        if raw_scopes is not None:
            if not isinstance(raw_scopes, (list, tuple)):
                return self.failure_result(
                    error_code="VALIDATION_ERROR",
                    error_message=(
                        "`scopes` must be a list of strings."
                    ),
                )
            scopes = [str(s) for s in raw_scopes if str(s).strip()]
            if not scopes:
                scopes = None

        try:
            redirect_uri = _resolve_redirect_uri(
                provider,
                explicit_redirect_uri,
                explicit_origin,
            )
        except Exception as exc:  # noqa: BLE001
            return self.failure_result(
                error_code="VALIDATION_ERROR",
                error_message=(
                    f"Could not resolve a redirect_uri: "
                    f"{type(exc).__name__}."
                ),
                metadata={"provider": provider},
            )

        try:
            facade = self._get_facade()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "start_byoa_connection: facade unavailable: %s",
                type(exc).__name__,
            )
            return self.failure_result(
                error_code="FACADE_UNAVAILABLE",
                error_message=(
                    "The Source Control facade is not available. "
                    "This is usually a deployment issue; ask the "
                    "user to check the server logs."
                ),
                metadata={"reason": type(exc).__name__},
            )

        # Build the payload the facade expects. `scopes` is
        # optional; only set it when the caller supplied one so
        # the facade's default scopes are preserved otherwise.
        try:
            payload_kwargs: Dict[str, Any] = {
                "redirect_uri": redirect_uri,
            }
            if scopes:
                payload_kwargs["scopes"] = scopes
            begin_payload = ConnectBeginRequest(**payload_kwargs)
        except Exception as exc:  # noqa: BLE001
            normalized = to_source_control_error(exc)
            return self.failure_result(
                error_code=normalized.code.value,
                error_message=normalized.message,
                metadata={"provider": provider},
            )

        try:
            response = await facade.begin_connection(
                provider, begin_payload
            )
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

        # Serialize explicitly so a future addition to
        # `ConnectBeginResponse` cannot accidentally surface a
        # secret through this tool.
        return self.success_result(
            {
                "provider": getattr(response, "provider", provider),
                "authorization_url": getattr(
                    response, "authorization_url", None
                ),
                "state": getattr(response, "state", None),
                "expires_in_seconds": int(
                    getattr(response, "expires_in_seconds", 0) or 0
                ),
                "redirect_uri": redirect_uri,
                "next_step": (
                    "Open `authorization_url` in a browser, "
                    "authorize PELDRUN on the provider's consent "
                    "page, then poll `source_control.list_providers` "
                    "until `is_connected` becomes true for this "
                    "provider."
                ),
            }
        )
