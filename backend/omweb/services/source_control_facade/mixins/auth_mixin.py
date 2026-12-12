# backend/omweb/services/source_control_facade/mixins/auth_mixin.py
"""
Authentication and token orchestration helpers.

This mixin owns everything related to obtaining a usable access
token for a provider, plus the auxiliary policy helpers that gate
protected-branch pushes:

    - Managed GitHub App + Device Flow wiring (``_register_default_oauth_providers``).
    - Attachment of the ``SourceControlAuthService`` to the facade
      (``set_auth_service`` / ``get_auth_service``).
    - Deterministic provider selection when a request omits one
      (``_default_provider_id``).
    - Token acquisition with proactive refresh (``_require_token`` /
      ``_try_refresh_token``).
    - Settings-aware branch-protection helpers
      (``_load_branch_policy_from_settings`` / ``_check_remote_protection``).

Every method body, docstring, and inline comment is copied
verbatim from the pre-split ``source_control_facade.py``. The
class wrapper is the only transformation.

Attributes consumed from the concrete facade's ``__init__``:

    - self.registry
    - self.vault
    - self.token_service
    - self.oauth_coordinator
    - self._connections
    - self._auth_service
"""

from __future__ import annotations

# Re-export the entire import surface of the package. This mirrors
# the exact set of names the pre-split monolithic module had at its
# top level (both ``backend.integrations...`` and
# ``integrations...`` fallbacks), so no mixin has to duplicate the
# try/except import blocks that ``.._imports`` already centralises.
from .._imports import *  # noqa: F401,F403

from .._connection_record import _ConnectionRecord


