# backend/omweb/tools/catalog/catalog.py
"""
Tool catalog: merged builtin + remote + custom sources with one-click install.

Mirrors ``omweb.skills.catalog`` but delegates installation to the SHARED
BundleManager singleton so catalog installs and manual ZIP uploads run the
exact same validate -> extract -> manifest -> pip -> blob -> register ->
activate pipeline (backend/storage/store/tools).

Integration contract (verified against the live tool stack):
    * One BundleManager instance only. The router-level singleton owns the
      registry cache; a second instance would desynchronize /bundles reads.
    * After install: invalidate the ToolRegistry instance cache and force
      the enablement flag, so upgrades load fresh code and a previously
      disabled id becomes active immediately (no restart required).
    * Catalog IDs must equal bundle manifest IDs; non-canonical or reserved
      IDs are rejected / marked preview-only instead of being rewritten.

Sources (merge priority, lowest first): builtin -> remote -> custom -> extra.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, TYPE_CHECKING

import httpx

from omweb.tools.catalog.errors import (
    CatalogChecksumError,
    CatalogDownloadError,
    CatalogItemNotFoundError,
    CatalogNotInstallableError,
    ToolCatalogError,
)
from omweb.tools.catalog.schema import ToolCatalogItem
from omweb.tools.registry import (
    RESERVED_BUILTIN_IDS,
    sanitize_tool_identifier,
    tool_registry,
)

if TYPE_CHECKING:  # pragma: no cover
    from omweb.tools.bundles.manager import BundleManager
    from omweb.tools.bundles.schema import BundleInstallResult

logger = logging.getLogger("omweb.tools.catalog")

# -- Constants ---------------------------------------------------------------

BUILTIN_CATALOG_FILENAME = "builtin_catalog.json"
CUSTOM_CATALOG_ENV_VAR = "PELDRUN_TOOL_CATALOG_PATH"
REMOTE_CATALOG_ENV_VAR = "PELDRUN_TOOL_CATALOG_URL"
ENABLED_ENV_VAR = "PELDRUN_TOOL_CATALOG_ENABLED"

# Empty by default: the official tool catalog repository is not published
# yet. Operators point this at their GitHub Pages / raw catalog.json URL.
DEFAULT_REMOTE_CATALOG_URL = "https://peldrunai.github.io/peldrun-tool-catalog/catalog.json"

REMOTE_CATALOG_CACHE_FILENAME = "tool_catalog_remote_cache.json"
REMOTE_CATALOG_TTL_SECONDS = 24 * 60 * 60
REMOTE_CATALOG_NEGATIVE_TTL_SECONDS = 5 * 60
REMOTE_CATALOG_FETCH_TIMEOUT_SECONDS = 15.0
REMOTE_CATALOG_MAX_BYTES = 2 * 1024 * 1024
REMOTE_CATALOG_MAX_REDIRECTS = 3
REMOTE_CATALOG_CACHE_SCHEMA_VERSION = 1

DOWNLOAD_TIMEOUT_SECONDS = 120.0
MAX_DOWNLOAD_REDIRECTS = 3
MAX_TOOL_ZIP_BYTES = 50 * 1024 * 1024  # 50 MB hard cap for tool bundles


# -- Helpers -----------------------------------------------------------------

def _resolve_remote_catalog_url() -> str:
    if REMOTE_CATALOG_ENV_VAR in os.environ:
        return os.environ[REMOTE_CATALOG_ENV_VAR].strip()
    return DEFAULT_REMOTE_CATALOG_URL


def _is_catalog_enabled() -> bool:
    raw = os.environ.get(ENABLED_ENV_VAR, "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _default_cache_dir() -> Path:
    # backend/omweb/tools/catalog/catalog.py -> backend/data
    backend_root = Path(__file__).resolve().parent.parent.parent.parent
    return backend_root / "data"


def _parse_catalog_payload(payload: Any, *, source_path: Path) -> Dict[str, ToolCatalogItem]:
    """Parse a catalog JSON document; skip malformed items, keep the rest."""
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        logger.warning("Tool catalog %s has no 'items' array; ignoring.", source_path)
        return {}

    items: Dict[str, ToolCatalogItem] = {}
    for idx, raw in enumerate(payload["items"]):
        if not isinstance(raw, dict):
            continue
        try:
            item = ToolCatalogItem.model_validate(raw)
        except Exception as exc:
            logger.warning(
                "Tool catalog %s: item %d failed validation (%s); skipping.",
                source_path, idx, exc,
            )
            continue

        # The registry sanitizes legacy ids, but BundleManager keeps
        # manifest.id verbatim. Reject non-canonical catalog ids so the
        # frontend "Installed" badge comparison never desynchronizes.
        if sanitize_tool_identifier(item.id) != item.id:
            logger.warning(
                "Tool catalog %s: item %r id is not canonical; skipping.",
                source_path, item.id,
            )
            continue

        # A bundle sharing a reserved builtin id is shadowed by list_tools,
        # so installing it would produce an invisible tool. Preview only.
        if item.id in RESERVED_BUILTIN_IDS:
            item.installable = False
            item.installability_reason = (
                "Preview only: id is reserved by a built-in tool."
            )

        items[item.id] = item
    return items


def _load_builtin_catalog() -> Dict[str, ToolCatalogItem]:
    path = Path(__file__).resolve().parent / BUILTIN_CATALOG_FILENAME
    if not path.is_file():
        return {}
    try:
        return _parse_catalog_payload(json.loads(path.read_text(encoding="utf-8")), source_path=path)
    except Exception as exc:
        logger.warning("Builtin tool catalog unreadable: %s", exc)
        return {}


def _load_custom_catalog() -> Dict[str, ToolCatalogItem]:
    raw = os.environ.get(CUSTOM_CATALOG_ENV_VAR, "").strip()
    if not raw:
        return {}
    try:
        path = Path(raw).expanduser().resolve()
        if not path.is_file():
            logger.warning("Custom tool catalog path %s does not exist.", path)
            return {}
        return _parse_catalog_payload(json.loads(path.read_text(encoding="utf-8")), source_path=path)
    except Exception as exc:
        logger.warning("Custom tool catalog unreadable: %s", exc)
        return {}


def _load_extra_paths(paths: Iterable[Path]) -> Dict[str, ToolCatalogItem]:
    merged: Dict[str, ToolCatalogItem] = {}
    for path in paths:
        try:
            if path.is_file():
                merged.update(
                    _parse_catalog_payload(json.loads(path.read_text(encoding="utf-8")), source_path=path)
                )
        except Exception as exc:
            logger.warning("Extra tool catalog %s unreadable: %s", path, exc)
    return merged


# -- ToolCatalog ---------------------------------------------------------------

class ToolCatalog:
    """Merged tool catalog with remote fetch, caching, and install orchestration."""

    def __init__(
        self,
        *,
        extra_paths: Optional[Iterable[Path]] = None,
        cache_dir: Optional[Path] = None,
        ttl_seconds: int = REMOTE_CATALOG_TTL_SECONDS,
        bundle_manager: Optional["BundleManager"] = None,
    ) -> None:
        self._extra_paths = [Path(p).expanduser().resolve() for p in (extra_paths or [])]
        self._bundle_manager = bundle_manager
        self._cache_dir = cache_dir or _default_cache_dir()
        self._cache_path = self._cache_dir / REMOTE_CATALOG_CACHE_FILENAME
        self._ttl_seconds = int(ttl_seconds)

        self._builtin_items: Dict[str, ToolCatalogItem] = {}
        self._custom_items: Dict[str, ToolCatalogItem] = {}
        self._extra_items: Dict[str, ToolCatalogItem] = {}
        self._remote_items: Dict[str, ToolCatalogItem] = {}
        self._items: Dict[str, ToolCatalogItem] = {}

        self._remote_loaded_at: float = 0.0
        self._remote_last_attempt_at: float = 0.0
        self._remote_last_error: Optional[str] = None

        self.reload()

    # -- Reads -----------------------------------------------------------

    def list_items(self) -> List[ToolCatalogItem]:
        items = list(self._items.values())
        items.sort(key=lambda i: (i.display_name or i.name or i.id).lower())
        return items

    def get_item(self, item_id: str) -> Optional[ToolCatalogItem]:
        return self._items.get(item_id) if item_id else None

    def get_or_raise(self, item_id: str) -> ToolCatalogItem:
        item = self.get_item(item_id)
        if item is None:
            raise CatalogItemNotFoundError(item_id)
        return item

    # -- Reload / merge ----------------------------------------------------

    def reload(self) -> int:
        self._builtin_items = _load_builtin_catalog()
        self._custom_items = _load_custom_catalog()
        self._extra_items = _load_extra_paths(self._extra_paths)
        self._load_remote_cache()
        self._rebuild_merged_items()
        logger.info("Tool catalog reloaded: %d items.", len(self._items))
        return len(self._items)

    def _rebuild_merged_items(self) -> None:
        merged: Dict[str, ToolCatalogItem] = {}
        merged.update(self._builtin_items)
        merged.update(self._remote_items)
        merged.update(self._custom_items)
        merged.update(self._extra_items)
        self._items = merged

    # -- Remote fetch (positive + negative TTL, never raises) ---------------

    async def ensure_fresh(self, force: bool = False) -> bool:
        if not _is_catalog_enabled():
            return False
        url = _resolve_remote_catalog_url()
        if not url:
            return True  # offline mode: builtin/custom only

        if not force:
            if self._remote_loaded_at > 0 and (time.time() - self._remote_loaded_at) <= self._ttl_seconds:
                return True
            if (
                self._remote_last_attempt_at > 0
                and (time.time() - self._remote_last_attempt_at) <= REMOTE_CATALOG_NEGATIVE_TTL_SECONDS
            ):
                return False

        ok = await self._fetch_remote(url)
        if ok:
            self._rebuild_merged_items()
        return ok

    async def refresh(self) -> bool:
        return await self.ensure_fresh(force=True)

    async def _fetch_remote(self, url: str) -> bool:
        # Record the attempt BEFORE any I/O so every failure path below
        # is covered by the negative cache window.
        self._remote_last_attempt_at = time.time()

        if not url.lower().startswith(("http://", "https://")):
            self._remote_last_error = f"Catalog URL scheme not HTTP(S): {url!r}"
            logger.warning(self._remote_last_error)
            return False

        try:
            async with httpx.AsyncClient(
                timeout=REMOTE_CATALOG_FETCH_TIMEOUT_SECONDS,
                follow_redirects=True,
                max_redirects=REMOTE_CATALOG_MAX_REDIRECTS,
            ) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code != 200:
                        self._remote_last_error = f"Catalog HTTP {response.status_code} from {url}"
                        logger.warning(self._remote_last_error)
                        return False
                    content = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                        content.extend(chunk)
                        if len(content) > REMOTE_CATALOG_MAX_BYTES:
                            self._remote_last_error = "Catalog exceeds size cap."
                            logger.warning(self._remote_last_error)
                            return False
                    raw = json.loads(bytes(content).decode("utf-8"))
        except Exception as exc:
            self._remote_last_error = f"Catalog fetch failed: {exc}"
            logger.warning(self._remote_last_error)
            return False

        items = _parse_catalog_payload(raw, source_path=Path(url))
        fetched_at = time.time()
        self._remote_items = items
        self._remote_loaded_at = fetched_at
        self._remote_last_error = None
        await asyncio.to_thread(self._write_remote_cache, items, url, fetched_at)
        logger.info("Fetched %d tool catalog items from %s.", len(items), url)
        return True

    def _load_remote_cache(self) -> bool:
        url = _resolve_remote_catalog_url()
        if not url or not self._cache_path.is_file():
            self._remote_items = {}
            self._remote_loaded_at = 0.0
            return False
        try:
            payload = json.loads(self._cache_path.read_text(encoding="utf-8"))
            meta = payload.get("_cache_meta")
            items_raw = payload.get("_items")
            if not isinstance(meta, dict) or not isinstance(items_raw, dict):
                return False
            if meta.get("schema_version") != REMOTE_CATALOG_CACHE_SCHEMA_VERSION:
                return False
            if meta.get("source_url") != url:
                return False
            items: Dict[str, ToolCatalogItem] = {}
            for item_id, item_dict in items_raw.items():
                try:
                    items[item_id] = ToolCatalogItem.model_validate(item_dict)
                except Exception:
                    continue
            self._remote_items = items
            self._remote_loaded_at = float(meta.get("fetched_at") or 0.0)
            return True
        except Exception as exc:
            logger.warning("Tool catalog cache unreadable: %s", exc)
            return False

    def _write_remote_cache(self, items: Dict[str, ToolCatalogItem], url: str, fetched_at: float) -> None:
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._cache_path.with_suffix(".tmp")
            payload = {
                "_cache_meta": {
                    "schema_version": REMOTE_CATALOG_CACHE_SCHEMA_VERSION,
                    "fetched_at": fetched_at,
                    "source_url": url,
                    "item_count": len(items),
                },
                "_items": {k: v.model_dump() for k, v in items.items()},
            }
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._cache_path)
        except Exception as exc:
            logger.warning("Tool catalog cache write failed: %s", exc)

    # -- BundleManager resolution (single shared instance) ------------------

    def _resolve_bundle_manager(self) -> "BundleManager":
        """
        Resolve the ONE BundleManager instance used across the app.

        Priority:
          1. Explicitly injected manager (tests / advanced wiring).
          2. The manager already attached to ToolRegistry at startup.
          3. The router-level singleton (lazy import), attached to the
             registry so both HTTP paths share one registry cache.
          4. Last resort: construct at the canonical store root and attach.
        """
        if self._bundle_manager is not None:
            return self._bundle_manager

        manager = tool_registry.get_bundle_manager()
        if manager is not None:
            return manager

        try:
            from omweb.routers.store.bundles import get_bundle_manager as router_get_manager
            manager = router_get_manager()
        except Exception:
            from omweb.tools.bundles.manager import BundleManager
            store_root = tool_registry.storage_dir / "store" / "tools"
            store_root.mkdir(parents=True, exist_ok=True)
            manager = BundleManager(store_root)

        tool_registry.set_bundle_manager(manager)
        return manager

    # -- Install -------------------------------------------------------------

    async def install_from_catalog(self, item_id: str) -> "BundleInstallResult":
        """
        Download, verify, install, and activate a catalog tool.

        Delegates to BundleManager.install_bundle: the same atomic pipeline
        as manual uploads. Post-install we invalidate the registry instance
        cache and force-enable the tool so it is usable immediately.
        """
        try:
            await self.ensure_fresh()
        except Exception:
            pass

        item = self.get_or_raise(item_id)
        if not item.installable:
            raise CatalogNotInstallableError(item_id, item.installability_reason)
        if not item.download_url or not item.checksum_sha256:
            raise CatalogNotInstallableError(item_id, "Missing download payload.")

        # Reject ids already owned by a non-bundle tool. ToolRegistry resolves
        # built-ins and legacy single-file tools before bundles, so installing
        # here would create a bundle that can never execute. Upgrades of an
        # existing bundle remain allowed.
        existing = tool_registry.get_tool(item.id)
        if existing is not None:
            source = existing.get("source") or (
                "builtin" if existing.get("is_builtin") else "custom_file"
            )
            if source != "bundle":
                raise CatalogNotInstallableError(
                    item_id,
                    f"id is already owned by a {source} tool; remove it first.",
                )

        logger.info("Installing tool %r v%s from catalog.", item.id, item.version)
        zip_bytes = await self._download_zip(
            url=item.download_url,
            expected_sha256=item.checksum_sha256,
            tool_hint=item.id,
        )

        manager = self._resolve_bundle_manager()
        # install_bundle runs pip synchronously; keep the event loop free.
        # source_filename is the audit trail: marks the blob as catalog-born.
        result = await asyncio.to_thread(
            manager.install_bundle,
            zip_bytes=zip_bytes,
            source_filename=f"catalog:{item.id}-{item.version}.zip",
        )

        # Activation: drop any stale in-memory instance (upgrade path) and
        # clear a leftover disabled flag from a previous install of this id.
        tool_registry.invalidate_tool_instance(result.id)
        tool_registry.set_tool_enabled(result.id, True)

        if tool_registry.get_tool(result.id) is None:
            # Install succeeded on disk but discovery cannot see the tool.
            # Surface loudly instead of pretending activation worked.
            raise ToolCatalogError(
                f"Tool {result.id!r} installed but not discoverable by the registry.",
                code="TOOL_CATALOG_ACTIVATION_FAILED",
                details={"item_id": result.id, "version": result.version},
            )

        logger.info("Tool %r v%s installed and active.", result.id, result.version)
        return result

    async def _download_zip(self, *, url: str, expected_sha256: str, tool_hint: str) -> bytes:
        """Stream the bundle over HTTPS with a hard size cap, then verify SHA-256."""
        if not url.lower().startswith("https://"):
            raise CatalogDownloadError(
                f"Tool {tool_hint!r} declares an unsafe download URL scheme.",
                code="TOOL_CATALOG_UNSAFE_URL",
                details={"item_id": tool_hint},
            )

        content = bytearray()
        hasher = hashlib.sha256()
        try:
            async with httpx.AsyncClient(
                timeout=DOWNLOAD_TIMEOUT_SECONDS,
                follow_redirects=True,
                max_redirects=MAX_DOWNLOAD_REDIRECTS,
            ) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code != 200:
                        raise CatalogDownloadError(
                            f"Tool {tool_hint!r} download failed: HTTP {response.status_code}.",
                            details={"item_id": tool_hint, "status_code": response.status_code},
                        )
                    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        if len(content) + len(chunk) > MAX_TOOL_ZIP_BYTES:
                            raise CatalogDownloadError(
                                f"Tool {tool_hint!r} exceeds {MAX_TOOL_ZIP_BYTES} bytes.",
                                code="TOOL_CATALOG_TOO_LARGE",
                                details={"item_id": tool_hint, "max_bytes": MAX_TOOL_ZIP_BYTES},
                            )
                        content.extend(chunk)
                        hasher.update(chunk)
        except ToolCatalogError:
            raise
        except httpx.TimeoutException as exc:
            raise CatalogDownloadError(
                f"Tool {tool_hint!r} download timed out.",
                code="TOOL_CATALOG_TIMEOUT",
                details={"item_id": tool_hint},
            ) from exc
        except httpx.HTTPError as exc:
            raise CatalogDownloadError(
                f"Tool {tool_hint!r} download failed: {exc}",
                code="TOOL_CATALOG_HTTP_ERROR",
                details={"item_id": tool_hint},
            ) from exc

        if not content:
            raise CatalogDownloadError(
                f"Tool {tool_hint!r} download returned an empty body.",
                code="TOOL_CATALOG_EMPTY_BODY",
                details={"item_id": tool_hint},
            )

        actual = hasher.hexdigest()
        if actual != expected_sha256:
            raise CatalogChecksumError(tool_hint, expected_sha256, actual)
        return bytes(content)

    # -- Status ----------------------------------------------------------------

    def get_status(self) -> Dict[str, Any]:
        now = time.time()
        return {
            "enabled": _is_catalog_enabled(),
            "item_count": len(self._items),
            "builtin_count": len(self._builtin_items),
            "custom_count": len(self._custom_items),
            "extra_count": len(self._extra_items),
            "remote_count": len(self._remote_items),
            "remote_url_effective": _resolve_remote_catalog_url() or None,
            "remote_cache_age_seconds": (
                max(0.0, now - self._remote_loaded_at) if self._remote_loaded_at > 0 else None
            ),
            "remote_last_attempt_age_seconds": (
                max(0.0, now - self._remote_last_attempt_at) if self._remote_last_attempt_at > 0 else None
            ),
            "remote_negative_cache_ttl_seconds": REMOTE_CATALOG_NEGATIVE_TTL_SECONDS,
            "remote_last_error": self._remote_last_error,
        }


# -- Singleton -----------------------------------------------------------------

_instance: Optional[ToolCatalog] = None


def get_tool_catalog() -> ToolCatalog:
    global _instance
    if _instance is None:
        _instance = ToolCatalog()
    return _instance


def reset_tool_catalog_for_tests() -> None:
    global _instance
    _instance = None


__all__ = [
    "ToolCatalog",
    "get_tool_catalog",
    "reset_tool_catalog_for_tests",
    "BUILTIN_CATALOG_FILENAME",
    "CUSTOM_CATALOG_ENV_VAR",
    "REMOTE_CATALOG_ENV_VAR",
    "ENABLED_ENV_VAR",
    "DEFAULT_REMOTE_CATALOG_URL",
]
