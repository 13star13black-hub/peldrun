// frontend/src/app/stores/_sections/ToolsSection.tsx

"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  FileArchive,
  Loader2,
  RefreshCw,
  Sparkles,
  Upload,
  Wrench,
} from "lucide-react";
import type { ToolDefinition } from "@/lib/types";
import type { BundleEntry } from "@/lib/bundleApi";
import { fetchToolManifest } from "@/lib/chatsApi";
import { BundleCard } from "@/components/store/BundleCard";
import { ToolCard, type ToolWithMeta } from "../_components/ToolCard";
import { CatalogToolCard } from "../_components/CatalogToolCard";
import { ToolDetailsModal } from "../_modals/ToolDetailsModal";
import { ToolSettingsModal } from "../_modals/ToolSettingsModal";
import type { SectionHeaderConfig } from "../_config/sections";
import type { ToolFilter } from "../_types/store";
import type { ToolCatalogItem } from "../_types/toolCatalog";

/**
 * Props for {@link ToolsSection}.
 * All action handlers are forwarded from the page orchestrator,
 * which owns `useToolActions` and `useBundleActions`.
 */
export interface ToolsSectionProps {
  tools: ToolDefinition[];
  bundles: BundleEntry[];
  searchQuery: string;
  toolFilter: ToolFilter;
  togglingToolId: string | null;
  onToggleTool: (toolId: string) => void;
  onDeleteTool: (toolId: string) => void;
  onOpenBundleUpload: () => void;
  onOpenToolUpload: () => void;
  onBundleActivate: (bundle: BundleEntry, version: string) => void;
  onBundleDelete: (bundle: BundleEntry) => void;
  onBundleDetails: (bundle: BundleEntry) => void;

  // -- Catalog (optional-ish) ----------------------------------------------
  //
  // The section renders identically to its pre-catalog version when
  // `catalogEnabled` is false (the tab bar is hidden, the Installed tab
  // renders exactly as before). The page is expected to pass all catalog
  // props -- the section does not fetch anything on its own.
  catalogItems: ToolCatalogItem[];
  isCatalogLoading: boolean;
  isCatalogRefreshing: boolean;
  catalogError: string | null;
  catalogEnabled: boolean;
  installingCatalogId: string | null;
  onLoadCatalog: () => Promise<void>;
  onRefreshCatalog: () => Promise<void>;
  onInstallFromCatalog: (item: ToolCatalogItem) => void;
  onOpenCatalogDetails: (item: ToolCatalogItem) => void;
}

/**
 * Build the section-specific header configuration for the Tools section.
 *
 * Two entry points are exposed:
 *  - Install Bundle (.zip)  → atomic, content-addressed bundles
 *  - Upload Single File     → legacy single-file tools (.py / .json)
 */
export function getToolsHeaderConfig(ctx: {
  onInstallBundle: () => void;
  onUploadSingleFile: () => void;
}): SectionHeaderConfig {
  return {
    title: "Sovereign Tools",
    subtitle: "Local Python tools and installed bundles",
    badge: "TOOLS",
    actions: [
      {
        id: "install-bundle",
        label: "Install Bundle (.zip)",
        icon: FileArchive,
        variant: "primary",
        onClick: ctx.onInstallBundle,
      },
      {
        id: "upload-single-file",
        label: "Upload Single File",
        icon: Upload,
        variant: "outline",
        onClick: ctx.onUploadSingleFile,
      },
    ],
  };
}

/**
 * Tools section content.
 *
 * Layout:
 *  1. Installed Bundles   → responsive grid (3 columns on lg).
 *                           Bundles are visual, versioned artifacts so a
 *                           grid layout surfaces them better.
 *  2. Single-File Tools   → vertical list (one row per tool).
 *                           Tools expose dense metadata (tags, safety,
 *                           permissions) which reads better in a row.
 *
 * Details:
 *  - Clicking the info icon on any tool opens a modal showing the full
 *    manifest. The modal state is local to this section because it does
 *    not need to be coordinated with any other part of the page.
 *
 * The section is otherwise stateless: all mutations are delegated to
 * the parent.
 */
type TabId = "installed" | "catalog";

