// src/features/memory/components/SimilarMemoriesPanel.tsx

/**
 * A "similar memories" preview, for the chat composer.
 *
 * Watches a live `query` prop (typically the user's current
 * message draft), debounces it, calls `POST /api/memory/search`
 * against the active scope, and renders the top candidates so
 * the user can see what the model will "remember" before
 * sending.
 *
 * UX contract
 * -----------
 *
 *   * Empty / short query (`< SEARCH_MIN_QUERY_LENGTH`): the
 *     panel is hidden entirely -- no empty state, no skeleton,
 *     no wasted request.
 *
 *   * Loading: a subtle inline "checking..." pill, no layout
 *     shift (the panel is height-stable at the pill level).
 *
 *   * Results: up to 3 entries, each one line with a truncated
 *     snippet. The panel is a HINT, not a full view -- clicking
 *     a candidate is deliberately NOT wired up, because acting
 *     on the entry belongs to a different surface (the browse
 *     page or the memory detail page).
 *
 *   * Empty results: a muted "no similar memories" line.
 *
 *   * Budget signal: when `dropped_for_budget > 0`, the panel
 *     appends "N memories omitted for size" in muted text --
 *     the same signal the spec requires in the usage dashboard
 *     (§1.4), surfaced at the point where it matters.
 *
 * Debouncing
 * ----------
 *
 * The panel does NOT debounce internally -- the parent owns
 * the input and passes a stable `query`. The panel debounces
 * locally via `useEffect`, using `SEARCH_DEBOUNCE_MS` from
 * `lib/constants`. Callers that already debounce (e.g. the
 * composer's rich editor) can pass `debounce={false}` to skip
 * the extra delay.
 */

'use client';

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Sparkles, X } from 'lucide-react';
// Animation: `motion` (the 2024 rename of framer-motion). If your
// project still imports from `framer-motion`, change the specifier
// below to `'framer-motion'` — the API is byte-identical.
import { AnimatePresence, motion } from 'motion/react';
import NeuralLoader from '@/components/NeuralLoader';

import type { MemoryScope } from '../types/enums';
import type { MemoryEntry } from '../types/entry';
import {
  SEARCH_DEBOUNCE_MS,
  SEARCH_MIN_QUERY_LENGTH,
} from '../lib/constants';
import { useSearchMemories } from '../api/mutations';
import { cn } from '../lib/cn';
import { SearchModeBadge } from './SearchModeBadge';

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

export interface SimilarMemoriesPanelProps {
  /** The current query text (typically the composer's draft). */
  query: string;

  /**
   * Contextual scope: the chat this composer belongs to.
   *
   * When provided (and `scope` is NOT), the backend resolves the
   * full set of relevant scopes for this chat -- user:default,
   * the owning project (if any), and this chat -- and searches
   * all of them. This is the correct mode for the composer:
   * the user wants their personal memories to surface here, not
   * just the ones stored in this specific chat.
   */
  chat_id?: string;

  /**
   * Contextual scope: the project this composer belongs to.
   * Meaningful only when `chat_id` is absent (or in addition to
   * it -- the backend unions the two).
   */
  project_id?: string;

  /**
   * Explicit scope: search ONLY this scope.
   *
   * Use when the caller wants to check "does a similar entry
   * already exist IN THIS SCOPE?" -- e.g. an entry editor
   * previewing potential duplicates before saving. Different
   * from the contextual mode above, which intentionally widens
   * the search to user + project + chat.
   */
  scope?: { scope_type: MemoryScope; scope_id: string };

  /**
   * Contextual: the user id whose personal memories should be
   * included. `"default"` in the current single-user backend.
   * Only consulted when `scope` is NOT provided.
   */
  user_id?: string;

  /** Maximum results to show. Defaults to 3. */
  limit?: number;

  /**
   * Whether to apply internal debouncing. Defaults to `true`.
   * Set to `false` when the caller already debounces.
   */
  debounce?: boolean;

