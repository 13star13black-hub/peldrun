# backend/omweb/routers/store/tool_catalog.py
"""
Tool catalog HTTP endpoints.

Exposes the ToolCatalog to the store frontend:

    GET    /catalog                    merged catalog + derived install state
    GET    /catalog/status             remote/cache diagnostics
    POST   /catalog/refresh            force a remote catalog refresh
    GET    /catalog/{item_id}          single catalog item + install state
    POST   /catalog/{item_id}/install  download + verify + install + activate

Mounting contract:
    This router MUST be mounted with the SAME prefix as the tool bundles
    router (wired in omweb.main). Uninstall, rollback, and health are NOT
    duplicated here: they already exist on /bundles/{bundle_id} and remain
    the single source of truth for installed-bundle lifecycle.

Route ordering:
    Static paths (/catalog/status, /catalog/refresh) are declared before
    /catalog/{item_id} so FastAPI never captures them as an item id.

Errors are structured exactly like the bundle endpoints:
    {"error": ..., "code": ..., "details": {...}}
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query

from omweb.routers.store.bundles import get_bundle_manager
from omweb.tools.bundles import (
    BundleError,
    BundleManifestError,
    BundleSecurityError,
    BundleStorageError,
    BundleValidationError,
)
from omweb.tools.catalog import (
    CatalogItemNotFoundError,
    ToolCatalogError,
    get_tool_catalog,
)
from omweb.tools.registry import tool_registry

logger = logging.getLogger("omweb.routers.store.tool_catalog")

router = APIRouter()


# ---------------------------------------------------------------------------
# Error normalization
# ---------------------------------------------------------------------------

_CATALOG_HTTP_STATUS: Dict[str, int] = {
    "TOOL_CATALOG_ITEM_NOT_FOUND": 404,
    "TOOL_CATALOG_NOT_INSTALLABLE": 400,
    "TOOL_CATALOG_UNSAFE_URL": 400,
    "TOOL_CATALOG_CHECKSUM_MISMATCH": 400,
    "TOOL_CATALOG_TOO_LARGE": 413,
    "TOOL_CATALOG_TIMEOUT": 504,
    "TOOL_CATALOG_HTTP_ERROR": 502,
    "TOOL_CATALOG_EMPTY_BODY": 502,
    "TOOL_CATALOG_DOWNLOAD_FAILED": 502,
    "TOOL_CATALOG_ACTIVATION_FAILED": 500,
}


def _catalog_error(exc: ToolCatalogError) -> HTTPException:
    """Map a catalog error code onto its transport-level HTTP status."""
    return HTTPException(
        status_code=_CATALOG_HTTP_STATUS.get(exc.code, 400),
        detail=exc.to_dict(),
    )


def _bundle_error(exc: BundleError, *, http_status: int) -> HTTPException:
    """Reuse the bundle error contract for install-pipeline failures."""
    return HTTPException(status_code=http_status, detail=exc.to_dict())


# ---------------------------------------------------------------------------
# Install-state derivation
# ---------------------------------------------------------------------------

def _tools_snapshot() -> Dict[str, Dict[str, Any]]:
    """
    Take ONE registry snapshot per request.

    Calling get_tool() per catalog item would trigger a full list_tools()
    scan (directory walk + manifest reads) for every item. A single
    snapshot keeps the endpoint O(items) in memory only.
    """
    snapshot: Dict[str, Dict[str, Any]] = {}
    for tool in tool_registry.list_tools():
        if isinstance(tool, dict) and tool.get("id"):
            snapshot[str(tool["id"])] = tool
    return snapshot


def _install_state(
    item_id: str,
    catalog_version: str,
    tools_by_id: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Derive the UI install state from the effective registry view.

    ``shadowed`` is the critical field: ToolRegistry resolves built-ins and
    legacy single-file tools BEFORE bundles. If a non-bundle tool already
    owns this id, a catalog install would be registered on disk but never
    executed. The UI must warn instead of implying success.
    """
    tool = tools_by_id.get(item_id)
    if tool is None:
        return {
            "is_installed": False,
            "installed_version": None,
            "needs_update": False,
            "is_enabled": False,
            "source": None,
            "shadowed": False,
        }

    installed_version = tool.get("version")
    source = tool.get("source") or (
        "builtin" if tool.get("is_builtin") else "custom_file"
    )
    return {
        "is_installed": True,
        "installed_version": installed_version,
        "needs_update": bool(installed_version and installed_version != catalog_version),
        "is_enabled": bool(tool.get("is_enabled", False)),
        "source": source,
        "shadowed": source != "bundle",
    }


