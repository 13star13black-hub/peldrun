// frontend/src/lib/toolCatalogApi.ts

/**
 * HTTP client for the Tool Catalog endpoints.
 *
 * Backend contract (backend/omweb/routers/store/tool_catalog.py), mounted
 * under the same prefix as the tool bundles router:
 *
 *   GET    /api/store/tools/catalog                    -> { items, total }
 *   GET    /api/store/tools/catalog/status             -> { status }
 *   POST   /api/store/tools/catalog/refresh            -> { status, refreshed, catalog }
 *   GET    /api/store/tools/catalog/{item_id}          -> { item }
 *   POST   /api/store/tools/catalog/{item_id}/install  -> { status, bundle, tool, registry }
 *
 * Design notes:
 *   - Type-only imports from the store types are erased at build time, so
 *     this module introduces no runtime dependency from lib/ into app/.
 *   - Every payload is normalized before it reaches React. Catalog data is
 *     remote and untrusted: a sparse item must render as a sparse card,
 *     never crash the section.
 *   - Errors are surfaced as ToolCatalogApiError carrying the backend's
 *     stable `code`, so callers can branch on semantics (checksum mismatch,
 *     install in progress, shadowed id) instead of parsing prose.
 */

import type {
  ToolCatalogErrorPayload,
  ToolCatalogInstallResponse,
  ToolCatalogInstallState,
  ToolCatalogItem,
  ToolCatalogItemResponse,
  ToolCatalogListResponse,
  ToolCatalogRefreshResponse,
  ToolCatalogStatus,
  ToolCatalogStatusResponse,
} from "@/app/stores/_types/toolCatalog";

const CATALOG_BASE = "/api/store/tools/catalog";

// ---------------------------------------------------------------------------
// Error type
// ---------------------------------------------------------------------------

/**
 * Structured catalog failure.
 *
 * `httpStatus === 0` means the request never reached the server (offline,
 * DNS failure, aborted connection) — distinct from a server-side rejection.
 */
export class ToolCatalogApiError extends Error {
  readonly code: string;
  readonly httpStatus: number;
  readonly details: Record<string, unknown>;

  constructor(
    message: string,
    code: string,
    httpStatus: number,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ToolCatalogApiError";
    this.code = code;
    this.httpStatus = httpStatus;
    this.details = details;
  }
}

// ---------------------------------------------------------------------------
// Error extraction
// ---------------------------------------------------------------------------

/**
 * Unwrap the backend error envelope.
 *
 * FastAPI nests HTTPException.detail under "detail", but a global exception
 * handler may flatten it. Both shapes are accepted. Validation errors
 * (detail is an array) yield null and fall back to a generic message.
 */
function extractErrorPayload(body: unknown): ToolCatalogErrorPayload | null {
  if (!body || typeof body !== "object") return null;

  const root = body as Record<string, unknown>;
  const candidate = root.detail ?? root;
  if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
    return null;
  }

  const record = candidate as Record<string, unknown>;
  if (typeof record.error !== "string") return null;

  return {
    error: record.error,
    code: typeof record.code === "string" ? record.code : "TOOL_CATALOG_UNKNOWN",
    details:
      record.details && typeof record.details === "object"
        ? (record.details as Record<string, unknown>)
        : {},
  };
}

