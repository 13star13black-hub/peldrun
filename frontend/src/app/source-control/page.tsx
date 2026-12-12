// frontend/src/app/source-control/page.tsx

"use client";

/**
 * Source Control page — the single destination for everything
 * Source Control.
 *
 * Sections (top to bottom):
 *
 *   1. Header (GitHub icon, title, live save indicator).
 *   2. Summary cards: Connection / Auth methods / OAuth tokens /
 *      Subsystem state. The token card surfaces expired tokens at
 *      a glance.
 *   3. Expired-token warning (conditional). Only rendered when at
 *      least one stored token is past its expiry. Each token can
 *      be deleted individually, or all expired tokens at once.
 *   4. GitHub Connection: AuthenticationSettingsPanel (managed
 *      Device Flow vs BYOA OAuth) + the GitHub provider card.
 *   5. Master switch for the entire Source Control subsystem.
 *   6. Behavior settings (Panel / Diff Viewer / Performance /
 *      Maintenance) — preserved from the previous version of this
 *      page.
 *   7. Sticky save indicator.
 *   8. Dialogs (Connect / Disconnect / Configure).
 *
 * The GitHub integration UI was previously hosted at
 * `/integrations`. It has been moved here so all Source Control
 * concerns live under a single URL. `/integrations` continues to
 * host MCP OAuth providers.
 */

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { motion, AnimatePresence } from "framer-motion";
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  Check,
  CheckCircle2,
  ChevronRight,
  Code2,
  FileDiff,
  Gauge,
  Key,
  Loader2,
  RotateCcw,
  Settings,
  Shield,
  ShieldAlert,
  Trash2,
  XCircle,
  Zap,
} from "lucide-react";

import { Icon } from "@/components/Icon/Icon";
import { Button } from "@/components/ui/button";
import { showToast } from "@/components/ui/ToastNotification";

import { useSourceControlSettings } from "@/features/source-control/state/source-control-settings-store";
import { useProviders } from "@/features/source-control/hooks/useProviders";
import { useSourceControlAuth } from "@/features/source-control/hooks/useSourceControlAuth";
import { useStoredTokens } from "@/features/source-control/hooks/useStoredTokens";
import { sourceControlClient } from "@/features/source-control/api/source-control-client";
import { ProviderConnectionCard } from "@/features/source-control/components/ProviderConnectionCard";
import { ProviderConnectDialog } from "@/features/source-control/components/ProviderConnectDialog";
import { DisconnectProviderDialog } from "@/features/source-control/components/DisconnectProviderDialog";
import { ProviderConfigDialog } from "@/features/source-control/components/ProviderConfigDialog";
import { AuthenticationSettingsPanel } from "@/features/source-control/components/authentication/AuthenticationSettingsPanel";
import type { ProviderDescriptorResponse } from "@/features/source-control/api/schemas";

// ----------------------------------------------------------------------
// Motion presets
// ----------------------------------------------------------------------

const FADE_UP = {
  initial: { opacity: 0, y: 20 },
  animate: { opacity: 1, y: 0 },
  transition: { duration: 0.5, ease: [0.16, 1, 0.3, 1] as const },
};

// ----------------------------------------------------------------------
// Page
// ----------------------------------------------------------------------

