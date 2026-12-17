// frontend/src/app/stores/_components/CatalogToolCard.tsx

"use client";

import React from "react";
import {
  AlertCircle,
  CheckCircle2,
  Download,
  Eye,
  Loader2,
  Lock,
  ShieldCheck,
  Tag,
  Wrench,
} from "lucide-react";
import type { ToolCatalogItem } from "../_types/toolCatalog";

/**
 * Catalog card for a tool available in the store catalog.
 *
 * Visual parity with CatalogSkillCard / ProviderPackageCard, with two
 * tool-specific behaviors:
 *
 *   1. Install state comes from item.install_state (server-derived from
 *      ToolRegistry.list_tools). The card never recomputes it locally,
 *      so the badge can never disagree with the runtime.
 *   2. A shadowed id blocks installation. ToolRegistry resolves built-ins
 *      and legacy files before bundles, so installing would register a
 *      bundle that never executes. We refuse instead of faking success.
 */

// ---------------------------------------------------------------------------
// Inline SVG sanitizer
// ---------------------------------------------------------------------------

/**
 * Defense-in-depth re-sanitization at render time.
 *
 * The catalog source is untrusted input: even if the backend validates
 * icons, dangerouslySetInnerHTML must never receive raw markup blindly.
 * Strips script blocks, foreignObject subtrees, event handlers,
 * javascript:/data: URLs, and CSS @import directives.
 */
function sanitizeSvg(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed.includes("<svg")) return null;
  return trimmed
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/<foreignObject[\s\S]*?<\/foreignObject>/gi, "")
    .replace(/\son\w+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, "")
    .replace(
      /(href|xlink:href|src)\s*=\s*("javascript:[^"]*"|'javascript:[^']*'|"data:[^"]*"|'data:[^']*')/gi,
      "",
    )
    .replace(/@import\s+url\([^)]*\)/gi, "");
}

// ---------------------------------------------------------------------------
// Icon renderer
// ---------------------------------------------------------------------------

/**
 * Name-based icons fall back to a generic wrench.
 *
 * A catalog item is not an installed tool, so it cannot be passed to
 * ToolIcon (which expects a full tool manifest). Only inline SVG payloads
 * are rendered verbatim; every named icon uses the neutral fallback.
 */
function CatalogToolIcon({
  item,
  size = 45,
}: {
  item: ToolCatalogItem;
  size?: number;
}) {
  const brand = item.brand_color || "currentColor";
  const iconValue = (item.icon || "").trim();
  const wrapperStyle: React.CSSProperties = {
    color: brand,
    display: "inline-flex",
    alignItems: "center",
    justifyContent: "center",
    width: size,
    height: size,
  };

  if (iconValue && item.icon_type === "svg") {
    const safe = sanitizeSvg(iconValue);
    if (safe) {
      return (
        <span
          style={wrapperStyle}
          aria-hidden="true"
          dangerouslySetInnerHTML={{ __html: safe }}
        />
      );
    }
  }

  return (
    <span style={wrapperStyle} aria-hidden="true">
      <Wrench size={size} />
    </span>
  );
}

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

export interface CatalogToolCardProps {
  item: ToolCatalogItem;
  /** True while this specific item is installing. */
  installing: boolean;
  onInstall: () => void;
  onOpenDetails: () => void;
  /** Shown only when the installed version matches the catalog version. */
  onOpenInstalled?: () => void;
}

// ---------------------------------------------------------------------------
// Card
// ---------------------------------------------------------------------------

