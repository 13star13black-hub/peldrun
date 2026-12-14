// frontend/src/lib/sandbox-override-storage.ts
//
// localStorage persistence for the per-chat sandbox override.
//
// Follows the same pattern as `omweb_active_llm_override`:
//   - Component reads/writes localStorage
//   - Composer reads the current value when submitting
//
// The value flows into `req.peldrun_sandbox` on the run-creation
// request, which the backend's `_resolve_sandbox_config` uses with
// precedence over `config.toml [sandbox]`.

const STORAGE_KEY = "omweb_sandbox_override";

export interface SandboxOverride {
  enabled: boolean;
  image: string;
  memory_limit: string;
  cpu_limit: number;
  timeout: number;
  network_enabled: boolean;
  read_only_root: boolean;
  cap_drop_all: boolean;
  no_new_privileges: boolean;
  pids_limit: number;
  run_as_user: string | null;
}

export const DEFAULT_SANDBOX_OVERRIDE: SandboxOverride = {
  enabled: false,
  image: "python:3.12-slim",
  memory_limit: "2g",
  cpu_limit: 1.0,
  timeout: 300,
  network_enabled: false,
  read_only_root: true,
  cap_drop_all: true,
  no_new_privileges: true,
  pids_limit: 200,
  run_as_user: null,
};

export function loadSandboxOverride(): SandboxOverride {
  if (typeof window === "undefined") {
    return { ...DEFAULT_SANDBOX_OVERRIDE };
  }
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_SANDBOX_OVERRIDE };
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object") {
      return { ...DEFAULT_SANDBOX_OVERRIDE, ...parsed };
    }
  } catch {
    // corrupt storage — fall through to default
  }
  return { ...DEFAULT_SANDBOX_OVERRIDE };
}

export function saveSandboxOverride(override: SandboxOverride): void {
  if (typeof window === "undefined") return;
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(override));
    window.dispatchEvent(
      new CustomEvent("omweb:sandbox-override", { detail: override })
    );
  } catch {
    // quota exceeded / disabled storage — ignore
  }
}

/**
 * Returns the payload for `req.peldrun_sandbox`, or null if no
 * override is enabled.
 *
 * The composer (or whoever builds the run-creation request body)
 * should call this and pass the result as `peldrun_sandbox` in the
 * request body. A `null` return means "no override, use backend's
 * config.toml setting".
 */
export function getSandboxOverrideForRequest(): Record<string, any> | null {
  const override = loadSandboxOverride();
  if (!override.enabled) return null;
  return {
    use_sandbox: true,
    image: override.image,
    memory_limit: override.memory_limit,
    cpu_limit: override.cpu_limit,
    timeout: override.timeout,
    network_enabled: override.network_enabled,
    read_only_root: override.read_only_root,
    cap_drop_all: override.cap_drop_all,
    no_new_privileges: override.no_new_privileges,
    pids_limit: override.pids_limit,
    run_as_user: override.run_as_user,
  };
}
