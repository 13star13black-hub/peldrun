// frontend/src/app/stores/_modals/CatalogToolDetailsModal.tsx
"use client";

import React, { useEffect } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Download,
  ExternalLink,
  Eye,
  Info,
  Lock,
  ShieldCheck,
  Sparkles,
  Tag,
  X,
} from "lucide-react";
import type { ToolCatalogItem } from "../_types/toolCatalog";

// ---------------------------------------------------------------------------
// Inline SVG sanitizer (defense-in-depth re-sanitization at render time).
// ---------------------------------------------------------------------------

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

function CatalogToolIcon({
  item,
  size = 36,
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
      <Sparkles size={size} />
    </span>
  );
}

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

export interface CatalogToolDetailsModalProps {
  open: boolean;
  item: ToolCatalogItem | null;
  /** True while this specific item is installing. */
  installing: boolean;
  /** Called when the user clicks Install / Update. */
  onInstall: () => void;
  /** Called when the user clicks Close. */
  onClose: () => void;
  /**
   * Called when the user clicks "View Installed" (only shown when the
   * installed version matches the catalog version). Optional -- if
   * omitted, no such button is rendered.
   */
  onOpenInstalled?: () => void;
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function CatalogToolDetailsModal({
  open,
  item,
  installing,
  onInstall,
  onClose,
  onOpenInstalled,
}: CatalogToolDetailsModalProps) {
  // Close on Escape + lock body scroll while open.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !installing) onClose();
    };
    document.addEventListener("keydown", onKey);
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = previousOverflow;
    };
  }, [open, installing, onClose]);

  if (!open || !item) return null;

  const displayName = item.display_name || item.name || item.id;
  const state = item.install_state;
  const blockedByShadow = state.shadowed;
  const installDisabled = !item.installable || installing || blockedByShadow;

  const tags = Array.isArray(item.tags) ? item.tags : [];
  const capabilities = Array.isArray(item.capabilities) ? item.capabilities : [];
  const warnings = Array.isArray(item.install_warnings) ? item.install_warnings : [];
  const screenshots = Array.isArray(item.screenshots) ? item.screenshots : [];
  const permissions =
    item.permissions && typeof item.permissions === "object"
      ? Object.entries(item.permissions)
      : [];

  const installTitle = blockedByShadow
    ? "Another tool already owns this id. Remove the conflicting tool first."
    : item.installability_reason;

  return (
    <div
      className="fixed inset-0 z-50 bg-black/60 backdrop-blur-xs flex items-center justify-center p-4"
      onClick={() => {
        if (!installing) onClose();
      }}
      role="dialog"
      aria-modal="true"
      aria-label={`${displayName} details`}
    >
      <div
        className="bg-background rounded-md max-w-2xl w-full max-h-[92vh] flex flex-col shadow-2xl overflow-hidden animate-in fade-in zoom-in-95 duration-150"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-4 px-6 py-4 border-b border-border bg-card">
          <div className="flex items-start gap-3 min-w-0">
            <div className="p-2 shrink-0 flex items-center justify-center rounded-lg bg-primary/10 ring-1 ring-primary/20">
              <CatalogToolIcon item={item} size={32} />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2 min-w-0">
                <h2 className="text-base font-bold font-mono truncate">
                  {displayName}
                </h2>
                <span className="px-1.5 py-0.5 rounded text-[10px] font-mono text-muted-foreground border border-border bg-muted/50 shrink-0">
                  v{item.version}
                </span>
              </div>
              {item.developer?.name && (
                <div className="flex items-center gap-1.5 mt-1 text-[11px] text-muted-foreground">
                  <span>by {item.developer.name}</span>
                  {item.developer.verified && (
                    <ShieldCheck
                      size={11}
                      className="text-emerald-500"
                      aria-label="Verified publisher"
                    />
                  )}
                </div>
              )}
              <div className="flex flex-wrap items-center gap-1.5 mt-1.5">
                {item.category && (
                  <span className="px-1.5 py-0.5 rounded-sm text-[10px] font-mono uppercase bg-muted text-muted-foreground border border-border">
                    {item.category}
                  </span>
                )}
                {item.safety_level && (
                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-mono uppercase bg-sky-500/10 text-sky-700 dark:text-sky-300 border border-sky-500/20">
                    <Lock size={9} />
                    {item.safety_level}
                  </span>
                )}
                {state.is_installed && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/20 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-300">
                    <CheckCircle2 className="h-2.5 w-2.5" />
                    Installed{state.installed_version ? ` v${state.installed_version}` : ""}
                  </span>
                )}
                {state.needs_update && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-blue-500/20 bg-blue-500/10 px-1.5 py-0.5 text-[10px] font-medium text-blue-700 dark:text-blue-300">
                    <Info className="h-2.5 w-2.5" />
                    Update available
                  </span>
                )}
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={installing}
            className="p-1 rounded-lg text-muted-foreground hover:text-foreground hover:bg-muted transition cursor-pointer shrink-0"
            aria-label="Close"
          >
            <X size={18} />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-6 text-xs space-y-4">
          {/* Description */}
          {item.description && (
            <p className="text-xs text-foreground leading-relaxed whitespace-pre-line">
              {item.description}
            </p>
          )}

          {/* Shadow conflict */}
          {blockedByShadow && (
            <div className="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/5 p-3">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
              <div className="min-w-0 flex-1">
                <p className="text-[11px] font-semibold text-destructive">
                  id conflict
                </p>
                <p className="mt-0.5 text-[10px] text-destructive/90">
                  id <span className="font-mono">{item.id}</span> is already
                  owned by a {state.source || "non-bundle"} tool. Installing
                  would register the bundle but it would never execute. Remove
                  the conflicting tool first.
                </p>
              </div>
            </div>
          )}

          {/* Install warnings */}
          {warnings.map((w, i) => (
            <div
              key={i}
              className="flex items-start gap-2 rounded-md border border-amber-500/20 bg-amber-500/5 p-3"
            >
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
              <p className="text-[11px] leading-relaxed text-amber-900/80 dark:text-amber-200/70">
                {w}
              </p>
            </div>
          ))}

          {/* Tags */}
          {tags.length > 0 && (
            <div>
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground font-semibold mb-1.5">
                Tags
              </div>
              <div className="flex flex-wrap gap-1.5">
                {tags.map((tag) => (
                  <span
                    key={tag}
                    className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground bg-muted border border-border"
                  >
                    <Tag size={9} className="opacity-60" />
                    {tag}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Capabilities */}
          {capabilities.length > 0 && (
            <div>
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground font-semibold mb-1.5">
                Capabilities
              </div>
              <div className="flex flex-wrap gap-1.5">
                {capabilities.map((cap) => (
                  <span
                    key={cap}
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono border bg-muted border-border text-muted-foreground"
                  >
                    {cap}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Permissions */}
          {permissions.length > 0 && (
            <div>
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground font-semibold mb-1.5">
                Permissions
              </div>
              <div className="flex flex-wrap gap-1.5">
                {permissions.map(([key, val]) => (
                  <span
                    key={key}
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono border bg-amber-500/10 border-amber-500/30 text-amber-700 dark:text-amber-300"
                  >
                    {key}
                    {typeof val === "boolean" ? (val ? "=true" : "=false") : ""}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Screenshots */}
          {screenshots.length > 0 && (
            <div>
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground font-semibold mb-1.5">
                Screenshots
              </div>
              <div className="flex flex-col gap-1">
                {screenshots.map((s) => (
                  <a
                    key={s}
                    href={s}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-primary hover:underline text-[11px] break-all"
                  >
                    <span className="truncate">{s}</span>
                    <ExternalLink size={11} className="shrink-0" />
                  </a>
                ))}
              </div>
            </div>
          )}

          {/* Links */}
          <div className="grid grid-cols-2 gap-2 pt-2 border-t border-border">
            {item.homepage && (
              <a
                href={item.homepage}
                target="_blank"
                rel="noopener noreferrer"
                className="text-[11px] text-primary hover:underline break-all"
              >
                Homepage
              </a>
            )}
            {item.docs_url && (
              <a
                href={item.docs_url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-[11px] text-primary hover:underline break-all"
              >
                Documentation
              </a>
            )}
            {item.repository_url && (
              <a
                href={item.repository_url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-[11px] text-primary hover:underline break-all"
              >
                Source
              </a>
            )}
            {item.changelog_url && (
              <a
                href={item.changelog_url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-[11px] text-primary hover:underline break-all"
              >
                Changelog
              </a>
            )}
          </div>

          {/* Installability reason (for preview-only items) */}
          {!item.installable && item.installability_reason && (
            <div className="flex items-start gap-2 rounded-md border border-border bg-muted/30 p-3">
              <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              <p className="text-[11px] text-muted-foreground">
                {item.installability_reason}
              </p>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-6 py-3 border-t border-border bg-muted/20 flex items-center justify-between gap-3">
          <span className="text-[10px] text-muted-foreground font-mono truncate">
            ID: {item.id}
          </span>
          <div className="flex items-center gap-2">
            {state.is_installed && !state.needs_update && onOpenInstalled && (
              <button
                type="button"
                onClick={onOpenInstalled}
                className="text-xs px-3 py-1.5 rounded-lg border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 transition cursor-pointer inline-flex items-center gap-1.5"
              >
                <Eye size={12} />
                View Installed
              </button>
            )}
            <button
              type="button"
              onClick={onInstall}
              disabled={installDisabled}
              title={installTitle}
              className={[
                "text-xs px-3 py-1.5 rounded-lg inline-flex items-center gap-1.5 transition",
                !installDisabled
                  ? "bg-primary text-primary-foreground hover:bg-primary/90 cursor-pointer"
                  : "cursor-not-allowed border border-border bg-muted text-muted-foreground",
              ].join(" ")}
            >
              <Download size={12} />
              {state.needs_update ? "Update" : "Install"}
            </button>
            <button
              type="button"
              onClick={onClose}
              disabled={installing}
              className="text-xs px-3 py-1.5 rounded-lg bg-muted hover:bg-muted/70 text-foreground border border-border transition cursor-pointer"
            >
              Close
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

export default CatalogToolDetailsModal;