  /**
   * When `true`, the panel renders as a small NeuralLoader icon
   * (a rotating brain) by DEFAULT, and expands into the full
   * panel on click. The expanded panel shows an X button that
   * collapses it back to the icon.
   *
   * Why this exists
   * ---------------
   * In the composer, the panel ate vertical space even when the
   * user was not looking at it — pushing the editor down and
   * making the empty-draft state feel crowded. Collapsing to a
   * small icon keeps the feature discoverable (the user sees a
   * memory preview is available) without paying the space cost
   * until they actually ask for it.
   *
   * Defaults to `false` — existing consumers (browse page,
   * entry editor) see NO change.
   */
  collapsible?: boolean;

  className?: string;
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function SimilarMemoriesPanel({
  query,
  scope,
  chat_id,
  project_id,
  user_id,
  limit = 3,
  debounce = true,
  collapsible = false,
  className,
}: SimilarMemoriesPanelProps) {
  const { t } = useTranslation('memory');
  const searchMutation = useSearchMemories();
  const [debounced, setDebounced] = useState(query);
  // Collapsed by default ONLY when the caller opted in. Non-
  // collapsible consumers start expanded — their behavior is
  // unchanged. The `expanded` flag is purely presentational:
  // it controls whether the icon or the panel is rendered,
  // not whether the search runs (which is driven by `query`).
  const [expanded, setExpanded] = useState(!collapsible);

  // [VISIBILITY] Whether the last COMPLETED search produced
  // results. Drives visibility for BOTH modes:
  //
  //   * collapsible     -> show the icon ONLY when there is
  //                        something to expand into.
  //   * non-collapsible -> kept as an EXTERNAL hint; the legacy
  //                        empty-state ("no similar memories")
  //                        is still rendered when the query is
  //                        long enough but matched nothing, to
  //                        preserve the entry editor's contract.
  //
  // Reads `mutation.data` DIRECTLY (not the derived `results`)
  // so a follow-up search does not flash the icon off between
  // the moment the user typed and the moment the new response
  // arrives — the previous result set is still the best
  // evidence we have while the next request is in flight.
  const hasAnyResults =
    (searchMutation.data?.results ?? []).length > 0;

  // [COLOR] Reflect the retrieval strategy that produced the
  // last result set.
  //
  // The backend emits COMPOUND mode strings -- verified against
  // production traffic: `'hybrid+rerank'`, not just `'hybrid'`.
  // A strict `===` comparison against `'hybrid'` therefore
  // falls through to the sky fallback every time, hiding the
  // distinction the color is meant to convey.
  //
  // We split on `+` and compare the BASE mode only, which
  // preserves the color for every current variant AND for any
  // future ones (`'vector+rerank'`, `'fts+rerank'`, ...). The
  // rerank suffix is intentionally IGNORED for color: rerank is
  // a refinement on top of a mode, not a different family.
  //
  // Palette (matches the published spec):
  //
  //   * hybrid*  -> violet #76c618 (FTS + vector fused)
  //   * vector*  -> purple #a855f7 (semantic-only)
  //   * anything else (fts*, undefined) -> sky #0ea5e9
  //     (keyword; the default memory accent already used by
  //      the Agentic button, so an FTS-only deployment reads
  //      as "the memory feature" and any other mode visibly
  //      stands out)
  const rawSearchMode = searchMutation.data?.search_mode;
  const normalizedSearchMode = (
    typeof rawSearchMode === 'string' ? rawSearchMode : ''
  ).toLowerCase();
  // `'hybrid+rerank'` -> `'hybrid'`; `'hybrid'` -> `'hybrid'`;
  // `undefined` -> `''` (falls through to sky).
  const baseSearchMode = normalizedSearchMode.split('+')[0];

  const brainColor =
    baseSearchMode === 'hybrid'
      ? '#76c618'
      : baseSearchMode === 'vector'
        ? '#a855f7'
        : '#000';

  

  // Spring used by every motion element so the collapsed icon,
  // the expanded panel, and the collapse button all feel like
  // the SAME control. Stiff + well-damped: responsive without
  // overshoot, which suits a control that sits above the editor.
  const spring = {
    type: 'spring' as const,
    stiffness: 380,
    damping: 28,
    mass: 0.6,
  };

  // ---- Debounce ------------------------------------------------
  useEffect(() => {
    if (!debounce) {
      setDebounced(query);
      return undefined;
    }
    const handle = setTimeout(() => setDebounced(query), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(handle);
  }, [query, debounce]);


  // ---- Fire search ---------------------------------------------
  useEffect(() => {
    // Below the minimum length there is nothing meaningful to
    // preview. Reset the mutation so results from a PREVIOUS
    // query never linger under a new, too-short draft.
    if (debounced.trim().length < SEARCH_MIN_QUERY_LENGTH) {
      searchMutation.reset();
      return;
    }

    // Build the request body based on the mode the caller chose.
    //
    //   * `scope` provided     -> explicit single-scope search.
    //   * otherwise            -> contextual (backend unions user
    //                             + project + chat automatically).
    //
    // Mixing the two would be ambiguous -- the backend prefers
    // explicit when both are present -- so we pick one mode and
    // stick with it.
    const body: Parameters<typeof searchMutation.mutate>[0] = {
      query: debounced,
      limit,
    };

    let hasTarget = false;

    if (scope) {
      body.scope_type = scope.scope_type;
      body.scope_id = scope.scope_id;
      hasTarget = true;
    } else {
      if (chat_id) {
        body.chat_id = chat_id;
        hasTarget = true;
      }
      if (project_id) {
        body.project_id = project_id;
        hasTarget = true;
      }
      if (user_id) {
        body.user_id = user_id;
        hasTarget = true;
      }
    }


    // No target -> nothing to search against. The parent should
    // gate rendering in this case, but the guard makes the
    // component safe if used without one. Reset so stale results
    // from a previous target never render under the new one.
    if (!hasTarget) {
      searchMutation.reset();
      return;
    }
    searchMutation.mutate(body);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debounced, scope, chat_id, project_id, user_id, limit]);

  // ---- Derived state ------------------------------------------
  const trimmed = debounced.trim();
  const belowMinLength = trimmed.length < SEARCH_MIN_QUERY_LENGTH;

  const isPending = searchMutation.isPending;
  // Results belong to the query that produced them. While the
  // debounced draft differs from the last dispatched query, or a
  // new search is still in flight, the cached data is STALE --
  // hide it instead of mislabeling old memories as matches for
  // what the user is typing right now.
  const isStale = searchMutation.variables?.query !== debounced;
  const data = searchMutation.data;
  const results: MemoryEntry[] =
    !isPending && !isStale ? (data?.results ?? []) : [];
  const dropped =
    !isPending && !isStale ? (data?.dropped_for_budget ?? 0) : 0;
  const searchMode = isStale ? undefined : data?.search_mode;

  // ---- Visibility gate ----------------------------------------
  //
  // The whole component is hidden when there is nothing worth
  // showing. Two distinct rules, one per mode:
  //
  //   * collapsible     -> hide unless the last completed search
  //                        returned results. This is the product
  //                        requirement: the icon must NOT stand
  //                        in for "there might be memories here"
  //                        — it appears only when there IS
  //                        something to expand into.
  //   * non-collapsible -> preserve the historical "hide below
  //                        min length" behavior. Existing
  //                        consumers (browse page, entry editor)
  //                        keep their empty-state panel.
  if (collapsible && !hasAnyResults) {
    return null;
  }
  if (!collapsible && belowMinLength) {
    return null;
  }

  // ---- Collapsed icon -----------------------------------------
  //
  // Rendered ONLY in the collapsible mode, and only when
  // `hasAnyResults` is true (see the gate above). Motion animates
  // its entry (scale + fade on mount) so it "pops in" the moment
  // the first result arrives, and toggling expand/collapse
  // animates the swap via `AnimatePresence`.
  if (collapsible && !expanded) {
    return (
      <AnimatePresence mode="wait" initial={false}>
        <motion.button
          key="collapsed-icon"
          type="button"
          onClick={() => setExpanded(true)}
          className={cn(
            'inline-flex items-center justify-center rounded-full p-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground',
            className,
          )}
          title={t('entry.similar.title')}
          aria-label={t('entry.similar.title')}
          initial={{ scale: 0.4, opacity: 0 }}
          animate={{ scale: 1, opacity: 1 }}
          exit={{ scale: 0.4, opacity: 0 }}
          whileHover={{ scale: 1.12 }}
          whileTap={{ scale: 0.94 }}
          transition={spring}
        >
          <NeuralLoader size={22} speed={10} color={brainColor} />
        </motion.button>
      </AnimatePresence>
    );
  }

  // ---- Expanded panel -----------------------------------------
  //
  // Motion handles both the mount animation (when the icon was
  // toggled to expanded) and per-item staggered entry, so the
  // result list builds top-to-bottom instead of slamming in.
  return (
    <AnimatePresence mode="wait" initial={false}>
      <motion.div
        key="expanded-panel"
        className={cn(
          'overflow-hidden rounded-md border border-border bg-muted/40 px-2.5 py-2 text-[11px]',
          className,
        )}
        aria-label={t('entry.similar.title')}
        initial={{ opacity: 0, y: -4, scale: 0.98 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        exit={{ opacity: 0, y: -4, scale: 0.98 }}
        transition={spring}
      >
        {/* Header */}
        <div className="mb-1 flex items-center gap-1 text-muted-foreground">
          <Sparkles size={10} aria-hidden="true" />
          <span className="font-medium">{t('entry.similar.title')}</span>
          {isPending && (
            <span className="ms-1 inline-flex items-center gap-1 opacity-70">
              <span
                aria-hidden="true"
                className="h-2 w-2 animate-spin rounded-full border border-muted-foreground border-t-transparent"
              />
              {t('entry.similar.checking')}
            </span>
          )}
          <div className="ms-auto flex items-center gap-1">
            {!isPending && searchMode !== undefined && (
              <SearchModeBadge mode={searchMode} />
            )}
            {collapsible && (
              <motion.button
                type="button"
                onClick={() => setExpanded(false)}
                className="rounded p-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                aria-label="Collapse similar memories"
                title="Collapse"
                whileHover={{ scale: 1.1 }}
                whileTap={{ scale: 0.9 }}
                transition={spring}
              >
                <X size={10} />
              </motion.button>
            )}
          </div>
        </div>

        {/* Body */}
        {!isPending && !isStale && results.length === 0 && (
          <p className="text-muted-foreground">
            {t('entry.similar.empty')}
          </p>
        )}

        {results.length > 0 && (
          <ul className="space-y-0.5">
            {results.map((m, idx) => (
              <motion.li
                key={m.memory_id}
                className="truncate text-foreground/80"
                title={m.content}
                initial={{ opacity: 0, x: -4 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{
                  delay: idx * 0.04,
                  duration: 0.18,
                  ease: 'easeOut',
                }}
              >
                · {m.content.slice(0, 120)}
              </motion.li>
            ))}
          </ul>
        )}

        {/* Budget overflow signal */}
        {dropped > 0 && (
          <p className="mt-1 text-[10px] text-amber-700 dark:text-amber-400">
            {t('entry.similar.budgetDropped', { count: dropped })}
          </p>
        )}

        {/* Error surface */}
        {searchMutation.error && !isPending && (
          <p className="mt-1 text-destructive" role="alert">
            {searchMutation.error.message}
          </p>
        )}
      </motion.div>
    </AnimatePresence>
  );
}
