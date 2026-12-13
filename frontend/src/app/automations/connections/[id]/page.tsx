// frontend/src/app/automations/connections/[id]/page.tsx

"use client";

/**
 * Connection detail page.
 *
 * Layout:
 *   1. Header: name, status, health, actions (Test / Start / Stop / Grant).
 *   2. Recent inbound events (inline — proves the connection works).
 *   3. Configuration (read-only JSON, editable via ConnectionForm when
 *      the backend gains `PATCH /connections`).
 *   4. Secrets (managed per-key via ConnectionSecretsPanel).
 *
 * Health refreshes automatically (30s) so a "Test" click or a
 * successful message exchange updates the badge without a manual
 * reload.
 *
 * Config edit is disabled with a tooltip explaining why — the
 * backend does not expose PATCH /connections on this build.
 */

import { useMemo, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  Plug,
  Play,
  Square,
  Beaker,
  ShieldCheck,
  ChevronDown,
  ChevronUp,
  Lock,
  Activity,
  Save,
  Plus,
  Trash2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useConnection,
  useConnectorPackage,
  useTestConnection,
  useStartConnection,
  useStopConnection,
  useGrantPermissions,
  useUpdateConnectionConfig,
} from "@/features/automation/api/hooks";
import { ConnectionSecretsPanel } from "@/features/automation/components/ConnectionSecretsPanel";
import { ConnectionEventsSummary } from "@/features/automation/components/ConnectionEventsSummary";
import { MaxCertificateBanner } from "@/features/automation/components/MaxCertificateBanner";
import { MaxConfigEditor } from "@/features/automation/components/MaxConfigEditor";
import {
  formatDateTime,
  formatRelativeTime,
} from "@/features/automation/lib/format";
import { getNodeIcon } from "@/features/automation/editor/registry/node-icons";

