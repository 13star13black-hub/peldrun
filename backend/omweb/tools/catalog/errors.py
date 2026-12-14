# backend/omweb/tools/catalog/errors.py
"""
Structured errors for the tool catalog subsystem.

Mirrors the BundleError contract (``to_dict``) so the HTTP layer can
normalize catalog failures into the same structured payload shape used
by the bundle endpoints: {"error": ..., "code": ..., "details": {...}}.
"""

from __future__ import annotations

from typing import Any, Dict, Optional


class ToolCatalogError(Exception):
    """Base catalog error carrying a machine-readable code and details."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "TOOL_CATALOG_ERROR",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error": self.message,
            "code": self.code,
            "details": self.details,
        }


class CatalogItemNotFoundError(ToolCatalogError):
    def __init__(self, item_id: str) -> None:
        super().__init__(
            f"Tool catalog item {item_id!r} does not exist.",
            code="TOOL_CATALOG_ITEM_NOT_FOUND",
            details={"item_id": item_id},
        )


class CatalogNotInstallableError(ToolCatalogError):
    def __init__(self, item_id: str, reason: str) -> None:
        super().__init__(
            f"Catalog item {item_id!r} cannot be installed: {reason}",
            code="TOOL_CATALOG_NOT_INSTALLABLE",
            details={"item_id": item_id, "reason": reason},
        )


class CatalogDownloadError(ToolCatalogError):
    """Raised for any transport-level failure while fetching a bundle."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "TOOL_CATALOG_DOWNLOAD_FAILED",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class CatalogChecksumError(ToolCatalogError):
    def __init__(self, item_id: str, expected: str, actual: str) -> None:
        super().__init__(
            f"Tool {item_id!r} SHA-256 mismatch. "
            f"Expected {expected[:16]}..., got {actual[:16]}...",
            code="TOOL_CATALOG_CHECKSUM_MISMATCH",
            details={"item_id": item_id, "expected": expected, "actual": actual},
        )


__all__ = [
    "ToolCatalogError",
    "CatalogItemNotFoundError",
    "CatalogNotInstallableError",
    "CatalogDownloadError",
    "CatalogChecksumError",
]
