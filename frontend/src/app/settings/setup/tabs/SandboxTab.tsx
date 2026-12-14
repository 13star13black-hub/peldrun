"use client";

import React from "react";
import { Box, ShieldAlert, ShieldCheck } from "lucide-react";

interface SandboxTabProps {
  config: any;
  setConfig: React.Dispatch<React.SetStateAction<any>>;
}

export function SandboxTab({ config, setConfig }: SandboxTabProps) {
  const useSandbox = Boolean(config.sandbox?.use_sandbox);

  const updateSandbox = (patch: Record<string, any>) => {
    setConfig((prev: any) => ({
      ...prev,
      sandbox: { ...prev.sandbox, ...patch },
    }));
  };

  return (
    <div className="llm-tab w-full space-y-6 max-auto font-sans pb-6">
      <div className="border-b border-border w-full pb-4 pt-4 bg-custom">
        <div className="flex items-center gap-2 pr-4 pl-4">
          <Box size={16} className="text-primary" />
          <h2 className="text-sm font-semibold font-heading text-foreground uppercase tracking-wide">
            Execution Sandboxing
          </h2>
        </div>
        <p className="text-xs text-muted-foreground mt-0.5 pr-4 pl-4">
          Local Docker containers provide kernel-level isolation for code execution.
        </p>
      </div>

      <div className="w-full max-w-7xl space-y-6 pt-8 m-auto">
        {/* Security posture banner */}
        {!useSandbox ? (
          <div className="p-4 rounded-md border border-amber-500/40 bg-amber-500/10 flex items-start gap-3">
            <ShieldAlert size={18} className="text-black shrink-0 mt-0.5" />
            <div className="space-y-1">
              <p className="text-xs font-semibold text-amber-900">
                Application-level isolation only
              </p>
              <p className="text-[11px] text-slate-950 leading-relaxed">
                Kernel-level isolation is disabled. The agent runs commands
                as your user account. Python and Node sandbox guards block
                common escape paths (path traversal, subprocess, inline code),
                but they are not a security boundary against a determined
                attacker. <strong>Enable Docker Sandbox for production use.</strong>
              </p>
            </div>
          </div>
        ) : (
          <div className="p-4 rounded-md border border-emerald-500/40 bg-emerald-300/10 flex items-start gap-3">
            <ShieldCheck size={18} className="text-emerald-950 shrink-0 mt-0.5" />
            <div className="space-y-1">
              <p className="text-xs font-semibold text-salt-950">
                Kernel-level isolation enabled
              </p>
              <p className="text-[11px] text-black leading-relaxed">
                Commands execute inside an isolated Docker container with
                restricted capabilities, read-only root filesystem, and
                process/memory limits. Requires Docker Desktop to be
                installed and running.
              </p>
            </div>
          </div>
        )}

        {/* Docker Sandbox Card */}
        <div className="p-5 rounded-md border border-border bg-card space-y-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-foreground uppercase tracking-wider block">
              Local Docker Sandbox
            </span>
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={useSandbox}
                onChange={(e) => updateSandbox({ use_sandbox: e.target.checked })}
                className="rounded border-border text-primary focus:ring-primary h-4 w-4"
              />
              <span className="text-xs text-foreground font-medium">
                Enable Docker Sandbox
              </span>
            </label>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="text-[11px] font-medium text-muted-foreground block mb-1">
                Docker Image
              </label>
              <input
                type="text"
                value={config.sandbox.image}
                onChange={(e) => updateSandbox({ image: e.target.value })}
                className="w-full bg-background border border-border rounded-md px-3 py-1.5 text-xs text-foreground shadow-peldrun-xs font-mono"
              />
            </div>
            <div>
              <label className="text-[11px] font-medium text-muted-foreground block mb-1">
                Memory Limit
              </label>
              <input
                type="text"
                value={config.sandbox.memory_limit}
                onChange={(e) => updateSandbox({ memory_limit: e.target.value })}
                placeholder="1g or 2g"
                className="w-full bg-background border border-border rounded-md px-3 py-1.5 text-xs text-foreground shadow-peldrun-xs font-mono"
              />
            </div>
            <div>
              <label className="text-[11px] font-medium text-muted-foreground block mb-1">
                CPU Cores Limit
              </label>
              <input
                type="number"
                step="0.5"
                value={config.sandbox.cpu_limit || 2.0}
                onChange={(e) => updateSandbox({ cpu_limit: parseFloat(e.target.value) || 2.0 })}
                className="w-full bg-background border border-border rounded-md px-3 py-1.5 text-xs text-foreground shadow-peldrun-xs font-mono"
              />
            </div>
            <div>
              <label className="text-[11px] font-medium text-muted-foreground block mb-1">
                Timeout (seconds)
              </label>
              <input
                type="number"
                value={config.sandbox.timeout || 300}
                onChange={(e) => updateSandbox({ timeout: parseInt(e.target.value, 10) || 300 })}
                className="w-full bg-background border border-border rounded-md px-3 py-1.5 text-xs text-foreground shadow-peldrun-xs font-mono"
              />
            </div>
          </div>

          <div className="pt-2 border-t border-border/60">
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={config.sandbox.network_enabled}
                onChange={(e) => updateSandbox({ network_enabled: e.target.checked })}
                className="rounded border-border text-primary focus:ring-primary h-4 w-4"
              />
              <span className="text-xs text-foreground font-medium">
                Enable Outbound Network Access inside Sandbox
              </span>
            </label>
          </div>
        </div>

        {/* Security Hardening Card — only visible when sandbox is enabled */}
        {useSandbox && (
          <div className="p-5 rounded-md border border-border bg-card space-y-4 shadow-sm">
            <div className="flex items-center justify-between border-b border-border/60 pb-3">
              <span className="text-xs font-semibold text-foreground uppercase tracking-wider block">
                Container Hardening
              </span>
              <span className="text-[10px] text-muted-foreground font-mono">
                defaults are safe for production
              </span>
            </div>

            <div className="space-y-3">
              <label className="flex items-start gap-3 cursor-pointer">
                <input
                  type="checkbox"
                  checked={config.sandbox.read_only_root !== false}
                  onChange={(e) => updateSandbox({ read_only_root: e.target.checked })}
                  className="mt-0.5 rounded border-border text-primary focus:ring-primary h-4 w-4"
                />
                <div className="flex-1">
                  <span className="text-xs text-foreground font-medium block">
                    Read-only root filesystem
                  </span>
                  <span className="text-[11px] text-muted-foreground">
                    Container root is read-only. Only /tmp and /workspace are writable.
                  </span>
                </div>
              </label>

              <label className="flex items-start gap-3 cursor-pointer">
                <input
                  type="checkbox"
                  checked={config.sandbox.cap_drop_all !== false}
                  onChange={(e) => updateSandbox({ cap_drop_all: e.target.checked })}
                  className="mt-0.5 rounded border-border text-primary focus:ring-primary h-4 w-4"
                />
                <div className="flex-1">
                  <span className="text-xs text-foreground font-medium block">
                    Drop all Linux capabilities
                  </span>
                  <span className="text-[11px] text-muted-foreground">
                    Removes NET_ADMIN, SYS_ADMIN, and other capabilities. Prevents container escape.
                  </span>
                </div>
              </label>

              <label className="flex items-start gap-3 cursor-pointer">
                <input
                  type="checkbox"
                  checked={config.sandbox.no_new_privileges !== false}
                  onChange={(e) => updateSandbox({ no_new_privileges: e.target.checked })}
                  className="mt-0.5 rounded border-border text-primary focus:ring-primary h-4 w-4"
                />
                <div className="flex-1">
                  <span className="text-xs text-foreground font-medium block">
                    No new privileges
                  </span>
                  <span className="text-[11px] text-muted-foreground">
                    Blocks setuid/setgid privilege escalation inside the container.
                  </span>
                </div>
              </label>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3 border-t border-border/60">
              <div>
                <label className="text-[11px] font-medium text-muted-foreground block mb-1">
                  PIDs Limit
                </label>
                <input
                  type="number"
                  min={10}
                  value={config.sandbox.pids_limit ?? 200}
                  onChange={(e) => updateSandbox({ pids_limit: parseInt(e.target.value, 10) || 200 })}
                  className="w-full bg-background border border-border rounded-md px-3 py-1.5 text-xs text-foreground shadow-peldrun-xs font-mono"
                />
                <p className="text-[10px] text-muted-foreground mt-1">
                  Maximum concurrent processes. Prevents fork bombs.
                </p>
              </div>
              <div>
                <label className="text-[11px] font-medium text-muted-foreground block mb-1">
                  Run as User (UID:GID)
                </label>
                <input
                  type="text"
                  value={config.sandbox.run_as_user || ""}
                  onChange={(e) => updateSandbox({ run_as_user: e.target.value.trim() || null })}
                  placeholder="1000:1000 (leave empty to use image default)"
                  className="w-full bg-background border border-border rounded-md px-3 py-1.5 text-xs text-foreground shadow-peldrun-xs font-mono"
                />
                <p className="text-[10px] text-muted-foreground mt-1">
                  Requires the image to have that user. For untrusted code, use a custom image with a non-root user.
                </p>
              </div>
            </div>

            <div className="pt-3 border-t border-border/60">
              <p className="text-[11px] text-amber-500/80 leading-relaxed">
                ⚠ Disabling these hardening options weakens container isolation.
                Only adjust if you understand the security trade-offs.
              </p>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
