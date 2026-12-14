// frontend/src/app/stores/_types/toolCatalog.ts

/**
 * Transport contracts for the Tool Catalog API.
 *
 * Field names are snake_case on purpose: they mirror the backend
 * Pydantic payloads verbatim (ToolCatalogItem.model_dump() plus the
 * server-derived install_state). Keeping the wire shape untouched
 * eliminates a mapping layer that could silently drift.
 *
 * Source of truth:
 *   backend/omweb/tools/catalog/schema.py
 *   backend/omweb/routers/store/tool_catalog.py
 */

export interface ToolCatalogDeveloperInfo {
  name: string;
  url?: string | null;
  email?: string | null;
  avatar_url?: string | null;
  github_username?: string | null;
  verified?: boolean;
}

/**
 * Install state derived server-side from ToolRegistry.list_tools().
 *
 * `shadowed` is the safety-critical flag: built-ins and legacy single-file
 * tools win over bundles during resolution, so a bundle installed under an
 * already-owned id would never execute.
 */
export interface ToolCatalogInstallState {
  is_installed: boolean;
  installed_version: string | null;
  needs_update: boolean;
  is_enabled: boolean;
  source: string | null;
  shadowed: boolean;
}

export interface ToolCatalogItem {
  id: string;
  name: string;
  display_name?: string | null;
  description: string;
  version: string;

  download_url?: string | null;
  checksum_sha256?: string | null;

  brand_color?: string | null;
  icon?: string | null;
  icon_type: "name" | "svg";

  category: string;
  safety_level: string;
  stability?: string | null;
  tags: string[];
  capabilities: string[];
  permissions: Record<string, unknown>;
  install_warnings: string[];

  author?: string | null;
  author_url?: string | null;
  homepage?: string | null;
  repository_url?: string | null;
  license?: string | null;
  docs_url?: string | null;
  changelog_url?: string | null;
  screenshots: string[];
  developer?: ToolCatalogDeveloperInfo | null;

  installable: boolean;
  installability_reason: string;
  install_state: ToolCatalogInstallState;
}

/** Mirrors InstallStep in the bundle install pipeline. */
export interface ToolBundleInstallStep {
  name: string;
  status: "ok" | "failed" | "skipped";
  duration_ms: number;
  detail: string;
}

export interface ToolBundleInstallReport {
  requirements_installed: boolean;
  requirements_skipped: boolean;
  duration_ms: number;
  steps: ToolBundleInstallStep[];
  warnings: string[];
}

export interface ToolBundleInstallResult {
  id: string;
  version: string;
  hash: string;
  name: string;
  description: string;
  size_bytes: number;
  file_count: number;
  capabilities: string[];
  tags: string[];
  install_report: ToolBundleInstallReport;
  warnings: string[];
}

export interface ToolCatalogStatus {
  enabled: boolean;
  item_count: number;
  builtin_count: number;
  custom_count: number;
  extra_count: number;
  remote_count: number;
  remote_url_effective: string | null;
  remote_cache_age_seconds: number | null;
  remote_last_attempt_age_seconds: number | null;
  remote_negative_cache_ttl_seconds: number;
  remote_last_error: string | null;
}

export interface ToolCatalogListResponse {
  items: ToolCatalogItem[];
  total: number;
}

export interface ToolCatalogItemResponse {
  item: ToolCatalogItem;
}

export interface ToolCatalogStatusResponse {
  status: ToolCatalogStatus;
}

export interface ToolCatalogRefreshResponse {
  status: "success" | "unavailable";
  refreshed: boolean;
  catalog: ToolCatalogStatus;
}

/**
 * Install response. `tool` is the effective registry entry returned by
 * ToolRegistry.get_tool(), proving the tool is discoverable and enabled
 * without a second round-trip.
 */
export interface ToolCatalogInstallResponse {
  status: string;
  bundle: ToolBundleInstallResult;
  tool: Record<string, unknown> | null;
  registry: { total_bundles: number };
}

/** Structured error envelope shared with the bundle endpoints. */
export interface ToolCatalogErrorPayload {
  error: string;
  code: string;
  details: Record<string, unknown>;
}
