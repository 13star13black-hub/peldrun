// frontend/src/app/stores/_hooks/useToolCatalog.ts

"use client";

/**
 * Tool Catalog state owner.
 *
 * Mirrors the dedicated-catalog-hook pattern established by
 * `useExtensionCatalog`, rather than growing `useToolActions` (which already
 * owns installed tools, toggling, and the single-file upload flow).
 *
 * Contract obligations towards ToolsSection (derived from SkillsSection):
 *   - The section is presentation-only. It never fetches; it calls the
 *     handlers exposed here.
 *   - `catalogEnabled` must be true before the Catalog tab can be opened,
 *     otherwise the tab bar is hidden and the lazy load can never fire.
 *     A lightweight status probe on mount resolves the real value.
 *   - A failed refresh must NOT clear already-loaded items. The section
 *     only renders the blocking error state when the item list is empty.
 *
 * Deliberate divergence from the skills catalog: install state is NOT
 * computed client-side. The backend derives it from ToolRegistry.list_tools,
 * which is the only place that knows resolution priority (built-ins and
 * legacy files shadow bundles). Reproducing that in the browser would let
 * the UI claim "Installed" for a bundle that can never execute.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ToolCatalogApiError,
  fetchToolCatalog,
  fetchToolCatalogStatus,
  installToolFromCatalog,
  refreshToolCatalog,
} from "@/lib/toolCatalogApi";
import type { ToolCatalogItem, ToolCatalogStatus } from "../_types/toolCatalog";

/**
 * Terminal result of a catalog install, consumed by the install modal.
 *
 * The modal is a pure UI component: it receives `null` while the install is
 * running, then this discriminated union. It never calls the API itself.
 * Co-located with its producer; move to `_types/toolCatalog` if a second
 * consumer ever appears.
 */
export type CatalogToolInstallResult =
  | { success: true; toolId: string; version: string; name: string }
  | { success: false; error: string; code?: string };

export interface UseToolCatalogResult {
  // -- List state ---------------------------------------------------------
  catalogItems: ToolCatalogItem[];
  isCatalogLoading: boolean;
  isCatalogRefreshing: boolean;
  catalogError: string | null;
  catalogEnabled: boolean;
  catalogStatus: ToolCatalogStatus | null;

  // -- Install state ------------------------------------------------------
  installingCatalogId: string | null;
  installModalItem: ToolCatalogItem | null;
  installResult: CatalogToolInstallResult | null;

  // -- Details state ------------------------------------------------------
  detailsItem: ToolCatalogItem | null;

  // -- Handlers -----------------------------------------------------------
  fetchCatalog: () => Promise<void>;
  refreshCatalog: () => Promise<void>;
  openInstallModal: (item: ToolCatalogItem) => void;
  closeInstallModal: () => void;
  startInstall: (item: ToolCatalogItem) => Promise<void>;
  openDetails: (item: ToolCatalogItem) => void;
  closeDetails: () => void;
}

/** Extract a human-readable message without leaking `[object Object]`. */
function toErrorMessage(exc: unknown, fallback: string): string {
  if (exc instanceof ToolCatalogApiError) return exc.message;
  if (exc instanceof Error && exc.message) return exc.message;
  return fallback;
}

