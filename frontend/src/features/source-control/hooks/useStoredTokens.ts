// frontend/src/features/source-control/hooks/useStoredTokens.ts

"use client";

/**
 * React hook that surfaces the stored OAuth tokens for the Source
 * Control subsystem.
 *
 * The backend already filters out expired tokens when selecting an
 * account to use (see `pick_valid_account` in token_service.py),
 * so the API never fails because of a stale token. But the USER
 * still has no way to see the accumulated stale entries or clean
 * them up. This hook fills that gap:
 *
 *     - `tokens`             — every stored identity, valid + expired.
 *     - `expiredTokens`      — just the expired ones (convenience).
 *     - `validTokens`        — just the valid ones (convenience).
 *     - `deleteToken(t)`     — delete ONE identity by full triple.
 *     - `deleteAllExpired()` — delete every expired identity.
 *     - `refresh()`          — reload from the backend.
 *
 * The hook talks to the backend directly via `fetch` rather than
 * going through `sourceControlClient` because the two endpoints
 * (`GET /auth/tokens`, `DELETE /auth/tokens/...`) are specific to
 * this hook and do not have a natural place in the generic
 * client. If the client grows methods for other callers later,
 * those methods can replace the raw fetches without changing the
 * hook's public API.
 */

import { useCallback, useEffect, useMemo, useState } from "react";

/** One stored OAuth token identity (no token value). */
export interface StoredToken {
  provider: string;
  account_id: string;
  base_url: string;
  /** ISO-8601 timestamp, or null when the provider does not
   *  issue expiring tokens. */
  expires_at: string | null;
  /** True when `expires_at` is in the past at fetch time. */
  is_expired: boolean;
  has_refresh_token: boolean;
}

const ENDPOINT = "/api/source-control/auth/tokens";

/** Composite key used for per-token delete-in-progress tracking. */
function tokenKey(t: StoredToken): string {
  return `${t.provider}::${t.base_url}::${t.account_id}`;
}

export interface UseStoredTokensResult {
  tokens: StoredToken[];
  expiredTokens: StoredToken[];
  validTokens: StoredToken[];
  isLoading: boolean;
  error: string | null;
  /** IDs of tokens currently being deleted. The UI can disable
   *  the per-token Delete button when its key is present here. */
  deletingIds: Set<string>;
  /** True while `deleteAllExpired` is in flight. */
  deletingAll: boolean;
  refresh: () => Promise<void>;
  deleteToken: (token: StoredToken) => Promise<void>;
  deleteAllExpired: () => Promise<void>;
}

export function useStoredTokens(): UseStoredTokensResult {
  const [tokens, setTokens] = useState<StoredToken[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deletingIds, setDeletingIds] = useState<Set<string>>(new Set());
  const [deletingAll, setDeletingAll] = useState(false);

  const refresh = useCallback(async () => {
    setIsLoading(true);
    setError(null);
    try {
      const res = await fetch(ENDPOINT, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data: StoredToken[] = await res.json();
      // Defensive sort so the UI never depends on backend order.
      data.sort((a, b) => {
        if (a.provider !== b.provider) return a.provider < b.provider ? -1 : 1;
        if (a.base_url !== b.base_url) return a.base_url < b.base_url ? -1 : 1;
        return a.account_id < b.account_id ? -1 : 1;
      });
      setTokens(data);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to load stored tokens."
      );
    } finally {
      setIsLoading(false);
    }
  }, []);

  const deleteToken = useCallback(
    async (token: StoredToken) => {
      const id = tokenKey(token);
      setDeletingIds((prev) => {
        const next = new Set(prev);
        next.add(id);
        return next;
      });
      try {
        const params = new URLSearchParams({ base_url: token.base_url });
        const res = await fetch(
          `${ENDPOINT}/${encodeURIComponent(
            token.provider
          )}/${encodeURIComponent(token.account_id)}?${params.toString()}`,
          { method: "DELETE" }
        );
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        // Optimistic local removal so the UI updates instantly;
        // the subsequent `refresh` reconciles with the backend.
        setTokens((prev) =>
          prev.filter((t) => tokenKey(t) !== tokenKey(token))
        );
      } finally {
        setDeletingIds((prev) => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
      }
    },
    []
  );

  const deleteAllExpired = useCallback(async () => {
    const expired = tokens.filter((t) => t.is_expired);
    if (expired.length === 0) return;
    setDeletingAll(true);
    try {
      // Sequential rather than parallel: the vault has a single
      // lock and each delete triggers a full index rewrite. The
      // operations are fast enough (~ms each) that the user does
      // not perceive a delay, and sequential deletes avoid any
      // risk of interleaved index writes.
      for (const token of expired) {
        try {
          await deleteToken(token);
        } catch {
          // Keep going: one failed delete should not abort the
          // remaining ones. The final refresh will reconcile.
        }
      }
      await refresh();
    } finally {
      setDeletingAll(false);
    }
  }, [tokens, deleteToken, refresh]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const expiredTokens = useMemo(
    () => tokens.filter((t) => t.is_expired),
    [tokens]
  );
  const validTokens = useMemo(
    () => tokens.filter((t) => !t.is_expired),
    [tokens]
  );

  return {
    tokens,
    expiredTokens,
    validTokens,
    isLoading,
    error,
    deletingIds,
    deletingAll,
    refresh,
    deleteToken,
    deleteAllExpired,
  };
}
