# backend/integrations/source_control/tools/list_providers.py
"""
The `source_control.list_providers` tool.

This tool reports the source-control providers that are currently
registered with the process-wide `ProviderRegistry`, together with
their declared capabilities.

The tool is read-only. It never touches the network and never reads
credentials. It is safe to invoke from any context, including at the
start of an agent run, when the agent needs to know which providers
are available before planning any further action.

Design rules:
    - The tool MUST NOT require credentials. It only inspects the
      registry.
    - The tool MUST NOT return connection state (tokens, expiry,
      scopes). Connection state belongs to a separate, dedicated
      tool.
    - The tool MUST be deterministic: the order of providers is
      stable across invocations.
    - The tool MUST handle an empty registry gracefully.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Mapping, Optional

from ..capabilities import CapabilityChecker
from ..errors import to_source_control_error
from ..registry import ProviderRegistry, get_default_registry
from .base import SourceControlTool, ToolContext, ToolResult

# Cross-package imports for the auth readiness fallback.
#
# The tool intentionally resolves the process-wide singletons lazily
# inside the helpers below (not at module import time) so that:
#   1. Importing this tool does not force the auth settings store or
#      the facade to be constructed when a caller only wants to
#      enumerate providers in a test that never touches auth.
#   2. The `omweb.*` vs `backend.omweb.*` top-level package duality
#      is handled uniformly: both paths are tried, matching the
#      pattern used by the router and lifespan.
#
# The imports are declared here as `Optional` sentinels so the
# module loads cleanly even when the `omweb/` package is not on
# `sys.path` (e.g. when this file is used from the pure
# integration-level test harness). The helpers degrade to
# `(False, False, False, None)` in that case, which matches the
# historic tool output.
try:
    from omweb.services.source_control_auth_settings import (
        get_default_auth_settings_store,
    )
except ImportError:  # pragma: no cover - repo layout variant
    try:
        from backend.omweb.services.source_control_auth_settings import (  # type: ignore[no-redef]
            get_default_auth_settings_store,
        )
    except ImportError:
        get_default_auth_settings_store = None  # type: ignore[assignment]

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

try:
    from ..domain.enums import ProviderId
except ImportError:  # pragma: no cover - repo layout variant
    from backend.integrations.source_control.domain.enums import (  # type: ignore[no-redef]
        ProviderId,
    )


__all__ = [
    "ListProvidersTool",
    "DEFAULT_INCLUDE_CAPABILITIES",
]


logger = logging.getLogger(__name__)


#: When True (default), the tool includes each provider's
#: capabilities and the derived operation lists. Callers that only
#: need the provider IDs can pass `include_capabilities=False` to
#: reduce the payload size.
DEFAULT_INCLUDE_CAPABILITIES: bool = True


# ---------------------------------------------------------------------------
# Tool
# ---------------------------------------------------------------------------


class ListProvidersTool(SourceControlTool):
    """
    Report the registered source-control providers.

    The tool exposes two optional inputs:

        - `include_capabilities` (bool, default True): when False,
          only the provider IDs are returned.

    The tool's output shape is::

        {
            "count": <int>,
            "providers": [
                {
                    "id": "<provider_id>",
                    "capabilities": {...},              # optional
                    "supported_operations": [...],      # optional
                    "unsupported_operations": [...],    # optional
                },
                ...
            ]
        }
    """

    def __init__(
        self,
        *,
        registry: ProviderRegistry | None = None,
        audit_logger: Any = None,
    ) -> None:
        super().__init__(audit_logger=audit_logger)
        # The registry is resolved lazily so that tests can replace
        # the default registry after the tool has been constructed.
        self._explicit_registry = registry

    # --- Metadata -------------------------------------------------------

    @property
    def name(self) -> str:
        return "source_control.list_providers"

    @property
    def description(self) -> str:
        return (
            "List the source-control providers that are configured "
            "in this workspace, with their declared capabilities."
        )

    @property
    def input_schema(self) -> Mapping[str, Any]:
        return {
            "type": "object",
            "properties": {
                "include_capabilities": {
                    "type": "boolean",
                    "description": (
                        "When true (default), include each provider's "
                        "capabilities and the derived operation lists."
                    ),
                    "default": DEFAULT_INCLUDE_CAPABILITIES,
                },
                "include_auth_state": {
                    "type": "boolean",
                    "description": (
                        "When true (default), include the authentication "
                        "readiness flags (`managed_ready`, `byoa_ready`) "
                        "and the connection state (`is_connected`, "
                        "`connection`) for each provider. Set to false "
                        "when only the provider IDs and capabilities are "
                        "needed (e.g. a lightweight probe)."
                    ),
                    "default": True,
                },
            },
            "required": [],
            "additionalProperties": False,
        }

    # --- Execution ------------------------------------------------------

    async def execute(
        self, context: ToolContext, **kwargs: Any
    ) -> ToolResult:
        """
        Return the list of registered providers.

        The tool NEVER raises. Every failure mode is expressed as a
        failed `ToolResult`.
        """
        # Coerce the input. The base class performs shallow
        # validation; here we apply the default and enforce the
        # type.
        raw_include = kwargs.get(
            "include_capabilities", DEFAULT_INCLUDE_CAPABILITIES
        )
        try:
            include_capabilities = bool(raw_include)
        except Exception as exc:  # noqa: BLE001
            normalized = to_source_control_error(exc)
            return self.failure_result(
                error_code=normalized.code.value,
                error_message=(
                    "`include_capabilities` must be a boolean."
                ),
            )

        raw_auth = kwargs.get("include_auth_state", True)
        try:
            include_auth_state = bool(raw_auth)
        except Exception as exc:  # noqa: BLE001
            normalized = to_source_control_error(exc)
            return self.failure_result(
                error_code=normalized.code.value,
                error_message=(
                    "`include_auth_state` must be a boolean."
                ),
            )

        # Resolve the registry. Prefer the explicit one when the
        # caller supplied it; otherwise use the process-wide default.
        registry = self._explicit_registry or get_default_registry()

        try:
            providers = self._serialize_registry(
                registry,
                include_capabilities=include_capabilities,
                include_auth_state=include_auth_state,
            )
        except Exception as exc:  # noqa: BLE001
            normalized = to_source_control_error(exc)
            return self.failure_result(
                error_code=normalized.code.value,
                error_message=(
                    "Failed to inspect the provider registry."
                ),
                data={"reason": normalized.message},
            )

        return self.success_result(
            {
                "count": len(providers),
                "providers": providers,
            },
            metadata={
                "include_capabilities": include_capabilities,
                "include_auth_state": include_auth_state,
            },
        )

    # --- Internal -------------------------------------------------------

    def _serialize_registry(
        self,
        registry: ProviderRegistry,
        *,
        include_capabilities: bool,
        include_auth_state: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Serialize every registered provider.

        The result is sorted by `provider_id` so that the output is
        deterministic. A provider whose capabilities cannot be read
        is included with an empty capability block rather than being
        skipped; the caller sees the full provider list and the
        problem is visible in the payload.

        When ``include_auth_state`` is True (the default), each
        entry also carries:

            - ``managed_ready``: whether the managed Device Flow path
              may be started for this provider (settings enabled the
              managed source, and a client ID is configured).
            - ``byoa_ready``: whether the BYOA OAuth path may be
              started (settings enabled the BYOA source, and the
              provider's OAuth App credentials are on disk).
            - ``is_connected``: whether a valid connection is
              registered for the provider.
            - ``connection``: metadata about the registered
              connection, or None. Contains only the auth source,
              the account's public identifiers, and the connect
              timestamp. NEVER contains tokens, refresh tokens,
              secrets, or scopes.
        """
        providers = registry.list_providers()

        serialized: List[Dict[str, Any]] = []
        for provider in providers:
            provider_id = str(getattr(provider, "provider_id", "") or "")
            if not provider_id:
                continue

            entry: Dict[str, Any] = {"id": provider_id}

            if include_capabilities:
                try:
                    capabilities = provider.capabilities
                except Exception as exc:  # noqa: BLE001
                    logger.debug(
                        "Provider '%s' failed to expose capabilities: %s",
                        provider_id,
                        type(exc).__name__,
                    )
                    entry["capabilities"] = {}
                    entry["supported_operations"] = []
                    entry["unsupported_operations"] = []
                else:
                    checker = CapabilityChecker(capabilities)
                    entry["capabilities"] = checker.to_dict()
                    entry["supported_operations"] = list(
                        checker.supported_operations()
                    )
                    entry["unsupported_operations"] = list(
                        checker.unsupported_operations()
                    )

            if include_auth_state:
                managed_ready, byoa_ready = self._resolve_auth_readiness(
                    provider_id
                )
                entry["managed_ready"] = managed_ready
                entry["byoa_ready"] = byoa_ready

                is_connected, connection = self._resolve_connection_state(
                    provider_id
                )
                entry["is_connected"] = is_connected
                entry["connection"] = connection

            serialized.append(entry)

        serialized.sort(key=lambda item: item["id"])
        return serialized

    # --- Auth state resolution -----------------------------------------

    def _resolve_auth_readiness(
        self, provider_id: str
    ) -> tuple[bool, bool]:
        """
        Return ``(managed_ready, byoa_ready)`` for ``provider_id``.

        Both values come from the SAME source of truth the auth
        service reads: the process-wide ``AuthSettingsStore``. This
        keeps the tool output in lockstep with
        ``SourceControlAuthService.is_managed_ready`` /
        ``is_byoa_ready`` without instantiating the service (which
        would require a facade, a token service, and a vault, and
        would defeat the tool's "no credentials required" rule).

        Additional constraints enforced here, matching the auth
        service:

            - ``managed_ready`` also requires a managed client ID to
              be resolvable. The service resolves a hard-coded
              default when the environment variable is unset, so the
              practical effect is identical to
              ``settings.is_source_enabled(provider, "managed")``.
            - ``byoa_ready`` also requires the provider's OAuth App
              credentials to be present on disk. The service checks
              this via
              ``facade._is_provider_configured(provider_id)``; we
              reproduce the same check so both code paths agree.

        On ANY failure the method returns ``(False, False)`` and
        logs at debug level. A broken settings file MUST NOT make
        the provider list unusable.
        """
        if get_default_auth_settings_store is None:
            return False, False

        try:
            settings = get_default_auth_settings_store().get()
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "list_providers: could not read auth settings for "
                "'%s': %s",
                provider_id,
                type(exc).__name__,
            )
            return False, False

        try:
            pid = ProviderId(provider_id)
        except (ValueError, Exception):  # noqa: BLE001
            return False, False

        try:
            managed_ready = bool(
                settings.is_source_enabled(pid, "managed")
            )
        except Exception:  # noqa: BLE001
            managed_ready = False

        try:
            byoa_ready = bool(settings.is_source_enabled(pid, "byoa"))
        except Exception:  # noqa: BLE001
            byoa_ready = False

        # BYOA additionally needs the OAuth App credentials on disk.
        # Skip the check when the source is already disabled to avoid
        # touching the facade needlessly.
        if byoa_ready and get_source_control_facade is not None:
            try:
                facade = get_source_control_facade()
                byoa_ready = bool(
                    facade._is_provider_configured(provider_id)
                )
            except Exception:  # noqa: BLE001
                byoa_ready = False

        return managed_ready, byoa_ready

    def _resolve_connection_state(
        self, provider_id: str
    ) -> tuple[bool, Optional[Dict[str, Any]]]:
        """
        Return ``(is_connected, connection_metadata)`` for
        ``provider_id``.

        ``connection_metadata`` is a JSON-safe dict with only public
        identifiers. It NEVER includes:

            - access tokens or refresh tokens,
            - token expiry,
            - OAuth scopes,
            - the client secret,
            - any vault key.

        Returns ``(False, None)`` when the facade singleton is
        unavailable, when the provider is unknown, or when the
        connection lookup raises.
        """
        if get_source_control_facade is None:
            return False, None

        try:
            facade = get_source_control_facade()
            conn = facade._get_connection(provider_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "list_providers: could not read connection state for "
                "'%s': %s",
                provider_id,
                type(exc).__name__,
            )
            return False, None

        if conn is None:
            return False, None

        connected_at = getattr(conn, "connected_at", None)
        try:
            connected_at_iso = (
                connected_at.isoformat() if connected_at else None
            )
        except Exception:  # noqa: BLE001
            connected_at_iso = None

        return True, {
            "auth_source": getattr(conn, "auth_source", "unknown"),
            "username": getattr(conn, "username", None),
            "account_id": getattr(conn, "account_id", None),
            "connected_at": connected_at_iso,
        }
