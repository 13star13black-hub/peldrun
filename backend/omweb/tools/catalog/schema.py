# backend/omweb/tools/catalog/schema.py
"""
Pydantic contracts for tool catalog items.

Design decisions (aligned with the live tool stack):
    * ``extra="allow"`` mirrors ProviderPackageCatalogItem: remote catalogs
      evolve independently, so unknown fields must not invalidate items.
    * IDs are NOT rewritten here. BundleManager registers ``manifest.id``
      verbatim, so the catalog manager rejects non-canonical IDs instead
      of silently normalizing them (which would break badge matching).
    * Missing download_url/checksum degrades an item to preview-only
      rather than rejecting it, matching the skills catalog behavior.
    * Installability requires HTTPS + a full 64-char SHA-256 digest.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX_COLOR_RE = re.compile(r"^#([A-Fa-f0-9]{6}|[A-Fa-f0-9]{3})$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(-[A-Za-z0-9.-]+)?(\+[A-Za-z0-9.-]+)?$")
_CANONICAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

SUPPORTED_SAFETY_LEVELS = {"safe", "read_only", "dangerous", "custom"}


class DeveloperInfo(BaseModel):
    """Structured publisher metadata, mirroring the provider catalog shape."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    name: str = Field(..., min_length=1)
    url: Optional[str] = None
    email: Optional[str] = None
    avatar_url: Optional[str] = None
    github_username: Optional[str] = None
    verified: bool = False


class ToolCatalogItem(BaseModel):
    """One installable (or preview-only) tool entry in the merged catalog."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    # --- Identity ---
    id: str
    name: str
    display_name: Optional[str] = None
    description: str = ""
    version: str

    # --- Install payload (strictly coupled for installability) ---
    download_url: Optional[str] = None
    checksum_sha256: Optional[str] = None

    # --- Branding ---
    brand_color: Optional[str] = None
    icon: Optional[str] = None
    icon_type: Literal["name", "svg"] = "name"

    # --- Classification ---
    category: str = "custom"
    safety_level: str = "safe"
    stability: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    capabilities: List[str] = Field(default_factory=list)
    permissions: Dict[str, Any] = Field(default_factory=dict)
    install_warnings: List[str] = Field(default_factory=list)

    # --- Publisher & links ---
    author: Optional[str] = None
    author_url: Optional[str] = None
    homepage: Optional[str] = None
    repository_url: Optional[str] = None
    license: Optional[str] = None
    docs_url: Optional[str] = None
    changelog_url: Optional[str] = None
    screenshots: List[str] = Field(default_factory=list)
    developer: Optional[DeveloperInfo] = None

    # --- Derived (computed below, may be overridden by the manager) ---
    installable: bool = False
    installability_reason: str = ""

    @field_validator("id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        # Must already be canonical: BundleManager keeps manifest.id as-is,
        # so rewriting here would desynchronize catalog vs installed IDs.
        if not _CANONICAL_ID_RE.match(v):
            raise ValueError(
                "id must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$ "
                "and equal the bundle manifest id."
            )
        return v

    @field_validator("version")
    @classmethod
    def _validate_version(cls, v: str) -> str:
        if not _SEMVER_RE.match(v):
            raise ValueError(f"version {v!r} must be semver (e.g. '1.0.0').")
        return v

    @field_validator("checksum_sha256")
    @classmethod
    def _validate_checksum(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip().lower()
        if not _SHA256_HEX_RE.match(v):
            raise ValueError("checksum_sha256 must be 64 hex characters.")
        return v

    @field_validator("brand_color")
    @classmethod
    def _validate_brand_color(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not _HEX_COLOR_RE.match(v):
            raise ValueError("brand_color must be a hex color like '#00C9A7'.")
        return v

    @field_validator("safety_level")
    @classmethod
    def _validate_safety_level(cls, v: str) -> str:
        if v not in SUPPORTED_SAFETY_LEVELS:
            raise ValueError(f"safety_level must be one of {SUPPORTED_SAFETY_LEVELS}.")
        return v

    @model_validator(mode="after")
    def _compute_installability(self) -> "ToolCatalogItem":
        """Degrade to preview-only instead of rejecting authoring mistakes."""
        if not self.download_url and not self.checksum_sha256:
            self.installable = False
            self.installability_reason = "Preview only: no download payload declared."
        elif not self.download_url or not self.checksum_sha256:
            self.installable = False
            self.installability_reason = (
                "Preview only: download_url and checksum_sha256 are both required."
            )
        elif not self.download_url.lower().startswith("https://"):
            self.installable = False
            self.installability_reason = "Preview only: download_url must use HTTPS."
        else:
            self.installable = True
            self.installability_reason = "Ready for installation."
        return self


__all__ = ["DeveloperInfo", "ToolCatalogItem", "SUPPORTED_SAFETY_LEVELS"]
