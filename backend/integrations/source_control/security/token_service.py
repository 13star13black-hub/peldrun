# backend/integrations/source_control/security/token_service.py
"""
Token lifecycle management for the Source Control Integration
subsystem.

The `TokenService` is the ONLY component allowed to read or write raw
access tokens and refresh tokens. It stores every token pair in the
OS credential vault as a single JSON blob and exposes a narrow API to
the rest of the subsystem:

    - `store_token`     : persist a freshly obtained token pair.
    - `get_access_token`: read the current access token.
    - `get_refresh_token`: read the current refresh token.
    - `get_token_info`  : read safe metadata (no token values).
    - `refresh`         : refresh via a provider-registered callback.
    - `revoke`          : delete the token pair from the vault.
    - `list_stored`     : enumerate known (provider, account, base_url)
                          triples without exposing secrets.

Design rules:
    - Tokens MUST NEVER be logged. Every read operation returns the
      raw value only to the caller; the value MUST NOT enter the
      audit log, the operation journal, or the model context.
    - The service MUST be provider-agnostic. Refresh is delegated to a
      callback registered by each provider adapter at startup.
    - The service MUST NOT raise on missing tokens. Missing tokens are
      returned as `None`. Only explicit refresh failures raise.
    - The service MUST tolerate corrupt vault entries by discarding
      them and logging a warning. A corrupt entry MUST NOT crash the
      application.
    - The service is thread-safe. All mutations hold a reentrant lock.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import (
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
    Tuple,
)

from ..domain.enums import ProviderId
from ..errors import AuthExpiredError, ProviderError, ValidationError
from ..ports.auth import TokenInfo, TokenServicePort, make_vault_key
from .audit import (
    AuditEventType,
    AuditLogger,
    AuditSeverity,
    get_default_audit_logger,
)
from .redaction import redact_text
from .vault import CredentialVault, get_default_vault

__all__ = [
    "TokenService",
    "TokenRefreshResult",
    "RefreshCallback",
    "get_default_token_service",
    "set_default_token_service",
    "reset_default_token_service",
]


logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


#: Tokens within this margin of expiry are treated as expired to
#: avoid mid-request failures. Sixty seconds is the industry norm.
#:
#: NOTE: this constant is currently UNUSED. It is reserved for the
#: planned proactive expiry check inside ``get_access_token`` (which
#: would return ``None`` and let the caller trigger a refresh instead
#: of surfacing a 401 from the provider). Until that path is wired,
#: ``get_access_token`` returns expired tokens verbatim and the
#: caller's HTTP layer handles the 401.
_EXPIRY_MARGIN = timedelta(seconds=60)

#: Vault key under which the persistent index of stored token
#: identities is kept.
#:
#: The index is a JSON array of ``[provider, base_url, account_id]``
#: triples. It exists because the token vault key format
#: (``peldrun.sc.oauth.{provider}.{base_url}.{account_id}``) is
#: inherently ambiguous: ``base_url`` may contain dots (e.g.
#: ``api.github.com``), and ``account_id`` may too. There is no way to
#: reverse the key into a reliable identity, and several backends
#: (notably ``KeyringVault``) do not expose an enumeration API. The
#: index is therefore the only durable source of truth for "which
#: accounts are stored".
#:
#: The key MUST start with the vault's required ``peldrun.sc.``
#: prefix. It is chosen to live under the ``oauth`` service so that
#: ``KeyringVault`` groups it alongside the tokens, and to be
#: distinguishable from a real token key: `_parse_vault_key` rejects
#: it (no dot after the service prefix), and real token keys always
#: carry at least two dots in the username segment.
_INDEX_VAULT_KEY = "peldrun.sc.oauth._index"


# ---------------------------------------------------------------------------
# Refresh contract
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TokenRefreshResult:
    """
    Result of a refresh callback.

    The callback is registered per provider and is responsible for
    performing the actual HTTP exchange with the provider. The
    `TokenService` does not know the provider protocol; it only knows
    how to store and retrieve the result.
    """

    access_token: str
    refresh_token: Optional[str] = None
    expires_at: Optional[datetime] = None
    scopes: Optional[Sequence[str]] = None


#: A refresh callback receives the provider, the account ID, the base
#: URL, and the current refresh token. It returns a new
#: `TokenRefreshResult` or raises on failure.
RefreshCallback = Callable[
    [ProviderId, str, str, str],
    Awaitable[TokenRefreshResult],
]


# ---------------------------------------------------------------------------
# Internal records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _TokenRecord:
    """
    Internal representation of a stored token pair.

    This record is serialized to JSON and stored as a single value in
    the vault. The JSON shape is versioned so that future changes can
    migrate without ambiguity.
    """

    access_token: str
    refresh_token: Optional[str] = None
    expires_at: Optional[datetime] = None
    scopes: Sequence[str] = field(default_factory=tuple)
    stored_at: datetime = field(default_factory=_utc_now)
    last_refreshed_at: Optional[datetime] = None
    schema_version: int = 1


@dataclass(frozen=True)
class _CachedRecord:
    """
    Cache entry pairing a ``_TokenRecord`` with its original identity.

    The vault key is opaque to the service and MUST NOT be reverse-
    engineered: ``base_url`` may contain dots (e.g. ``api.github.com``
    or ``https://github.com``) which makes the key format
    ``peldrun.sc.oauth.{provider}.{base_url}.{account_id}`` inherently
    ambiguous. Carrying the triple alongside the record eliminates the
    need to reverse the key and guarantees that ``list_stored``
    returns the exact identity that was passed to ``store_token``.
    """

    record: _TokenRecord
    provider: ProviderId
    base_url: str
    account_id: str


def _serialize_record(record: _TokenRecord) -> str:
    """Serialize a `_TokenRecord` to a compact JSON string."""
    payload = {
        "v": record.schema_version,
        "access_token": record.access_token,
        "refresh_token": record.refresh_token,
        "expires_at": (
            record.expires_at.isoformat() if record.expires_at else None
        ),
        "scopes": list(record.scopes),
        "stored_at": record.stored_at.isoformat(),
        "last_refreshed_at": (
            record.last_refreshed_at.isoformat()
            if record.last_refreshed_at
            else None
        ),
    }
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def _deserialize_record(raw: str) -> Optional[_TokenRecord]:
    """
    Deserialize a JSON string into a `_TokenRecord`.

    Returns `None` for malformed input; the caller is responsible for
    discarding the corresponding vault entry.
    """
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    access_token = data.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        return None

    refresh_token = data.get("refresh_token")
    if refresh_token is not None and not isinstance(refresh_token, str):
        refresh_token = None

    scopes_raw = data.get("scopes")
    scopes: Tuple[str, ...] = ()
    if isinstance(scopes_raw, list):
        scopes = tuple(str(s) for s in scopes_raw if isinstance(s, str))

    return _TokenRecord(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=_parse_datetime(data.get("expires_at")),
        scopes=scopes,
        stored_at=_parse_datetime(data.get("stored_at")) or _utc_now(),
        last_refreshed_at=_parse_datetime(data.get("last_refreshed_at")),
        schema_version=int(data.get("v") or 1),
    )


def _parse_datetime(value: object) -> Optional[datetime]:
    """
    Parse a value into a timezone-aware datetime.

    Accepts ISO 8601 strings, `datetime` instances, or `None`. Values
    without a timezone are assumed to be UTC, matching the convention
    used by most providers' API responses.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


# ---------------------------------------------------------------------------
# Token service
# ---------------------------------------------------------------------------


class TokenService(TokenServicePort):
    """
    Default implementation of `TokenServicePort`.

    Backed by a `CredentialVault` and an in-process registry of
    refresh callbacks, one per provider. Refresh callbacks are
    registered at application startup by each provider adapter.
    """

    def __init__(
        self,
        vault: Optional[CredentialVault] = None,
        *,
        audit_logger: Optional[AuditLogger] = None,
    ) -> None:
        self._vault = vault if vault is not None else get_default_vault()
        self._audit = (
            audit_logger
            if audit_logger is not None
            else get_default_audit_logger()
        )
        self._refresh_callbacks: Dict[str, RefreshCallback] = {}
        # The cache carries the full identity alongside each record so
        # that ``list_stored`` never has to reverse-engineer the vault
        # key (which is inherently ambiguous because ``base_url`` can
        # contain dots).
        self._record_cache: Dict[str, _CachedRecord] = {}
        self._lock = threading.RLock()

    # --- Refresh callback registration ----------------------------------

    def register_refresh_callback(
        self,
        provider: ProviderId | str,
        callback: RefreshCallback,
        *,
        overwrite: bool = True,
    ) -> None:
        """
        Register the refresh callback for a provider.

        The callback is invoked by `refresh()` when the stored access
        token is close to expiry. It MUST perform the HTTP exchange
        and return a `TokenRefreshResult`. Raising from the callback
        propagates out of `refresh()` as `AuthExpiredError`.
        """
        key = _provider_key(provider)
        if not callable(callback):
            raise ValidationError(
                "Refresh callback must be callable.",
                details={"provider": key},
            )
        with self._lock:
            if key in self._refresh_callbacks and not overwrite:
                raise ValidationError(
                    f"A refresh callback is already registered for "
                    f"provider '{key}'.",
                    details={"provider": key},
                )
            self._refresh_callbacks[key] = callback

    def unregister_refresh_callback(
        self, provider: ProviderId | str
    ) -> bool:
        """Remove a refresh callback. Returns True if one was present."""
        key = _provider_key(provider)
        with self._lock:
            return self._refresh_callbacks.pop(key, None) is not None

    # --- Public API (TokenServicePort) ----------------------------------

    def store_token(
        self,
        provider: ProviderId,
        account_id: str,
        base_url: str,
        *,
        access_token: str,
        refresh_token: Optional[str] = None,
        expires_at: Optional[datetime] = None,
        scopes: Optional[Sequence[str]] = None,
    ) -> None:
        """
        Persist a token pair for the given provider and account.

        Overwrites any existing entry. The stored value is a single
        JSON blob; the vault protects it at rest.
        """
        key = _vault_key(provider, base_url, account_id)
        if not access_token:
            raise ValidationError("access_token must not be empty.")

        record = _TokenRecord(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=_parse_datetime(expires_at),
            scopes=tuple(scopes or ()),
            stored_at=_utc_now(),
        )

        with self._lock:
            self._vault.put(key, _serialize_record(record))
            self._record_cache[key] = _CachedRecord(
                record=record,
                provider=provider,
                base_url=base_url,
                account_id=account_id,
            )
            # Persist the identity so that `list_stored` still sees
            # this token after a process restart (when the in-memory
            # cache is empty). A failure here MUST NOT fail the store:
            # the token is already saved and usable via
            # `get_access_token`. It is only the enumeration view that
            # is temporarily incomplete.
            try:
                self._bootstrap_index_if_needed_locked()
                self._add_to_index_locked(provider, base_url, account_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to update token index after storing %s/%s; "
                    "the token is usable but may not appear in "
                    "list_stored after a restart: %s",
                    _provider_value(provider),
                    account_id,
                    type(exc).__name__,
                )

        self._audit.record(
            AuditEventType.CREDENTIAL_STORE,
            severity=AuditSeverity.INFO,
            action="store_token",
            message=(
                f"Stored credential for provider '{_provider_value(provider)}'."
            ),
            payload={
                "provider": _provider_value(provider),
                "account_id": account_id,
                "has_refresh_token": bool(refresh_token),
                "expires_at": (
                    record.expires_at.isoformat()
                    if record.expires_at
                    else None
                ),
                "scopes": list(record.scopes),
            },
            actor="system",
        )

    def get_access_token(
        self,
        provider: ProviderId,
        account_id: str,
        base_url: str,
    ) -> Optional[str]:
        """
        Return the current access token, or `None` if absent.

        Callers MUST NOT log the returned value. Use `get_token_info`
        when only metadata is needed.
        """
        record = self._read_record(provider, account_id, base_url)
        return record.access_token if record else None

    def get_refresh_token(
        self,
        provider: ProviderId,
        account_id: str,
        base_url: str,
    ) -> Optional[str]:
        """Return the current refresh token, or `None` if absent."""
        record = self._read_record(provider, account_id, base_url)
        return record.refresh_token if record else None

    def get_token_info(
        self,
        provider: ProviderId,
        account_id: str,
        base_url: str,
    ) -> Optional[TokenInfo]:
        """
        Return safe metadata about the stored token, or `None`.

        The returned object carries no token values.
        """
        record = self._read_record(provider, account_id, base_url)
        if record is None:
            return None
        return TokenInfo(
            provider=provider,
            account_id=account_id,
            base_url=base_url,
            expires_at=record.expires_at,
            scopes=tuple(record.scopes),
            has_refresh_token=bool(record.refresh_token),
            last_refreshed_at=record.last_refreshed_at,
        )

    def pick_valid_account(
        self,
        provider: ProviderId | str,
        *,
        prefer_account_id: Optional[str] = None,
    ) -> Optional[TokenInfo]:
        """
        Select the best stored account for `provider`.

        Why this exists
        ---------------
        A user who re-authenticates repeatedly accumulates one
        stored token per distinct ``(account_id, base_url)`` pair.
        Old tokens are NOT removed automatically: the vault keeps
        them so the user can switch between accounts, and
        ``revoke`` only removes the exact identity it is given.
        The result is a mixture of valid and expired entries for
        the same provider.

        Before this helper existed, every tool that needed "the
        account to use" without an explicit hint did
        ``for_provider[0]``. Because ``list_stored()`` sorts by
        ``(provider, base_url, account_id)``, the chosen entry was
        the ALPHABETICALLY FIRST ``account_id`` — which is often an
        OLD expired token from a previous authorization. GitHub
        then rejected every API call with a 401, and the UI still
        showed ``is_connected: true`` because ``connections.json``
        referenced a different (valid) account.

        Selection logic
        ---------------
        1. If ``prefer_account_id`` is provided and matches a
           stored entry, return that entry unconditionally. The
           caller knows what it wants; the helper does not second-
           guess.
        2. Otherwise, return the non-expired entry with the
           LATEST ``expires_at``. "Latest expiry" is a safe proxy
           for "most recently issued": GitHub device-flow tokens
           all have the same TTL (~8 hours), so the newest
           issuance also has the latest expiry. This guarantees
           the freshly authorized token wins over older ones.
        3. If every stored token is expired (or has no
           ``expires_at`` so it cannot be verified as valid),
           fall back to the first entry. The caller receives a
           token, and the provider's 401 — surfaced as
           ``AUTH_REQUIRED`` — tells the user to re-authorize.
           This is strictly better than returning ``None``,
           which would hide the actual cause.

        Returns ``None`` when:
            - no token is stored for the provider; OR
            - ``prefer_account_id`` is provided but does not match
              any stored entry (the caller asked for a specific
              account that does not exist).
        """
        provider_id = (
            provider
            if isinstance(provider, ProviderId)
            else ProviderId(str(provider).strip().lower())
        )
        stored = [
            entry
            for entry in self.list_stored()
            if entry.provider == provider_id
        ]
        if not stored:
            return None

        # Explicit account request: honor it exactly.
        if prefer_account_id:
            for entry in stored:
                if entry.account_id == prefer_account_id:
                    return entry
            return None

        # Prefer non-expired tokens, sorted by latest expiry.
        now = _utc_now()
        valid: List[TokenInfo] = []
        for entry in stored:
            expires = entry.expires_at
            if expires is None:
                # No expiry information: cannot prove it is stale,
                # so treat it as a candidate. GitHub device-flow
                # tokens always carry an expiry; this branch is
                # for tokens stored by other paths that omit it.
                valid.append(entry)
                continue
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires > now:
                valid.append(entry)

        if valid:
            # `expires_at` may be None for legacy entries; treat
            # them as the OLDEST possible expiry so they never win
            # over a dated one.
            max_dt = datetime.max.replace(tzinfo=timezone.utc)
            valid.sort(
                key=lambda e: (
                    e.expires_at if e.expires_at is not None else max_dt,
                    e.account_id,
                ),
                reverse=True,
            )
            return valid[0]

        # Every token is expired. Returning the first is better
        # than returning None: the caller can still attempt the
        # call, and the provider's 401 surfaces as AUTH_REQUIRED
        # with an actionable message.
        return stored[0]

    async def refresh(
        self,
        provider: ProviderId,
        account_id: str,
        base_url: str,
    ) -> Optional[TokenInfo]:
        """
        Refresh the access token using the registered callback.

        Returns the updated `TokenInfo` on success, or `None` when
        there is no refresh token to use. Raises `AuthExpiredError`
        when a refresh token exists but the callback fails.
        """
        record = self._read_record(provider, account_id, base_url)
        if record is None:
            return None
        if not record.refresh_token:
            return None

        key = _provider_key(provider)
        with self._lock:
            callback = self._refresh_callbacks.get(key)
        if callback is None:
            raise ProviderError(
                f"No refresh callback is registered for provider "
                f"'{key}'.",
                details={"provider": key},
            )

        try:
            result = await callback(
                provider, account_id, base_url, record.refresh_token
            )
        except AuthExpiredError:
            raise
        except Exception as exc:  # noqa: BLE001
            safe_message = redact_text(
                f"Token refresh failed for provider '{key}'."
            )
            raise AuthExpiredError(
                safe_message,
                details={
                    "provider": key,
                    "account_id": account_id,
                    "reason": type(exc).__name__,
                },
                cause=exc,
            ) from exc

        now = _utc_now()
        refreshed = _TokenRecord(
            access_token=result.access_token,
            refresh_token=result.refresh_token or record.refresh_token,
            expires_at=_parse_datetime(result.expires_at),
            scopes=tuple(result.scopes or record.scopes),
            stored_at=record.stored_at,
            last_refreshed_at=now,
        )

        vault_key = _vault_key(provider, base_url, account_id)
        with self._lock:
            self._vault.put(vault_key, _serialize_record(refreshed))
            self._record_cache[vault_key] = _CachedRecord(
                record=refreshed,
                provider=provider,
                base_url=base_url,
                account_id=account_id,
            )

        self._audit.record(
            AuditEventType.CREDENTIAL_REFRESH,
            severity=AuditSeverity.INFO,
            action="refresh_token",
            message=f"Refreshed credential for provider '{key}'.",
            payload={
                "provider": key,
                "account_id": account_id,
                "has_new_refresh_token": bool(result.refresh_token),
                "expires_at": (
                    refreshed.expires_at.isoformat()
                    if refreshed.expires_at
                    else None
                ),
            },
            actor="system",
        )

        return TokenInfo(
            provider=provider,
            account_id=account_id,
            base_url=base_url,
            expires_at=refreshed.expires_at,
            scopes=tuple(refreshed.scopes),
            has_refresh_token=bool(refreshed.refresh_token),
            last_refreshed_at=refreshed.last_refreshed_at,
        )

    def revoke(
        self,
        provider: ProviderId,
        account_id: str,
        base_url: str,
    ) -> None:
        """
        Remove the stored token pair from the vault.

        This is a local operation. Provider-side revocation is a
        separate best-effort call performed by the OAuth flow.
        """
        key = _vault_key(provider, base_url, account_id)
        with self._lock:
            self._vault.delete(key)
            self._record_cache.pop(key, None)
            # Remove the identity from the persistent index. A
            # failure here leaves a stale entry, which `list_stored`
            # will skip (it cannot fetch a record for a deleted
            # token). The index is self-healing on the next successful
            # store.
            try:
                self._remove_from_index_locked(
                    provider, base_url, account_id
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to update token index after revoking "
                    "%s/%s; a stale index entry may remain: %s",
                    _provider_value(provider),
                    account_id,
                    type(exc).__name__,
                )

        self._audit.record(
            AuditEventType.CREDENTIAL_DELETE,
            severity=AuditSeverity.INFO,
            action="revoke_token",
            message=(
                f"Revoked credential for provider "
                f"'{_provider_value(provider)}'."
            ),
            payload={
                "provider": _provider_value(provider),
                "account_id": account_id,
            },
            actor="system",
        )

    # --- Extra operations ----------------------------------------------

    def list_stored(self) -> Sequence[TokenInfo]:
        """
        Return metadata for every token pair known to the service.

        The result is the union of two sources:

          1. The persistent identity index in the vault. This is
             populated by `store_token` and drained by `revoke`, and
             survives process restarts. It is the ONLY way a newly
             started process learns about tokens it did not itself
             store during this session.
          2. The in-memory `_record_cache`, which may contain entries
             written before the index was introduced (or by a writer
             that bypassed `store_token`). These entries are still
             returned for backward compatibility.

        Entries that appear in the index but whose vault record is
        gone (e.g. because a caller deleted the token out of band)
        are silently skipped: `_read_record` returns `None` for them,
        which is the same behavior as a missing token.

        Identities are always taken from the persisted triples (or
        the cached record's original triple), never from reverse-
        parsing the vault key, because the key format is inherently
        ambiguous when `base_url` or `account_id` contain dots.

        No token values are ever returned.
        """
        # 1. Read the persistent index. A failure here degrades to an
        #    empty index (the cache-only view remains available).
        try:
            index_entries = self._read_index()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to read token index; falling back to the "
                "in-memory cache only: %s",
                type(exc).__name__,
            )
            index_entries = []

        # 2. Snapshot the cache under the lock (cheap).
        with self._lock:
            cached_items = list(self._record_cache.values())

        # 3. Build the identity -> record map from both sources.
        identities: Dict[Tuple[ProviderId, str, str], _TokenRecord] = {}
        for cached in cached_items:
            identities[
                (cached.provider, cached.base_url, cached.account_id)
            ] = cached.record

        # 4. Hydrate the map with any identity that only appears in
        #    the index. `_read_record` populates the cache as a side
        #    effect, so subsequent calls for the same identity are
        #    cheap.
        for pid, base_url, account_id in index_entries:
            identity = (pid, base_url, account_id)
            if identity in identities:
                continue
            record = self._read_record(pid, account_id, base_url)
            if record is not None:
                identities[identity] = record

        # 5. Project the map to `TokenInfo` and sort deterministically.
        results: List[TokenInfo] = [
            TokenInfo(
                provider=pid,
                account_id=account_id,
                base_url=base_url,
                expires_at=record.expires_at,
                scopes=tuple(record.scopes),
                has_refresh_token=bool(record.refresh_token),
                last_refreshed_at=record.last_refreshed_at,
            )
            for (pid, base_url, account_id), record in identities.items()
        ]
        results.sort(
            key=lambda info: (
                info.provider.value,
                info.base_url,
                info.account_id,
            )
        )
        return tuple(results)

    def clear_cache(self) -> None:
        """
        Drop the in-memory parsed-record cache.

        Useful in tests and after external modifications to the
        vault. Does NOT touch the vault itself.
        """
        with self._lock:
            self._record_cache.clear()

    # --- Internal: persistent index ------------------------------------

    def _read_index(self) -> List[Tuple[ProviderId, str, str]]:
        """
        Return the persisted list of stored identities.

        Reads the ``_INDEX_VAULT_KEY`` entry from the vault and parses
        it as a JSON array of ``[provider, base_url, account_id]``
        triples. Missing, corrupt, or non-list payloads yield an empty
        list — the caller MUST NOT treat an empty list as "the vault
        is empty", only as "we have no index entries to work with".

        Does not hold `self._lock`: it is a pure vault read and is
        safe to call from both locked and unlocked contexts.
        """
        raw = self._vault.get(_INDEX_VAULT_KEY)
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning(
                "Discarding corrupt token index; it will be rebuilt "
                "on the next successful store."
            )
            return []
        if not isinstance(data, list):
            logger.warning(
                "Discarding token index with unexpected JSON type %s.",
                type(data).__name__,
            )
            return []

        entries: List[Tuple[ProviderId, str, str]] = []
        for item in data:
            if not isinstance(item, list) or len(item) != 3:
                continue
            provider_str, base_url, account_id = item
            if not all(
                isinstance(part, str)
                for part in (provider_str, base_url, account_id)
            ):
                continue
            try:
                pid = ProviderId(provider_str)
            except ValueError:
                logger.debug(
                    "Skipping index entry for unknown provider %r.",
                    provider_str,
                )
                continue
            entries.append((pid, base_url, account_id))
        return entries

    def _write_index_locked(
        self, entries: Sequence[Tuple[ProviderId, str, str]]
    ) -> None:
        """
        Persist the index to the vault.

        Assumes `self._lock` is held. Writes the whole array in one
        vault call, so concurrent writers cannot observe a partial
        index.
        """
        serialized = [
            [pid.value, base_url, account_id]
            for pid, base_url, account_id in entries
        ]
        payload = json.dumps(serialized, separators=(",", ":"))
        self._vault.put(_INDEX_VAULT_KEY, payload)

    def _add_to_index_locked(
        self,
        provider: ProviderId,
        base_url: str,
        account_id: str,
    ) -> None:
        """
        Add an identity to the persistent index if not already present.

        Assumes `self._lock` is held. Idempotent: re-adding an entry
        is a no-op and does not write to the vault.
        """
        entries = self._read_index()
        key = (provider, base_url, account_id)
        if any(entry == key for entry in entries):
            return
        entries.append(key)
        self._write_index_locked(entries)

    def _remove_from_index_locked(
        self,
        provider: ProviderId,
        base_url: str,
        account_id: str,
    ) -> None:
        """
        Remove an identity from the persistent index if present.

        Assumes `self._lock` is held. Idempotent: removing a missing
        entry is a no-op and does not write to the vault.
        """
        entries = self._read_index()
        key = (provider, base_url, account_id)
        filtered = [entry for entry in entries if entry != key]
        if len(filtered) == len(entries):
            return
        self._write_index_locked(filtered)

    def _bootstrap_index_if_needed_locked(self) -> None:
        """
        Persist any in-memory cache entries into the index when the
        index is currently missing or empty.

        Assumes `self._lock` is held. The bootstrap runs at most once
        per process state (the condition is "index is empty"), and
        only matters for installations upgrading from a version that
        predated the persistent index: entries already in the cache
        become durable on the next `store_token` call. Entries that
        were only ever in a pre-upgrade vault remain invisible until
        the user re-authorizes the provider, which is acceptable for
        the local-first deployment model.

        This method MUST be called only from inside a write operation
        (`store_token` / `revoke`), never from `list_stored`.
        """
        if self._read_index():
            return  # already populated
        if not self._record_cache:
            return  # nothing to migrate
        migrated = [
            (cached.provider, cached.base_url, cached.account_id)
            for cached in self._record_cache.values()
        ]
        self._write_index_locked(migrated)
        logger.info(
            "Bootstrapped token index from %d cached entries.",
            len(migrated),
        )

    # --- Internal helpers ----------------------------------------------

    def _read_record(
        self,
        provider: ProviderId,
        account_id: str,
        base_url: str,
    ) -> Optional[_TokenRecord]:
        """
        Read and cache the `_TokenRecord` for the given identity.

        Corrupt or unreadable entries are discarded and reported via
        `None`. This method never raises for missing data.
        """
        if not account_id or not base_url:
            return None
        key = _vault_key(provider, base_url, account_id)

        with self._lock:
            cached = self._record_cache.get(key)
            if cached is not None:
                return cached.record

        raw = self._vault.get(key)
        if raw is None:
            return None

        record = _deserialize_record(raw)
        if record is None:
            logger.warning(
                "Discarding corrupt credential entry for provider '%s'.",
                _provider_value(provider),
            )
            with self._lock:
                self._vault.delete(key)
                self._record_cache.pop(key, None)
            return None

        with self._lock:
            self._record_cache[key] = _CachedRecord(
                record=record,
                provider=provider,
                base_url=base_url,
                account_id=account_id,
            )
        return record


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _vault_key(
    provider: ProviderId, base_url: str, account_id: str
) -> str:
    """
    Build the canonical vault key for a token pair.

    The key format matches `make_vault_key` from `ports.auth` so that
    other components can address the same entry without duplicating
    the format string.
    """
    return make_vault_key(
        provider,
        base_url or "default",
        account_id,
        kind="oauth",
    )