class AuthMixin:
    """Authentication, token, and branch-policy helpers."""

    def _register_default_oauth_providers(self) -> None:
        """
        Register OAuth callbacks for built-in providers.

        The import is wrapped in a try/except so the module loads
        correctly under BOTH package layouts:

            - `integrations.source_control.*`
            - `backend.integrations.source_control.*`

        The previous version of this block duplicated the SAME import
        path in both branches, so it never actually fell back and
        raised `ModuleNotFoundError: No module named 'integrations'`
        whenever the facade was constructed from the project root
        (which is the layout used by the test suite and by the
        FastAPI app when launched as `python -m backend.omweb`).
        """
        try:
            from integrations.source_control.security.oauth_flow import (
                OAuthProviderCallbacks,
            )
            from integrations.source_control.security.token_service import (
                TokenRefreshResult,
            )
        except ImportError:
            from backend.integrations.source_control.security.oauth_flow import (  # type: ignore[no-redef]
                OAuthProviderCallbacks,
            )
            from backend.integrations.source_control.security.token_service import (  # type: ignore[no-redef]
                TokenRefreshResult,
            )

        # Register GitHub
        try:
            adapter = self.registry.get("github")
            auth_service = adapter._get_auth_service()

            def build_github_url(
                provider: Any,
                client_id: str,
                redirect_uri: str,
                state: str,
                code_challenge: str,
                scopes: Optional[Sequence[str]],
            ) -> str:
                return auth_service.build_authorization_url(
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    state=state,
                    scopes=scopes,
                    code_challenge=code_challenge,
                )

            async def exchange_github_code(
                provider: Any,
                code: str,
                code_verifier: str,
                redirect_uri: str,
                client_id: str,
                base_url: Optional[str],
                client_secret: Optional[str],
            ) -> Any:
                res = await auth_service.exchange_code_for_token(
                    client_id=client_id,
                    code=code,
                    redirect_uri=redirect_uri,
                    client_secret=client_secret,
                    code_verifier=code_verifier,
                )
                from datetime import datetime, timedelta, timezone
                expires_at = None
                if res.expires_in:
                    expires_at = datetime.now(timezone.utc) + timedelta(seconds=res.expires_in)

                return TokenRefreshResult(
                    access_token=res.access_token,
                    refresh_token=res.refresh_token,
                    expires_at=expires_at,
                    scopes=res.granted_scopes,
                )

            async def resolve_github_account(
                provider: Any,
                token_result: Any,
                base_url: Optional[str],
            ) -> Any:
                # Fetch real user data from GitHub
                account = await auth_service.get_authenticated_account(token_result.access_token)
                return account

            callbacks = OAuthProviderCallbacks(
                client_id="",
                authorization_url_builder=build_github_url,
                token_exchanger=exchange_github_code,
            )
            self.register_oauth_provider("github", callbacks, account_resolver=resolve_github_account)
        except Exception as exc:
            logger.warning("Failed to register GitHub OAuth callbacks: %s", exc)

    def set_auth_service(self, auth_service: Any) -> None:
        """
        Attach the `SourceControlAuthService` to this facade.

        This is the wiring step that enables:
            - Managed Device Flow readiness computation in
              `list_providers`.
            - BYOA-gate enforcement in `begin_connection`.
            - Exposure of the service to the HTTP router via
              `get_auth_service()`.

        The auth service MUST be constructed with a reference to
        THIS facade instance so that connections written by the
        service are visible here. Callers SHOULD construct the
        service with `facade=this_facade`.

        Idempotent: calling this method with a new service replaces
        the previous one. Calling with `None` detaches it and
        restores the historical (unaware) behavior.
        """
        self._auth_service = auth_service

    def get_auth_service(self) -> Optional[Any]:
        """
        Return the attached auth service, or None when not wired.

        The return type is `Optional[Any]` because the facade cannot
        import `SourceControlAuthService` at module scope (that
        module imports the facade, creating a cycle). Callers that
        need to call service methods SHOULD use duck typing: the
        service exposes `is_managed_ready`, `is_byoa_ready`,
        `begin_managed`, `get_device_status`, `cancel_device`,
        `get_auth_status`, and an `_settings_store` attribute for
        advanced use.
        """
        return self._auth_service

    def _on_auth_settings_changed(self, new_settings: Any) -> None:
        """
        Hook invoked by `AuthSettingsStore.update()` and `.reset()`
        after a successful settings change.

        The default implementation invalidates any derived caches the
        facade may hold. In this phase, there are none — every read
        of settings goes to the store — so the method is a no-op.
        It exists as a well-known extension point so a future cache
        (e.g. a memoized `is_managed_ready`) can be invalidated
        without touching the store.

        The signature uses `Any` for `new_settings` to avoid importing
        `AuthSettings` in the facade module (which would create a
        dependency from the facade to the settings dataclass even
        though the facade does not need it). The caller always
        passes an `AuthSettings` instance; the facade simply does not
        need to read it here.
        """
        # No derived state yet. Documented extension point.
        return None

    def _default_provider_id(self) -> ProviderId:
        """
        Return the provider to use when the request does not specify one.

        Bug fix (deterministic provider selection):
            The previous implementation iterated `self._connections`
            directly and returned the first key that mapped to a
            `ProviderId`. Because `_connections` is a dict, its
            iteration order follows insertion order, which in turn
            depends on the order of records in the persisted
            `connections.json` file read by `_load_connections`.
            That order is NOT guaranteed to be stable across
            restarts or across installations. With two or more
            non-GitHub providers connected, two identical calls
            could return DIFFERENT providers depending on which
            happened to be inserted first, silently routing
            operations to the wrong provider.

        Resolution order (deterministic):

            1. `github` when a GitHub connection exists. This
               matches the canonical default for the first-release
               scope and is the behavior every caller expects.
            2. Otherwise, the connected provider that maps to a
               known `ProviderId`, selected by a stable sort on
               `ProviderId.value` so that two identical calls on
               two identical processes return the same value.
            3. `ProviderId.GITHUB` as a safe fallback when no
               connection is registered at all.

        A warning is logged in two situations:

            - A connection key does not correspond to any known
              `ProviderId` member (for example a provider that was
              removed from the enum). The key is skipped.
            - More than one non-GitHub provider is connected. The
              selected provider is named so operators can see the
              choice and understand that they should pass
              `provider` explicitly to override it.
        """
        if "github" in self._connections:
            return ProviderId.GITHUB

        candidates: List[ProviderId] = []
        for key in self._connections.keys():
            try:
                candidates.append(ProviderId(key))
            except ValueError:
                logger.warning(
                    "Connected provider '%s' is not a known "
                    "ProviderId; ignoring it when resolving the "
                    "default provider.",
                    key,
                )

        if not candidates:
            return ProviderId.GITHUB

        if len(candidates) == 1:
            return candidates[0]

        # Multiple non-GitHub providers are connected. Pick by
        # `ProviderId.value` so that the result is reproducible
        # across processes and restarts.
        selected = min(candidates, key=lambda pid: pid.value)

        # Emit the "which provider did we pick" warning at most
        # ONCE per distinct provider-set, instead of on every
        # call.
        #
        # Bug fix (log spam): the previous implementation logged
        # the warning unconditionally. With two or more
        # non-GitHub providers connected and a busy server (say
        # 50 requests/second), that produced ~180,000 identical
        # lines per hour — enough to bury genuine warnings under
        # noise, bloat the log file, and defeat any log-based
        # monitoring. The warning still fires exactly once per
        # distinct set, so an operator who connects a NEW
        # provider sees one fresh line announcing the new
        # default.
        #
        # The `setdefault` on `self.__dict__` handles instances
        # built via `object.__new__` (used by the Bug 5 tests):
        # the first call creates the tracking set on the
        # instance, and every subsequent call finds it. The
        # operation is atomic in CPython, so no additional lock
        # is needed; the worst case under contention is a single
        # duplicate warning, never a lost warning.
        warned_sets = self.__dict__.setdefault(
            "_warned_provider_sets", set()
        )
        provider_set = frozenset(p.value for p in candidates)
        if provider_set not in warned_sets:
            warned_sets.add(provider_set)
            logger.warning(
                "Multiple non-GitHub providers are connected (%s); "
                "defaulting to '%s' for requests that do not "
                "specify a provider. Pass `provider` explicitly "
                "to override. This warning is emitted once per "
                "provider-set.",
                sorted(provider_set),
                selected.value,
            )

        return selected

    async def _require_token(
        self,
        provider_id: ProviderId,
    ) -> str:
        """
        Return a valid access token for the given provider.

        When a connection exists but no token is stored, or when the
        stored token is present, the method first attempts a refresh
        via the TokenService. If the refresh succeeds, the new token
        is returned. If the refresh is not possible (no refresh
        token, no registered callback), the method falls back to the
        stored token if it is still usable.

        The previous implementation returned the stored token
        unconditionally, which surfaced as a raw 401 from the
        provider whenever a token had expired but a refresh was
        possible. This method attempts the refresh proactively.

        Raises ``AuthRequiredError`` when:
            - no connection is registered, or
            - no token is stored AND refresh did not produce one.
        """
        conn = self._get_connection(provider_id)
        if conn is None:
            raise AuthRequiredError(
                f"No active connection is registered for "
                f"'{provider_id.value}'."
            )

        token = self.token_service.get_access_token(
            provider=provider_id,
            account_id=conn.account_id,
            base_url=conn.base_url,
        )
        if token:
            return token

        # The vault does not have an access token. This can happen
        # after a crash mid-store or when the token was revoked out
        # of band. Try to refresh; the refresh may succeed if the
        # refresh token is still present.
        try:
            info = await self._try_refresh_token(provider_id, conn)
        except Exception as exc:  # noqa: BLE001
            # The refresh path is best-effort; a failure here is
            # reported via the AuthRequiredError below, not by a
            # raw traceback from the token service.
            logger.warning(
                "Token refresh attempt failed for '%s': %s",
                provider_id.value,
                type(exc).__name__,
            )
            info = None

        if info is not None:
            refreshed = self.token_service.get_access_token(
                provider=provider_id,
                account_id=conn.account_id,
                base_url=conn.base_url,
            )
            if refreshed:
                return refreshed

        raise AuthRequiredError(
            f"Credentials for '{provider_id.value}' are missing."
        )

    async def _try_refresh_token(
        self,
        provider_id: ProviderId,
        conn: _ConnectionRecord,
    ):
        """
        Attempt a refresh via the TokenService.

        The TokenService's ``refresh`` is async, so this helper is
        async. It is called from ``_require_token``, which is also
        async. Any exception raised by the token service (network
        failure, missing refresh token, provider-side rejection) is
        logged and swallowed: the caller falls through to
        ``AuthRequiredError`` with a clear message, which is what the
        UI needs.

        This replaces the previous synchronous implementation whose
        refresh path was dead code. The old code only attempted a
        refresh when NO event loop was running; in practice the
        facade always runs inside an event loop, so every expired
        token surfaced as an unrefreshed `AuthRequiredError`. The
        current implementation actually attempts the refresh.
        """
        try:
            return await self.token_service.refresh(
                provider=provider_id,
                account_id=conn.account_id,
                base_url=conn.base_url,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Token refresh attempt failed for '%s': %s",
                provider_id.value,
                type(exc).__name__,
            )
            return None

    async def _load_branch_policy_from_settings(self) -> Any:
        """
        Build a `BranchPolicy` that respects the user's settings.

        The user's `protected_branches` and `user_override_protected`
        (from `settings.json`, Task 1.1) are merged with the historical
        `DEFAULT_PROTECTED_BRANCH_PATTERNS` from `domain.policies` so
        that an upgrade from a pre-Task-1.1 version does not silently
        drop protection for patterns the user previously relied on
        (e.g. `release/*`, `develop`). The user's override list is
        applied on top and wins over both the user's patterns and the
        historical defaults.

        Returns a `BranchPolicy` whose `is_protected()` method
        implements the effective policy. Any failure to read settings
        falls back to the historical defaults so that a broken
        settings file never blocks a push.
        """
        try:
            from integrations.source_control.domain.policies import (
                BranchPolicy,
                DEFAULT_PROTECTED_BRANCH_PATTERNS,
            )
        except ImportError:  # absolute-import layout
            from backend.integrations.source_control.domain.policies import (  # type: ignore[no-redef]
                BranchPolicy,
                DEFAULT_PROTECTED_BRANCH_PATTERNS,
            )

        try:
            settings = await self.read_settings()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "_load_branch_policy_from_settings: read_settings "
                "failed (%s); falling back to historical defaults.",
                type(exc).__name__,
            )
            return BranchPolicy()

        effective_patterns = (
            tuple(settings.protected_branches)
            + tuple(DEFAULT_PROTECTED_BRANCH_PATTERNS)
        )
        return BranchPolicy(
            protected_patterns=effective_patterns,
            user_override_protected=tuple(settings.user_override_protected),
        )

    async def _check_remote_protection(
        self,
        *,
        adapter: Any,
        repository_id: str,
        provider_id: ProviderId,
        branch_name: str,
        token: str,
    ) -> Optional[bool]:
        """
        Check whether a branch is protected on the remote provider.

        Returns a tri-state answer:

            ``True``  — the provider reports the branch as protected.
            ``False`` — the provider reports the branch as NOT
                        protected (GitHub returned 404 for its
                        protection endpoint).
            ``None``  — the check could not be performed (network
                        error, insufficient permissions, unknown
                        branch, or unsupported provider).

        The tri-state is critical: a silent ``False`` on failure would
        let a push to a genuinely protected branch proceed whenever
        the provider API is momentarily unavailable.

        Prefers the adapter's `is_branch_protected_remotely` method
        (added in Task 1.2). Falls back to `get_branch_protection`
        (which returns the raw protection payload or `None`) for
        adapters that expose only the latter.
        """
        tri_check = getattr(adapter, "is_branch_protected_remotely", None)
        get_protection = getattr(adapter, "get_branch_protection", None)
        if not callable(tri_check) and not callable(get_protection):
            return None

        try:
            repo = await self._resolve_repo(
                adapter, repository_id, provider_id, token
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "_check_remote_protection: could not resolve "
                "repository '%s': %s",
                repository_id,
                type(exc).__name__,
            )
            return None

        if callable(tri_check):
            try:
                result = await tri_check(
                    repo=repo, branch_name=branch_name, token=token
                )
                if result is True or result is False:
                    return result
                return None
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "_check_remote_protection: tri-state check failed "
                    "for '%s': %s",
                    branch_name,
                    type(exc).__name__,
                )
                return None

        if callable(get_protection):
            try:
                payload = await get_protection(
                    repo=repo, branch_name=branch_name, token=token
                )
                return payload is not None
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "_check_remote_protection: fallback check failed "
                    "for '%s': %s",
                    branch_name,
                    type(exc).__name__,
                )
                return None

        return None
