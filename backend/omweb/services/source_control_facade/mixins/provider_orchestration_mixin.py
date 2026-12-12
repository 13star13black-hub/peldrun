# backend/omweb/services/source_control_facade/mixins/provider_orchestration_mixin.py
"""
Provider discovery and connection orchestration.

This mixin owns the "provider-facing" surface of the facade:

    - ``list_providers`` / ``list_connections`` — read-only views.
    - ``register_oauth_provider`` — registration hook used during
      application startup.
    - ``get_provider_config`` / ``save_provider_config`` /
      ``delete_provider_config`` — OAuth App credential management
      (Client ID to JSON, Client Secret to vault).
    - ``begin_connection`` / ``complete_oauth_callback`` — the BYOA
      OAuth 2.0 PKCE flow.
    - ``validate_connection`` / ``disconnect_provider`` — lifecycle.

Every method body, docstring, and inline comment is copied
verbatim from the pre-split ``source_control_facade.py``.

Attributes consumed from the concrete facade's ``__init__``:

    - self.registry
    - self.vault
    - self.token_service
    - self.oauth_coordinator
    - self._auth_service
    - self._connections (via _get_connection)
"""

from __future__ import annotations

# Re-export the entire import surface of the package. This mirrors
# the exact set of names the pre-split monolithic module had at its
# top level (both ``backend.integrations...`` and
# ``integrations...`` fallbacks), so no mixin has to duplicate the
# try/except import blocks that ``.._imports`` already centralises.
from .._imports import *  # noqa: F401,F403

from .._connection_record import _ConnectionRecord
from .._constants import _DEFAULT_OAUTH_REDIRECT
from .._helpers import _utc_now