def _serialize_item(item: Any, tools_by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    payload = item.model_dump()
    payload["install_state"] = _install_state(item.id, item.version, tools_by_id)
    return payload


# ---------------------------------------------------------------------------
# Per-item install locks
# ---------------------------------------------------------------------------

_install_locks: Dict[str, asyncio.Lock] = {}
_locks_guard = asyncio.Lock()


async def _install_lock_for(item_id: str) -> asyncio.Lock:
    """
    Return the install lock for an item, creating it on first use.

    install_bundle() runs pip synchronously and mutates registry.json; two
    concurrent installs of the same id would race on the same files. The
    guard lock only protects lock creation, never the install itself.
    """
    async with _locks_guard:
        lock = _install_locks.get(item_id)
        if lock is None:
            lock = asyncio.Lock()
            _install_locks[item_id] = lock
        return lock


# ---------------------------------------------------------------------------
# 1. List catalog
# ---------------------------------------------------------------------------

@router.get("/catalog")
async def list_catalog(
    refresh: bool = Query(False, description="Force a remote catalog refresh"),
):
    """Return every catalog item with its derived install state."""
    catalog = get_tool_catalog()
    try:
        await catalog.ensure_fresh(force=refresh)
    except Exception as exc:
        # A failing remote must never break the catalog view; builtin and
        # cached items remain usable.
        logger.warning("Catalog refresh skipped: %s", exc)

    tools_by_id = _tools_snapshot()
    items = [_serialize_item(item, tools_by_id) for item in catalog.list_items()]
    return {"items": items, "total": len(items)}


# ---------------------------------------------------------------------------
# 2. Diagnostics
# ---------------------------------------------------------------------------

@router.get("/catalog/status")
async def catalog_status():
    """Expose cache age, negative-cache window, and last remote error."""
    return {"status": get_tool_catalog().get_status()}


# ---------------------------------------------------------------------------
# 3. Force refresh
# ---------------------------------------------------------------------------

@router.post("/catalog/refresh")
async def refresh_catalog():
    """Bypass both TTLs and re-fetch the remote catalog."""
    catalog = get_tool_catalog()
    ok = await catalog.refresh()
    return {
        "status": "success" if ok else "unavailable",
        "refreshed": ok,
        "catalog": catalog.get_status(),
    }


# ---------------------------------------------------------------------------
# 4. Item detail
# ---------------------------------------------------------------------------

@router.get("/catalog/{item_id}")
async def get_catalog_item(item_id: str):
    catalog = get_tool_catalog()
    try:
        await catalog.ensure_fresh()
    except Exception:
        pass

    item = catalog.get_item(item_id)
    if item is None:
        raise _catalog_error(CatalogItemNotFoundError(item_id))
    return {"item": _serialize_item(item, _tools_snapshot())}


# ---------------------------------------------------------------------------
# 5. Install from catalog
# ---------------------------------------------------------------------------

@router.post("/catalog/{item_id}/install")
async def install_from_catalog(item_id: str):
    """
    Download, verify, install, and activate a catalog tool.

    The response includes the effective registry entry (``tool``) so the
    caller can prove the tool is discoverable and enabled immediately,
    without a second round-trip.
    """
    catalog = get_tool_catalog()
    lock = await _install_lock_for(item_id)
    if lock.locked():
        raise HTTPException(status_code=409, detail={
            "error": f"An install for {item_id!r} is already in progress.",
            "code": "TOOL_CATALOG_INSTALL_IN_PROGRESS",
            "details": {"item_id": item_id},
        })

    async with lock:
        try:
            result = await catalog.install_from_catalog(item_id)
        except ToolCatalogError as exc:
            logger.info("Catalog install rejected: %s", exc)
            raise _catalog_error(exc)
        except (BundleValidationError, BundleManifestError, BundleSecurityError) as exc:
            logger.info("Catalog bundle rejected: %s", exc)
            raise _bundle_error(exc, http_status=400)
        except BundleStorageError as exc:
            logger.warning("Catalog install storage error: %s", exc)
            raise _bundle_error(exc, http_status=500)
        except BundleError as exc:
            logger.warning("Catalog install error: %s", exc)
            raise _bundle_error(exc, http_status=400)
        except Exception as exc:
            logger.exception("Unexpected catalog install error")
            raise HTTPException(status_code=500, detail={
                "error": str(exc),
                "code": "TOOL_CATALOG_INSTALL_FAILED",
                "details": {"exception_type": type(exc).__name__},
            })

        manager = get_bundle_manager()
        return {
            "status": "success",
            "bundle": result.model_dump(),
            "tool": tool_registry.get_tool(result.id),
            "registry": {"total_bundles": len(manager.list_bundles())},
        }
