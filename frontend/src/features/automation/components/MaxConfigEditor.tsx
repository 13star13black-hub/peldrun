"use client";

/**
 * MAX connection configuration editor.
 *
 * Writes only keys that `MaxConnector.initialize()` and
 * `routers/webhook_max.py` actually consume:
 *
 *   mode          "webhook" | "polling"
 *   webhook_url   FULL HTTPS endpoint, including /api/webhook/max
 *   webhook_secret  compared against X-Max-Bot-Api-Secret
 *   ca_bundle_path  optional TLS bundle override
 *
 * Any other key already present on the connection (for example
 * `polling_interval_seconds`) is preserved untouched. The legacy
 * `webhook_base_url` key is removed on save -- the connector never
 * read it, and leaving it behind misleads the operator.
 *
 * Saving is delegated to the parent so there is exactly one write
 * path: PATCH /config followed by stop -> start, because initialize()
 * reads the config once at spawn time.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  Download,
  Eye,
  EyeOff,
  Info,
  KeyRound,
  Loader2,
  RefreshCw,
  RotateCcw,
  Save,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Trash2,
  Zap,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useDownloadMaxCertificate,
  useMaxCertificateStatus,
  useRemoveMaxCertificate,
} from "../api/hooks";

const WEBHOOK_PATH = "/api/webhook/max";
const SECRET_HEADER = "X-Max-Bot-Api-Secret";
const MAX_API_HOST = "platform-api2.max.ru";
const UPDATE_TYPES = ["message_created", "bot_started"];

type Draft = Record<string, unknown>;
type Mode = "webhook" | "polling";

interface Props {
  connectionId: string;
  config: Draft;
  busy: boolean;
  onSave: (next: Draft) => void | Promise<void>;
}

function str(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  return "";
}

/** Order-independent serialization so dirty detection ignores key order. */
function stable(value: unknown): string {
  if (value === null || typeof value !== "object") {
    return JSON.stringify(value) ?? "null";
  }
  if (Array.isArray(value)) return `[${value.map(stable).join(",")}]`;
  const obj = value as Draft;
  return `{${Object.keys(obj)
    .sort()
    .map((k) => `${JSON.stringify(k)}:${stable(obj[k])}`)
    .join(",")}}`;
}

function changedKeys(before: Draft, after: Draft): string[] {
  const keys = new Set([...Object.keys(before), ...Object.keys(after)]);
  return [...keys].filter((k) => stable(before[k]) !== stable(after[k])).sort();
}

function randomSecret(bytes = 32): string {
  const buf = new Uint8Array(bytes);
  if (typeof crypto !== "undefined" && crypto.getRandomValues) {
    crypto.getRandomValues(buf);
  } else {
    for (let i = 0; i < bytes; i += 1) buf[i] = Math.floor(Math.random() * 256);
  }
  return Array.from(buf, (b) => b.toString(16).padStart(2, "0")).join("");
}