export default function SourceControlPage() {
  // ============ Source Control settings ============
  const hydrated = useSourceControlSettings((s) => s.hydrated);
  const hydrate = useSourceControlSettings((s) => s.hydrate);
  const enabled = useSourceControlSettings((s) => s.enabled);
  const saving = useSourceControlSettings((s) => s.saving);
  const setEnabled = useSourceControlSettings((s) => s.setEnabled);
  const saveError = useSourceControlSettings((s) => s.lastError);
  const lastSavedAt = useSourceControlSettings((s) => s.lastSavedAt);
  const defaultPanelMode = useSourceControlSettings((s) => s.defaultPanelMode);
  const setDefaultPanelMode = useSourceControlSettings((s) => s.setDefaultPanelMode);
  const defaultSourceControlMode = useSourceControlSettings((s) => s.defaultSourceControlMode);
  const setDefaultSourceControlMode = useSourceControlSettings((s) => s.setDefaultSourceControlMode);
  const autoOpenOnOperation = useSourceControlSettings((s) => s.autoOpenOnOperation);
  const setAutoOpenOnOperation = useSourceControlSettings((s) => s.setAutoOpenOnOperation);
  const diffViewMode = useSourceControlSettings((s) => s.diffViewMode);
  const setDiffViewMode = useSourceControlSettings((s) => s.setDiffViewMode);
  const diffSampleLines = useSourceControlSettings((s) => s.diffSampleLines);
  const setDiffSampleLines = useSourceControlSettings((s) => s.setDiffSampleLines);
  const pollingIntervalMs = useSourceControlSettings((s) => s.pollingIntervalMs);
  const setPollingIntervalMs = useSourceControlSettings((s) => s.setPollingIntervalMs);
  const listPageSize = useSourceControlSettings((s) => s.listPageSize);
  const setListPageSize = useSourceControlSettings((s) => s.setListPageSize);
  const resetToDefaults = useSourceControlSettings((s) => s.resetToDefaults);

  // ============ GitHub connection (moved from /integrations) ============
  const {
    providers,
    connections,
    isLoading: providersLoading,
    error: providersError,
    connectingProvider,
    savingConfigProvider,
    connectProvider,
    disconnectProvider,
    saveProviderConfig,
    deleteProviderConfig,
    refresh: refreshProviders,
  } = useProviders();

  const auth = useSourceControlAuth();

  // ============ OAuth tokens ============
  const tokensState = useStoredTokens();

  // ============ Effects ============
  useEffect(() => {
    if (!hydrated) void hydrate();
  }, [hydrated, hydrate]);

  useEffect(() => {
    void auth.refresh();
    void refreshProviders();
    void tokensState.refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ============ Local state ============
  const [providerToConnect, setProviderToConnect] = useState<ProviderDescriptorResponse | null>(null);
  const [providerToDisconnect, setProviderToDisconnect] = useState<ProviderDescriptorResponse | null>(null);
  const [providerToConfigure, setProviderToConfigure] = useState<ProviderDescriptorResponse | null>(null);
  const [isDisconnecting, setIsDisconnecting] = useState(false);

  // ============ Derived values ============
  const githubProvider = useMemo(
    () => providers.find((p) => p.provider_id === "github") ?? null,
    [providers]
  );
  const githubConnection = useMemo(
    () => connections.find((c) => c.provider === "github") ?? null,
    [connections]
  );
  const expiredCount = tokensState.expiredTokens.length;
  const validCount = tokensState.validTokens.length;

  const lastSavedLabel = useMemo(() => {
    if (!lastSavedAt) return null;
    const seconds = Math.max(0, Math.floor((Date.now() - lastSavedAt) / 1000));
    if (seconds < 5) return "just now";
    if (seconds < 60) return `${seconds}s ago`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    return new Date(lastSavedAt).toLocaleTimeString();
  }, [lastSavedAt]);

  // ============ Handlers: connect / disconnect / configure ============
  const handleOpenConnect = (provider: ProviderDescriptorResponse) => {
    if (provider.managed_ready) {
      void auth.startManagedFlow(provider.provider_id);
    } else {
      setProviderToConnect(provider);
    }
  };

  const handleConfirmConnect = async () => {
    if (!providerToConnect) return;
    await connectProvider(providerToConnect.provider_id);
    if (!providersError) {
      setProviderToConnect(null);
    }
  };

  const handleOpenDisconnect = (providerId: string) => {
    const provider = providers.find((p) => p.provider_id === providerId);
    if (provider) setProviderToDisconnect(provider);
  };

  const handleConfirmDisconnect = async (revokeUpstream: boolean) => {
    if (!providerToDisconnect) return;
    setIsDisconnecting(true);
    try {
      await disconnectProvider(providerToDisconnect.provider_id, revokeUpstream);
      setProviderToDisconnect(null);
      // After disconnect, the token list may still contain entries;
      // refresh so the expired-token warning stays in sync.
      await tokensState.refresh();
    } finally {
      setIsDisconnecting(false);
    }
  };

  const handleOpenConfigure = (provider: ProviderDescriptorResponse) => {
    setProviderToConfigure(provider);
  };

  const handleDeleteConfig = async (): Promise<boolean> => {
    if (!providerToConfigure) return false;
    const ok = await deleteProviderConfig(providerToConfigure.provider_id);
    if (ok) setProviderToConfigure(null);
    return ok;
  };

  const handleSaveConfig = async (
    clientId: string,
    clientSecret: string
  ): Promise<boolean> => {
    if (!providerToConfigure) return false;
    const ok = await saveProviderConfig(
      providerToConfigure.provider_id,
      clientId,
      clientSecret
    );
    if (ok) setProviderToConfigure(null);
    return ok;
  };

  const handleValidateProvider = useCallback(
    async (providerId: string): Promise<void> => {
      try {
        await sourceControlClient.validateConnection(providerId);
        await Promise.resolve(refreshProviders());
      } catch (err) {
        // eslint-disable-next-line no-console
        console.error("Validate connection failed:", err);
      }
    },
    [refreshProviders]
  );

  // ============ Handlers: tokens ============
  const handleDeleteToken = useCallback(
    async (token: (typeof tokensState.tokens)[number]) => {
      try {
        await tokensState.deleteToken(token);
        showToast.success(
          "Token Removed",
          `Removed token for ${token.provider} account ${token.account_id}.`
        );
      } catch (err) {
        showToast.error(
          "Delete Failed",
          err instanceof Error ? err.message : "Could not remove token."
        );
      }
    },
    [tokensState]
  );

  const handleDeleteAllExpired = useCallback(async () => {
    if (expiredCount === 0) return;
    const confirmed = window.confirm(
      `Delete ${expiredCount} expired token(s)? This removes them locally; the underlying OAuth grants remain valid on GitHub until their own TTL expires.`
    );
    if (!confirmed) return;
    try {
      await tokensState.deleteAllExpired();
      showToast.success(
        "Expired Tokens Cleared",
        `${expiredCount} token(s) removed from the local vault.`
      );
    } catch (err) {
      showToast.error(
        "Cleanup Failed",
        err instanceof Error ? err.message : "Could not remove tokens."
      );
    }
  }, [expiredCount, tokensState]);

  // ============ Render ============
  return (
    <div className="h-full w-full overflow-y-auto bg-setbg text-foreground font-sans flex flex-col relative">
      {/* Ambient background — same visual language as the runtime page */}


      {/* ═══ Header ═══ */}
      <motion.header
        initial={{ opacity: 0, y: -20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.5 }}
        className="border-b border-border bg-card/60 backdrop-blur-xl px-6 py-4 sticky top-0 z-20"
      >
        <div className="max-w-7xl mx-auto flex items-center justify-between gap-4 flex-wrap">
          <div className="flex items-center gap-3">
            <Link
              href="/settings"
              className="p-2 rounded hover:bg-muted transition-colors"
              aria-label="Back to Settings"
            >
              <ArrowLeft size={16} className="text-muted-foreground" />
            </Link>
            <div className="p-2">
              <Icon name="github" size={45} />
            </div>
            <div>
              <h1 className="text-base font-semibold font-heading tracking-wide">
                Source Control
              </h1>
              <p className="text-[10px] text-muted-foreground">
                GitHub connection · OAuth tokens · panel & diff behavior
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            <Link
              href="/integrations"
              className="hidden sm:inline-flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground transition-colors px-2 py-1 rounded hover:bg-muted"
              title="Open the full Integrations page (MCP OAuth providers and any other non-GitHub integrations)"
            >
              Open Integrations
              <ChevronRight size={12} />
            </Link>
            <SaveIndicator
              state={saving ? "saving" : saveError ? "error" : lastSavedLabel ? "idle" : "idle"}
              lastSavedAt={lastSavedAt}
              errorMsg={saveError}
            />
          </div>
        </div>
      </motion.header>

      <main className="max-w-7xl w-full mx-auto p-6 space-y-6 flex-1 relative">
        {/* ═══ Error banners ═══ */}
        {saveError && (
          <div
            role="alert"
            className="flex items-start gap-3 p-3.5 rounded-sm  border border-rose-500/40 bg-rose-500/10 text-rose-600 dark:text-rose-400 text-xs"
          >
            <AlertCircle size={15} className="shrink-0 mt-0.5" />
            <div>
              <div className="font-semibold mb-0.5">
                Failed to save settings to disk
              </div>
              <div className="font-mono text-[11px] break-all">
                {saveError}
              </div>
            </div>
          </div>
        )}

        {providersError && (
          <div
            role="alert"
            className="flex items-start gap-3 p-3.5 rounded-sm  border border-rose-500/40 bg-rose-500/10 text-rose-600 dark:text-rose-400 text-xs"
          >
            <AlertCircle size={15} className="shrink-0 mt-0.5" />
            <div>
              <div className="font-semibold mb-0.5">Provider error</div>
              <div>{providersError}</div>
              <button
                type="button"
                onClick={refreshProviders}
                className="mt-2 text-[11px] underline hover:opacity-80"
              >
                Try again
              </button>
            </div>
          </div>
        )}

        {/* ═══ Summary cards ═══ */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <SummaryCard
            label="GitHub Connection"
            value={
              providersLoading
                ? "Loading…"
                : githubConnection?.is_connected
                ? "Connected"
                : "Not connected"
            }
            icon={
              githubConnection?.is_connected ? (
                <CheckCircle2 size={18} className="text-emerald-500" />
              ) : (
                <XCircle size={18} className="text-rose-500" />
              )
            }
            accent={githubConnection?.is_connected ? "#10b981" : "#f43f5e"}
            subtitle={
              githubConnection?.is_connected
                ? `${githubConnection.username ?? "unknown"} · ${
                    githubConnection.auth_source ?? "unknown"
                  }`
                : "Click Connect below to start the auth flow"
            }
            delay={0}
          />

          <SummaryCard
            label="Auth Methods"
            value={
              githubProvider?.managed_ready && githubProvider?.byoa_ready
                ? "Managed + BYOA"
                : githubProvider?.managed_ready
                ? "Managed"
                : githubProvider?.byoa_ready
                ? "BYOA"
                : "None"
            }
            icon={<Key size={18} className="text-primary" />}
            accent="#3b82f6"
            subtitle={
              githubProvider?.managed_ready
                ? "Device Flow available"
                : githubProvider?.byoa_ready
                ? "OAuth App configured"
                : "Configure in the panel below"
            }
            delay={0.05}
          />

          <SummaryCard
            label="OAuth Tokens"
            value={
              tokensState.isLoading
                ? "Loading…"
                : expiredCount > 0
                ? `${validCount} valid · ${expiredCount} expired`
                : validCount > 0
                ? `${validCount} valid`
                : "None"
            }
            icon={
              expiredCount > 0 ? (
                <AlertTriangle size={18} className="text-amber-500" />
              ) : (
                <Shield size={18} className="text-emerald-500" />
              )
            }
            accent={
              expiredCount > 0
                ? "#f59e0b"
                : validCount > 0
                ? "#10b981"
                : "#6b7280"
            }
            subtitle={
              expiredCount > 0
                ? "Scroll down to clean up expired tokens"
                : "Stored OAuth tokens in the local vault"
            }
            delay={0.1}
          />

          <SummaryCard
            label="Subsystem"
            value={enabled ? "Enabled" : "Disabled"}
            icon={
              enabled ? (
                <Zap size={18} className="text-emerald-500" />
              ) : (
                <XCircle size={18} className="text-rose-500" />
              )
            }
            accent={enabled ? "#10b981" : "#f43f5e"}
            subtitle={
              enabled
                ? "Panel and review cards are active"
                : "All Source Control UI is hidden"
            }
            delay={0.15}
          />
        </div>

        {/* ═══ Expired tokens warning ═══ */}
        <AnimatePresence>
          {expiredCount > 0 && (
            <motion.div
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              transition={{ duration: 0.3 }}
              className="overflow-hidden"
            >
              <div className="rounded-sm  border border-amber-500/40 bg-amber-500/10 p-4">
                <div className="flex items-start gap-3">
                  <div className="p-2 rounded bg-amber-500/20 shrink-0">
                    <ShieldAlert size={20} className="text-amber-600 dark:text-amber-400" />
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-start justify-between gap-3 flex-wrap">
                      <div>
                        <h3 className="text-sm font-semibold text-amber-900 dark:text-amber-200">
                          {expiredCount} expired OAuth token
                          {expiredCount === 1 ? "" : "s"} detected
                        </h3>
                        <p className="text-[11px] text-amber-800 dark:text-amber-300 mt-0.5">
                          These tokens can no longer authenticate requests.
                          PELDRUN already skips them when picking an
                          account, but you can clean them up to keep the
                          vault tidy.
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={handleDeleteAllExpired}
                        disabled={tokensState.deletingAll}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium rounded border border-amber-500/60 bg-amber-500/20 text-amber-900 dark:text-amber-100 hover:bg-amber-500/30 disabled:opacity-50 transition-colors"
                      >
                        {tokensState.deletingAll ? (
                          <Loader2 size={11} className="animate-spin" />
                        ) : (
                          <Trash2 size={11} />
                        )}
                        Delete all expired
                      </button>
                    </div>

                    <ul className="mt-3 space-y-1.5">
                      {tokensState.expiredTokens.map((token) => {
                        const id = `${token.provider}::${token.base_url}::${token.account_id}`;
                        const isDeleting = tokensState.deletingIds.has(id);
                        const matchedConn = connections.find(
                          (c) =>
                            c.account_id === token.account_id &&
                            c.provider === token.provider
                        );
                        const display =
                          matchedConn?.username ?? token.account_id;
                        return (
                          <li
                            key={id}
                            className="flex items-center justify-between gap-2 text-[11px] px-2 py-1 rounded bg-amber-500/5 border border-amber-500/20"
                          >
                            <span className="font-mono text-amber-900 dark:text-amber-200 truncate">
                              {token.provider} · {display} ·{" "}
                              <span className="opacity-70">
                                {token.base_url}
                              </span>
                            </span>
                            <button
                              type="button"
                              onClick={() => handleDeleteToken(token)}
                              disabled={isDeleting}
                              className="inline-flex items-center gap-1 text-[10px] font-medium px-2 py-0.5 rounded border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 disabled:opacity-40 transition-colors shrink-0"
                              title={`Delete token for ${token.account_id}`}
                            >
                              {isDeleting ? (
                                <Loader2 size={10} className="animate-spin" />
                              ) : (
                                <Trash2 size={10} />
                              )}
                              Delete
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        {/* ═══ GitHub Connection (moved from /integrations) ═══ */}
        <motion.section
          {...FADE_UP}
          transition={{ ...FADE_UP.transition, delay: 0.2 }}
          className="relative p-5 rounded-sm  bg-card shadow-md space-y-5"
        >
          <div className="pointer-events-none absolute top-0 left-0 right-0 h-[2px] rounded-t-md bg-gradient-to-r from-transparent via-card/60 to-transparent" />

          <div className="flex items-center gap-3">
            <div className="p-1">
              <Icon name="github" size={30} />
            </div>
            <div>
              <h3 className="text-md text-black dark:text-white font-semibold font-heading uppercase tracking-wider">
                GitHub Connection
              </h3>
              <p className="text-[11px] text-muted-foreground">
                Manage GitHub authentication and the active connection
              </p>
            </div>
          </div>

          {/* Auth settings panel (managed vs BYOA) */}
          <AuthenticationSettingsPanel
            auth={auth}
            providers={providers}
            connections={connections}
            savingConfigProvider={savingConfigProvider ?? null}
            connectingProvider={connectingProvider ?? null}
            onConfigureByoa={handleOpenConfigure}
            onStartByoaConnect={(p) => setProviderToConnect(p)}
            onDisconnectProvider={handleOpenDisconnect}
            onRefreshProviders={async () => {
              await Promise.resolve(refreshProviders());
            }}
          />

          {/* Provider card grid */}
          <div>
            <div className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground mb-2">
              Providers
            </div>
            {providersLoading && providers.length === 0 ? (
              <div className="flex justify-center py-6">
                <Loader2 size={20} className="animate-spin text-primary" />
              </div>
            ) : providers.length === 0 ? (
              <div className="text-center py-6 text-xs text-muted-foreground bg-card/50 rounded border border-dashed border-border">
                No providers registered.
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                {providers.map((provider) => {
                  const connection = connections.find(
                    (c) => c.provider === provider.provider_id
                  );
                  return (
                    <ProviderConnectionCard
                      key={provider.provider_id}
                      provider={provider}
                      connection={connection}
                      isConnecting={
                        connectingProvider === provider.provider_id
                      }
                      onConnect={() => handleOpenConnect(provider)}
                      onDisconnect={handleOpenDisconnect}
                      onValidate={handleValidateProvider}
                      onConfigure={handleOpenConfigure}
                    />
                  );
                })}
              </div>
            )}
          </div>
        </motion.section>

        {/* ═══ Master switch ═══ */}
        <motion.div
          {...FADE_UP}
          transition={{ ...FADE_UP.transition, delay: 0.25 }}
          className="rounded-sm  bg-gigbg p-5 shadow-sm"
        >
          <div className="flex items-start justify-between gap-4">
            <div className="flex items-start gap-3 flex-1">
              <Settings size={20} className="text-primary shrink-0 mt-0.5" />
              <div>
                <h2 className="text-sm font-semibold text-foreground">
                  {enabled
                    ? "Source Control is Enabled"
                    : "Source Control is Disabled"}
                </h2>
                <p className="mt-1 text-xs text-muted-foreground">
                  {enabled
                    ? "The Source Control side panel, review cards, and all repository features are active."
                    : "The GitBranch icon is hidden from the chat header, the panel is never mounted, and review cards are not rendered."}
                </p>
              </div>
            </div>
            <ToggleSwitch
              checked={enabled}
              onChange={setEnabled}
              ariaLabel="Enable Source Control"
            />
          </div>
        </motion.div>

        {/* ═══ Behavior settings ═══ */}
        <fieldset
          disabled={!enabled}
          className={`border-0 p-0 m-0 min-w-0 transition-opacity ${
            enabled ? "opacity-100" : "opacity-60"
          }`}
        >
          <Section
            icon={<Code2 className="w-4 h-4" />}
            title="Panel Behavior"
            description="Choose how the right-hand panel opens and which mode the Source Control tabs start in."
            delay={0.3}
          >
            <Field label="Default right-hand panel">
              <SegmentedControl
                value={defaultPanelMode}
                onChange={(v) =>
                  setDefaultPanelMode(
                    v as "workspace" | "source-control" | "hidden"
                  )
                }
                options={[
                  { value: "workspace", label: "Workspace" },
                  { value: "source-control", label: "Source Control" },
                  { value: "hidden", label: "Hidden" },
                ]}
              />
            </Field>
            <Field label="Default Source Control mode">
              <SegmentedControl
                value={defaultSourceControlMode}
                onChange={(v) =>
                  setDefaultSourceControlMode(
                    v as "agent" | "manual" | "browse"
                  )
                }
                options={[
                  { value: "agent", label: "Agent" },
                  { value: "manual", label: "Manual" },
                  { value: "browse", label: "Browse" },
                ]}
              />
            </Field>
            <Field label="Open panel automatically on new operation">
              <ToggleSwitch
                checked={autoOpenOnOperation}
                onChange={setAutoOpenOnOperation}
                ariaLabel="Auto-open panel on new operation"
              />
            </Field>
          </Section>

          <Section
            icon={<FileDiff className="w-4 h-4" />}
            title="Diff Viewer"
            description="Control how code changes are rendered."
            delay={0.35}
          >
            <Field label="Diff layout">
              <SegmentedControl
                value={diffViewMode}
                onChange={(v) =>
                  setDiffViewMode(v as "unified" | "split")
                }
                options={[
                  { value: "unified", label: "Unified" },
                  { value: "split", label: "Split" },
                ]}
              />
            </Field>
            <Field
              label="Diff sample lines"
              hint="Higher values show more of the change but load slower."
            >
              <NumberInput
                value={diffSampleLines}
                onChange={setDiffSampleLines}
                min={100}
                max={5000}
                step={100}
                suffix="lines"
              />
            </Field>
          </Section>

          <Section
            icon={<Gauge className="w-4 h-4" />}
            title="Performance"
            description="Tune polling and pagination. The defaults are fine for most users."
            delay={0.4}
          >
            <Field
              label="Polling interval"
              hint="How often to check for operation state changes."
            >
              <NumberInput
                value={pollingIntervalMs}
                onChange={setPollingIntervalMs}
                min={500}
                max={30000}
                step={500}
                suffix="ms"
              />
            </Field>
            <Field
              label="List page size"
              hint="Rows per page in commits, pull requests, and issues."
            >
              <NumberInput
                value={listPageSize}
                onChange={setListPageSize}
                min={10}
                max={100}
                step={10}
                suffix="items"
              />
            </Field>
          </Section>

          <Section
            icon={<RotateCcw className="w-4 h-4" />}
            title="Maintenance"
            description="Reset all settings to their factory defaults."
            delay={0.45}
          >
            <button
              type="button"
              onClick={() => {
                if (
                  window.confirm(
                    "Reset all Source Control settings to their defaults? This includes disabling the subsystem."
                  )
                ) {
                  resetToDefaults();
                }
              }}
              className="inline-flex items-center gap-1.5 text-xs px-3 py-1.5 rounded border border-rose-300 bg-rose-50 text-rose-700 hover:bg-rose-100 disabled:cursor-not-allowed disabled:opacity-50 transition-colors"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              Reset to defaults
            </button>
          </Section>
        </fieldset>

        {/* ═══ Sticky save indicator ═══ */}
        <div className="sticky bottom-0 -mx-4 sm:-mx-6 lg:-mx-8 mt-8 px-4 sm:px-6 lg:px-8 py-3 bg-background/95 backdrop-blur border-t border-border">
          {saving ? (
            <div className="flex items-center gap-2 text-xs font-medium text-primary">
              <Loader2 className="w-4 h-4 animate-spin" />
              Saving to disk…
            </div>
          ) : saveError ? (
            <div className="flex items-center gap-2 text-xs font-medium text-rose-700">
              <AlertCircle className="w-4 h-4" />
              Last save failed. See the banner above for details.
            </div>
          ) : lastSavedLabel ? (
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <Check className="w-4 h-4 text-emerald-600" />
              <span className="font-medium text-foreground">Saved</span>
              <span>·</span>
              <span>{lastSavedLabel}</span>
            </div>
          ) : (
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <Check className="w-4 h-4 text-emerald-600" />
              Changes save automatically to disk.
            </div>
          )}
        </div>
      </main>

      {/* ═══ Dialogs ═══ */}
      <ProviderConnectDialog
        isOpen={!!providerToConnect}
        provider={providerToConnect}
        isConnecting={connectingProvider === providerToConnect?.provider_id}
        onClose={() => setProviderToConnect(null)}
        onConfirm={handleConfirmConnect}
      />

      <DisconnectProviderDialog
        isOpen={!!providerToDisconnect}
        providerName={providerToDisconnect?.display_name || ""}
        isDisconnecting={isDisconnecting}
        onClose={() => setProviderToDisconnect(null)}
        onConfirm={handleConfirmDisconnect}
      />

      <ProviderConfigDialog
        isOpen={!!providerToConfigure}
        provider={providerToConfigure}
        isSaving={savingConfigProvider === providerToConfigure?.provider_id}
        onClose={() => setProviderToConfigure(null)}
        onSave={handleSaveConfig}
        onDelete={handleDeleteConfig}
        existingClientId={
          providerToConfigure?.is_configured ? "••••••••••••••••" : undefined
        }
      />
    </div>
  );
}

// ----------------------------------------------------------------------
// Building blocks
// ----------------------------------------------------------------------

function SummaryCard({
  label,
  value,
  icon,
  accent,
  subtitle,
  delay = 0,
}: {
  label: string;
  value: React.ReactNode;
  icon: React.ReactNode;
  accent: string;
  subtitle: React.ReactNode;
  delay?: number;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.5, delay, ease: [0.16, 1, 0.3, 1] }}
      whileHover={{ y: -4, transition: { duration: 0.2 } }}
      className="group relative p-5 rounded-sm  border border-card bg-card overflow-hidden shadow-sm hover:shadow-md hover:border-primary/30 transition-all"
    >
      <div
        className="absolute top-0 left-0 right-0 h-[1px] opacity-30 group-hover:opacity-100 transition-opacity"
        style={{
          background: `linear-gradient(90deg, transparent 0%, ${accent} 50%, transparent 100%)`,
        }}
      />
      <div
        className="absolute -top-10 -right-10 w-32 h-32 rounded-full opacity-[0.08] group-hover:opacity-[0.15] transition-opacity blur-2xl"
        style={{ backgroundColor: accent }}
      />
      <div className="relative flex items-start justify-between">
        <div className="flex-1 space-y-3 min-w-0">
          <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground block">
            {label}
          </span>
          <div
            className="text-lg lg:text-xl font-bold font-mono tabular-nums truncate"
            style={{ color: accent }}
          >
            {value}
          </div>
          <div
            className="text-[11px] text-muted-foreground truncate"
            title={typeof subtitle === "string" ? subtitle : undefined}
          >
            {subtitle}
          </div>
        </div>
        <div className="p-2.5 rounded-sm shrink-0 ml-2" style={{ color: accent }}>
          {icon}
        </div>
      </div>
    </motion.div>
  );
}

function SaveIndicator({
  state,
  lastSavedAt,
  errorMsg,
}: {
  state: "idle" | "saving" | "error";
  lastSavedAt: number | null;
  errorMsg?: string | null;
}) {
  const label =
    state === "saving"
      ? "Saving…"
      : state === "error"
      ? errorMsg ?? "Save failed"
      : lastSavedAt
      ? "Auto-save on"
      : "Auto-save on";
  const cls =
    state === "saving"
      ? "text-primary border-primary/40 bg-primary/10"
      : state === "error"
      ? "text-rose-600 dark:text-rose-400 border-rose-500/40 bg-rose-500/10"
      : "text-muted-foreground bg-muted/40";
  const icon =
    state === "saving" ? (
      <Loader2 size={11} className="animate-spin" />
    ) : state === "error" ? (
      <AlertCircle size={11} />
    ) : (
      <CheckCircle2 size={11} />
    );
  return (
    <span
      className={`hidden sm:flex items-center gap-1.5 text-[10px] font-mono px-2 py-1 rounded-sm  border border-transparent ${cls}`}
    >
      {icon}
      <span>{label}</span>
    </span>
  );
}

function Section({
  icon,
  title,
  description,
  children,
  delay = 0,
}: {
  icon: React.ReactNode;
  title: string;
  description?: string;
  children: React.ReactNode;
  delay?: number;
}) {
  return (
    <motion.section
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.5, delay, ease: [0.16, 1, 0.3, 1] }}
      className="mt-6 rounded-sm  bg-gigbg shadow-sm overflow-hidden"
    >
      <header className="px-5 py-3 border-b border-border bg-black/5">
        <h2 className="text-sm font-semibold text-foreground flex items-center gap-1.5">
          <span className="text-primary">{icon}</span>
          {title}
        </h2>
        {description && (
          <p className="mt-1 text-xs text-muted-foreground">{description}</p>
        )}
      </header>
      <div className="p-5 space-y-4">{children}</div>
    </motion.section>
  );
}

function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-4 py-1">
      <div className="flex-1 min-w-0">
        <div className="text-xs font-medium text-foreground">{label}</div>
        {hint && (
          <p className="text-[11px] text-muted-foreground mt-0.5">{hint}</p>
        )}
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  );
}

function ToggleSwitch({
  checked,
  onChange,
  ariaLabel,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  ariaLabel: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:cursor-not-allowed ${
        checked ? "bg-peldrun-success" : "border border-gigbg bg-black/20"
      }`}
    >
      <span
        className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
          checked ? "translate-x-6" : "translate-x-1"
        }`}
      />
    </button>
  );
}

function SegmentedControl({
  value,
  onChange,
  options,
}: {
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <div className="inline-flex rounded-sm  bg-muted p-0.5">
      {options.map((opt) => (
        <button
          key={opt.value}
          type="button"
          onClick={() => onChange(opt.value)}
          className={`px-2.5 py-1 text-[11px] font-medium rounded transition-colors disabled:cursor-not-allowed ${
            value === opt.value
              ? "bg-background text-foreground shadow-sm"
              : "text-muted-foreground hover:text-foreground"
          }`}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}

function NumberInput({
  value,
  onChange,
  min,
  max,
  step,
  suffix,
}: {
  value: number;
  onChange: (v: number) => void;
  min: number;
  max: number;
  step: number;
  suffix: string;
}) {
  return (
    <div className="flex items-center gap-1">
      <input
        type="number"
        value={value}
        min={min}
        max={max}
        step={step}
        onChange={(e) => {
          const parsed = Number(e.target.value);
          if (!Number.isNaN(parsed)) onChange(parsed);
        }}
        className="w-20 text-xs px-2 py-1 rounded border border-border bg-background focus:outline-none focus:ring-1 focus:ring-primary text-right font-mono disabled:cursor-not-allowed disabled:opacity-60"
      />
      <span className="text-[11px] text-muted-foreground">{suffix}</span>
    </div>
  );
}
