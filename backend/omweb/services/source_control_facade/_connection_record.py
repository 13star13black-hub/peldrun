# backend/omweb/services/source_control_facade/_connection_record.py
"""
Facade-private connection record dataclass.

``_ConnectionRecord`` carries only identifiers and timestamps — never
tokens. It is extracted here so that both the connection registry
mixin and the facade ``__init__`` can import it without any circular
dependency on the facade class itself.

The body of the dataclass, including every field docstring and the
``to_dict`` / ``from_dict`` methods, is preserved verbatim from the
pre-split module.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Mapping, Optional


@dataclass(frozen=True)
class _ConnectionRecord:
    """
    Facade-private metadata for a provider connection.

    The record carries only identifiers and timestamps. It never
    contains tokens, refresh tokens, or any other secret. Tokens are
    stored in the OS credential vault and addressed via
    `(provider, account_id, base_url)`.

    `auth_source` identifies which authentication strategy created
    the connection. Values:

        - "managed"        : PELDRUN GitHub App via Device Flow.
        - "byoa"           : User-provided OAuth App.
        - "legacy_unknown" : A connection that predates the
                             introduction of `auth_source`. It is
                             preserved as-is and never converted
                             automatically; the user must
                             explicitly re-authorize to move it to
                             managed or byoa.

    The field is always present on new records; `from_dict` defaults
    it to "legacy_unknown" for records written by an older version,
    so no destructive migration is required.
    """

    provider: str
    account_id: str
    base_url: str
    username: str
    connected_at: datetime
    last_validated_at: Optional[datetime] = None
    auth_source: str = "legacy_unknown"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "account_id": self.account_id,
            "base_url": self.base_url,
            "username": self.username,
            "connected_at": self.connected_at.isoformat(),
            "last_validated_at": (
                self.last_validated_at.isoformat()
                if self.last_validated_at
                else None
            ),
            "auth_source": self.auth_source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "_ConnectionRecord":
        raw_source = data.get("auth_source")
        if isinstance(raw_source, str) and raw_source.strip():
            auth_source = raw_source.strip().lower()
        else:
            auth_source = "legacy_unknown"
        return cls(
            provider=str(data["provider"]),
            account_id=str(data["account_id"]),
            base_url=str(data["base_url"]),
            username=str(data.get("username") or ""),
            connected_at=datetime.fromisoformat(str(data["connected_at"])),
            last_validated_at=(
                datetime.fromisoformat(str(data["last_validated_at"]))
                if data.get("last_validated_at")
                else None
            ),
            auth_source=auth_source,
        )