function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  if (n < 1024) return `${n} B`;
  return `${(n / 1024).toFixed(1)} KB`;
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through */
  }
  try {
    const el = document.createElement("textarea");
    el.value = text;
    el.setAttribute("readonly", "");
    el.style.position = "fixed";
    el.style.opacity = "0";
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

export function MaxConfigEditor({ connectionId, config, busy, onSave }: Props) {
  const certQuery = useMaxCertificateStatus();
  const downloadCert = useDownloadMaxCertificate();
  const removeCert = useRemoveMaxCertificate();

  const [draft, setDraft] = useState<Draft>(() => ({ ...config }));
  const [revealSecret, setRevealSecret] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);
  const [snippetOpen, setSnippetOpen] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [advancedText, setAdvancedText] = useState("");
  const [advancedError, setAdvancedError] = useState<string | null>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);

  useEffect(() => {
    setDraft({ ...config });
    setConfirmRemove(false);
  }, [config]);

  useEffect(() => {
    if (copied === null) return;
    const t = window.setTimeout(() => setCopied(null), 1600);
    return () => window.clearTimeout(t);
  }, [copied]);

  const mode: Mode = str(draft.mode) === "webhook" ? "webhook" : "polling";
  const secret = str(draft.webhook_secret);
  const caPath = str(draft.ca_bundle_path);
  // The connector reads the FULL endpoint, not a base. Never derive it
  // from window.location.origin: the browser talks to the frontend,
  // while MAX must reach the backend over public HTTPS.
  const webhookUrl = str(draft.webhook_url).trim().replace(/\/+$/, "");
  const isLoopback =
    /^https?:\/\/(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(:|\/|$)/i.test(
      webhookUrl,
    );
  const isHttps = webhookUrl.startsWith("https://");
  const hasPath = webhookUrl.endsWith(WEBHOOK_PATH);

  const cert = certQuery.data;
  const certInstalled = cert?.exists === true;
  const certBusy = downloadCert.isPending || removeCert.isPending;
  const anyBusy = busy || certBusy;

  const patch = useCallback((key: string, value: unknown) => {
    setDraft((prev) => ({ ...prev, [key]: value }));
  }, []);

  const doCopy = useCallback(async (label: string, value: string) => {
    if (await copyText(value)) setCopied(label);
    else showToast.error("Copy failed", "Select the text and copy manually.");
  }, []);

  const payload = useMemo<Draft>(() => {
    const next: Draft = { ...draft, mode };
    // Drop the invented legacy key so the stored config matches the
    // connector contract exactly.
    delete next.webhook_base_url;
    const s = secret.trim();
    const p = caPath.trim();
    if (s) next.webhook_secret = s;
    else delete next.webhook_secret;
    if (p) next.ca_bundle_path = p;
    else delete next.ca_bundle_path;
    if (mode === "webhook" && webhookUrl) next.webhook_url = webhookUrl;
    else if (mode !== "webhook") delete next.webhook_url;
    return next;
  }, [draft, mode, secret, caPath, webhookUrl]);

  const diff = useMemo(() => changedKeys(config, payload), [config, payload]);
  const dirty = diff.length > 0;

  const errors = useMemo(() => {
    const list: string[] = [];
    if (mode !== "webhook") return list;
    if (!webhookUrl) {
      list.push("Webhook mode requires 'webhook_url' — the full HTTPS endpoint.");
    } else if (isLoopback) {
      list.push(
        "MAX cannot reach localhost. Use Polling on this machine, or expose the backend on a public HTTPS host.",
      );
    } else if (!isHttps) {
      list.push("webhook_url must start with https:// — the connector rejects plain http.");
    }
    if (!secret.trim()) list.push("Webhook mode requires a shared secret.");
    else if (secret.trim().length < 16)
      list.push("Shared secret must be at least 16 characters.");
    return list;
  }, [mode, webhookUrl, isLoopback, isHttps, secret]);

  const warnings = useMemo(() => {
    const list: string[] = [];
    if (mode === "webhook") {
      if (webhookUrl && isHttps && !isLoopback && !hasPath)
        list.push(`webhook_url should end with ${WEBHOOK_PATH} — that is the route the backend serves.`);
      if (secret.trim().length >= 16 && secret.trim().length < 32)
        list.push("Secret is valid but short — 64 hex characters is recommended.");
    }
    if (!certInstalled)
      list.push("Trusted Root CA missing — outbound MAX API calls will fail TLS verification.");
    return list;
  }, [mode, webhookUrl, isHttps, isLoopback, hasPath, secret, certInstalled]);

  const checks = useMemo(
    () => [
      { id: "url", label: "webhook_url set", ok: Boolean(webhookUrl) },
      { id: "https", label: "Public HTTPS, not localhost", ok: isHttps && !isLoopback },
      { id: "path", label: `Ends with ${WEBHOOK_PATH}`, ok: hasPath },
      { id: "secret", label: "Shared secret ≥ 16 characters", ok: secret.trim().length >= 16 },
      { id: "cert", label: "Trusted Root CA installed", ok: certInstalled },
    ],
    [webhookUrl, isHttps, isLoopback, hasPath, secret, certInstalled],
  );
  const readyCount = checks.filter((c) => c.ok).length;

  const registrationBody = useMemo(
    () =>
      JSON.stringify(
        {
          url: webhookUrl || `https://your-host${WEBHOOK_PATH}`,
          update_types: UPDATE_TYPES,
          secret: revealSecret && secret ? secret : "<WEBHOOK_SECRET>",
        },
        null,
        2,
      ),
    [webhookUrl, revealSecret, secret],
  );

  const appendPath = () => {
    if (!webhookUrl) return;
    patch("webhook_url", `${webhookUrl}${WEBHOOK_PATH}`);
  };

  const handleSave = () => {
    if (errors.length > 0) {
      showToast.error("Cannot save yet", errors[0]);
      return;
    }
    void onSave(payload);
  };

  const handleReset = () => {
    setDraft({ ...config });
    setAdvancedError(null);
    setConfirmRemove(false);
    showToast.success("Draft reset", "Restored the saved configuration.");
  };

  const handleGenerate = () => {
    patch("webhook_secret", randomSecret(32));
    setRevealSecret(true);
    showToast.success("Secret generated", "64 hex characters from a CSPRNG.");
  };

  const handleDownload = async () => {
    try {
      const r = await downloadCert.mutateAsync();
      showToast.success(
        r.downloaded ? "Certificate installed" : "Already installed",
        r.downloaded ? `${formatBytes(r.size_bytes)} · trusted root ready` : r.path,
      );
    } catch (err) {
      showToast.error("Download failed", err instanceof Error ? err.message : "Unknown error");
    }
  };

  const handleRemove = async () => {
    try {
      const r = await removeCert.mutateAsync();
      setConfirmRemove(false);
      showToast.success(r.deleted ? "Certificate removed" : "Nothing to remove", r.path);
    } catch (err) {
      showToast.error("Remove failed", err instanceof Error ? err.message : "Unknown error");
    }
  };

  const openAdvanced = () => {
    setAdvancedText(JSON.stringify(payload, null, 2));
    setAdvancedError(null);
    setAdvancedOpen(true);
  };

  const applyAdvanced = () => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(advancedText);
    } catch (err) {
      setAdvancedError(err instanceof Error ? err.message : "Invalid JSON");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setAdvancedError("Configuration must be a JSON object.");
      return;
    }
    setAdvancedError(null);
    setDraft(parsed as Draft);
    setAdvancedOpen(false);
    showToast.success("Draft replaced", "Review the changes, then save.");
  };

  return (
    <div className="max-cfg space-y-3">
      <style>{STYLE}</style>

      <div className="mc-hero">
        <div className="mc-hero-glow" aria-hidden />
        <div className="relative flex items-start justify-between gap-3 flex-wrap">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="mc-mark">M</span>
              <span className="text-[13px] font-semibold tracking-tight text-white">
                MAX Bot API
              </span>
              <span className="mc-host">{MAX_API_HOST}</span>
            </div>
            <p className="mt-1.5 text-[11px] leading-relaxed text-white/70 max-w-md">
              Transport, webhook contract and TLS trust. Values are written to the
              connection config and applied when the connector restarts.
            </p>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <span className={`mc-pill ${mode === "webhook" ? "mc-pill-push" : "mc-pill-pull"}`}>
              {mode === "webhook" ? <Zap size={10} /> : <RefreshCw size={10} />}
              {mode === "webhook" ? "Push" : "Pull"}
            </span>
            <span className={`mc-pill ${certInstalled ? "mc-pill-ok" : "mc-pill-warn"}`}>
              {certInstalled ? <ShieldCheck size={10} /> : <ShieldAlert size={10} />}
              {certInstalled ? "TLS ready" : "TLS missing"}
            </span>
          </div>
        </div>
      </div>

      <div>
        <div className="mc-label">Inbound transport</div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
          <ModeCard
            active={mode === "polling"}
            disabled={anyBusy}
            icon={<RefreshCw size={14} />}
            title="Polling"
            subtitle="You pull updates from MAX"
            bullets={["Works on a local machine", "No tunnel, no public URL", "Latency = poll interval"]}
            onClick={() => patch("mode", "polling")}
          />
          <ModeCard
            active={mode === "webhook"}
            disabled={anyBusy}
            icon={<Zap size={14} />}
            title="Webhook"
            subtitle="MAX pushes updates to you"
            bullets={["Real-time delivery", "Requires public HTTPS", "Rejects http and localhost"]}
            onClick={() => patch("mode", "webhook")}
          />
        </div>
        <p className="mc-hint">
          Mutually exclusive — registering a webhook stops
          <code className="mc-code">GET /updates</code> from delivering.
        </p>
      </div>

      {mode === "polling" && (
        <div className="mc-note">
          <Info size={12} className="shrink-0 mt-0.5" />
          <div>
            <strong>Polling needs no public endpoint.</strong> The connector pulls on
            the platform poll interval. TLS trust below still applies — outbound calls
            verify the MAX certificate chain.
          </div>
        </div>
      )}

      {mode === "webhook" && (
        <div className="mc-panel">
          <div className="mc-panel-head">
            <KeyRound size={12} />
            Webhook contract
            <span className="mc-counter">{readyCount}/{checks.length} ready</span>
          </div>

          <div className="space-y-3 p-3">
            {isLoopback && (
              <div className="mc-alert mc-alert-bad">
                <AlertTriangle size={12} className="shrink-0 mt-0.5" />
                <div>
                  This URL points at your own machine. MAX delivers from the internet
                  and cannot reach it. Switch to <strong>Polling</strong> for local use.
                </div>
              </div>
            )}

            <div>
              <div className="mc-label">
                webhook_url
                <span className="mc-len">full endpoint, https only</span>
              </div>
              <div className="flex items-center gap-1.5">
                <input
                  value={str(draft.webhook_url)}
                  onChange={(e) => patch("webhook_url", e.target.value)}
                  placeholder={`https://bot.example.com${WEBHOOK_PATH}`}
                  disabled={anyBusy}
                  spellCheck={false}
                  className={`mc-input font-mono flex-1 ${
                    webhookUrl && (!isHttps || isLoopback) ? "mc-input-bad" : ""
                  }`}
                />
                <CopyButton
                  copied={copied === "url"}
                  disabled={anyBusy || !webhookUrl}
                  onClick={() => doCopy("url", webhookUrl)}
                />
              </div>
              <div className="mt-1.5 flex items-center gap-2 flex-wrap">
                <Button
                  size="sm"
                  variant="outline"
                  onClick={appendPath}
                  disabled={anyBusy || !webhookUrl || hasPath}
                  className="h-7 text-[11px]"
                >
                  Append {WEBHOOK_PATH}
                </Button>
                <span className="mc-hint !mt-0">
                  Must reach the <strong>backend</strong> (default port 8088), not the
                  frontend. The UI does not proxy this path.
                </span>
              </div>
            </div>

            <div>
              <div className="mc-label">
                Shared secret
                <span className="mc-len">{secret.trim().length} chars</span>
              </div>
              <div className="flex items-center gap-1.5">
                <input
                  type={revealSecret ? "text" : "password"}
                  value={secret}
                  onChange={(e) => patch("webhook_secret", e.target.value)}
                  placeholder="Generate one, or paste an existing secret"
                  disabled={anyBusy}
                  spellCheck={false}
                  autoComplete="new-password"
                  className={`mc-input font-mono flex-1 ${
                    secret.length > 0 && secret.trim().length < 16 ? "mc-input-bad" : ""
                  }`}
                />
                <button
                  type="button"
                  title={revealSecret ? "Hide secret" : "Reveal secret"}
                  aria-label={revealSecret ? "Hide secret" : "Reveal secret"}
                  disabled={anyBusy}
                  onClick={() => setRevealSecret((v) => !v)}
                  className="mc-icon-btn"
                >
                  {revealSecret ? <EyeOff size={13} /> : <Eye size={13} />}
                </button>
                <CopyButton
                  copied={copied === "secret"}
                  disabled={anyBusy || !secret}
                  onClick={() => doCopy("secret", secret)}
                />
              </div>
              <div className="mt-1.5 flex items-center gap-2 flex-wrap">
                <Button
                  size="sm"
                  variant="outline"
                  onClick={handleGenerate}
                  disabled={anyBusy}
                  className="gap-1.5 h-7 text-[11px]"
                >
                  <RotateCcw size={11} /> Generate 64-hex secret
                </Button>
                <span className="mc-hint !mt-0">
                  Compared in constant time against{" "}
                  <code className="mc-code">{SECRET_HEADER}</code>.
                </span>
              </div>
            </div>

            <div className="mc-checks">
              {checks.map((c) => (
                <div key={c.id} className={`mc-check ${c.ok ? "is-ok" : "is-off"}`}>
                  <span className="mc-check-dot">
                    {c.ok ? <Check size={9} /> : <span className="mc-dot-inner" />}
                  </span>
                  {c.label}
                </div>
              ))}
            </div>

            <div className="mc-collapse">
              <button
                type="button"
                className="mc-collapse-head"
                onClick={() => setSnippetOpen((v) => !v)}
              >
                <Terminal size={11} />
                Registration payload
                <span className="mc-collapse-note">
                  {revealSecret ? "secret included" : "secret masked"}
                </span>
                {snippetOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
              </button>
              {snippetOpen && (
                <div className="p-2.5 pt-0 space-y-2">
                  <p className="mc-hint !mt-0">
                    Send this body to the MAX Bot API subscriptions endpoint with your
                    bot access token in the{" "}
                    <code className="mc-code">Authorization</code> header.
                  </p>
                  <pre className="mc-pre mc-scroll">{registrationBody}</pre>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={anyBusy}
                    onClick={() => doCopy("body", registrationBody)}
                    className="gap-1.5 h-7 text-[11px] w-full"
                  >
                    {copied === "body" ? <Check size={11} /> : <Copy size={11} />}
                    {copied === "body" ? "Copied" : "Copy payload"}
                  </Button>
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      <div className="mc-panel">
        <div className="mc-panel-head">
          <ShieldCheck size={12} />
          TLS trust — Russian Trusted Root CA
        </div>
        <div className="space-y-3 p-3">
          <p className="mc-hint !mt-0">
            The MAX API certificate chains to the Минцифры root, absent from Python&apos;s{" "}
            <code className="mc-code">certifi</code> bundle. Without it every call fails
            with <code className="mc-code">CERTIFICATE_VERIFY_FAILED</code>.
          </p>

          <div className={`mc-cert ${certInstalled ? "is-ok" : "is-off"}`}>
            <div className="flex items-start gap-2.5 min-w-0">
              <span className="mc-cert-icon">
                {certQuery.isLoading ? (
                  <Loader2 size={14} className="animate-spin" />
                ) : certInstalled ? (
                  <ShieldCheck size={14} />
                ) : (
                  <ShieldAlert size={14} />
                )}
              </span>
              <div className="min-w-0 flex-1">
                <div className="text-[12px] font-semibold">
                  {certQuery.isLoading
                    ? "Checking certificate…"
                    : certInstalled
                      ? "Certificate installed"
                      : "Certificate not installed"}
                </div>
                <div className="mc-path">{cert?.path ?? "—"}</div>
                {certInstalled && (
                  <div className="mt-1 flex items-center gap-2 flex-wrap text-[10px]">
                    <span className="mc-tag">{formatBytes(cert?.size_bytes ?? 0)}</span>
                    <span className="mc-tag font-mono">
                      sha256 {(cert?.sha256 ?? "").slice(0, 16)}…
                    </span>
                    {cert?.sha256 && (
                      <CopyButton
                        tiny
                        copied={copied === "sha"}
                        onClick={() => doCopy("sha", cert.sha256 as string)}
                      />
                    )}
                  </div>
                )}
                {certQuery.isError && (
                  <div className="mt-1 text-[10px] text-[#F04438]">
                    Could not read certificate status. Is the backend running?
                  </div>
                )}
              </div>
            </div>

            <div className="mt-2.5 flex items-center gap-1.5 flex-wrap">
              <Button
                size="sm"
                onClick={handleDownload}
                disabled={anyBusy}
                className="gap-1.5 h-7 text-[11px] mc-btn-primary"
              >
                {downloadCert.isPending ? (
                  <Loader2 size={11} className="animate-spin" />
                ) : (
                  <Download size={11} />
                )}
                {certInstalled ? "Re-check" : "Download certificate"}
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => certQuery.refetch()}
                disabled={anyBusy || certQuery.isFetching}
                className="gap-1.5 h-7 text-[11px]"
              >
                <RefreshCw size={11} className={certQuery.isFetching ? "animate-spin" : ""} />
                Refresh
              </Button>
              {certInstalled &&
                (confirmRemove ? (
                  <span className="flex items-center gap-1.5">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={handleRemove}
                      disabled={anyBusy}
                      className="gap-1.5 h-7 text-[11px] mc-btn-danger"
                    >
                      {removeCert.isPending ? (
                        <Loader2 size={11} className="animate-spin" />
                      ) : (
                        <Trash2 size={11} />
                      )}
                      Confirm remove
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setConfirmRemove(false)}
                      disabled={anyBusy}
                      className="h-7 text-[11px]"
                    >
                      Cancel
                    </Button>
                  </span>
                ) : (
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setConfirmRemove(true)}
                    disabled={anyBusy}
                    className="gap-1.5 h-7 text-[11px] mc-btn-ghost-danger"
                  >
                    <Trash2 size={11} /> Remove
                  </Button>
                ))}
            </div>
          </div>

          <div>
            <div className="mc-label">ca_bundle_path override</div>
            <div className="flex items-center gap-1.5">
              <input
                value={caPath}
                onChange={(e) => patch("ca_bundle_path", e.target.value)}
                placeholder="Leave empty to use the downloaded certificate"
                disabled={anyBusy}
                spellCheck={false}
                className="mc-input font-mono flex-1"
              />
              <Button
                size="sm"
                variant="outline"
                onClick={() => patch("ca_bundle_path", cert?.path ?? "")}
                disabled={anyBusy || !cert?.path}
                className="h-[30px] text-[11px] whitespace-nowrap"
              >
                Use downloaded
              </Button>
            </div>
            <p className="mc-hint">
              Point at a corporate bundle if your network intercepts TLS. Clear it to
              fall back to the managed certificate above.
            </p>
          </div>
        </div>
      </div>

      <div className="mc-collapse">
        <button
          type="button"
          className="mc-collapse-head"
          onClick={() => (advancedOpen ? setAdvancedOpen(false) : openAdvanced())}
        >
          <Terminal size={11} />
          Advanced — raw config
          <span className="mc-collapse-note">keys the form does not cover</span>
          {advancedOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
        </button>
        {advancedOpen && (
          <div className="p-2.5 pt-0 space-y-2">
            <textarea
              value={advancedText}
              onChange={(e) => {
                setAdvancedText(e.target.value);
                setAdvancedError(null);
              }}
              rows={9}
              spellCheck={false}
              disabled={anyBusy}
              className={`mc-input mc-scroll font-mono resize-y ${
                advancedError ? "mc-input-bad" : ""
              }`}
            />
            {advancedError && <div className="mc-error-text">{advancedError}</div>}
            <div className="flex items-center gap-1.5">
              <Button
                size="sm"
                variant="outline"
                onClick={applyAdvanced}
                disabled={anyBusy}
                className="h-7 text-[11px]"
              >
                Apply to draft
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setAdvancedOpen(false)}
                disabled={anyBusy}
                className="h-7 text-[11px]"
              >
                Close
              </Button>
              <span className="mc-hint !mt-0">Replaces the draft; nothing is sent yet.</span>
            </div>
          </div>
        )}
      </div>

      {errors.length > 0 && (
        <div className="mc-alert mc-alert-bad">
          <AlertTriangle size={12} className="shrink-0 mt-0.5" />
          <ul className="space-y-0.5">
            {errors.map((e) => (
              <li key={e}>{e}</li>
            ))}
          </ul>
        </div>
      )}
      {errors.length === 0 && warnings.length > 0 && (
        <div className="mc-alert mc-alert-warn">
          <AlertTriangle size={12} className="shrink-0 mt-0.5" />
          <ul className="space-y-0.5">
            {warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="mc-footer">
        <div className="min-w-0 flex-1">
          {dirty ? (
            <>
              <div className="text-[11px] font-medium">
                {diff.length} unsaved change{diff.length === 1 ? "" : "s"}
              </div>
              <div className="mt-1 flex flex-wrap gap-1">
                {diff.map((k) => (
                  <span key={k} className="mc-diff">{k}</span>
                ))}
              </div>
            </>
          ) : (
            <div className="text-[11px] text-muted-foreground">
              Configuration is in sync with the server.
            </div>
          )}
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <Button
            size="sm"
            variant="ghost"
            onClick={handleReset}
            disabled={anyBusy || !dirty}
            className="gap-1.5 h-8 text-[11px]"
          >
            <RotateCcw size={11} /> Reset
          </Button>
          <Button
            size="sm"
            onClick={handleSave}
            disabled={anyBusy || !dirty || errors.length > 0}
            className="gap-1.5 h-8 text-[11px] mc-btn-primary"
          >
            {busy ? <Loader2 size={11} className="animate-spin" /> : <Save size={11} />}
            {busy ? "Applying…" : "Save & restart"}
          </Button>
        </div>
      </div>

      <p className="mc-hint text-center">
        Connection <span className="font-mono">{connectionId.slice(0, 8)}</span> · saving
        restarts the connector so the new config is read at spawn.
      </p>
    </div>
  );
}

function ModeCard({
  active,
  disabled,
  icon,
  title,
  subtitle,
  bullets,
  onClick,
}: {
  active: boolean;
  disabled: boolean;
  icon: React.ReactNode;
  title: string;
  subtitle: string;
  bullets: string[];
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-pressed={active}
      className={`mc-mode ${active ? "is-active" : ""}`}
    >
      <span className="mc-mode-top">
        <span className="mc-mode-icon">{icon}</span>
        <span className="min-w-0">
          <span className="block text-[12px] font-semibold leading-tight">{title}</span>
          <span className="block text-[10px] opacity-70 leading-tight">{subtitle}</span>
        </span>
        <span className="mc-mode-radio">{active && <Check size={9} />}</span>
      </span>
      <span className="mc-mode-bullets">
        {bullets.map((b) => (
          <span key={b} className="mc-mode-bullet">{b}</span>
        ))}
      </span>
    </button>
  );
}

function CopyButton({
  copied,
  disabled,
  onClick,
  tiny,
}: {
  copied: boolean;
  disabled?: boolean;
  onClick: () => void;
  tiny?: boolean;
}) {
  return (
    <button
      type="button"
      title={copied ? "Copied" : "Copy"}
      aria-label={copied ? "Copied" : "Copy"}
      disabled={disabled}
      onClick={onClick}
      className={`mc-icon-btn ${copied ? "is-copied" : ""} ${tiny ? "is-tiny" : ""}`}
    >
      {copied ? <Check size={tiny ? 10 : 13} /> : <Copy size={tiny ? 10 : 13} />}
    </button>
  );
}

const STYLE = `
.max-cfg{
  --mc-core:#5B4BF0; --mc-deep:#1B1440; --mc-mid:#2A1E63;
  --mc-push:#00D3F2; --mc-pull:#FFB020;
  --mc-ok:#12B76A; --mc-warn:#FFB020; --mc-bad:#F04438;
  --mc-line:rgba(91,75,240,.22); --mc-tint:rgba(91,75,240,.06);
}
.max-cfg .mc-hero{
  position:relative; overflow:hidden; border-radius:12px; padding:14px;
  background:linear-gradient(122deg,var(--mc-deep) 0%,var(--mc-mid) 46%,#3B2A9E 72%,#1D3F7A 100%);
  border:1px solid rgba(0,211,242,.20);
}
.max-cfg .mc-hero-glow{
  position:absolute; inset:-40% -10% auto auto; width:280px; height:280px;
  background:radial-gradient(circle,rgba(0,211,242,.30),transparent 62%);
  filter:blur(6px); animation:mc-drift 14s ease-in-out infinite alternate;
}
@keyframes mc-drift{from{transform:translate3d(0,0,0)}to{transform:translate3d(-26px,22px,0)}}
.max-cfg .mc-mark{
  display:grid; place-items:center; width:20px; height:20px; border-radius:6px;
  background:linear-gradient(140deg,var(--mc-core),var(--mc-push));
  color:#fff; font-size:11px; font-weight:800;
  box-shadow:0 0 0 1px rgba(255,255,255,.18),0 4px 14px rgba(91,75,240,.5);
}
.max-cfg .mc-host{
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:9.5px;
  color:rgba(255,255,255,.55); padding:2px 6px; border-radius:999px;
  background:rgba(255,255,255,.08); border:1px solid rgba(255,255,255,.12);
}
.max-cfg .mc-pill{
  display:inline-flex; align-items:center; gap:4px; padding:3px 8px;
  border-radius:999px; font-size:10px; font-weight:600; white-space:nowrap;
}
.max-cfg .mc-pill-push{color:#04222B;background:var(--mc-push)}
.max-cfg .mc-pill-pull{color:#2B1C00;background:var(--mc-pull)}
.max-cfg .mc-pill-ok{color:#04240F;background:var(--mc-ok)}
.max-cfg .mc-pill-warn{color:#2B1C00;background:var(--mc-warn)}
.max-cfg .mc-label{
  display:flex; align-items:center; gap:6px; font-size:11px; font-weight:600;
  margin-bottom:5px; color:var(--mc-core);
}
.dark .max-cfg .mc-label{color:#A99BFF}
.max-cfg .mc-len,.max-cfg .mc-counter{
  margin-left:auto; font-size:9.5px; font-weight:500; opacity:.7;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
}
.max-cfg .mc-hint{margin-top:5px;font-size:10.5px;line-height:1.55;color:hsl(var(--muted-foreground))}
.max-cfg .mc-code{
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:10px;
  padding:1px 4px; margin:0 2px; border-radius:4px;
  background:var(--mc-tint); border:1px solid var(--mc-line);
}
.max-cfg .mc-input{
  width:100%; padding:7px 9px; font-size:11.5px; border-radius:8px;
  background:hsl(var(--background)); color:hsl(var(--foreground));
  border:1px solid var(--mc-line); outline:none;
  transition:border-color .16s,box-shadow .16s;
}
.max-cfg .mc-input::placeholder{color:hsl(var(--muted-foreground));opacity:.75}
.max-cfg .mc-input:focus{border-color:var(--mc-core);box-shadow:0 0 0 3px rgba(91,75,240,.18)}
.max-cfg .mc-input:disabled{opacity:.55;cursor:not-allowed}
.max-cfg .mc-input-bad{border-color:var(--mc-bad)}
.max-cfg .mc-mode{
  text-align:left; padding:10px; border-radius:10px; cursor:pointer;
  border:1px solid var(--mc-line); background:var(--mc-tint);
  color:hsl(var(--foreground)); transition:transform .16s,border-color .16s,box-shadow .16s,background .16s;
}
.max-cfg .mc-mode:hover:not(:disabled){transform:translateY(-1px);border-color:var(--mc-core)}
.max-cfg .mc-mode:disabled{opacity:.55;cursor:not-allowed}
.max-cfg .mc-mode.is-active{
  border-color:var(--mc-core);
  background:linear-gradient(150deg,rgba(91,75,240,.16),rgba(0,211,242,.08));
  box-shadow:0 0 0 1px var(--mc-core),0 8px 22px -12px rgba(91,75,240,.75);
}
.max-cfg .mc-mode-top{display:flex;align-items:center;gap:8px}
.max-cfg .mc-mode-icon{
  display:grid;place-items:center;width:26px;height:26px;border-radius:8px;flex:none;
  background:linear-gradient(140deg,var(--mc-core),#7B5BFF);color:#fff;
}
.max-cfg .mc-mode-radio{
  margin-left:auto;display:grid;place-items:center;width:16px;height:16px;flex:none;
  border-radius:999px;border:1px solid var(--mc-line);color:#fff;
}
.max-cfg .mc-mode.is-active .mc-mode-radio{background:var(--mc-core);border-color:var(--mc-core)}
.max-cfg .mc-mode-bullets{display:flex;flex-direction:column;gap:2px;margin-top:8px}
.max-cfg .mc-mode-bullet{font-size:10px;line-height:1.45;opacity:.78;padding-left:9px;position:relative}
.max-cfg .mc-mode-bullet::before{
  content:"";position:absolute;left:0;top:6px;width:3px;height:3px;border-radius:999px;background:var(--mc-push);
}
.max-cfg .mc-panel{border:1px solid var(--mc-line);border-radius:10px;overflow:hidden;background:var(--mc-tint)}
.max-cfg .mc-panel-head{
  display:flex;align-items:center;gap:6px;padding:8px 12px;font-size:11px;font-weight:600;
  color:#fff;background:linear-gradient(100deg,var(--mc-mid),var(--mc-core));
}
.max-cfg .mc-panel-head .mc-counter{color:rgba(255,255,255,.8)}
.max-cfg .mc-icon-btn{
  display:grid;place-items:center;width:30px;height:30px;flex:none;border-radius:8px;cursor:pointer;
  border:1px solid var(--mc-line);background:hsl(var(--background));color:var(--mc-core);
  transition:background .16s,color .16s,border-color .16s,transform .12s;
}
.max-cfg .mc-icon-btn:hover:not(:disabled){background:var(--mc-core);color:#fff;border-color:var(--mc-core)}
.max-cfg .mc-icon-btn:active:not(:disabled){transform:scale(.94)}
.max-cfg .mc-icon-btn:disabled{opacity:.4;cursor:not-allowed}
.max-cfg .mc-icon-btn.is-tiny{width:22px;height:22px;border-radius:6px}
.max-cfg .mc-icon-btn.is-copied{background:var(--mc-ok);border-color:var(--mc-ok);color:#fff}
.max-cfg .mc-checks{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:5px}
.max-cfg .mc-check{display:flex;align-items:center;gap:6px;font-size:10.5px;line-height:1.4}
.max-cfg .mc-check.is-off{opacity:.62}
.max-cfg .mc-check-dot{display:grid;place-items:center;width:14px;height:14px;flex:none;border-radius:999px;color:#fff}
.max-cfg .mc-check.is-ok .mc-check-dot{background:var(--mc-ok);animation:mc-pop .26s ease-out}
.max-cfg .mc-check.is-off .mc-check-dot{border:1px solid var(--mc-line)}
.max-cfg .mc-dot-inner{width:4px;height:4px;border-radius:999px;background:var(--mc-warn)}
@keyframes mc-pop{0%{transform:scale(.4)}60%{transform:scale(1.18)}100%{transform:scale(1)}}
.max-cfg .mc-collapse{border:1px solid var(--mc-line);border-radius:10px;overflow:hidden}
.max-cfg .mc-collapse-head{
  display:flex;align-items:center;gap:6px;width:100%;padding:8px 10px;cursor:pointer;
  font-size:11px;font-weight:600;background:var(--mc-tint);color:hsl(var(--foreground));border:0;text-align:left;
}
.max-cfg .mc-collapse-head:hover{background:rgba(91,75,240,.12)}
.max-cfg .mc-collapse-note{margin-left:auto;font-size:9.5px;font-weight:500;opacity:.65}
.max-cfg .mc-pre{
  margin:0;padding:9px;border-radius:8px;font-size:10px;line-height:1.55;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
  background:var(--mc-deep);color:#D9D2FF;border:1px solid rgba(0,211,242,.18);
  max-height:200px;overflow:auto;white-space:pre;
}
.max-cfg .mc-note,.max-cfg .mc-alert{display:flex;gap:8px;padding:9px 11px;border-radius:9px;font-size:10.5px;line-height:1.55}
.max-cfg .mc-note{background:rgba(0,211,242,.09);border:1px solid rgba(0,211,242,.30)}
.max-cfg .mc-alert-bad{background:rgba(240,68,56,.09);border:1px solid rgba(240,68,56,.35);color:var(--mc-bad)}
.max-cfg .mc-alert-warn{background:rgba(255,176,32,.10);border:1px solid rgba(255,176,32,.38)}
.max-cfg .mc-alert ul{margin:0;padding:0;list-style:none}
.max-cfg .mc-cert{padding:10px;border-radius:9px;border:1px solid var(--mc-line);background:hsl(var(--background))}
.max-cfg .mc-cert.is-ok{border-color:rgba(18,183,106,.45);box-shadow:inset 3px 0 0 var(--mc-ok)}
.max-cfg .mc-cert.is-off{border-color:rgba(255,176,32,.45);box-shadow:inset 3px 0 0 var(--mc-warn)}
.max-cfg .mc-cert-icon{display:grid;place-items:center;width:26px;height:26px;flex:none;border-radius:8px;color:#fff}
.max-cfg .mc-cert.is-ok .mc-cert-icon{background:var(--mc-ok)}
.max-cfg .mc-cert.is-off .mc-cert-icon{background:var(--mc-warn);color:#2B1C00}
.max-cfg .mc-path{margin-top:2px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:9.5px;opacity:.7;word-break:break-all}
.max-cfg .mc-tag{padding:2px 6px;border-radius:5px;background:var(--mc-tint);border:1px solid var(--mc-line)}
.max-cfg .mc-error-text{font-size:10.5px;color:var(--mc-bad)}
.max-cfg .mc-footer{
  display:flex;align-items:flex-end;gap:10px;flex-wrap:wrap;padding:10px;border-radius:10px;
  border:1px solid var(--mc-line);background:linear-gradient(100deg,var(--mc-tint),rgba(0,211,242,.05));
}
.max-cfg .mc-diff{
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:9.5px;
  padding:2px 6px;border-radius:5px;color:#fff;background:var(--mc-core);
}
.max-cfg .mc-btn-primary{background:var(--mc-core)!important;color:#fff!important}
.max-cfg .mc-btn-primary:hover:not(:disabled){background:#4A3AD8!important}
.max-cfg .mc-btn-danger{border-color:var(--mc-bad)!important;color:var(--mc-bad)!important}
.max-cfg .mc-btn-ghost-danger{color:var(--mc-bad)!important}
.max-cfg button:focus-visible,.max-cfg input:focus-visible,.max-cfg textarea:focus-visible{outline:2px solid var(--mc-push);outline-offset:2px}
.max-cfg .mc-scroll{scrollbar-width:thin;scrollbar-color:var(--mc-core) rgba(91,75,240,.12)}
.max-cfg .mc-scroll::-webkit-scrollbar{width:9px;height:9px}
.max-cfg .mc-scroll::-webkit-scrollbar-track{background:rgba(91,75,240,.12);border-radius:9px}
.max-cfg .mc-scroll::-webkit-scrollbar-thumb{
  background:linear-gradient(180deg,var(--mc-core),var(--mc-push));
  border-radius:9px;border:2px solid transparent;background-clip:padding-box;
}
@media (prefers-reduced-motion:reduce){.max-cfg *{animation:none!important;transition:none!important}}
`;

export default MaxConfigEditor;