// ---------------------------------------------------------------------------
// Transport
// ---------------------------------------------------------------------------

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${CATALOG_BASE}${path}`, {
      credentials: "same-origin",
      cache: "no-store",
      ...init,
      headers: {
        Accept: "application/json",
        ...(init?.headers ?? {}),
      },
    });
  } catch (exc) {
    throw new ToolCatalogApiError(
      "Could not reach the tool catalog service.",
      "TOOL_CATALOG_NETWORK_ERROR",
      0,
      { cause: exc instanceof Error ? exc.message : String(exc) },
    );
  }

  // Read as text first: a proxy may return HTML on 502, and response.json()
  // would throw an opaque SyntaxError that hides the real HTTP status.
  const raw = await response.text();
  let body: unknown = null;
  if (raw) {
    try {
      body = JSON.parse(raw);
    } catch {
      body = null;
    }
  }

  if (!response.ok) {
    const payload = extractErrorPayload(body);
    throw new ToolCatalogApiError(
      payload?.error ?? `Tool catalog request failed (HTTP ${response.status}).`,
      payload?.code ?? "TOOL_CATALOG_HTTP_ERROR",
      response.status,
      payload?.details ?? {},
    );
  }

  if (body === null) {
    throw new ToolCatalogApiError(
      "Tool catalog returned an empty or non-JSON body.",
      "TOOL_CATALOG_BAD_RESPONSE",
      response.status,
    );
  }

  return body as T;
}

// ---------------------------------------------------------------------------
// Payload normalization
// ---------------------------------------------------------------------------

const EMPTY_INSTALL_STATE: ToolCatalogInstallState = {
  is_installed: false,
  installed_version: null,
  needs_update: false,
  is_enabled: false,
  source: null,
  shadowed: false,
};

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

/**
 * Guarantee every field the card dereferences actually exists.
 *
 * The backend always emits these today, but the catalog is a remote source
 * and a future proxy or fixture may omit them. Defaulting here keeps the
 * rendering layer free of defensive noise.
 */
function normalizeItem(item: ToolCatalogItem): ToolCatalogItem {
  return {
    ...item,
    description: typeof item.description === "string" ? item.description : "",
    icon_type: item.icon_type === "svg" ? "svg" : "name",
    tags: asStringArray(item.tags),
    capabilities: asStringArray(item.capabilities),
    screenshots: asStringArray(item.screenshots),
    install_warnings: asStringArray(item.install_warnings),
    permissions:
      item.permissions && typeof item.permissions === "object" ? item.permissions : {},
    install_state: item.install_state ?? EMPTY_INSTALL_STATE,
  };
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/** List the merged catalog. `forceRefresh` bypasses both server-side TTLs. */
export async function fetchToolCatalog(forceRefresh = false): Promise<ToolCatalogItem[]> {
  const query = forceRefresh ? "?refresh=true" : "";
  const data = await request<ToolCatalogListResponse>(query);
  return Array.isArray(data.items) ? data.items.map(normalizeItem) : [];
}

/** Remote/cache diagnostics: cache age, negative-cache window, last error. */
export async function fetchToolCatalogStatus(): Promise<ToolCatalogStatus> {
  const data = await request<ToolCatalogStatusResponse>("/status");
  return data.status;
}

/** Force a remote re-fetch. Never throws on a failed upstream; inspect `refreshed`. */
export async function refreshToolCatalog(): Promise<ToolCatalogRefreshResponse> {
  return request<ToolCatalogRefreshResponse>("/refresh", { method: "POST" });
}

/** Fetch one catalog item with its current install state. */
export async function fetchToolCatalogItem(itemId: string): Promise<ToolCatalogItem> {
  const data = await request<ToolCatalogItemResponse>(
    `/${encodeURIComponent(itemId)}`,
  );
  return normalizeItem(data.item);
}

/**
 * Download, verify, install, and activate a catalog tool.
 *
 * Long-running by design: the backend streams the bundle, verifies SHA-256,
 * and may run pip. The response carries the effective registry entry so the
 * caller can confirm activation without a second round-trip.
 *
 * Rejects with ToolCatalogApiError on any failure, notably:
 *   TOOL_CATALOG_CHECKSUM_MISMATCH   - payload integrity failure
 *   TOOL_CATALOG_NOT_INSTALLABLE     - preview-only or shadowed id
 *   TOOL_CATALOG_INSTALL_IN_PROGRESS - concurrent install of the same item
 */
export async function installToolFromCatalog(
  itemId: string,
): Promise<ToolCatalogInstallResponse> {
  return request<ToolCatalogInstallResponse>(
    `/${encodeURIComponent(itemId)}/install`,
    { method: "POST" },
  );
}
