// frontend/src/app/stores/_modals/CatalogToolInstallModal.tsx
"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Loader2,
  Wrench,
  X,
  XCircle,
} from "lucide-react";
import type { CatalogToolInstallResult } from "../_hooks/useToolCatalog";
import type { ToolCatalogItem } from "../_types/toolCatalog";

// ---------------------------------------------------------------------------
// Phase model
// ---------------------------------------------------------------------------
//
// The catalog install endpoint is synchronous from the HTTP layer's
// point of view: POST /catalog/{id}/install returns the full
// BundleInstallResult when the pipeline completes. We cannot stream
// per-phase progress, so the modal advances through these simulated
// phases on a timer while the request is in-flight. When the backend
// responds, the modal jumps to a terminal state (success or error).
//
// Phases mirror the real BundleManager pipeline (backend/omweb/tools/
// bundles/manager.py) so the user sees labels that match what the
// server is actually doing:
//
//     catalog._download_zip      -> Download / Verify checksum
//     validate_zip               -> Validate archive structure
//     safe_extract               -> Extract to staging
//     parse_manifest             -> Parse manifest
//     _run_pip_install           -> Install dependencies
//     storage.commit_blob        -> Commit blob
//     _save_registry + activate  -> Register & activate
const PHASE_LABELS = [
  "Fetching bundle",
  "Verifying checksum",
  "Validating archive",
  "Extracting files",
  "Parsing manifest",
  "Installing dependencies",
  "Registering tool",
] as const;

/** 0..6 = running phases, 7 = complete (success only). */
type Phase = 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7;

/**
 * Longer than the skills modal (400ms): tool bundles may include a
 * requirements.txt whose pip install can take up to 60 seconds, and
 * we want the progress bar to still feel honest when the backend
 * finally responds. 1200ms * 6 phases = 7.2s of simulated motion,
 * leaving ~85% of the bar filled while waiting.
 */
const PHASE_INTERVAL_MS = 1200;

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