export default function ConnectionDetailPage() {
  const params = useParams();
  const connectionId = params.id as string;

  // Refetch every 30 s so `health` / `last_tested_at` reflect the
  // latest Test or automatic poller interaction.
  const { data: conn, isLoading, error, refetch } = useConnection(connectionId, {
    refetchInterval: 30_000,
  });
  const { data: pkg } = useConnectorPackage(conn?.package_id);

  // Display metadata resolved server-side: prefer the
  // `icon_name` / `brand_color` extracted from the package
  // manifest; fall back to the package_key suffix for legacy
  // rows that predate those manifest fields.
  const iconName =
    pkg?.icon_name?.trim() ||
    (pkg?.package_key ? pkg.package_key.split(".").pop() : undefined) ||
    "package";
  const brandColor = pkg?.brand_color ?? undefined;
  const Icon = getNodeIcon(undefined, iconName, brandColor);

  const test = useTestConnection();
  const start = useStartConnection();
  const stop = useStopConnection();
  const grant = useGrantPermissions();

  const [showTestResult, setShowTestResult] = useState(false);

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (error || !conn) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl">
        <Link
          href="/automations/connections"
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to connections
        </Link>
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">
            Failed to load connection.
          </strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Not found"}
          </p>
        </div>
      </div>
    );
  }

  const handleTest = async () => {
    try {
      const r = await test.mutateAsync({ id: connectionId });
      setShowTestResult(true);
      if (r.ok) {
        showToast.success("Connection OK");
      } else {
        showToast.error(
          "Connection failed",
          r.error_message ?? "Unknown error",
        );
      }
      // Force a refetch so health / last_tested_at update now.
      await refetch();
    } catch (err) {
      showToast.error(
        "Test failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleStart = async () => {
    try {
      const r = await start.mutateAsync(connectionId);
      showToast.success(
        r.already_running ? "Already running" : "Started",
        r.package_key,
      );
      await refetch();
    } catch (err) {
      showToast.error(
        "Failed to start",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleStop = async () => {
    try {
      const r = await stop.mutateAsync(connectionId);
      showToast.success(
        r.was_running ? "Stopped" : "Was not running",
        r.package_key,
      );
      await refetch();
    } catch (err) {
      showToast.error(
        "Failed to stop",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleGrant = async () => {
    try {
      await grant.mutateAsync({
        id: connectionId,
        body: { network: true, filesystem: false },
      });
      showToast.success("Permissions granted", connectionId.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const busy =
    test.isPending ||
    start.isPending ||
    stop.isPending ||
    grant.isPending;

  const healthVariant =
    conn.health === "healthy"
      ? "success"
      : conn.health === "degraded"
        ? "warning"
        : conn.health === "unhealthy"
          ? "danger"
          : "neutral";

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <Link
        href="/automations/connections"
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to connections
      </Link>

      {/* Header */}
      <div className="flex items-start justify-between gap-3 mb-6 flex-wrap">
        <div>
          <h1 className="text-xl font-bold flex items-center gap-2">
            <Icon className="text-primary" size={20} />
            {conn.name}
            <Badge variant={conn.status === "active" ? "success" : "neutral"}>
              {conn.status}
            </Badge>
            <Badge variant={healthVariant}>{conn.health}</Badge>
          </h1>
          <p className="text-xs text-muted-foreground font-mono mt-1">
            id: {conn.connection_id}
          </p>
        </div>
        <div className="flex items-center gap-1 flex-wrap">
          <Button
            size="sm"
            variant="outline"
            onClick={handleTest}
            disabled={busy}
            className="gap-1.5"
          >
            <Beaker size={12} /> Test
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={handleStart}
            disabled={busy}
            className="gap-1.5"
          >
            <Play size={12} /> Start
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={handleStop}
            disabled={busy}
            className="gap-1.5"
          >
            <Square size={12} /> Stop
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={handleGrant}
            disabled={busy}
            className="gap-1.5"
          >
            <ShieldCheck size={12} /> Grant perms
          </Button>
        </div>
      </div>

      {pkg?.package_key === "max" && (
        <div className="mb-6">
          <MaxCertificateBanner />
        </div>
      )}

      {/* Status cards */}
      <div className="grid grid-cols-3 gap-3 mb-6 text-sm">
        <InfoCard
          label="Health"
          value={
            <Badge variant={healthVariant} className="text-xs">
              {conn.health}
            </Badge>
          }
        />
        <InfoCard
          label="Last tested"
          value={
            <span title={formatDateTime(conn.last_tested_at)}>
              {conn.last_tested_at
                ? formatRelativeTime(conn.last_tested_at)
                : "Never"}
            </span>
          }
        />
        <InfoCard
          label="Revision"
          value={<span className="font-mono">{conn.revision}</span>}
        />
      </div>

      {showTestResult && conn.last_tested_result && (
        <div className="mb-6 border border-border rounded-md bg-card">
          <button
            type="button"
            onClick={() => setShowTestResult((v) => !v)}
            className="w-full flex items-center justify-between px-3 py-2 text-xs font-medium"
          >
            <span>Last test result</span>
            {showTestResult ? (
              <ChevronUp size={12} />
            ) : (
              <ChevronDown size={12} />
            )}
          </button>
          {showTestResult && (
            <pre className="px-3 pb-3 text-[10px] overflow-x-auto">
              {JSON.stringify(conn.last_tested_result, null, 2)}
            </pre>
          )}
        </div>
      )}

      {/* Recent events */}
      <div className="mb-6">
        <ConnectionEventsSummary connectionId={connectionId} limit={5} />
      </div>

      {/* Config (editable) */}
      <ConnectionConfigEditor
        connectionId={connectionId}
        config={conn.config ?? {}}
        packageKey={pkg?.package_key}
      />

      {/* Secrets */}
      <ConnectionSecretsPanel
        connectionId={connectionId}
        manifest={pkg?.manifest}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Config editor
// ---------------------------------------------------------------------------

/**
 * Editable connection configuration.
 *
 * Discord gets a first-class "watched channels" editor because the REST
 * API has no global inbox: the connector must be told exactly which
 * channel ids to poll. Every other package falls back to a raw JSON
 * textarea so future connectors need no frontend change.
 *
 * Saving issues ``PATCH /connections/{id}/config`` and then restarts the
 * connector process: ``initialize()`` reads the config once at spawn
 * time, so without a restart the new channels would only take effect on
 * the next server boot.
 */
function ConnectionConfigEditor({
  connectionId,
  config,
  packageKey,
}: {
  connectionId: string;
  config: Record<string, unknown>;
  packageKey?: string;
}) {
  const updateConfig = useUpdateConnectionConfig();
  const start = useStartConnection();
  const stop = useStopConnection();

  const initialChannels = useMemo(() => {
    const raw = config?.channel_ids;
    if (Array.isArray(raw)) return raw.map(String);
    if (typeof raw === "string" && raw.trim()) return [raw.trim()];
    const single = config?.channel_id;
    if (typeof single === "string" && single.trim()) return [single.trim()];
    return [];
  }, [config]);

  const [channels, setChannels] = useState<string[]>(initialChannels);
  const [jsonText, setJsonText] = useState(() =>
    JSON.stringify(config ?? {}, null, 2),
  );
  const [jsonError, setJsonError] = useState<string | null>(null);

  const isDiscord = packageKey === "discord";
  const isMax = packageKey === "max";

  // Inbound transport. Gateway is the default: real-time delivery with
  // no public URL or tunnel. Polling is the REST fallback for networks
  // that block outbound WebSockets, and needs a channel allowlist.
  const [mode, setMode] = useState<"gateway" | "polling">(() =>
    config?.mode === "polling" ? "polling" : "gateway",
  );
  const busy =
    updateConfig.isPending || start.isPending || stop.isPending;

  const persist = async (next: Record<string, unknown>) => {
    try {
      await updateConfig.mutateAsync({ id: connectionId, config: next });
      await stop.mutateAsync(connectionId);
      await start.mutateAsync(connectionId);
      showToast.success("Configuration saved", "Connector restarted");
    } catch (err) {
      showToast.error(
        "Failed to save",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleSaveChannels = () => {
    const cleaned = channels.map((c) => c.trim()).filter(Boolean);
    // Polling has no global inbox: refuse an empty allowlist instead of
    // silently leaving inbound disabled.
    if (mode === "polling" && cleaned.length === 0) {
      showToast.error(
        "Polling needs at least one channel",
        "Add a channel id, or switch the transport to Gateway.",
      );
      return;
    }
    const rest: Record<string, unknown> = { ...(config ?? {}) };
    delete rest.channel_id;
    void persist({ ...rest, mode, channel_ids: cleaned });
  };

  const handleSaveJson = () => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(jsonText);
    } catch (err) {
      setJsonError(err instanceof Error ? err.message : "Invalid JSON");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setJsonError("Config must be a JSON object");
      return;
    }
    setJsonError(null);
    void persist(parsed as Record<string, unknown>);
  };

  return (
    <section className="mb-6 border border-border rounded-md shadow-md p-4 bg-card">
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-sm font-semibold">Configuration</h2>
        <span className="text-[10px] text-muted-foreground">
          Saving restarts the connector
        </span>
      </div>

      {isDiscord ? (
        <div className="space-y-3">
          <div className="space-y-1.5">
            <label className="block text-xs font-medium">
              Inbound transport
            </label>
            <div className="flex gap-2">
              {(["gateway", "polling"] as const).map((value) => (
                <button
                  key={value}
                  type="button"
                  onClick={() => setMode(value)}
                  disabled={busy}
                  className={`flex-1 px-2.5 py-1.5 rounded-md border text-xs ${
                    mode === value
                      ? "border-primary bg-primary/10 text-foreground font-medium"
                      : "border-border text-muted-foreground hover:text-foreground"
                  }`}
                >
                  {value === "gateway"
                    ? "Gateway (real-time)"
                    : "Polling (REST)"}
                </button>
              ))}
            </div>
            <p className="text-[11px] text-muted-foreground">
              {mode === "gateway"
                ? "WebSocket to Discord. Real-time, no public URL or tunnel needed. Receives every channel the bot can see."
                : "Periodic REST reads. Use only when outbound WebSockets are blocked. Requires the channel allowlist below."}
            </p>
          </div>

          <label className="block text-xs font-medium">
            {mode === "gateway"
              ? "Channel allowlist (optional)"
              : "Watched channel IDs (required)"}
          </label>
          <p className="text-[11px] text-muted-foreground">
            {mode === "gateway"
              ? "Leave empty to accept every channel the bot can see, or list ids to restrict inbound. Get an id via right-click → Copy Channel ID (Developer Mode)."
              : "Polling drains only the channels listed here. Get an id from Discord via right-click → Copy Channel ID (requires Developer Mode)."}
          </p>
          {channels.length === 0 && (
            <div
              className={`text-[11px] ${
                mode === "gateway"
                  ? "text-emerald-600 dark:text-emerald-400"
                  : "text-amber-600 dark:text-amber-400"
              }`}
            >
              {mode === "gateway"
                ? "Empty allowlist — accepting messages from all channels."
                : "No channels configured yet — inbound polling is disabled."}
            </div>
          )}
          {channels.map((value, idx) => (
            <div key={idx} className="flex items-center gap-2">
              <input
                value={value}
                onChange={(e) =>
                  setChannels((prev) =>
                    prev.map((c, i) => (i === idx ? e.target.value : c)),
                  )
                }
                placeholder="1557701528016392224"
                className="flex-1 px-2.5 py-1.5 bg-background border border-border rounded-md text-sm font-mono"
              />
              <Button
                size="sm"
                variant="ghost"
                onClick={() =>
                  setChannels((prev) => prev.filter((_, i) => i !== idx))
                }
                disabled={busy}
                aria-label="Remove channel"
              >
                <Trash2 size={12} />
              </Button>
            </div>
          ))}
          <div className="flex items-center gap-2 pt-1">
            <Button
              size="sm"
              variant="outline"
              onClick={() => setChannels((prev) => [...prev, ""])}
              disabled={busy}
              className="gap-1.5"
            >
              <Plus size={12} /> Add channel
            </Button>
            <Button
              size="sm"
              onClick={handleSaveChannels}
              disabled={busy}
              className="gap-1.5"
            >
              <Save size={12} />
              {busy ? "Saving…" : "Save"}
            </Button>
          </div>
        </div>
      ) : isMax ? (
        <MaxConfigEditor
          connectionId={connectionId}
          config={config}
          busy={busy}
          onSave={persist}
        />
      ) : (
        <div className="space-y-2">
          <textarea
            value={jsonText}
            onChange={(e) => {
              setJsonText(e.target.value);
              setJsonError(null);
            }}
            rows={6}
            className={`w-full p-2 bg-background border rounded text-xs font-mono ${
              jsonError ? "border-destructive" : "border-border"
            }`}
          />
          {jsonError && (
            <div className="text-[11px] text-destructive">{jsonError}</div>
          )}
          <Button
            size="sm"
            onClick={handleSaveJson}
            disabled={busy}
            className="gap-1.5"
          >
            <Save size={12} />
            {busy ? "Saving…" : "Save"}
          </Button>
        </div>
      )}
    </section>
  );
}

function InfoCard({
  label,
  value,
}: {
  label: string;
  value: React.ReactNode;
}) {
  return (
    <div className="border border-border rounded-md p-3">
      <div className="text-xs text-muted-foreground mb-1">{label}</div>
      <div className="font-medium">{value}</div>
    </div>
  );
}