export function ToolsSection({
  tools,
  bundles,
  searchQuery,
  toolFilter,
  togglingToolId,
  onToggleTool,
  onDeleteTool,
  onBundleActivate,
  onBundleDelete,
  onBundleDetails,
  catalogItems,
  isCatalogLoading,
  isCatalogRefreshing,
  catalogError,
  catalogEnabled,
  installingCatalogId,
  onLoadCatalog,
  onRefreshCatalog,
  onInstallFromCatalog,
  onOpenCatalogDetails,
}: ToolsSectionProps) {
  const [detailsTool, setDetailsTool] = useState<ToolWithMeta | null>(null);
  const [activeTab, setActiveTab] = useState<TabId>("installed");

  // -- Lazy catalog load -------------------------------------------------------
  //
  // Loaded the first time the user opens the Catalog tab. The dependency
  // array contains only `activeTab` because re-running on `catalogItems`
  // change would cause an infinite loop (loading sets catalogItems to
  // non-empty, which triggers another effect, which...).
  //
  // An empty result is fine: if the load succeeds with zero items, the
  // effect will fire again the next time the user opens the tab.
  useEffect(() => {
    if (
      activeTab === "catalog" &&
      catalogItems.length === 0 &&
      !isCatalogLoading
    ) {
      void onLoadCatalog();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab]);
  // Settings modal: which tool (if any) is being configured.
  const [settingsTool, setSettingsTool] = useState<ToolWithMeta | null>(null);

  /**
   * Open the details modal for a tool.
   *
   * Strategy:
   *  1. Display the row's already-loaded (short) data immediately so the
   *     user sees content without any delay.
   *  2. Fetch the full manifest from `/api/store/tools/{id}` in the
   *     background.
   *  3. Merge the response into the currently-open tool — but only if
   *     the modal is still showing the same tool (guards against a race
   *     when the user closes and opens a different tool quickly).
   */
  const openDetails = useCallback(async (tool: ToolWithMeta) => {
    setDetailsTool(tool);
    try {
      const full = await fetchToolManifest(tool.id);
      if (full) {
        setDetailsTool((prev) =>
          prev && prev.id === tool.id
            ? ({ ...prev, ...(full as Partial<ToolWithMeta>) } as ToolWithMeta)
            : prev
        );
      }
    } catch (err) {
      console.error("Failed to load full tool manifest:", err);
    }
  }, []);

  const filteredTools = useMemo(() => {
    return tools.filter((tl) => {
      const q = searchQuery.toLowerCase().trim();
      const matchesQuery =
        !q ||
        tl.name.toLowerCase().includes(q) ||
        (tl.description || "").toLowerCase().includes(q) ||
        (tl.category || "").toLowerCase().includes(q);
      if (!matchesQuery) return false;
      if (toolFilter === "builtin") return tl.is_builtin;
      if (toolFilter === "custom") return !tl.is_builtin;
      return true;
    });
  }, [tools, searchQuery, toolFilter]);

  // -- Catalog filter --------------------------------------------------------
  //
  // Same search box, different fields. We intentionally ignore `toolFilter`
  // here (builtin/custom) because catalog items are not yet installed --
  // that distinction does not apply.
  const filteredCatalog = useMemo(() => {
    const q = searchQuery.toLowerCase().trim();
    if (!q) return catalogItems;
    return catalogItems.filter((c) => {
      return (
        c.id.toLowerCase().includes(q) ||
        (c.name || "").toLowerCase().includes(q) ||
        (c.display_name || "").toLowerCase().includes(q) ||
        (c.description || "").toLowerCase().includes(q) ||
        (c.tags || []).some((t) => t.toLowerCase().includes(q))
      );
    });
  }, [catalogItems, searchQuery]);

  const hasBundles = bundles.length > 0;

  // -- Tab bar ---------------------------------------------------------------
  //
  // Hidden entirely when the backend's kill switch is off. When
  // `catalogEnabled` is false, the section renders the Installed tab
  // exactly as it did before the catalog feature shipped.
  const tabBar = catalogEnabled ? (
    <div className="flex items-center justify-between gap-2 border-b mb-4">
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => setActiveTab("installed")}
          className={[
            "relative -mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors",
            activeTab === "installed"
              ? "border-primary text-foreground"
              : "border-transparent text-muted-foreground hover:text-foreground",
          ].join(" ")}
        >
          Installed
          <span className="inline-flex items-center rounded-full px-1.5 py-0.5 text-[10px] font-semibold bg-muted text-muted-foreground">
            {tools.length + bundles.length}
          </span>
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("catalog")}
          className={[
            "relative -mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors",
            activeTab === "catalog"
              ? "border-primary text-foreground"
              : "border-transparent text-muted-foreground hover:text-foreground",
          ].join(" ")}
        >
          Catalog
          {isCatalogLoading ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : (
            <span className="inline-flex items-center rounded-full px-1.5 py-0.5 text-[10px] font-semibold bg-muted text-muted-foreground">
              {catalogItems.length}
            </span>
          )}
        </button>
      </div>
      {activeTab === "catalog" && (
        <button
          type="button"
          onClick={() => void onRefreshCatalog()}
          disabled={isCatalogRefreshing || isCatalogLoading}
          className={[
            "mb-1 inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors",
            isCatalogRefreshing || isCatalogLoading
              ? "cursor-wait opacity-60"
              : "hover:bg-muted hover:border-primary/40",
          ].join(" ")}
        >
          <RefreshCw
            className={[
              "h-3 w-3",
              isCatalogRefreshing ? "animate-spin" : "",
            ].join(" ")}
          />
          {isCatalogRefreshing ? "Refreshing..." : "Refresh"}
        </button>
      )}
    </div>
  ) : null;

  // -- Catalog tab early return ---------------------------------------------
  //
  // Four states: initial loading, initial error, empty, populated.
  // The tab bar stays visible in every state so the user can switch
  // back to Installed without losing orientation.
  if (activeTab === "catalog" && catalogEnabled) {
    if (isCatalogLoading && catalogItems.length === 0) {
      return (
        <div>
          {tabBar}
          <div className="flex flex-col items-center justify-center gap-2 py-12">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
            <p className="text-xs text-muted-foreground">Loading catalog...</p>
          </div>
        </div>
      );
    }
    if (catalogError && catalogItems.length === 0) {
      return (
        <div>
          {tabBar}
          <div className="flex flex-col items-center justify-center gap-2 p-12 text-center rounded-2xl border border-dashed border-destructive/30 bg-destructive/5">
            <AlertCircle className="h-8 w-8 text-destructive" />
            <p className="text-sm font-medium text-destructive">
              Failed to load catalog
            </p>
            <p className="max-w-md text-xs text-muted-foreground">
              {catalogError}
            </p>
          </div>
        </div>
      );
    }
    if (filteredCatalog.length === 0) {
      return (
        <div>
          {tabBar}
          <div className="flex flex-col items-center justify-center gap-2 p-12 text-center rounded-2xl border border-dashed border-border bg-card/40">
            <Sparkles className="h-10 w-10 text-muted-foreground/50" />
            <p className="text-sm font-semibold text-foreground">
              {searchQuery.trim()
                ? "No matching catalog items"
                : "Catalog is empty"}
            </p>
            <p className="max-w-md text-xs text-muted-foreground">
              {searchQuery.trim()
                ? "Try adjusting your search."
                : "No tools are currently published in the catalog. You can still upload a .zip manually from the Installed tab."}
            </p>
          </div>
        </div>
      );
    }
    return (
      <div>
        {tabBar}
        <div className="flex flex-col gap-3">
          {filteredCatalog.map((item) => (
            <CatalogToolCard
              key={item.id}
              item={item}
              installing={installingCatalogId === item.id}
              onInstall={() => onInstallFromCatalog(item)}
              onOpenDetails={() => onOpenCatalogDetails(item)}
            />
          ))}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {tabBar}

      {/* ── Installed Bundles (grid) ────────────────────────────── */}
      {hasBundles && (
        <div>
          <div className="flex items-center justify-between mb-3">
            <div className="flex items-center gap-2">
              <FileArchive size={14} className="text-primary" />
              <h3 className="text-sm font-bold text-foreground">
                Installed Bundles
              </h3>
              <span className="text-[10px] font-mono px-1.5 py-0.5 rounded-full bg-muted text-muted-foreground border border-border">
                {bundles.length}
              </span>
            </div>
            <span className="text-[10px] text-muted-foreground font-mono">
              Content-addressed · Atomic install · Rollback ready
            </span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
            {bundles.map((bd) => (
              <BundleCard
                key={bd.id}
                bundle={bd}
                onActivate={(version) => onBundleActivate(bd, version)}
                onDelete={() => onBundleDelete(bd)}
                onViewDetails={() => onBundleDetails(bd)}
              />
            ))}
          </div>
        </div>
      )}

      {/* ── Single-File Tools (list) ────────────────────────────── */}
      <div>
        {hasBundles && (
          <div className="flex items-center gap-2 mb-3">
            <Wrench size={14} className="text-muted-foreground" />
            <h3 className="text-sm font-bold text-foreground">
              Single-File Tools
            </h3>
            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded-full bg-muted text-muted-foreground border border-border">
              {filteredTools.length}
            </span>
          </div>
        )}

        {filteredTools.length === 0 ? (
          <div className="flex flex-col items-center justify-center p-12 text-center rounded-2xl border border-dashed border-border bg-card/40">
            <Wrench className="h-10 w-10 text-muted-foreground mb-3" />
            <h3 className="text-sm font-semibold text-foreground">
              No tools found
            </h3>
            <p className="text-xs text-muted-foreground mt-1">
              Upload a custom Python tool (.py) or JSON manifest to extend
              capabilities.
            </p>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            {filteredTools.map((tl) => (
              <ToolCard
                key={tl.id}
                tool={tl}
                isToggling={togglingToolId === tl.id}
                onToggle={onToggleTool}
                onDelete={onDeleteTool}
                onViewDetails={openDetails}
                onOpenSettings={(tool) => setSettingsTool(tool)}
              />
            ))}
          </div>
        )}
      </div>

      {/* ── Tool details modal ─────────────────────────────────── */}
      <ToolDetailsModal
        open={detailsTool !== null}
        tool={detailsTool}
        onClose={() => {
          setDetailsTool(null);
        }}
      />

      {/* ── Tool settings modal ────────────────────────────────── */}
      <ToolSettingsModal
        open={settingsTool !== null}
        toolId={settingsTool?.id ?? null}
        toolName={settingsTool?.name ?? ""}
        onClose={() => setSettingsTool(null)}
      />
    </div>
  );
}
