// frontend/src/components/chat/sandbox-override-control.tsx
//
// Per-chat Docker sandbox override control.
//
// Rendered inside `chat-sub-header.tsx` (Zone 3 — the utility
// zone). The user can toggle it on to use Docker isolation for the
// current chat, overriding the global `config.toml [sandbox]`
// section without affecting other chats.
//
// The current value is persisted to localStorage via
// `sandbox-override-storage.ts`. The composer reads it through
// `getSandboxOverrideForRequest()` when building the run-creation
// request body.

"use client";

import React, { useState, useEffect } from "react";
import { Box, ChevronDown } from "lucide-react";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  SandboxOverride,
  DEFAULT_SANDBOX_OVERRIDE,
  loadSandboxOverride,
  saveSandboxOverride,
} from "@/lib/sandbox-override-storage";

export function SandboxOverrideControl() {
  const [override, setOverride] = useState<SandboxOverride>(
    DEFAULT_SANDBOX_OVERRIDE
  );
  const [open, setOpen] = useState(false);

  // Hydrate from localStorage on mount. Reading localStorage in a
  // `useEffect` (not during render) prevents SSR hydration mismatch.
  useEffect(() => {
    setOverride(loadSandboxOverride());
  }, []);

  const updateOverride = (patch: Partial<SandboxOverride>) => {
    setOverride((prev) => {
      const next = { ...prev, ...patch };
      saveSandboxOverride(next);
      return next;
    });
  };

  const isEnabled = override.enabled;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className={[
            "inline-flex items-center gap-1.5 h-7 px-2.5 text-xs font-medium rounded-md border transition-all cursor-pointer shrink-0",
            isEnabled
              ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-500 hover:bg-emerald-500/20"
              : "border-border bg-card text-muted-foreground hover:bg-muted hover:text-foreground",
          ].join(" ")}
          title={
            isEnabled
              ? "Docker sandbox override active for this chat"
              : "Sandbox override (uses global setting)"
          }
          aria-label="Sandbox override control"
        >
          <Box size={13} />
          <span>Sandbox</span>
          <ChevronDown size={11} />
        </button>
      </PopoverTrigger>

      <PopoverContent
        side="bottom"
        align="end"
        sideOffset={6}
        className="w-80 p-0 overflow-hidden"
      >
        <div className="flex items-center justify-between px-3 py-2 border-b border-border bg-muted/40">
          <div className="flex items-center gap-2">
            <Box size={13} className="text-primary" />
            <span className="text-xs font-semibold text-foreground">
              Sandbox Override
            </span>
          </div>
          <span className="text-[10px] text-muted-foreground">
            this chat only
          </span>
        </div>

        <div className="px-3 py-2.5 border-b border-border/60">
          <label className="flex items-start gap-3 cursor-pointer">
            <input
              type="checkbox"
              checked={override.enabled}
              onChange={(e) => updateOverride({ enabled: e.target.checked })}
              className="mt-0.5 rounded border-border text-primary focus:ring-primary h-4 w-4"
            />
            <div className="flex-1">
              <span className="text-xs text-foreground font-medium block">
                Override sandbox for this chat
              </span>
              <span className="text-[10px] text-muted-foreground">
                Overrides the global sandbox setting for this chat.
                Requires Docker Desktop to be running.
              </span>
            </div>
          </label>
        </div>

        {override.enabled && (
          <>
            <div className="px-3 py-2.5 space-y-2.5 border-b border-border/60">
              <div>
                <label className="text-[10px] font-medium text-muted-foreground block mb-1">
                  Docker Image
                </label>
                <input
                  type="text"
                  value={override.image}
                  onChange={(e) => updateOverride({ image: e.target.value })}
                  className="w-full bg-background border border-border rounded px-2 py-1 text-[11px] font-mono"
                />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="text-[10px] font-medium text-muted-foreground block mb-1">
                    Memory
                  </label>
                  <input
                    type="text"
                    value={override.memory_limit}
                    onChange={(e) =>
                      updateOverride({ memory_limit: e.target.value })
                    }
                    className="w-full bg-background border border-border rounded px-2 py-1 text-[11px] font-mono"
                  />
                </div>
                <div>
                  <label className="text-[10px] font-medium text-muted-foreground block mb-1">
                    CPU
                  </label>
                  <input
                    type="number"
                    step="0.5"
                    value={override.cpu_limit}
                    onChange={(e) =>
                      updateOverride({
                        cpu_limit: parseFloat(e.target.value) || 1.0,
                      })
                    }
                    className="w-full bg-background border border-border rounded px-2 py-1 text-[11px] font-mono"
                  />
                </div>
              </div>
              <div>
                <label className="text-[10px] font-medium text-muted-foreground block mb-1">
                  Timeout (seconds)
                </label>
                <input
                  type="number"
                  value={override.timeout}
                  onChange={(e) =>
                    updateOverride({
                      timeout: parseInt(e.target.value, 10) || 300,
                    })
                  }
                  className="w-full bg-background border border-border rounded px-2 py-1 text-[11px] font-mono"
                />
              </div>
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={override.network_enabled}
                  onChange={(e) =>
                    updateOverride({ network_enabled: e.target.checked })
                  }
                  className="rounded border-border h-3.5 w-3.5"
                />
                <span className="text-[11px] text-foreground">
                  Allow outbound network
                </span>
              </label>
            </div>

            <div className="px-3 py-2 bg-muted/20">
              <p className="text-[10px] text-muted-foreground leading-relaxed">
                Other chats still use the global sandbox setting.
                Uncheck to revert this chat to the global config.
              </p>
            </div>
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}

export default SandboxOverrideControl;
