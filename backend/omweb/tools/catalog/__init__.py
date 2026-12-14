# backend/omweb/tools/catalog/__init__.py
"""Tool catalog module: fetch, cache, merge, and install tools from catalogs."""

from omweb.tools.catalog.catalog import (
    BUILTIN_CATALOG_FILENAME,
    CUSTOM_CATALOG_ENV_VAR,
    DEFAULT_REMOTE_CATALOG_URL,
    ENABLED_ENV_VAR,
    REMOTE_CATALOG_ENV_VAR,
    ToolCatalog,
    get_tool_catalog,
    reset_tool_catalog_for_tests,
)
from omweb.tools.catalog.errors import (
    CatalogChecksumError,
    CatalogDownloadError,
    CatalogItemNotFoundError,
    CatalogNotInstallableError,
    ToolCatalogError,
)
from omweb.tools.catalog.schema import DeveloperInfo, ToolCatalogItem

__all__ = [
    "ToolCatalog",
    "get_tool_catalog",
    "reset_tool_catalog_for_tests",
    "BUILTIN_CATALOG_FILENAME",
    "CUSTOM_CATALOG_ENV_VAR",
    "REMOTE_CATALOG_ENV_VAR",
    "ENABLED_ENV_VAR",
    "DEFAULT_REMOTE_CATALOG_URL",
    "ToolCatalogItem",
    "DeveloperInfo",
    "ToolCatalogError",
    "CatalogItemNotFoundError",
    "CatalogNotInstallableError",
    "CatalogDownloadError",
    "CatalogChecksumError",
]