export interface CatalogToolInstallModalProps {
  open: boolean;
  item: ToolCatalogItem | null;
  /**
   * Terminal result from the caller.
   *
   *   `null`             -> install is in-flight (running).
   *   `{success: true}`  -> install completed; show success banner.
   *   `{success: false}` -> install failed; show error banner.
   *
   * The modal does NOT call the API itself. The caller (useToolCatalog)
   * owns the fetch, the timing, and the translation of thrown errors
   * into this discriminated union.
   */
  result: CatalogToolInstallResult | null;
  onClose: () => void;
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function CatalogToolInstallModal({
  open,
  item,
  result,
  onClose,
}: CatalogToolInstallModalProps) {
  const [phase, setPhase] = useState<Phase>(0);
  const [logs, setLogs] = useState<string[]>([]);
  const logsEndRef = useRef<HTMLDivElement>(null);

  // Deduplication refs. React 18 Strict Mode double-invokes effects in
  // development; without these guards every log line and the terminal
  // banner would appear twice.
  const lastEmittedPhaseRef = useRef<number>(-1);
  const lastEmittedResultRef = useRef<"success" | "fail" | null>(null);

  const isRunning = open && result === null;
  const isSuccess = result?.success === true;
  const isFailed = result?.success === false;

  // -- Reset when a fresh install starts ------------------------------------
  //
  // The guard `result === null` is critical: without it the reset would
  // fire the moment the backend responds (null -> {success:true}), wiping
  // the logs and banner we just populated.
  useEffect(() => {
    if (open && item && result === null) {
      setPhase(0);
      setLogs([]);
      lastEmittedPhaseRef.current = -1;
      lastEmittedResultRef.current = null;
    }
  }, [open, item, result]);

  // -- Advance phase on a timer while running -------------------------------
  //
  // Capped at phase 6 so the user sees "Registering tool..." with the bar
  // at ~85% until the backend responds. Jumping to 100% requires the
  // success effect below.
  useEffect(() => {
    if (!isRunning) return;
    const id = setInterval(() => {
      setPhase((prev) => (prev >= 6 ? 6 : ((prev + 1) as Phase)));
    }, PHASE_INTERVAL_MS);
    return () => clearInterval(id);
  }, [isRunning]);

  // -- Emit one log line per phase transition -------------------------------
  useEffect(() => {
    if (!isRunning || !item) return;
    if (phase <= lastEmittedPhaseRef.current) return;
    lastEmittedPhaseRef.current = phase;

    let line: string | null = null;
    switch (phase) {
      case 0:
        line = `[system] Fetching ${item.id} v${item.version} from catalog`;
        break;
      case 1:
        line = "[system] Computing SHA-256 checksum...";
        break;
      case 2:
        line = "[system] Checksum verified. Validating archive structure.";
        break;
      case 3:
        line = "[system] Extracting files to staging directory";
        break;
      case 4:
        line = "[system] Parsing manifest.json against bundle schema";
        break;
      case 5:
        line = "[system] Installing pip dependencies (may take up to 60s)";
        break;
      case 6:
        line = "[system] Committing blob & registering in tool registry";
        break;
    }
    if (line) setLogs((prev) => [...prev, line]);
  }, [phase, isRunning, item]);

  // -- Terminal state (success / failure) -----------------------------------
  useEffect(() => {
    if (!item) return;
    if (isSuccess && lastEmittedResultRef.current !== "success") {
      lastEmittedResultRef.current = "success";
      setPhase(7);
      setLogs((prev) => [
        ...prev,
        `[system] Installation completed successfully: ${item.id} v${item.version}`,
      ]);
      return;
    }
    if (
      isFailed &&
      result?.success === false &&
      lastEmittedResultRef.current !== "fail"
    ) {
      lastEmittedResultRef.current = "fail";
      setLogs((prev) => [
        ...prev,
        `[error] ${result.error}`,
        ...(result.code ? [`[error] code=${result.code}`] : []),
      ]);
    }
  }, [isSuccess, isFailed, item, result]);

  // -- Auto-scroll the log console -----------------------------------------
  useEffect(() => {
    logsEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [logs.length]);

  // -- Escape closes only when finished -------------------------------------
  useEffect(() => {
    if (!open) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isRunning) onClose();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [open, isRunning, onClose]);

  // -- Render guard ---------------------------------------------------------
  if (!open || !item) return null;

  const displayName = item.display_name || item.name || item.id;
  const progressPct = isSuccess ? 100 : Math.round((phase / 7) * 100);
  const headerTitle = isSuccess
    ? `Installed ${displayName}`
    : isFailed
    ? `Failed to install ${displayName}`
    : `Installing ${displayName} v${item.version}`;
  const headerSubtitle = isSuccess
    ? "The tool is now active and available to agents."
    : isFailed
    ? "The install failed. See the log for details."
    : "Downloading and installing the tool from the catalog...";

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="tool-install-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
    >
      {/* Backdrop -- click only closes when not running. */}
      <button
        type="button"
        aria-label="Close install modal"
        onClick={() => {
          if (!isRunning) onClose();
        }}
        className="absolute inset-0 cursor-default bg-black/60 backdrop-blur-sm"
        tabIndex={-1}
      />

      {/* Dialog */}
      <div className="relative z-10 flex w-full max-w-3xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl max-h-[90vh]">
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b px-5 py-4">
          <div className="flex items-start gap-3">
            <div
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary ring-1 ring-primary/20"
              aria-hidden="true"
            >
              <Wrench className="h-5 w-5" />
            </div>
            <div className="min-w-0">
              <h2
                id="tool-install-title"
                className="text-sm font-semibold text-foreground"
              >
                {headerTitle}
              </h2>
              <p className="mt-0.5 text-[11px] text-muted-foreground">
                {headerSubtitle}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isRunning}
            aria-label="Close"
            className={[
              "rounded-md p-1 text-muted-foreground transition-colors",
              isRunning
                ? "cursor-not-allowed opacity-40"
                : "hover:bg-muted hover:text-foreground",
            ].join(" ")}
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto scrollbar-thin px-5 py-4 space-y-4">
          {/* Progress bar + phase chips */}
          <div>
            <div className="mb-2 flex items-center justify-between text-xs">
              <span className="font-medium text-foreground">
                {isSuccess
                  ? "Installation complete"
                  : isFailed
                  ? "Installation failed"
                  : PHASE_LABELS[Math.min(phase, 6)]}
              </span>
              <span className="font-mono text-muted-foreground">
                {progressPct}%
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
              <div
                className={[
                  "h-full transition-all duration-500",
                  isFailed
                    ? "bg-destructive"
                    : isSuccess
                    ? "bg-emerald-500"
                    : "bg-primary",
                ].join(" ")}
                style={{ width: `${progressPct}%` }}
              />
            </div>
            <div className="mt-2 flex flex-wrap gap-1">
              {PHASE_LABELS.map((label, idx) => {
                const done = idx < phase || isSuccess;
                const active = idx === phase && !isSuccess && !isFailed;
                return (
                  <span
                    key={label}
                    className={[
                      "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium",
                      done
                        ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                        : active
                        ? "bg-primary/10 text-primary"
                        : "bg-muted text-muted-foreground",
                    ].join(" ")}
                  >
                    {done && <CheckCircle2 className="h-2.5 w-2.5" />}
                    {active && (
                      <Loader2 className="h-2.5 w-2.5 animate-spin" />
                    )}
                    {label}
                  </span>
                );
              })}
            </div>
          </div>

          {/* Log console */}
          <div>
            <div className="mb-1 flex items-center justify-between">
              <span className="text-[11px] font-semibold text-foreground">
                Install log
              </span>
              <span className="text-[10px] text-muted-foreground">
                {logs.length} line{logs.length === 1 ? "" : "s"}
              </span>
            </div>
            <div className="max-h-64 overflow-y-auto rounded-md border bg-muted/30 p-2 font-mono text-[10px] leading-relaxed scrollbar-thin">
              {logs.length === 0 && (
                <p className="italic text-muted-foreground">
                  Waiting for output...
                </p>
              )}
              {logs.map((line, idx) => {
                const isError = line.startsWith("[error]");
                return (
                  <div
                    key={idx}
                    className={isError ? "text-destructive" : "text-foreground"}
                  >
                    {line}
                  </div>
                );
              })}
              <div ref={logsEndRef} />
            </div>
          </div>

          {/* Success banner */}
          {isSuccess && result?.success === true && (
            <div className="flex items-start gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/5 p-3">
              <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
              <div className="min-w-0 flex-1">
                <p className="text-[11px] font-semibold text-emerald-900 dark:text-emerald-200">
                  {displayName} v{result.version}
                </p>
                <p className="mt-0.5 text-[10px] text-emerald-900/70 dark:text-emerald-200/70">
                  The tool is installed and active in the registry.
                </p>
              </div>
            </div>
          )}

          {/* Failure banner */}
          {isFailed && result?.success === false && (
            <div className="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/5 p-3">
              <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
              <div className="min-w-0 flex-1">
                <p className="text-[11px] font-semibold text-destructive">
                  {result.error}
                </p>
                {result.code && (
                  <p className="mt-0.5 font-mono text-[10px] text-destructive/80">
                    {result.code}
                  </p>
                )}
              </div>
            </div>
          )}

          {/* Trust warning -- visible only during the pre-progress window. */}
          {isRunning && logs.length === 0 && (
            <div className="flex items-start gap-2 rounded-md border border-amber-500/20 bg-amber-500/5 p-3">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
              <p className="text-[11px] leading-relaxed text-amber-900/80 dark:text-amber-200/70">
                Only install tools from publishers you trust. The bundle was
                SHA-256 verified against the catalog, but installation still
                copies files to disk and may run dependency installers (pip).
              </p>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-2 border-t px-5 py-3">
          <div className="text-[10px] text-muted-foreground">
            {isSuccess
              ? "The tool is ready. This window can be closed."
              : isFailed
              ? "Review the log above, then close to retry."
              : "The install runs synchronously and may take up to 60 seconds with pip."}
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isRunning}
            className={[
              "rounded-md px-3 py-1.5 text-xs font-medium transition-colors",
              isRunning
                ? "cursor-not-allowed border opacity-50"
                : isSuccess
                ? "border bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/15"
                : "border hover:bg-muted",
            ].join(" ")}
          >
            {isRunning ? "Installing..." : isSuccess ? "Done" : "Close"}
          </button>
        </div>
      </div>
    </div>
  );
}

export default CatalogToolInstallModal;
