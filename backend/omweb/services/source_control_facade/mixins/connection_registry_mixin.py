# backend/omweb/services/source_control_facade/mixins/connection_registry_mixin.py
"""
Connection registry persistence and access helpers.

This mixin owns the FACADE-PRIVATE metadata that maps a provider
name to its ``_ConnectionRecord`` (which carries account ID, base
URL, username, and timestamps — never tokens). It also owns the
on-disk provider-config file that stores the user-provided OAuth
Client IDs (Client Secrets go to the vault, not to the JSON file).

Every method in this module is a mechanical extraction of a method
from the pre-split ``source_control_facade.py``; bodies are copied
verbatim, including all docstrings and inline comments. The only
transformation is the class wrapper that lets the concrete
``SourceControlFacade`` inherit from it.

Methods owned by this mixin:

    - _connections_path
    - _load_connections
    - _save_connections
    - _get_connection
    - _maybe_reload_connections
    - _set_connection
    - _remove_connection
    - _provider_config_path
    - _load_provider_configs
    - _save_provider_configs
    - _is_provider_configured

The mixin relies on the following attributes being set by the
concrete facade's ``__init__`` before any of these methods are
called:

    - self._data_root             (Path)
    - self._connections           (Dict[str, _ConnectionRecord])
    - self._connections_mtime_ns  (int)
    - self.vault                  (CredentialVault)
"""

from __future__ import annotations

# Re-export the entire import surface of the package. This mirrors
# the exact set of names the pre-split monolithic module had at its
# top level (both ``backend.integrations...`` and
# ``integrations...`` fallbacks), so no mixin has to duplicate the
# try/except import blocks that ``.._imports`` already centralises.
from .._imports import *  # noqa: F401,F403

from .._connection_record import _ConnectionRecord
from .._constants import (
    _CONNECTIONS_FILE_NAME,
    _PROVIDER_CONFIG_FILE_NAME,
)


class ConnectionRegistryMixin:
    """Connection registry persistence and access helpers."""

    # ------------------------------------------------------------------
    # 1. Connection registry helpers
    # ------------------------------------------------------------------

    def _connections_path(self) -> Path:
        return self._data_root / _CONNECTIONS_FILE_NAME

    def _load_connections(self) -> None:
        """Load the persisted connection index, if present and readable.

        Also records the file's ``st_mtime_ns`` so that
        ``_maybe_reload_connections`` can detect subsequent external
        writes (another worker, or a different module instance) and
        keep the in-memory dict fresh.

        The load builds a NEW dict and swaps it into place only after
        parsing completes successfully. This is safe against readers
        that hold a reference to the old ``_connections`` dict while
        the reload happens.
        """
        path = self._connections_path()
        if not path.exists():
            self._connections = {}
            self._connections_mtime_ns = 0
            return
        try:
            # Capture mtime BEFORE reading so that a concurrent
            # writer cannot leave us with "new content, old mtime".
            pre_stat = path.stat()
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning(
                "Failed to read connections index %s: %s",
                path,
                type(exc).__name__,
            )
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning(
                "Connections index %s is not valid JSON: %s",
                path,
                type(exc).__name__,
            )
            return
        if not isinstance(data, dict):
            logger.warning(
                "Connections index %s is not a JSON object.", path
            )
            return

        new_connections: Dict[str, _ConnectionRecord] = {}
        for item in data.get("connections", []):
            if not isinstance(item, dict):
                continue
            try:
                record = _ConnectionRecord.from_dict(item)
            except (KeyError, ValueError):
                continue
            new_connections[record.provider] = record

        # Atomic swap: concurrent readers see either the old dict
        # or the new one, never a partially-populated one.
        self._connections = new_connections
        self._connections_mtime_ns = pre_stat.st_mtime_ns

        logger.info(
            "Loaded %d connection(s) from %s "
            "(pid=%d, module=%s, facade_id=%x)",
            len(new_connections),
            path,
            os.getpid(),
            __name__,
            id(self),
        )

    def _save_connections(self) -> None:
        """
        Persist the connection index atomically.

        Schema version 2 adds the `auth_source` field to every
        connection record. The migration from version 1 is purely
        additive: `_load_connections` accepts records without the
        field and defaults them to "legacy_unknown", so a version 1
        file is read correctly and upgraded in place on the next
        write without any data loss.
        """
        path = self._connections_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 2,
            "connections": [
                record.to_dict() for record in self._connections.values()
            ],
        }
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(path)
        # Refresh the tracked mtime after our own write so that the
        # next `_maybe_reload_connections` call does NOT treat our
        # own write as an external change. If the stat fails, leave
        # the previous value in place; the next call will reload on
        # the next mtime change, which is harmless.
        try:
            self._connections_mtime_ns = path.stat().st_mtime_ns
        except OSError:
            pass

    def _get_connection(self, provider: ProviderId | str) -> Optional[_ConnectionRecord]:
        self._maybe_reload_connections()
        key = provider.value if isinstance(provider, ProviderId) else str(provider)
        return self._connections.get(key)

    def _maybe_reload_connections(self) -> None:
        """Reload the connection index from disk if it has changed.

        Multi-worker deployments and double-import scenarios give
        each process (or each module instance) its own
        ``_connections`` dict. When the device flow completes in
        one process, it writes ``connections.json``; other
        processes would otherwise keep serving the stale in-memory
        state forever. This method detects the file change (via
        ``st_mtime_ns``) and reloads the dict on the next access.

        The cost is a single ``stat()`` per ``_get_connection``
        call -- negligible next to the HTTP round-trip that
        triggered it. No file read happens unless the mtime has
        actually changed, so the steady-state "no disk I/O per
        request" requirement is preserved.
        """
        try:
            path = self._connections_path()
            if not path.exists():
                return
            current_mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return
        if current_mtime_ns == self._connections_mtime_ns:
            return
        logger.info(
            "Connections index changed on disk "
            "(mtime_ns: %d -> %d); reloading "
            "(pid=%d, module=%s, facade_id=%x).",
            self._connections_mtime_ns,
            current_mtime_ns,
            os.getpid(),
            __name__,
            id(self),
        )
        self._load_connections()

    def _set_connection(self, record: _ConnectionRecord) -> None:
        logger.info(
            "Setting connection for '%s' "
            "(pid=%d, module=%s, facade_id=%x); "
            "total connections after set: %d",
            record.provider,
            os.getpid(),
            __name__,
            id(self),
            len(self._connections) + 1,
        )
        self._connections[record.provider] = record
        self._save_connections()

    def _remove_connection(self, provider: ProviderId | str) -> Optional[_ConnectionRecord]:
        key = provider.value if isinstance(provider, ProviderId) else str(provider)
        record = self._connections.pop(key, None)
        if record is not None:
            self._save_connections()
        return record

    def _provider_config_path(self) -> Path:
        return self._data_root / _PROVIDER_CONFIG_FILE_NAME

    def _load_provider_configs(self) -> Dict[str, str]:
        """Load the provider configs (Client IDs) from disk."""
        path = self._provider_config_path()
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to load provider configs: %s", type(exc).__name__)
            return {}

    def _save_provider_configs(self, configs: Dict[str, str]) -> None:
        """Save the provider configs (Client IDs) to disk atomically."""
        path = self._provider_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(configs, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _is_provider_configured(self, provider_id: str) -> bool:
        """Check if both Client ID (JSON) and Client Secret (Vault) exist."""
        configs = self._load_provider_configs()
        client_id = configs.get(provider_id)
        if not client_id:
            return False

        secret_key = f"peldrun.sc.oauth_secret_{provider_id}"
        secret = self.vault.get(secret_key)
        return bool(secret)