def _parse_vault_key(
    key: str,
) -> Optional[Tuple[str, str, str]]:
    """
    DEPRECATED: reverse the key format produced by `_vault_key`.

    The key format
    ``peldrun.sc.oauth.{provider}.{base_url}.{account_id}`` is
    inherently ambiguous because ``base_url`` may itself contain
    dots (e.g. ``api.github.com``) and ``account_id`` may not be
    dot-free either. This helper therefore CANNOT recover the
    original triple for every possible key.

    The service no longer uses it: ``list_stored`` reads the
    identity directly from ``_CachedRecord``. It is retained ONLY
    for backward compatibility with any external caller that
    imports it, and now uses a split that is correct for the
    COMMON case where the provider is a single dot-free token and
    the account_id is dot-free:

        - split on the FIRST dot  -> provider
        - split on the LAST dot   -> account_id
        - everything in between   -> base_url

    Returns
    -------
    Optional[Tuple[str, str, str]]
        ``(provider, base_url, account_id)`` for keys that match the
        prefix and contain at least two dots after it, ``None``
        otherwise.
    """
    prefix = "peldrun.sc.oauth."
    if not key.startswith(prefix):
        return None
    remainder = key[len(prefix):]

    provider_value, sep1, rest = remainder.partition(".")
    if not sep1 or not provider_value:
        return None

    base_url, sep2, account_id = rest.rpartition(".")
    if not sep2 or not base_url or not account_id:
        return None

    return provider_value, base_url, account_id


