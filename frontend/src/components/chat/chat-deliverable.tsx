//frontend\src\components\chat\chat-deliverable.tsx

"use client";

import React from "react";
import { FileText, ExternalLink, Activity, Check, Copy, AlertCircle, RotateCcw, PlayCircle } from "lucide-react";
import { useAppStorage } from "@/hooks/use-app-storage";
import { useProviderBadge } from "@/lib/providerBadge";
import { ProviderModelBadge } from "./chat-thread/ProviderModelBadge";
import { resolveFileCategory } from "./chat-thread/utils";
import { ChatReasoningPanel } from "./chat-thread/ChatReasoningPanel";
import { UsageBadgeGroup } from "@/components/chat/UsageBadges";
import { MarkdownRenderer } from "@/components/chat/markdown-renderer";
import type { TokenUsageInfo, TurnUsage } from "@/lib/types";
import type { ArtifactOperation } from "./chat-thread";
import { Icon } from "@/components/Icon/Icon";


/**
 * Return True when a workspace-relative path lives inside a hidden
 * directory (.git, .peldrun, .env, …). Used to strip workspace internals
 * from the user-facing deliverables card — the Files tab still shows
 * them in full.
 */
function isHiddenPath(raw: string): boolean {
  if (!raw) return true;
  return raw.split(/[/\\]/).some((segment) => segment.startsWith("."));
}

/**
 * Extract the lowercase file extension from a workspace-relative path.
 *
 * Returns "" when the path has no extension (e.g. "Makefile", "README")
 * or when the only dot is a leading hidden-file dot (".gitignore"),
 * which is NOT an extension separator.
 */
function getFileExtension(path: string): string {
  const name = (path || "").split("/").pop() || "";
  const dot = name.lastIndexOf(".");
  if (dot <= 0) return "";
  return name.slice(dot + 1).toLowerCase();
}

/**
 * Extensions known to have a dedicated icon in @/components/Icon/Icon.
 *
 * Extend this list whenever new extension icons are added to the
 * library. Any extension NOT in this list falls back to the generic
 * FileText icon — the deliverable tile always renders a visible glyph,
 * never a blank gap.
 *
 * Why a whitelist instead of a runtime 404 probe
 * ----------------------------------------------
 *   * The Icon component renders nothing for unknown names (typical
 *     map-lookup implementation), and React offers no way for the
 *     parent to detect a silently-empty child. A whitelist is the only
 *     deterministic signal available.
 *   * A whitelist is cheap (compile-time Set lookup, no network I/O,
 *     no layout shift while icons resolve asynchronously).
 *   * Adding an entry is a one-line diff. Forgetting to add one is
 *     safe — the file simply falls back to FileText, not to a broken
 *     tile.
 *
 * If the Icon library ever exposes a `hasIcon(name)` helper or an
 * `onError` callback, replace this whitelist with that call — the
 * rest of the FileTypeIcon implementation does not need to change.
 */
/**
 * Map a lowercase file extension to the semantic language name that
 * the icon library uses as its key.
 *
 * Why language names rather than raw extensions
 * ---------------------------------------------
 *   * Modern icon libraries (vscode-icons, Material Icon Theme,
 *     Codicons) key their glyphs by LANGUAGE, not by file suffix.
 *     `typescript` resolves once and covers `.ts` (and any future
 *     `.d.ts` variant), whereas `ts`/`d.ts` would each need their
 *     own entry.
 *   * Semantic names let us change the glyph for an entire family
 *     (all JS flavours, all image formats) by editing one line.
 *   * Unmapped extensions degrade gracefully — see FileTypeIcon
 *     below, which falls back to <FileText>.
 *
 * Maintenance contract
 * --------------------
 *   * Adding a new extension: add one entry here. Do NOT touch the
 *     language whitelist unless the language itself is new.
 *   * Adding a new language: add entries here AND add the language
 *     to ICON_SUPPORTED_LANGUAGES.
 *   * If your icon library lacks a mapped language, delete it from
 *     ICON_SUPPORTED_LANGUAGES. The map entry can stay — every file
 *     of that language will simply fall back to <FileText> instead
 *     of an empty tile.
 *
 * Conservative defaults for JSX/TSX
 * ---------------------------------
 * `.jsx` and `.tsx` are mapped to `javascript` / `typescript`, NOT
 * to `react`. Reason: `react` is common but not universal across
 * icon libraries — mapping to a language we know exists avoids
 * silent 404s. If your library ships a dedicated `react` glyph,
 * change the two lines marked below to `react`.
 */