export function useToolCatalog(
  reload: () => void | Promise<void>,
): UseToolCatalogResult {
  const [catalogItems, setCatalogItems] = useState<ToolCatalogItem[]>([]);
  const [isCatalogLoading, setIsCatalogLoading] = useState(false);
  const [isCatalogRefreshing, setIsCatalogRefreshing] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  // Optimistic default matches the backend kill switch default ("true").
  // Starting at false would hide the tab permanently: the lazy load only
  // fires when the user opens a tab that would never render.
  const [catalogEnabled, setCatalogEnabled] = useState(true);
  const [catalogStatus, setCatalogStatus] = useState<ToolCatalogStatus | null>(null);

  const [installingCatalogId, setInstallingCatalogId] = useState<string | null>(null);
  const [installModalItem, setInstallModalItem] = useState<ToolCatalogItem | null>(null);
  const [installResult, setInstallResult] = useState<CatalogToolInstallResult | null>(null);
  const [detailsItem, setDetailsItem] = useState<ToolCatalogItem | null>(null);

  const mountedRef = useRef(true);
  const loadInFlightRef = useRef(false);
  const refreshInFlightRef = useRef(false);
  const installInFlightRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // -- Kill-switch probe --------------------------------------------------
  //
  // Runs once per mount. GET /catalog/status is served from memory on the
  // backend and never touches the remote catalog, so this is cheap and
  // does not consume the remote fetch budget or the negative-cache window.
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const status = await fetchToolCatalogStatus();
        if (cancelled || !mountedRef.current) return;
        setCatalogStatus(status);
        setCatalogEnabled(status.enabled);
      } catch {
        // A failed probe keeps the optimistic default. Hiding the tab on a
        // transient error would make the feature silently unreachable.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // -- Load ---------------------------------------------------------------

  /**
   * Load the merged catalog.
   *
   * `silent` suppresses the loading flag so post-install refreshes do not
   * flash the section back into its skeleton state.
   */
  const loadCatalog = useCallback(
    async (options?: { force?: boolean; silent?: boolean }): Promise<void> => {
      // The section's lazy-load effect can fire again on every tab revisit.
      // An in-flight guard turns those into no-ops instead of a stampede.
      if (loadInFlightRef.current) return;
      loadInFlightRef.current = true;

      const silent = options?.silent === true;
      if (!silent) setIsCatalogLoading(true);

      try {
        const items = await fetchToolCatalog(options?.force === true);
        if (!mountedRef.current) return;
        setCatalogItems(items);
        setCatalogError(null);
      } catch (exc) {
        if (!mountedRef.current) return;
        setCatalogError(toErrorMessage(exc, "Failed to load the tool catalog."));
      } finally {
        loadInFlightRef.current = false;
        if (!silent && mountedRef.current) setIsCatalogLoading(false);
      }
    },
    [],
  );

  const fetchCatalog = useCallback(async (): Promise<void> => {
    await loadCatalog();
  }, [loadCatalog]);

  // -- Refresh ------------------------------------------------------------

  /**
   * Force a remote re-fetch, then reload the merged list.
   *
   * A failed upstream is NOT fatal: builtin and cached items remain valid.
   * The error message is still recorded, but the section only surfaces it
   * as a blocking state when there is nothing to show.
   */
  const refreshCatalog = useCallback(async (): Promise<void> => {
    if (refreshInFlightRef.current) return;
    refreshInFlightRef.current = true;
    setIsCatalogRefreshing(true);

    try {
      const outcome = await refreshToolCatalog();
      if (!mountedRef.current) return;

      setCatalogStatus(outcome.catalog);
      setCatalogEnabled(outcome.catalog.enabled);

      const items = await fetchToolCatalog(false);
      if (!mountedRef.current) return;
      setCatalogItems(items);
      setCatalogError(
        outcome.refreshed
          ? null
          : outcome.catalog.remote_last_error ??
            "Remote catalog is unavailable. Showing bundled and cached items.",
      );
    } catch (exc) {
      if (!mountedRef.current) return;
      setCatalogError(toErrorMessage(exc, "Failed to refresh the tool catalog."));
    } finally {
      refreshInFlightRef.current = false;
      if (mountedRef.current) setIsCatalogRefreshing(false);
    }
  }, []);

  // -- Details ------------------------------------------------------------

  const openDetails = useCallback((item: ToolCatalogItem): void => {
    setDetailsItem(item);
  }, []);

  const closeDetails = useCallback((): void => {
    setDetailsItem(null);
  }, []);

  // -- Install ------------------------------------------------------------

  const openInstallModal = useCallback((item: ToolCatalogItem): void => {
    setInstallResult(null);
    setInstallModalItem(item);
  }, []);

  const closeInstallModal = useCallback((): void => {
    // Only the modal is dismissed. An in-flight install keeps running and
    // still clears `installingCatalogId` in its finally block, so the card
    // spinner stays truthful until the request actually settles.
    setInstallModalItem(null);
    setInstallResult(null);
  }, []);

  const startInstall = useCallback(
    async (item: ToolCatalogItem): Promise<void> => {
      if (installInFlightRef.current) return;
      installInFlightRef.current = true;
      setInstallingCatalogId(item.id);
      setInstallResult(null);

      try {
        const response = await installToolFromCatalog(item.id);
        if (!mountedRef.current) return;

        setInstallResult({
          success: true,
          toolId: response.bundle.id,
          version: response.bundle.version,
          name: response.bundle.name,
        });

        // The backend already activated the tool. Refresh the installed
        // collections so it appears in the Installed tab immediately.
        await Promise.resolve(reload());

        // Silent re-fetch so every card's server-derived install_state
        // reflects the new installation without a loading flash.
        await loadCatalog({ silent: true });
      } catch (exc) {
        if (!mountedRef.current) return;
        setInstallResult({
          success: false,
          error: toErrorMessage(exc, "Installation failed."),
          code: exc instanceof ToolCatalogApiError ? exc.code : undefined,
        });
      } finally {
        installInFlightRef.current = false;
        if (mountedRef.current) setInstallingCatalogId(null);
      }
    },
    [reload, loadCatalog],
  );

  return {
    catalogItems,
    isCatalogLoading,
    isCatalogRefreshing,
    catalogError,
    catalogEnabled,
    catalogStatus,
    installingCatalogId,
    installModalItem,
    installResult,
    detailsItem,
    fetchCatalog,
    refreshCatalog,
    openInstallModal,
    closeInstallModal,
    startInstall,
    openDetails,
    closeDetails,
  };
}