class ProviderOrchestrationMixin:
    """Provider discovery and connection orchestration."""

    # ------------------------------------------------------------------
    # 3. Provider & Connection Orchestration
    # ------------------------------------------------------------------

    async def list_providers(self) -> Sequence[ProviderDescriptorResponse]:
        """List registered providers and their technical capabilities."""
        descriptors: list[ProviderDescriptorResponse] = []
        for raw_pid in self.registry.list_provider_ids():
            pid_str = (
                raw_pid.value if isinstance(raw_pid, ProviderId) else str(raw_pid)
            )
            try:
                adapter = self.registry.get(pid_str)
            except (ValueError, KeyError):
                continue

            caps = getattr(adapter, "capabilities", None) or ProviderCapabilities()
            caps_resp = ProviderCapabilitiesResponse(
                list_repositories=caps.list_repositories,
                read_files=caps.read_files,
                create_branch=caps.create_branch,
                push_branch=caps.push_branch,
                create_change_request=caps.create_change_request,
                list_checks=caps.list_checks,
                comments=caps.comments,
                merge_change_request=caps.merge_change_request,
                self_managed_instance=caps.self_managed_instance,
            )

            # Compute managed/byoa readiness from the auth service
            # when it is wired. Both values are FALSE when the auth
            # service is not attached, so a facade constructed for a
            # test or an embedding application that does not use the
            # managed path still produces a valid response.
            #
            # `is_configured` retains its historical meaning (BYOA
            # credentials present in the vault/JSON). It is
            # ORTHOGONAL to `managed_ready`: a provider with
            # `is_configured=False` and `managed_ready=True` is
            # perfectly usable via the managed path, and the UI
            # MUST enable the "Connect" button when either
            # readiness flag is True.
            managed_ready = False
            byoa_ready = False
            if self._auth_service is not None:
                try:
                    managed_ready = bool(
                        self._auth_service.is_managed_ready(pid_str)
                    )
                    byoa_ready = bool(
                        self._auth_service.is_byoa_ready(pid_str)
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "list_providers: could not compute readiness "
                        "for '%s': %s",
                        pid_str,
                        type(exc).__name__,
                    )
            else:
                # Defensive fallback: the auth service is not wired
                # onto this facade instance. Three scenarios reach
                # this branch:
                #
                #   1. The facade was constructed directly (e.g. in
                #      tests) and `set_auth_service(...)` was never
                #      called.
                #   2. The application entrypoint bypasses the
                #      eager-wiring done in
                #      `omweb.main_components.lifespan_startup`
                #      (e.g. a CLI tool or a script that imports
                #      the facade without running FastAPI startup).
                #   3. `set_auth_service(...)` raised during startup
                #      and the failure was logged as non-fatal.
                #
                # In all three cases, the router's lazy
                # `_get_auth_service` would eventually wire the
                # service on the first `/auth/*` request — but
                # `GET /providers` may legitimately be the very
                # first request a caller (typically an agent)
                # issues. Without this fallback, such a caller
                # would observe `managed_ready=False` and
                # `byoa_ready=False` even when the persisted
                # settings say otherwise, and would silently
                # abandon the managed Device Flow.
                #
                # The fallback reads the SAME settings store the
                # auth service would read (via the process-wide
                # `get_default_auth_settings_store()` singleton),
                # so both code paths agree on the result. It
                # reproduces `is_managed_ready` / `is_byoa_ready`
                # from `SourceControlAuthService` WITHOUT
                # instantiating the full service: constructing the
                # service requires a facade reference and a token
                # service, and would re-enter the eager-wiring path
                # this branch is defending against.
                #
                # Import-path note: `source_control_auth_settings`
                # (like `source_control_auth_service`) uses
                # `from ...integrations...` internally, so it only
                # imports cleanly under the `backend.omweb.services`
                # top-level package. The router already handles this
                # via a `try ..services.. except backend.omweb.
                # services..` fallback; we mirror that exact pattern
                # so this fallback works whether the mixin itself
                # was loaded via the `omweb.*` or `backend.omweb.*`
                # path.
                try:
                    try:
                        from ...source_control_auth_settings import (
                            get_default_auth_settings_store,
                        )
                    except ImportError:
                        from backend.omweb.services.source_control_auth_settings import (  # type: ignore[no-redef]
                            get_default_auth_settings_store,
                        )

                    _fallback_settings = (
                        get_default_auth_settings_store().get()
                    )
                    _fallback_pid = ProviderId(pid_str)

                    # `is_source_enabled` accepts a string source
                    # tag; `begin_connection` in this same mixin
                    # already relies on that contract (it passes
                    # "byoa"), so we stay consistent with it.
                    managed_ready = bool(
                        _fallback_settings.is_source_enabled(
                            _fallback_pid, "managed"
                        )
                    )
                    byoa_ready = bool(
                        _fallback_settings.is_source_enabled(
                            _fallback_pid, "byoa"
                        )
                    )

                    # BYOA additionally requires the provider's
                    # OAuth App credentials to be present on disk.
                    # `SourceControlAuthService.is_byoa_ready`
                    # checks this via
                    # `facade._is_provider_configured(...)`; we
                    # reproduce the same check here so the two
                    # paths stay in lockstep.
                    if byoa_ready:
                        try:
                            byoa_ready = bool(
                                self._is_provider_configured(pid_str)
                            )
                        except Exception:  # noqa: BLE001
                            byoa_ready = False
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "list_providers: auth service not wired "
                        "and settings fallback failed for '%s': %s",
                        pid_str,
                        type(exc).__name__,
                    )
                    managed_ready = False
                    byoa_ready = False

            manifest = getattr(adapter, "manifest", None)
            web_url = (
                getattr(manifest, "web_base_url", "https://github.com")
                if manifest
                else "https://github.com"
            )
            api_url = (
                getattr(manifest, "api_base_url", "https://api.github.com")
                if manifest
                else "https://api.github.com"
            )

            descriptors.append(
                ProviderDescriptorResponse(
                    provider_id=pid_str,
                    display_name=pid_str.title() + " Cloud",
                    is_connected=self._get_connection(pid_str) is not None,
                    is_configured=self._is_provider_configured(pid_str),
                    managed_ready=managed_ready,
                    byoa_ready=byoa_ready,
                    capabilities=caps_resp,
                    web_base_url=web_url,
                    api_base_url=api_url,
                )
            )
        return descriptors

    async def list_connections(self) -> Sequence[ConnectionStatusResponse]:
        """List connection and authentication status for all providers."""
        connections: list[ConnectionStatusResponse] = []
        for raw_pid in self.registry.list_provider_ids():
            pid_str = (
                raw_pid.value if isinstance(raw_pid, ProviderId) else str(raw_pid)
            )
            record = self._get_connection(pid_str)
            if record is None:
                connections.append(
                    ConnectionStatusResponse(
                        provider=pid_str,
                        is_connected=False,
                    )
                )
                continue
            connections.append(
                ConnectionStatusResponse(
                    provider=record.provider,
                    is_connected=True,
                    account_id=record.account_id,
                    username=record.username,
                    base_url=record.base_url,
                    last_validated_at=record.last_validated_at,
                    auth_source=record.auth_source,
                )
            )
        return connections

    def register_oauth_provider(
        self,
        provider: ProviderId | str,
        callbacks: OAuthProviderCallbacks,
        *,
        account_resolver: Optional[Any] = None,
        overwrite: bool = False,
    ) -> None:
        """
        Register OAuth callbacks for a provider.

        MUST be called during application startup for every provider
        that supports OAuth. Without registration, `begin_connection`
        raises a clear `ValidationError`.
        """
        provider_id = (
            provider if isinstance(provider, ProviderId) else ProviderId(str(provider))
        )
        self.oauth_coordinator.register_provider(
            provider_id, callbacks, overwrite=overwrite
        )
        if account_resolver is not None:
            self.oauth_coordinator.register_account_resolver(
                provider_id, account_resolver
            )

    async def get_provider_config(self, provider: str) -> dict:
        """Retrieve the configured Client ID (Secret is never returned)."""
        provider_id = provider.strip().lower()
        configs = self._load_provider_configs()
        client_id = configs.get(provider_id)
        if not client_id:
            raise NotFoundError(f"No configuration found for '{provider_id}'.")
        return {"client_id": client_id, "is_configured": True}

    async def delete_provider_config(self, provider: str) -> ActionSuccessResponse:
        """Delete both the Client ID (JSON) and Client Secret (Vault)."""
        provider_id = provider.strip().lower()

        # 1. Delete from JSON
        configs = self._load_provider_configs()
        if provider_id in configs:
            del configs[provider_id]
            self._save_provider_configs(configs)

        # 2. Delete from Vault
        secret_key = f"peldrun.sc.oauth_secret_{provider_id}"
        try:
            self.vault.delete(secret_key)
        except Exception as exc:
            logger.warning("Failed to delete secret from vault: %s", exc)

        self._audit(
            AuditEventType.OTHER,
            action="delete_provider_config",
            message=f"OAuth credentials deleted for '{provider_id}'.",
            payload={"provider": provider_id},
            actor="user",
        )

        return ActionSuccessResponse(
            message=f"Successfully deleted OAuth credentials for {provider_id.title()}."
        )

    async def save_provider_config(
        self, provider: str, payload: SaveProviderConfigRequest
    ) -> ActionSuccessResponse:
        """
        Save user-provided OAuth App credentials.
        Client ID goes to JSON, Client Secret goes to Vault.
        """
        provider_id = provider.strip().lower()
        self.registry.get(provider_id)

        # 1. Save Client ID to JSON file
        configs = self._load_provider_configs()
        configs[provider_id] = payload.client_id
        self._save_provider_configs(configs)

        # 2. Save Client Secret to OS Vault
        secret_key = f"peldrun.sc.oauth_secret_{provider_id}"
        self.vault.put(secret_key, payload.client_secret)

        self._audit(
            AuditEventType.OTHER,
            action="save_provider_config",
            message=f"OAuth App credentials configured for '{provider_id}'.",
            payload={"provider": provider_id},
            actor="user",
        )

        return ActionSuccessResponse(
            message=f"Successfully configured OAuth credentials for {provider_id.title()}."
        )

    async def begin_connection(
        self, provider: str, payload: ConnectBeginRequest
    ) -> ConnectBeginResponse:
        """Start an OAuth 2.0 PKCE handshake and return the authorization URL.

        This endpoint drives the BYOA path. The managed path is
        driven by `SourceControlAuthService.begin_managed`, which
        does NOT share this method: managed uses Device Flow and
        does not accept a client_secret.

        When the auth service is wired, this method checks that the
        BYOA source is enabled for `provider` BEFORE validating
        credentials. This produces a precise "BYOA is disabled"
        error when the user disabled the source, instead of the
        historical "credentials not configured" message which is
        technically correct but misleading in that state.

        The historical behavior (credential check only) is
        preserved when the auth service is not wired, so custom
        facades and existing tests continue to work unchanged.
        """
        provider_id = ProviderId(provider.strip().lower())
        self.registry.get(provider_id.value)

        # Gate 1: BYOA source must be enabled. The check is
        # performed BEFORE the credential check so the error
        # message is actionable ("BYOA is disabled" instead of
        # "credentials not configured").
        #
        # `settings.is_source_enabled` accepts the string form
        # "byoa" and coerces it internally, so no `AuthSource`
        # import is required here.
        if self._auth_service is not None:
            try:
                settings = self._auth_service._settings_store.get()
            except Exception as exc:  # noqa: BLE001
                # If we cannot reach the settings store, fall
                # through to the credential check. This is the
                # historical behavior and keeps the endpoint
                # usable even when the auth subsystem is in an
                # unexpected state.
                logger.warning(
                    "begin_connection: could not read auth "
                    "settings (%s); skipping BYOA gate.",
                    type(exc).__name__,
                )
                settings = None

            if settings is not None:
                if not settings.enabled:
                    raise AuthDisabledError(
                        "Source Control authentication is disabled "
                        "in settings. Enable it in Integrations to "
                        "connect."
                    )
                if not settings.is_source_enabled(
                    provider_id, "byoa"
                ):
                    raise AuthSourceDisabledError(
                        f"BYOA is disabled for "
                        f"'{provider_id.value}'. Enable it in "
                        f"Integrations settings to connect, or use "
                        f"the managed GitHub App instead.",
                        details={
                            "provider": provider_id.value,
                            "source": "byoa",
                        },
                    )

        # BYOK: Verify that the user has configured credentials
        configs = self._load_provider_configs()
        client_id = configs.get(provider_id.value)
        secret_key = f"peldrun.sc.oauth_secret_{provider_id.value}"
        client_secret = self.vault.get(secret_key)

        if not client_id or not client_secret:
            raise ValidationError(
                f"OAuth credentials for '{provider_id.value}' are not configured. "
                "Please provide Client ID and Secret first."
            )

        scopes = getattr(payload, "scopes", None) or None
        redirect_uri = (
            getattr(payload, "redirect_uri", None) or _DEFAULT_OAUTH_REDIRECT
        )

        result = self.oauth_coordinator.begin_authorization(
            provider_id,
            client_id=client_id,
            scopes=scopes,
            redirect_uri=redirect_uri,
        )

        self._audit(
            AuditEventType.AUTH_BEGIN,
            action="begin_connection",
            message=f"OAuth authorization started for '{provider_id.value}'.",
            payload={
                "provider": provider_id.value,
                "redirect_uri": redact_url(result.redirect_uri),
            },
            actor="user",
        )

        expires_in = 600
        if getattr(result, "expires_at", None):
            delta = result.expires_at - _utc_now()
            expires_in = max(1, int(delta.total_seconds()))

        return ConnectBeginResponse(
            provider=provider_id.value,
            authorization_url=result.authorization_url,
            state=result.state,
            expires_in_seconds=expires_in,
        )

    async def complete_oauth_callback(
        self, provider: str, code: str, state: str
    ) -> ActionSuccessResponse:
        """Complete an OAuth PKCE exchange and persist the connection record."""
        provider_id = ProviderId(provider.strip().lower())
        self.registry.get(provider_id.value)

        session = self.oauth_coordinator.sessions.get(state)
        if session is None:
            raise ValidationError(
                f"Unknown or expired OAuth state '{state}'."
            )
        redirect_uri = session.redirect_uri

        # BYOK: Fetch credentials for the code exchange
        configs = self._load_provider_configs()
        client_id = configs.get(provider_id.value)
        secret_key = f"peldrun.sc.oauth_secret_{provider_id.value}"
        client_secret = self.vault.get(secret_key)

        if not client_id or not client_secret:
            raise ValidationError(
                f"OAuth credentials for '{provider_id.value}' were deleted mid-flow."
            )

        auth_result = await self.oauth_coordinator.complete_authorization(
            provider_id,
            state=state,
            code=code,
            redirect_uri=redirect_uri,
            client_id=client_id,
            client_secret=client_secret,
        )

        record = _ConnectionRecord(
            provider=provider_id.value,
            account_id=auth_result.account_id,
            base_url=auth_result.base_url or "default",
            username=auth_result.username or "",
            connected_at=_utc_now(),
            last_validated_at=_utc_now(),
            # BYOA is the ONLY flow that reaches this method.
            # Managed connections are stamped with
            # `auth_source="managed"` by
            # `SourceControlAuthService._on_device_completed`.
            # Stamping the source here guarantees every new
            # connection carries an unambiguous provenance marker,
            # which the UI uses to decide which settings dialog
            # (if any) to show.
            auth_source="byoa",
        )
        self._set_connection(record)

        self._audit(
            AuditEventType.AUTH_COMPLETE,
            action="complete_oauth_callback",
            message=f"OAuth completed for '{provider_id.value}'.",
            payload={
                "provider": provider_id.value,
                "username": auth_result.username,
                "account_id": auth_result.account_id,
            },
            actor="user",
        )

        return ActionSuccessResponse(
            message=(
                f"Connected to {provider_id.value.title()} as "
                f"'{auth_result.username}'."
            )
        )

    async def validate_connection(
        self, provider: str, payload: ValidateConnectionRequest
    ) -> ConnectionStatusResponse:
        """Validate a connection by querying the provider identity."""
        provider_id = ProviderId(provider.strip().lower())
        adapter = self.registry.get(provider_id.value)

        conn = self._get_connection(provider_id)
        if conn is None:
            raise AuthRequiredError(
                f"No active connection is registered for "
                f"'{provider_id.value}'."
            )

        if getattr(payload, "force_refresh", False):
            try:
                await self.token_service.refresh(
                    provider=provider_id,
                    account_id=conn.account_id,
                    base_url=conn.base_url,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Token refresh failed for '%s': %s",
                    provider_id.value,
                    type(exc).__name__,
                )

        token = self.token_service.get_access_token(
            provider=provider_id,
            account_id=conn.account_id,
            base_url=conn.base_url,
        )
        if not token:
            raise AuthRequiredError(
                f"Credentials for '{provider_id.value}' are missing."
            )

        account = await adapter.get_authenticated_account(token)

        updated = replace(
            conn,
            username=account.username or conn.username,
            last_validated_at=_utc_now(),
        )
        self._set_connection(updated)

        return ConnectionStatusResponse(
            provider=account.provider.value
            if isinstance(account.provider, ProviderId)
            else account.provider,
            is_connected=bool(account.connected),
            account_id=account.account_id,
            username=account.username,
            base_url=account.base_url,
            last_validated_at=updated.last_validated_at,
        )

    async def disconnect_provider(
        self, provider: str, payload: DisconnectRequest
    ) -> ActionSuccessResponse:
        """Disconnect a provider, revoke upstream token, and purge credentials."""
        provider_id = ProviderId(provider.strip().lower())
        conn = self._get_connection(provider_id)

        if conn is not None:
            token = self.token_service.get_access_token(
                provider=provider_id,
                account_id=conn.account_id,
                base_url=conn.base_url,
            )
            if token and getattr(payload, "revoke_upstream_token", False):
                try:
                    adapter = self.registry.get(provider_id.value)
                    auth = getattr(adapter, "auth", None)
                    if auth is not None and hasattr(auth, "revoke_token"):
                        await auth.revoke_token(token)
                except Exception as exc:  # noqa: BLE001
                    # Best-effort; log the failure so operators can
                    # investigate without leaking the token.
                    logger.warning(
                        "Provider-side revocation failed for '%s': %s",
                        provider_id.value,
                        type(exc).__name__,
                    )

            self.token_service.revoke(
                provider=provider_id,
                account_id=conn.account_id,
                base_url=conn.base_url,
            )
            self._remove_connection(provider_id)

        self._audit(
            AuditEventType.CONNECTION_DISCONNECT,
            action="disconnect_provider",
            message=f"Disconnected '{provider_id.value}'.",
            payload={
                "provider": provider_id.value,
                "revoked_upstream": bool(
                    getattr(payload, "revoke_upstream_token", False)
                ),
            },
            actor="user",
        )

        return ActionSuccessResponse(
            message=(
                f"Disconnected provider '{provider_id.value.title()}' "
                f"and purged credentials."
            )
        )