const EXTENSION_TO_LANGUAGE: Record<string, string> = {
  // JavaScript / TypeScript family
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  jsx: "javascript", // swap to "react" if your library supports it
  ts: "typescript",
  tsx: "typescript", // swap to "react" if your library supports it
  // Stylesheet languages
  css: "css",
  scss: "sass",
  sass: "sass",
  less: "less",
  // Markup / config / data
  html: "html",
  htm: "html",
  json: "json",
  yaml: "yaml",
  yml: "yaml",
  toml: "toml",
  xml: "xml",
  // Prose / documentation
  md: "markdown",
  mdx: "markdown",
  txt: "text",
  // Backend / systems languages
  py: "python",
  rb: "ruby",
  php: "php",
  java: "java",
  kt: "kotlin",
  swift: "swift",
  go: "go",
  rs: "rust",
  c: "c",
  cpp: "cpp",
  cc: "cpp",
  h: "c",
  hpp: "cpp",
  cs: "csharp",
  // Shells and query languages
  sh: "shell",
  bash: "shell",
  zsh: "shell",
  ps1: "powershell",
  sql: "sql",
  // Media — collapsed to a single glyph per family
  svg: "svg",
  png: "image",
  jpg: "image",
  jpeg: "image",
  gif: "image",
  webp: "image",
  mp3: "audio",
  wav: "audio",
  ogg: "audio",
  mp4: "video",
  // Documents / archives — grouped by format family
  pdf: "pdf",
  doc: "word",
  docx: "word",
  xls: "excel",
  xlsx: "excel",
  ppt: "powerpoint",
  pptx: "powerpoint",
  zip: "archive",
  tar: "archive",
  gz: "archive",
  rar: "archive",
};

/**
 * Language names that @/components/Icon/Icon ACTUALLY provides glyphs
 * for.
 *
 * This is the 404 guard. When an extension maps to a language that
 * is NOT in this set, FileTypeIcon falls back to <FileText>. The
 * alternative — passing an unknown name to <Icon> — would either
 * render an empty box (silent 404) or throw (depending on the
 * library's implementation). Neither is acceptable for a user-facing
 * deliverables card.
 *
 * Trim this set to match your library. Start with the entries below
 * as a baseline and remove any that your library lacks — the
 * corresponding files will fall back to <FileText> cleanly.
 */
const ICON_SUPPORTED_LANGUAGES = new Set<string>([
  "javascript", "typescript",
  "css", "sass", "less",
  "html", "json", "yaml", "toml", "xml",
  "markdown", "text",
  "python", "ruby", "php", "java", "kotlin", "swift", "go", "rust",
  "c", "cpp", "csharp",
  "shell", "powershell", "sql",
  "svg", "image", "audio", "video",
  "pdf", "word", "excel", "powerpoint", "archive",
  // Uncomment if your library has these dedicated glyphs:
  // "react", "vue", "angular",
]);

/**
 * Render the icon for a file based on its extension.
 *
 * Priority:
 *   1. Extension-specific icon from @/components/Icon/Icon when the
 *      extension is in ICON_SUPPORTED_EXTENSIONS.
 *   2. Generic FileText otherwise — the tile always shows a
 *      recognizable file glyph, never an empty gap.
 *
 * `className` is forwarded to whichever child wins, so callers that
 * colour the icon (e.g. red for deleted entries) work uniformly.
 */
/**
 * Render the icon for a file, keyed by its LANGUAGE, not its raw
 * extension.
 *
 * Resolution chain:
 *   1. Extract the lowercase extension from the path.
 *   2. Look up the language name in EXTENSION_TO_LANGUAGE.
 *   3. Confirm the language is present in ICON_SUPPORTED_LANGUAGES
 *      (404 guard — see the whitelist's docstring for rationale).
 *   4. Only when all three succeed, render <Icon name={lang} />.
 *      Otherwise render <FileText> — the tile always shows a
 *      recognizable glyph, never an empty gap.
 *
 * `className` is forwarded verbatim to whichever child wins, so
 * callers that colour the icon (e.g. `text-destructive` for deleted
 * entries) work identically on both branches.
 */
function FileTypeIcon({
  path,
  size = 14,
  className,
}: {
  path: string;
  size?: number;
  className?: string;
}) {
  const ext = getFileExtension(path);
  const lang = ext ? EXTENSION_TO_LANGUAGE[ext] : undefined;
  if (lang && ICON_SUPPORTED_LANGUAGES.has(lang)) {
    return <Icon name={lang} size={size} className={className} />;
  }
  return <FileText size={size} className={className} />;
}

