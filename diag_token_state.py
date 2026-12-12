# Diagnostic script: inspect token state WITHOUT importing the
# source_control_facade package (which currently has a circular
# import when imported from a script). We only import:
#   - the token service (independent of the facade)
#   - the ProviderId enum (independent)
#   - connections.json is read directly from disk.
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from integrations.source_control.security.token_service import (  # noqa: E402
    get_default_token_service,
)
from integrations.source_control.domain.enums import ProviderId  # noqa: E402


CONN_FILE = (
    Path(__file__).resolve().parent
    / "backend"
    / "data"
    / "source_control"
    / "connections.json"
)


async def main() -> None:
    ts = get_default_token_service()

    # --- 1. Token service view --------------------------------------
    print("=== token_service.list_stored() ===")
    stored = []
    try:
        stored = list(ts.list_stored())
        print(f"count: {len(stored)}")
        for i, entry in enumerate(stored):
            print(
                f"  [{i}] provider={entry.provider.value!r} "
                f"account_id={entry.account_id!r} "
                f"base_url={entry.base_url!r} "
                f"has_refresh={entry.has_refresh_token} "
                f"expires_at={entry.expires_at}"
            )
    except Exception as exc:
        print(f"  FAILED: {type(exc).__name__}: {exc}")

    # --- 2. get_access_token for each -------------------------------
    print()
    print("=== get_access_token ===")
    for entry in stored:
        try:
            token = ts.get_access_token(
                entry.provider, entry.account_id, entry.base_url
            )
            if token:
                print(
                    f"  OK   provider={entry.provider.value} "
                    f"account_id={entry.account_id!r} "
                    f"base_url={entry.base_url!r} "
                    f"token_len={len(token)} "
                    f"prefix={token[:10]!r}..."
                )
            else:
                print(
                    f"  NONE provider={entry.provider.value} "
                    f"account_id={entry.account_id!r} "
                    f"base_url={entry.base_url!r}"
                )
        except Exception as exc:
            print(
                f"  FAILED for account_id={entry.account_id!r}: "
                f"{type(exc).__name__}: {exc}"
            )

    # --- 3. get_token_info (expiry) --------------------------------
    print()
    print("=== get_token_info (expiry check) ===")
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    for entry in stored:
        try:
            info = ts.get_token_info(
                entry.provider, entry.account_id, entry.base_url
            )
            if info is None:
                print(
                    f"  None for account_id={entry.account_id!r}"
                )
                continue
            expires = info.expires_at
            expired_str = "unknown"
            if expires is not None:
                if expires.tzinfo is None:
                    expired_str = (
                        "EXPIRED (naive timestamp; assume UTC)"
                        if expires.replace(tzinfo=timezone.utc) <= now
                        else "valid (naive)"
                    )
                else:
                    expired_str = (
                        f"EXPIRED at {expires.isoformat()}"
                        if expires <= now
                        else f"valid until {expires.isoformat()}"
                    )
            print(
                f"  account_id={entry.account_id!r} "
                f"base_url={entry.base_url!r} "
                f"expires_at={expires} "
                f"[{expired_str}]"
            )
        except Exception as exc:
            print(
                f"  FAILED for account_id={entry.account_id!r}: "
                f"{type(exc).__name__}: {exc}"
            )

    # --- 4. connections.json on disk --------------------------------
    print()
    print("=== connections.json (on disk) ===")
    if CONN_FILE.is_file():
        try:
            data = json.loads(
                CONN_FILE.read_text(encoding="utf-8")
            )
            print(f"  schema_version: {data.get('schema_version')}")
            conns = data.get("connections", [])
            print(f"  count: {len(conns)}")
            for i, c in enumerate(conns):
                print(
                    f"  [{i}] provider={c.get('provider')!r} "
                    f"account_id={c.get('account_id')!r} "
                    f"base_url={c.get('base_url')!r} "
                    f"auth_source={c.get('auth_source')!r} "
                    f"connected_at={c.get('connected_at')!r}"
                )
        except Exception as exc:
            print(f"  FAILED: {type(exc).__name__}: {exc}")
    else:
        print(f"  NOT FOUND: {CONN_FILE}")


if __name__ == "__main__":
    asyncio.run(main())