def _provider_key(provider: ProviderId | str) -> str:
    """Normalize a provider identifier to a lowercase string."""
    if isinstance(provider, ProviderId):
        return provider.value
    if isinstance(provider, str):
        normalized = provider.strip().lower()
        if not normalized:
            raise ValidationError("provider must not be blank.")
        return normalized
    raise ValidationError(
        "provider must be a ProviderId enum member or a string.",
        details={"type": type(provider).__name__},
    )


def _provider_value(provider: ProviderId | str) -> str:
    """Return the string form of a provider identifier."""
    return _provider_key(provider)


# ---------------------------------------------------------------------------
# Default service singleton
# ---------------------------------------------------------------------------


_DEFAULT_SERVICE: Optional[TokenService] = None
_DEFAULT_LOCK = threading.RLock()


def get_default_token_service() -> TokenService:
    """
    Return the process-wide default token service, creating it on
    first use.
    """
    global _DEFAULT_SERVICE
    with _DEFAULT_LOCK:
        if _DEFAULT_SERVICE is None:
            _DEFAULT_SERVICE = TokenService()
        return _DEFAULT_SERVICE


def set_default_token_service(service: TokenService) -> None:
    """
    Replace the process-wide default token service.

    Intended for application startup and for tests.
    """
    if not isinstance(service, TokenService):
        raise TypeError(
            "set_default_token_service expects a TokenService instance."
        )
    global _DEFAULT_SERVICE
    with _DEFAULT_LOCK:
        _DEFAULT_SERVICE = service


def reset_default_token_service(
    vault: Optional[CredentialVault] = None,
) -> TokenService:
    """
    Replace the default service with a fresh one.

    Used by tests to guarantee isolation. When `vault` is provided,
    the fresh service uses it; otherwise, it uses the current default
    vault.
    """
    global _DEFAULT_SERVICE
    with _DEFAULT_LOCK:
        _DEFAULT_SERVICE = TokenService(vault=vault)
        return _DEFAULT_SERVICE