interface ChatDeliverableProps {
  finalResult: string;
  chatId?: string;
  /**
   * When provided, media preview URLs (img/video thumbnails) resolve
   * against the project workspace instead of the chat session folder.
   * The agent writes deliverables into the project workspace, so the
   * chat-scoped /api/chats/{id}/raw route cannot see them.
   */
  projectId?: string | null;
  status?: "completed" | "failed" | "stopped" | "paused";
  turnIndex?: number;
  isTurnRawTrace?: boolean;
  lastThoughtContent?: string;
  producedFiles?: { name: string; path: string; action?: string; status?: string }[];
  /**
   * File operation records for this turn.
   *
   * Preferred over ``producedFiles`` when non-empty. Renders the four
   * action groups (created / modified / moved / deleted) with the
   * correct semantics for each: deleted entries are never clickable,
   * moved entries show both paths, modified entries keep their preview
   * affordance.
   *
   * When empty or absent, ``producedFiles`` is rendered in the legacy
   * single-group view (zero behavior change for old turns).
   */
  artifactOperations?: ArtifactOperation[];
  onSelectFile: (fileName: string) => void;
  copiedSection: string | null;
  onCopy: (text: string, identifier: string) => void;
  execMode?: "agent" | "chat";
  showRawTrace: boolean;
  setShowRawTrace: (show: boolean) => void;
  modelName?: string;
  /**
   * Display name of the provider that produced this deliverable.
   *
   * Preferred over reading `useAppStorage("active_provider")`
   * internally because:
   *   * Historical turns need their OWN provider snapshot
   *     (`turn.provider`), not whatever the user has selected NOW.
   *   * Live turns (rendered by ChatThread with `hideHeader={true}`)
   *     do not show the header at all, so the field is unused there
   *     — but keeping it optional makes the component safe for any
   *     future call site.
   *
   * When `undefined`, the component falls back to the currently-active
   * provider (legacy behavior, preserved for backward compatibility).
   */
  providerName?: string;
  timestamp?: string;
  /**
   * Full per-turn usage snapshot.
   *
   * The preferred way to feed this component with the complete
   * accounting matrix (tokens + cache hits + reasoning tokens +
   * cost + latency + throughput + provider). Callers that hold a
   * `TurnUsage` object should pass it here rather than re-packing
   * its individual fields — `UsageBadgeGroup` resolves every
   * sub-field internally.
   *
   * HistoricalTurn passes `turn={turn.usage}` (the ChatTurn's
   * TurnUsage snapshot); the live turn in ChatThread uses the flat
   * `tokensUsed` / `costUsd` / `latencyMs` fallbacks because it
   * does not yet have a fully-populated TurnUsage object.
   */
  turn?: Partial<TurnUsage> | null;
  /**
   * Inner TokenUsageInfo, when the caller only has the raw token
   * matrix (no cost/latency/provenance wrapper).
   *
   * Mutually exclusive with `turn` in practice; both are forwarded
   * to `UsageBadgeGroup` and its resolution chain prefers whichever
   * source supplies each field first. Kept for callers that
   * cannot build a full TurnUsage object.
   */
  usage?: TokenUsageInfo | null;
  tokensUsed?: { input?: number; output?: number; total?: number };
  costUsd?: number | null;
  latencyMs?: number | null;
  tokensPerSecond?: number | null;
  /**
   * Connection base URL that produced this turn.
   *
   * Used only by the `checkIsLocalProvider` heuristic so local
   * runtimes (LM Studio, Ollama, llama.cpp) render as
   * "Free (Local)" instead of "$0.00". Optional; when omitted,
   * detection falls back to the provider name alone.
   */
  baseUrl?: string | null;
  onRegenerate?: (turnIndex?: number) => void;
  hideHeader?: boolean;
  /**
   * Optional reasoning text rendered BETWEEN the identity header and
   * the primary response.
   *
   * Used by HistoricalTurn to place the Reasoning panel in the same
   * visual position as the live turn:
   *
   *   ChatThread (live):   Badge → Reasoning → Deliverable
   *   HistoricalTurn:      Deliverable { Header → Reasoning → Content }
   *
   * When undefined, nothing is rendered. Live turns pass this prop
   * as undefined because ChatThread already renders the panel
   * externally (before the deliverable).
   */
  reasoningContent?: string;
  /**
   * v3: forwarded to the primary-response MarkdownRenderer so ```ui card
   * prompt actions become clickable. Ignored in the error/stop branch —
   * cards do not appear in error payloads, and passing the callback
   * there would just add noise.
   */
  onSendPrompt?: (prompt: string) => void;
}