export function CatalogToolCard({
  item,
  installing,
  onInstall,
  onOpenDetails,
  onOpenInstalled,
}: CatalogToolCardProps) {
  const state = item.install_state;
  const displayName = item.display_name || item.name || item.id;
  const isPreviewOnly = !item.installable;
  const blockedByShadow = state.shadowed;
  const installDisabled = !item.installable || installing || blockedByShadow;

  const installTitle = blockedByShadow
    ? "Another tool already owns this id. Remove the conflicting tool first."
    : item.installability_reason;

  return (
    <article
      className={[
        "group relative flex flex-col sm:flex-row sm:items-center gap-4",
        "p-4 rounded-sm border transition-all hover:shadow-md",
        "border-card border-l-[5px] bg-card",
      ].join(" ")}
      style={{ borderLeftColor: item.brand_color || undefined }}
    >
      <div className="flex items-center gap-3 sm:gap-4 flex-1 min-w-0">
        <div className="shrink-0 flex h-full w-[50px] items-center justify-center">
          <CatalogToolIcon item={item} size={45} />
        </div>

        <div className="min-w-0 flex-1">
          {/* Title row */}
          <div className="flex items-center gap-1.5 flex-wrap mb-1">
            <h3
              className="truncate text-sm font-semibold text-foreground font-mono"
              title={displayName}
            >
              {displayName}
            </h3>

            <span className="inline-flex items-center rounded-md bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
              v{item.version}
            </span>

            {item.category && (
              <span className="px-1.5 py-0.5 rounded-sm text-[10px] font-mono uppercase bg-muted text-muted-foreground border border-border">
                {item.category}
              </span>
            )}

            {item.developer?.verified && (
              <ShieldCheck
                size={13}
                className="text-emerald-500"
                aria-label="Verified publisher"
              />
            )}

            {isPreviewOnly && (
              <span className="inline-flex items-center rounded-full border border-muted-foreground/20 bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                Preview only
              </span>
            )}

            {state.is_installed && (
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/20 bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
                <CheckCircle2 className="h-2.5 w-2.5" />
                Installed
              </span>
            )}

            {state.needs_update && (
              <span className="inline-flex items-center gap-1 rounded-full border border-blue-500/20 bg-blue-500/10 px-2 py-0.5 text-[11px] font-medium text-blue-700 dark:text-blue-300">
                Update available
              </span>
            )}

            {state.is_installed && !state.is_enabled && (
              <span className="inline-flex items-center rounded-full border border-border bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                Disabled
              </span>
            )}

            {item.stability === "deprecated" && (
              <span className="inline-flex items-center rounded-full border border-amber-500/20 bg-amber-500/10 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300">
                Deprecated
              </span>
            )}
          </div>

          {/* Description */}
          <p
            className="line-clamp-2 text-xs leading-relaxed text-muted-foreground"
            title={item.description}
          >
            {item.description?.trim() || "No description provided."}
          </p>

          {/* Tags */}
          {item.tags.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {item.tags.slice(0, 6).map((tag, i) => (
                <span
                  key={`${tag}-${i}`}
                  className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground bg-muted border border-border"
                >
                  <Tag size={9} className="opacity-60" />
                  {tag}
                </span>
              ))}
            </div>
          )}

          {/* Safety footer */}
          {item.safety_level && (
            <div className="mt-2 flex items-center gap-1 text-[11px] text-muted-foreground">
              <Lock size={11} className="opacity-70 shrink-0" />
              <span className="capitalize">{item.safety_level}</span>
            </div>
          )}

          {/* Shadow conflict: installing would produce a dead bundle */}
          {blockedByShadow && (
            <div className="mt-2 flex items-start gap-1.5 rounded-md border border-destructive/30 bg-destructive/5 px-2 py-1.5">
              <AlertCircle className="mt-0.5 h-3 w-3 shrink-0 text-destructive" />
              <p className="text-[10px] leading-relaxed text-destructive">
                id <span className="font-mono">{item.id}</span> is already owned
                by a {state.source || "non-bundle"} tool. Installing would
                register the bundle but it would never execute. Remove the
                conflicting tool first.
              </p>
            </div>
          )}

          {/* Install warnings preview */}
          {item.install_warnings.length > 0 && (
            <div className="mt-2 flex items-start gap-1.5 rounded-md border border-amber-500/20 bg-amber-500/5 px-2 py-1.5">
              <AlertCircle className="mt-0.5 h-3 w-3 shrink-0 text-amber-600 dark:text-amber-400" />
              <p className="text-[10px] leading-relaxed text-amber-900/80 dark:text-amber-200/70">
                {item.install_warnings[0]}
                {item.install_warnings.length > 1 && (
                  <span className="ml-1 font-medium">
                    +{item.install_warnings.length - 1} more
                  </span>
                )}
              </p>
            </div>
          )}
        </div>
      </div>

      {/* Actions */}
      <div className="flex items-center gap-1.5 flex-wrap sm:flex-nowrap shrink-0 sm:self-center">
        <button
          type="button"
          onClick={onOpenDetails}
          disabled={installing}
          className="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium border border-border text-foreground hover:bg-muted transition-colors disabled:opacity-50 cursor-pointer"
        >
          <Eye className="h-3.5 w-3.5" />
          Details
        </button>

        {state.is_installed && !state.needs_update && onOpenInstalled ? (
          <button
            type="button"
            onClick={onOpenInstalled}
            className="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 transition-colors cursor-pointer"
          >
            <CheckCircle2 className="h-3.5 w-3.5" />
            View Installed
          </button>
        ) : (
          <button
            type="button"
            onClick={onInstall}
            disabled={installDisabled}
            title={installTitle}
            className={[
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors",
              !installDisabled
                ? "bg-primary text-primary-foreground hover:bg-primary/90 cursor-pointer"
                : "cursor-not-allowed border bg-muted text-muted-foreground",
            ].join(" ")}
          >
            {installing ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {state.needs_update ? "Updating..." : "Installing..."}
              </>
            ) : !item.installable ? (
              <>
                <Eye className="h-3.5 w-3.5" />
                Preview
              </>
            ) : (
              <>
                <Download className="h-3.5 w-3.5" />
                {state.needs_update ? "Update" : "Install"}
              </>
            )}
          </button>
        )}
      </div>
    </article>
  );
}

export default CatalogToolCard;