export function ChatDeliverable({
  finalResult,
  chatId,
  projectId,
  status = "completed",
  turnIndex,
  isTurnRawTrace = false,
  lastThoughtContent,
  producedFiles = [],
  artifactOperations = [],
  onSelectFile,
  copiedSection,
  onCopy,
  execMode = "agent",
  showRawTrace,
  setShowRawTrace,
  modelName = "Assistant",
  providerName,
  timestamp,
  turn,
  usage,
  tokensUsed,
  costUsd,
  latencyMs,
  tokensPerSecond,
  baseUrl,
  onRegenerate,
  hideHeader = false,
  reasoningContent,
  onSendPrompt,
}: ChatDeliverableProps) {
  const copyId = typeof turnIndex === "number" ? `turn-res-${turnIndex}` : "final-result";

  // Resolve provider name + badge icon for THIS deliverable.
  //
  // Priority:
  //   1. `providerName` prop — the turn's own snapshot. Set by
  //      HistoricalTurn using `turn.provider ?? activeProvider`,
  //      which is the provider that ACTUALLY produced the turn.
  //   2. `useAppStorage("active_provider")` — the currently-active
  //      provider. Used as a last-resort fallback for call sites
  //      that do not (yet) pass the prop, preserving backward
  //      compatibility with any external consumer.
  //
  // The badge is resolved from whichever of the two wins, so the
  // icon and the label always refer to the SAME provider.
  const [activeProviderFallback] = useAppStorage("active_provider");
  const resolvedProviderName = providerName ?? activeProviderFallback;
  const providerBadge = useProviderBadge(resolvedProviderName);

  // Hide dot-prefixed paths (`.git/…`, `.peldrun/…`, `.env`,
  // `.gitignore`, …) from the user-facing deliverables list.
  // These paths are implementation details of the workspace — they
  // are not what the agent "produced" for the user, and they pollute
  // the deliverable card with dozens of internal Git files (hooks,
  // objects, refs, …) that bury the actual deliverables.
  //
  // The workspace panel (Files tab) still shows them in full, so the
  // user can inspect the Git internals when needed.
  //
  // The check splits on both POSIX and Windows separators so that
  // paths from either side of the stack are treated uniformly.
  const visibleProducedFiles = (producedFiles || []).filter((f) => {
    const raw = f.path || f.name || "";
    if (!raw) return false;
    return !isHiddenPath(raw);
  });

  // Normalize artifactOperations and drop any entry whose visible path
  // (current or previous) lands inside a hidden directory. The move case
  // requires BOTH paths to be visible — otherwise the struck-through
  // "old path" would leak a .git internal into the deliverables card.
  const visibleArtifactOperations = (artifactOperations || []).filter(
    (op) => {
      if (!op || !op.path) return false;
      if (isHiddenPath(op.path)) return false;
      if (op.previousPath && isHiddenPath(op.previousPath)) return false;
      return true;
    }
  );

  const hasArtifactOps = visibleArtifactOperations.length > 0;
  const hasFiles = visibleProducedFiles.length > 0;
  const hasAnyDeliverables = hasArtifactOps || hasFiles;

  let displayContent = finalResult;
  if (isTurnRawTrace) {
    if (lastThoughtContent && lastThoughtContent.trim()) {
      displayContent = lastThoughtContent;
    } else if (hasFiles) {
      displayContent = "Task deliverables and files have been generated successfully in your workspace.";
    } else {
      displayContent = "Task completed successfully.";
    }
  }

  // Telemetry presence check.
  //
  // A turn may carry usage without a `tokensUsed` aggregate — for
  // example a provider that returns only cache-hit counters, a
  // local runtime that reports latency without token counts, or a
  // proxied endpoint that emits `costUsd` alone. Gating on
  // `tokensUsed.total` alone would silently drop all of those.
  //
  // The union check below mirrors the empty-state guard inside
  // `UsageBadgeGroup` (which returns null only when tokens, cost,
  // and latency are ALL empty), so the trigger button appears
  // exactly when the expanded panel would have something to show.
  const hasUsage = Boolean(
    (tokensUsed && tokensUsed.total && tokensUsed.total > 0) ||
      (usage &&
        ((usage.input_tokens ?? 0) > 0 ||
          (usage.output_tokens ?? 0) > 0 ||
          (usage.total_tokens ?? 0) > 0 ||
          (usage.cached_input_tokens ?? 0) > 0 ||
          (usage.reasoning_output_tokens ?? 0) > 0)) ||
      (turn &&
        ((turn.usage?.input_tokens ?? 0) > 0 ||
          (turn.usage?.output_tokens ?? 0) > 0 ||
          (turn.usage?.total_tokens ?? 0) > 0 ||
          (turn.usage?.cached_input_tokens ?? 0) > 0 ||
          (turn.usage?.reasoning_output_tokens ?? 0) > 0 ||
          (turn.cost_usd !== null && turn.cost_usd !== undefined) ||
          (turn.latency_ms !== null &&
            turn.latency_ms !== undefined &&
            turn.latency_ms > 0))) ||
      (costUsd !== null && costUsd !== undefined) ||
      (latencyMs !== null && latencyMs !== undefined && latencyMs > 0)
  );

  // [FIX-ARTIFACT-OPS] Build a single tile for one operation.
  //
  // Shared between the created / modified / moved groups so image, video,
  // and generic-file rendering stay byte-identical to the legacy path.
  // The "deleted" case is intentionally NOT shared: it must never be
  // clickable and must render a strikethrough path, so it has its own
  // branch here.
  const renderOperationTile = (
    op: ArtifactOperation,
    _group: "created" | "modified" | "moved" | "deleted"
  ) => {
    const targetPath = op.path;
    const fileUrl = projectId
      ? `/api/files/raw-project/${encodeURIComponent(projectId)}/${targetPath
          .split("/")
          .map(encodeURIComponent)
          .join("/")}`
      : chatId
        ? `/api/chats/${chatId}/raw/${targetPath
            .split("/")
            .map(encodeURIComponent)
            .join("/")}`
        : null;

    // Deleted entries are historical records: no preview, no click.
    if (op.action === "deleted") {
      return (
        <div
          key={op.id}
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-card border border-card text-xs opacity-80"
        >
          <FileTypeIcon path={targetPath} size={13} className="text-destructive shrink-0" />
          <span className="font-mono truncate max-w-[200px] line-through text-muted-foreground">
            {targetPath}
          </span>
          <span className="text-[9px] px-1 py-0.2 rounded bg-red-500/20 text-red-600 dark:text-red-400 font-mono font-semibold">
            Deleted
          </span>
        </div>
      );
    }

    // Moved entries show both sides. The new path remains clickable
    // because the file still exists at the destination (unless the same
    // turn then deleted it — that would produce a separate `deleted`
    // record, which the user can see in the Deleted group).
    if (op.action === "moved") {
      return (
        <button
          key={op.id}
          type="button"
          onClick={() => onSelectFile(targetPath)}
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-card hover:bg-muted text-foreground border border-card text-xs cursor-pointer shadow-sm hover:shadow-xl transition-all"
          title={`Preview ${targetPath} in Workspace`}
        >
          <FileTypeIcon path={targetPath} size={13} className="text-primary shrink-0" />
          <span className="font-mono truncate max-w-[120px] line-through text-muted-foreground">
            {op.previousPath || "(unknown)"}
          </span>
          <span className="text-[10px] text-muted-foreground">→</span>
          <span className="font-medium font-mono truncate max-w-[120px]">
            {targetPath}
          </span>
          <ExternalLink size={10} className="opacity-60 shrink-0" />
        </button>
      );
    }

    // Created / modified: identical preview logic to the legacy path.
    const isModified = op.action === "modified";
    const info = resolveFileCategory(targetPath);

    if (info.isImage && fileUrl) {
      return (
        <button
          key={op.id}
          type="button"
          onClick={() => onSelectFile(targetPath)}
          className="relative w-24 h-24 sm:w-28 sm:h-28 rounded-md overflow-hidden bg-muted/40 border border-border shadow-sm hover:border-primary/50 hover:shadow-md transition-all group cursor-pointer flex-shrink-0"
          title={`Preview ${targetPath} in Workspace`}
        >
          <img
            src={fileUrl}
            alt={targetPath}
            className="w-full h-full object-cover"
            loading="lazy"
          />
          <div className="absolute inset-0 bg-black/40 opacity-0 group-hover:opacity-100 transition-opacity flex items-end p-1.5">
            <span className="text-[10px] text-white truncate max-w-full font-mono">
              {targetPath.split("/").pop()}
            </span>
          </div>
          <span
            className={`absolute top-1 right-1 text-[9px] px-1 py-0.5 rounded text-white font-mono font-semibold shadow-sm ${
              isModified ? "bg-amber-500" : "bg-emerald-500"
            }`}
          >
            {isModified ? "Mod" : "New"}
          </span>
        </button>
      );
    }

    if (info.isAudioVideo && fileUrl) {
      return (
        <button
          key={op.id}
          type="button"
          onClick={() => onSelectFile(targetPath)}
          className="relative w-24 h-24 sm:w-28 sm:h-28 rounded-md overflow-hidden bg-black flex items-center justify-center border border-border shadow-sm hover:border-primary/50 hover:shadow-md transition-all group cursor-pointer flex-shrink-0"
          title={`Preview ${targetPath} in Workspace`}
        >
          <video
            src={fileUrl}
            className="w-full h-full object-cover opacity-80"
            muted
            playsInline
            preload="metadata"
          />
          <div className="absolute inset-0 flex items-center justify-center bg-black/20 group-hover:bg-black/40 transition-colors">
            <PlayCircle className="text-white w-8 h-8 opacity-80 drop-shadow-md" />
          </div>
          <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/80 to-transparent p-1.5 pointer-events-none">
            <span className="text-[10px] text-white truncate max-w-full font-mono">
              {targetPath.split("/").pop()}
            </span>
          </div>
        </button>
      );
    }

    return (
      <button
        key={op.id}
        type="button"
        onClick={() => onSelectFile(targetPath)}
        className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-card hover:bg-muted text-foreground border border-card text-xs cursor-pointer shadow-sm hover:shadow-xl transition-all"
        title={`Preview ${targetPath} in Workspace`}
      >
        <FileTypeIcon path={targetPath} size={13} className="text-primary shrink-0" />
        <span className="font-medium font-mono truncate max-w-[200px]">
          {targetPath}
        </span>
        <span
          className={`text-[9px] px-1 py-0.2 rounded font-mono font-semibold ${
            isModified
              ? "bg-amber-500/20 text-amber-600 dark:text-amber-400"
              : "bg-emerald-500/20 text-emerald-600 dark:text-emerald-400"
          }`}
        >
          {isModified ? "Modified" : "New"}
        </span>
        <ExternalLink size={10} className="opacity-60 shrink-0" />
      </button>
    );
  };

  return (
    <div className="space-y-3 font-sans group/msg">
      {/* 1. Assistant Identity Header (conditionally hidden based on prop) */}
      {!hideHeader && (
        <div className="flex items-center justify-between text-xs text-muted-foreground pt-1">
          <ProviderModelBadge
            providerName={resolvedProviderName}
            modelName={modelName}
            providerBadge={providerBadge}
            execMode={execMode}
            timestamp={timestamp}
          />
        </div>
      )}

      {/* 1b. Reasoning panel — rendered BELOW the identity header
          and ABOVE the primary response.

          This matches the visual order used by ChatThread for the
          live turn (Badge → Reasoning → Deliverable). Without this
          placement, HistoricalTurn would render the panel ABOVE
          the header, which looked broken.

          The `!hideHeader` guard is defensive: when the header is
          suppressed (i.e., ChatThread's live call), the caller is
          expected to render the panel itself before this component. */}
      {!hideHeader && reasoningContent && reasoningContent.trim() !== "" && (
        <ChatReasoningPanel
          thoughtContent={reasoningContent}
          isRunning={false}
        />
      )}

      {/* 2. Primary Response.
          On failure/stop, this block is intentionally hidden: the
          red alert box below (section 4) renders the same message
          via MarkdownRenderer with the correct destructive styling.
          Showing both would duplicate the message — once at the top
          (with normal prose colors) and once in the alert box
          (with destructive colors). The duplicate was confusing
          users because the top occurrence rendered `### ⚠️ ...`
          literally when the error text itself started with a
          markdown header that the outer box wasn't designed to
          wrap in prose styling. */}
      {status !== "failed" && status !== "stopped" && (
        <div className="p-4 rounded-md bg-card/40 text-foreground text-sm leading-relaxed">
          {/* v3: `onSendPrompt` is forwarded to CardRuntimeContext so
              prompt-action buttons on ```ui cards dispatch a new
              message. Passed only here — the error branch below
              never contains cards. */}
          <MarkdownRenderer
            content={displayContent}
            onSendPrompt={onSendPrompt}
          />
        </div>
      )}

      {/* 3. Diagnostic Trace Toggle */}
      {isTurnRawTrace && (
        <div className="border border-border/60 rounded-lg overflow-hidden bg-background/40">
          <button
            type="button"
            onClick={() => setShowRawTrace(!showRawTrace)}
            className="w-full flex items-center justify-between px-3.5 py-1.5 text-muted-foreground hover:text-foreground text-[11px] font-mono cursor-pointer"
          >
            <span className="flex items-center gap-1.5">
              <Activity size={13} className="shrink-0" />
              <span>Execution Trace & Observations</span>
            </span>
            <span>{showRawTrace ? "Hide diagnostic trace" : "View diagnostic trace"}</span>
          </button>
          {showRawTrace && (
            <div className="p-2.5 border-t border-border/40 font-mono text-[11px] text-muted-foreground bg-muted/30 whitespace-pre-wrap max-h-48 overflow-y-auto">
              {finalResult}
            </div>
          )}
        </div>
      )}

      {/* 4. Adaptive Deliverable Box: Error or Stop Alert.
          The message is rendered through MarkdownRenderer so the
          structured error cards produced by the backend's
          `format_smart_error` (### heading, > hint, ``` code block,
          **bold**) render with proper formatting instead of showing
          raw `### ⚠️ ...` and `> 💡 **Hint:**` syntax.
          The prose classes inside the wrapper neutralize any
          prose-inheritance conflicts with the destructive color
          palette. */}
      {(status === "failed" || status === "stopped") && (
        <div className="p-3.5 rounded-lg bg-destructive/10 border border-destructive/30 text-destructive text-xs flex items-start gap-2.5">
          <AlertCircle size={15} className="shrink-0 mt-0.5" />
          <div className="space-y-1 flex-1 min-w-0">
            <span className="font-semibold block">
              {status === "stopped" ? "Execution Stopped by Operator" : "Execution Terminated with Error"}
            </span>
            <div className="text-[11px] leading-relaxed prose prose-sm max-w-none prose-headings:text-destructive prose-headings:font-semibold prose-headings:text-sm prose-headings:mt-0 prose-headings:mb-1 prose-p:text-destructive prose-p:opacity-90 prose-p:text-[11px] prose-strong:text-destructive prose-blockquote:text-destructive prose-blockquote:border-destructive/40 prose-blockquote:text-[11px] prose-blockquote:opacity-90 prose-blockquote:my-1 prose-blockquote:py-1 prose-code:text-destructive prose-code:bg-destructive/10 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-code:text-[10px] prose-pre:bg-destructive/5 prose-pre:border prose-pre:border-destructive/20 prose-pre:text-destructive prose-pre:text-[10px] prose-pre:my-1 prose-pre:overflow-x-auto">
              <MarkdownRenderer
                content={
                  finalResult ||
                  (status === "stopped"
                    ? "Task was stopped by operator."
                    : "Execution was aborted or encountered an error.")
                }
              />
            </div>
          </div>
        </div>
      )}

      {/* 5. Adaptive Deliverable Box: Generated Files.
          Two rendering paths coexist for backward compatibility:
            * `artifactOperations` (post-migration turns) → grouped by
              action (created / modified / moved / deleted).
            * `producedFiles` (pre-migration turns) → the legacy single
              flat group, byte-identical to the pre-fix behavior. */}
      {execMode === "agent" && status === "completed" && hasAnyDeliverables && (
        <div className="p-3.5 rounded-md bg-slate-200/30 text-xs space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-emerald-500 font-semibold tracking-wide text-xs">
              TASK DELIVERABLES & OUTPUT FILES ({hasArtifactOps ? visibleArtifactOperations.length : visibleProducedFiles.length})
            </span>
          </div>
          {hasArtifactOps ? (
            <div className="space-y-3">
              {/* Created group */}
              {visibleArtifactOperations.filter((o) => o.action === "created").length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-[10px] text-emerald-600 dark:text-emerald-400 font-semibold uppercase tracking-wide">
                    Created ({visibleArtifactOperations.filter((o) => o.action === "created").length})
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {visibleArtifactOperations
                      .filter((o) => o.action === "created")
                      .map((op) => renderOperationTile(op, "created"))}
                  </div>
                </div>
              )}
              {/* Modified group */}
              {visibleArtifactOperations.filter((o) => o.action === "modified").length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-[10px] text-amber-600 dark:text-amber-400 font-semibold uppercase tracking-wide">
                    Modified ({visibleArtifactOperations.filter((o) => o.action === "modified").length})
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {visibleArtifactOperations
                      .filter((o) => o.action === "modified")
                      .map((op) => renderOperationTile(op, "modified"))}
                  </div>
                </div>
              )}
              {/* Moved group */}
              {visibleArtifactOperations.filter((o) => o.action === "moved").length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-[10px] text-blue-600 dark:text-blue-400 font-semibold uppercase tracking-wide">
                    Moved ({visibleArtifactOperations.filter((o) => o.action === "moved").length})
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {visibleArtifactOperations
                      .filter((o) => o.action === "moved")
                      .map((op) => renderOperationTile(op, "moved"))}
                  </div>
                </div>
              )}
              {/* Deleted group — historical record only, never clickable */}
              {visibleArtifactOperations.filter((o) => o.action === "deleted").length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-[10px] text-red-600 dark:text-red-400 font-semibold uppercase tracking-wide">
                    Deleted ({visibleArtifactOperations.filter((o) => o.action === "deleted").length})
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {visibleArtifactOperations
                      .filter((o) => o.action === "deleted")
                      .map((op) => renderOperationTile(op, "deleted"))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="flex flex-wrap gap-2">
              {visibleProducedFiles.map((f, idx) => {
              const isModified = f.action === "modified" || f.status === "modified";
              const targetPath = f.path || f.name;

              // Determine preview capability
              const info = resolveFileCategory(targetPath);
          // Project mode: serve media from the project workspace via the
          // path-scoped raw route (works for internal AND external
          // workspaces). Chat mode keeps the legacy per-chat raw route.
          // Per-segment encoding is preserved so spaces and special
          // characters in folder names resolve correctly.
          const fileUrl = projectId
            ? `/api/files/raw-project/${encodeURIComponent(projectId)}/${targetPath
                .split("/")
                .map(encodeURIComponent)
                .join("/")}`
            : chatId
              ? `/api/chats/${chatId}/raw/${targetPath
                  .split("/")
                  .map(encodeURIComponent)
                  .join("/")}`
              : null;

              // 1. Image Preview
              if (info.isImage && fileUrl) {
                return (
                  <button
                    key={`${targetPath}-${idx}`}
                    type="button"
                    onClick={() => onSelectFile(targetPath)}
                    className="relative w-24 h-24 sm:w-28 sm:h-28 rounded-md overflow-hidden bg-muted/40 border border-border shadow-sm hover:border-primary/50 hover:shadow-md transition-all group cursor-pointer flex-shrink-0"
                    title={`Preview ${targetPath} in Workspace`}
                  >
                    <img
                      src={fileUrl}
                      alt={targetPath}
                      className="w-full h-full object-cover"
                      loading="lazy"
                    />
                    <div className="absolute inset-0 bg-black/40 opacity-0 group-hover:opacity-100 transition-opacity flex items-end p-1.5">
                      <span className="text-[10px] text-white truncate max-w-full font-mono">
                        {targetPath.split("/").pop()}
                      </span>
                    </div>
                    {isModified && (
                      <span className="absolute top-1 right-1 text-[9px] px-1 py-0.5 rounded bg-amber-500 text-white font-mono font-semibold shadow-sm">
                        Mod
                      </span>
                    )}
                    {!isModified && (
                      <span className="absolute top-1 right-1 text-[9px] px-1 py-0.5 rounded bg-emerald-500 text-white font-mono font-semibold shadow-sm">
                        New
                      </span>
                    )}
                  </button>
                );
              }

              // 2. Video/Audio Preview
              if (info.isAudioVideo && fileUrl) {
                return (
                  <button
                    key={`${targetPath}-${idx}`}
                    type="button"
                    onClick={() => onSelectFile(targetPath)}
                    className="relative w-24 h-24 sm:w-28 sm:h-28 rounded-md overflow-hidden bg-black flex items-center justify-center border border-border shadow-sm hover:border-primary/50 hover:shadow-md transition-all group cursor-pointer flex-shrink-0"
                    title={`Preview ${targetPath} in Workspace`}
                  >
                    <video
                      src={fileUrl}
                      className="w-full h-full object-cover opacity-80"
                      muted
                      playsInline
                      preload="metadata"
                    />
                    <div className="absolute inset-0 flex items-center justify-center bg-black/20 group-hover:bg-black/40 transition-colors">
                      <PlayCircle className="text-white w-8 h-8 opacity-80 drop-shadow-md" />
                    </div>
                    <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/80 to-transparent p-1.5 pointer-events-none">
                      <span className="text-[10px] text-white truncate max-w-full font-mono">
                        {targetPath.split("/").pop()}
                      </span>
                    </div>
                  </button>
                );
              }

              // 3. Fallback: Generic File Icon (PDFs, code, data, etc.)
              return (
                <button
                  key={`${targetPath}-${idx}`}
                  type="button"
                  onClick={() => onSelectFile(targetPath)}
                  className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-sm bg-card hover:bg-muted text-black border border-card text-xs cursor-pointer shadow-sm hover:shadow-xl transition-all"
                  title={`Preview ${targetPath} in Workspace`}
                >
                  <FileTypeIcon path={targetPath} size={18} className="text-primary shrink-0" />
                  <span className="font-medium font-mono truncate max-w-[200px]">{targetPath}</span>
                  {isModified ? (
                    <span className="text-[9px] px-1 py-0.2 rounded bg-amber-500/20 text-amber-600 dark:text-amber-400 font-mono font-semibold">
                      Modified
                    </span>
                  ) : (
                    <span className="text-[9px] px-1 py-0.2 rounded bg-emerald-500/20 text-emerald-600 dark:text-emerald-400 font-mono font-semibold">
                      New
                    </span>
                  )}
                  <ExternalLink size={10} className="opacity-60 shrink-0" />
                </button>
              );
            })}
          </div>
          )}
        </div>
      )}

      {/* 6. Bottom Action Toolbar */}
      <div className="flex items-center justify-between gap-2 pt-2 text-xs opacity-0 group-hover/msg:opacity-100 focus-within:opacity-100 transition-opacity duration-200">
        <div className="flex items-center">
          {hasUsage && (
            <UsageBadgeGroup
              // Full per-turn snapshot (preferred). Carries the token
              // matrix, prompt-cache hits, reasoning tokens, cost,
              // latency, throughput, and provider snapshot in a
              // single object — the resolution chain in
              // UsageBadgeGroup picks whichever fields are present.
              turn={turn}
              // Raw token matrix fallback for callers without a
              // TurnUsage wrapper.
              usage={usage}
              // Flat props from ChatThread's live turn — the source
              // that feeds the current in-progress response.
              tokensUsed={tokensUsed}
              // Pass `costUsd` as-is (may be null). CostBadge treats
              // null as "unknown" and hides the badge; a `?? 0`
              // coercion here would render unknown as "$0.00" which
              // is actively misleading.
              costUsd={costUsd}
              latencyMs={latencyMs}
              tokensPerSecond={tokensPerSecond}
              // Feed the resolved provider name + base URL so the
              // `checkIsLocalProvider` heuristic can classify local
              // runtimes correctly ("Free (Local)" vs "$0.00").
              provider={resolvedProviderName}
              baseUrl={baseUrl}
              model={modelName}
              variant="card"
            />
          )}
        </div>

        <div className="flex items-center gap-1.5">
          {onRegenerate && (
            <button
              type="button"
              onClick={() => onRegenerate(turnIndex)}
              className="flex items-center gap-1.5 px-2.5 py-1 text-black/50 hover:text-foreground cursor-pointer transition-all text-[11px]"
              title="Regenerate Response"
            >
              <RotateCcw size={12} className="shrink-0" />

            </button>
          )}

          <button
            type="button"
            onClick={() => onCopy(displayContent, copyId)}
            className="flex items-center gap-1.5 px-2.5 py-1 text-black/50 hover:text-foreground cursor-pointer transition-all text-[11px]"
            title="Copy Response"
          >
            {copiedSection === copyId ? (
              <>
                <Check size={12} className="text-emerald-500 shrink-0" />
                <span className="text-emerald-500 font-medium font-mono">Copied!</span>
              </>
            ) : (
              <>
                <Copy size={12} className="shrink-0" />
              </>
            )}
          </button>
        </div>
      </div>
    </div>
  );
}

export default ChatDeliverable;
