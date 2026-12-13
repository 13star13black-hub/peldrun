// src/app/memory/browse/page.tsx

/**
 * The browse page (`/memory/browse`) -- the primary entry list.
 *
 * Layout (desktop-only):
 *
 *   * Header: title + active scope badge + "New memory" button.
 *   * Two-column body: sticky sidebar (16rem) + main column.
 *   * Sidebar: Personal + Projects in two compact cards.
 *   * Main: filter bar + entry list + "Load more".
 *
 * The `md:` breakpoint at 768px is kept for narrow laptops, but
 * the app targets desktop so the mobile-only horizontal scope
 * chips have been removed (they never appeared at desktop widths
 * anyway, and they add code that no path uses).
 *
 * Design aligned with the app's SearchTab:
 *
 *   * Sidebar cards use `border-border/60 bg-card` -- the same
 *     chrome used inside MemorySection in other pages.
 *   * Section headers use the standard `text-[10px] uppercase
 *     tracking-wider` pattern.
 *   * Entries get the same hover treatment as MemorySummaryCard.
 *
 * Behaviour is unchanged from the pre-redesign version:
 *
 *   * URL `?scope=` → store on mount.
 *   * Store → URL on scope change.
 *   * Pagination via `Load more` (offset accumulation).
 *   * Filter / scope change resets the offset.
 */

'use client';

import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import {
  keepPreviousData,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  Archive,
  Brain,
  Plus,
  Trash2,
  User,
  FolderOpen,
  MessageSquare,
} from 'lucide-react';

import { showToast } from '@/components/ui/ToastNotification';

import BrainNetwork from "@/components/BrainNetwork";

import type {
  MemoryEntry,
  MemoryScopeRef,
} from '../../../features/memory/types/entry';
import type { MemoryApiError } from '../../../features/memory/types/errors';
import { MemoryScope } from '../../../features/memory/types/enums';
import { memoryClient } from '../../../features/memory/api/client';
import { memoryKeys } from '../../../features/memory/api/keys';
import {
  useProjectsList,
  useMemorySettings,
} from '../../../features/memory/api/queries';
import { useProjectStore } from '@/stores/project-store';
import {
  useDeleteEntry,
  usePromoteEntry,
} from '../../../features/memory/api/mutations';
import {
  DEFAULT_PAGE_SIZE,
  HARD_DELETE_CONFIRM_TOKEN,
} from '../../../features/memory/lib/constants';
import { useMemoryUIStore } from '../../../features/memory/stores/memory-ui-store';
import { cn } from '../../../features/memory/lib/cn';
import { EntryFilters } from '../../../features/memory/components/EntryFilters';
import { EntryList } from '../../../features/memory/components/EntryList';
import { EntryEditor } from '../../../features/memory/components/EntryEditor';
import { ConfirmDangerDialog } from '../../../features/memory/components/ConfirmDangerDialog';
import { EmptyState } from '../../../features/memory/components/EmptyState';
import { ScopeBadge } from '../../../features/memory/components/ScopeBadge';
import { MemoryBanner } from '../../../features/memory/components/MemoryBanner';
import { useKeyboardShortcuts } from '../../../features/memory/hooks/useKeyboardShortcuts';

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

// `MemoryScope` in the shared enums may or may not yet export a `CHAT`
// member (the backend does). Because `MemoryScope` is a string-backed
// enum, the literal `'chat'` is byte-equal to `MemoryScope.CHAT` when
// the member exists -- so using the literal keeps this file compiling
// regardless of which version of `enums.ts` is present, and remains
// correct at runtime in both cases.
const CHAT_SCOPE_TYPE = 'chat';

export default function MemoryBrowsePage() {
  const { t } = useTranslation('memory');
  const router = useRouter();
  const searchParams = useSearchParams();

  // ---- Zustand: filters + active scope ---------------------------
  const filters = useMemoryUIStore((s) => s.filters);
  const activeScope = useMemoryUIStore((s) => s.active_scope);
  const setActiveScope = useMemoryUIStore((s) => s.setActiveScope);

  // URL -> store on mount.
  useEffect(() => {
    const scopeParam = searchParams?.get('scope');
    if (scopeParam) {
      useMemoryUIStore.getState().setActiveScopeByString(scopeParam);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ---- Queries ---------------------------------------------------
  const projectsQuery = useProjectsList();
  const settingsQuery = useMemorySettings();
  const canWrite = settingsQuery.data?.mode === 'read_write';
  const canRead = settingsQuery.data?.mode !== 'disabled';

  // ---- Project display names ------------------------------------
  //
  // The `/api/memory/projects` endpoint returns one row per project
  // that HAS memories. That row carries the canonical `project_id`
  // (which the memory scopes use as `scope_id`) but NOT a
  // human-readable name -- memory is a separate subsystem from the
  // app's project catalog and does not own the display metadata.
  //
  // The canonical name source is the app-wide `useProjectStore`
  // (Zustand) -- the same store `frontend/src/app/projects/page.tsx`
  // uses for the project grid. We subscribe here and look up the
  // name per project. This mapping is DISPLAY-ONLY: every scope
  // reference, URL param, API call, and identity check still uses
  // the immutable `project_id`.
  //
  // `loadProjects()` is idempotent (guarded by the store), so
  // calling it here when the store is empty lazily hydrates the
  // catalog on direct URL navigation to `/memory/browse` without
  // requiring the user to visit `/projects` first.
  const projectOrder = useProjectStore((s) => s.projectOrder);
  const projectsById = useProjectStore((s) => s.projectsById);
  const loadProjects = useProjectStore((s) => s.loadProjects);

  useEffect(() => {
    if (projectOrder.length === 0) {
      void loadProjects();
    }
  }, [projectOrder.length, loadProjects]);

  const projectNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const id of projectOrder) {
      const name = projectsById[id]?.name;
      if (typeof name === 'string' && name.trim()) {
        map.set(id, name.trim());
      }
    }
    return map;
  }, [projectsById, projectOrder]);

  // Standalone chats are surfaced as Sessions in the sidebar. Their
  // memory scope is `chat:<chat_id>`. Project chats are deliberately
  // NOT shown here: their extracted memory lives under the project
  // scope (`project:<id>`) and is accessed through the Projects
  // section, not per-session.
  //
  // The chats query tries `memoryClient.chats.list()` first (which
  // carries the app's auth + error interceptors when available) and
  // falls back to a direct fetch against the standard backend route
  // (`backend/omweb/routers/chats.py` -> `GET /api/chats`) so this
  // page keeps working even if the client has no chats sub-API yet.
  const chatsQuery = useQuery({
    queryKey: ['chats', 'list', 'standalone-for-memory'],
    queryFn: async ({ signal }) => {
      const mc = memoryClient as unknown as {
        chats?: {
          list?: (
            args?: unknown,
            opts?: unknown,
          ) => Promise<{
            chats?: Array<Record<string, unknown>>;
          }>;
        };
      };
      if (mc.chats?.list) {
        return await mc.chats.list(
          { include_archived: false },
          { signal },
        );
      }
      const res = await fetch(
        '/api/chats?include_archived=false',
        { signal },
      );
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      return (await res.json()) as {
        chats?: Array<Record<string, unknown>>;
      };
    },
    staleTime: 30_000,
  });

  // ---- Pagination -----------------------------------------------
  const [offset, setOffset] = useState(0);
  const [entries, setEntries] = useState<MemoryEntry[]>([]);

  const scopeRef: MemoryScopeRef | null = activeScope;
  const scopeString = scopeRef
    ? `${scopeRef.scope_type}:${scopeRef.scope_id}`
    : '';

  // Reset pagination when scope or filters change.
  useEffect(() => {
    setOffset(0);
    setEntries([]);
  }, [
    scopeString,
    filters.status,
    filters.memory_type,
    filters.is_pinned,
  ]);

  // ---- The list query -------------------------------------------
  const listQuery = useQuery<
    Awaited<ReturnType<typeof memoryClient.entries.list>>,
    MemoryApiError
  >({
    queryKey: memoryKeys.entries.list({
      scope: scopeString,
      status: filters.status,
      memory_type: filters.memory_type,
      is_pinned: filters.is_pinned,
      limit: DEFAULT_PAGE_SIZE,
      offset,
    }),
    queryFn: async ({ signal }) => {
      const [scopeType, ...rest] = scopeString.split(':');
      const scopeId = rest.join(':');
      return memoryClient.entries.list(
        {
          scope_type: scopeType,
          scope_id: scopeId,
          limit: DEFAULT_PAGE_SIZE,
          offset,
          status: filters.status,
          memory_type: filters.memory_type,
          is_pinned: filters.is_pinned,
        },
        { signal },
      );
    },
    enabled: canRead && scopeRef !== null && scopeString.length > 0,
    staleTime: 10_000,
    placeholderData: keepPreviousData,
  });

  // ---- Accumulate pages -----------------------------------------
  useEffect(() => {
    const response = listQuery.data;
    if (!response) return;
    if (response.offset !== offset) return;

    if (offset === 0) {
      setEntries(response.memories);
      return;
    }

    setEntries((prev) => {
      const existing = new Set(prev.map((e) => e.memory_id));
      const fresh = response.memories.filter(
        (e) => !existing.has(e.memory_id),
      );
      return fresh.length === 0 ? prev : [...prev, ...fresh];
    });
  }, [listQuery.data, offset]);

  // ---- Derived flags --------------------------------------------
  const hasMore =
    (listQuery.data?.count ?? 0) === DEFAULT_PAGE_SIZE &&
    entries.length > 0 &&
    entries.length === offset + (listQuery.data?.count ?? 0);

  const isLoading = listQuery.isPending && !listQuery.data;
  const isLoadingMore = listQuery.isFetching && offset > 0;

  // ---- Dialogs ---------------------------------------------------
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingEntry, setEditingEntry] = useState<MemoryEntry | undefined>();
  const [deletingEntry, setDeletingEntry] = useState<MemoryEntry | null>(null);
  const [promotingEntry, setPromotingEntry] = useState<MemoryEntry | null>(
    null,
  );

  const deleteMutation = useDeleteEntry();
  const promoteMutation = usePromoteEntry();

  // ---- Bulk selection -------------------------------------------
  //
  // The list shows one scope at a time (selected via the sidebar),
  // so every entry in `entries` shares the same `(scope_type,
  // scope_id)` pair in practice. The handlers below enforce that
  // invariant: a bulk action across multiple scopes is rejected
  // with an error toast -- silently deleting across scopes would
  // be a footgun (the user picked the scope via the sidebar and
  // may not realize the filter changed underneath).
  const queryClient = useQueryClient();
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [bulkAction, setBulkAction] = useState<
    { type: 'delete' } | null
  >(null);
  const [pendingBulkType, setPendingBulkType] = useState<
    'archive' | 'delete' | null
  >(null);

  // Clear the selection whenever the scope or filters change. The
  // visible list is the contract the user sees when they pressed
  // "Select all", so changing that list must invalidate the
  // selection -- otherwise a subsequent bulk action would target
  // entries the user no longer sees.
  //
  // Declared AFTER the selection state because the dependency list
  // and body reference `setSelectedIds` / `setBulkAction`, which
  // must already be initialized. (TypeScript rejects a reference
  // to a block-scoped `const` before its declaration even if the
  // effect's body runs only after mount.)
  useEffect(() => {
    setSelectedIds(new Set());
    setBulkAction(null);
  }, [
    scopeString,
    filters.status,
    filters.memory_type,
    filters.is_pinned,
  ]);

  const bulkScopeInfo = useMemo(() => {
    const scopes = new Set<string>();
    for (const entry of entries) {
      if (selectedIds.has(entry.memory_id)) {
        scopes.add(`${entry.scope_type}:${entry.scope_id}`);
      }
    }
    if (scopes.size === 0) {
      return { isMulti: false, label: '', scopes: [] as string[] };
    }
    if (scopes.size === 1) {
      const single = [...scopes][0];
      return { isMulti: false, label: single, scopes: [single] };
    }
    return {
      isMulti: true,
      label: `${scopes.size}`,
      scopes: [...scopes],
    };
  }, [entries, selectedIds]);

  function handleToggleSelection(memoryId: string) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(memoryId)) {
        next.delete(memoryId);
      } else {
        next.add(memoryId);
      }
      return next;
    });
  }

  function handleSelectAllOnPage() {
    setSelectedIds(new Set(entries.map((e) => e.memory_id)));
  }

  function handleClearSelection() {
    setSelectedIds(new Set());
  }

  /**
   * Execute a bulk action (soft = archive, hard = permanent delete).
   *
   * Iterates `memoryClient.entries.delete` directly (NOT the
   * `deleteMutation` hook) so we control invalidation: the hook
   * invalidates on every successful call, producing N redundant
   * cache invalidations for an N-entry bulk delete. Calling the
   * client directly and invalidating once at the end keeps the
   * cache coherent without the churn.
   *
   * Results are aggregated with `Promise.allSettled` so a single
   * failure (e.g. a race where one entry was already deleted in
   * another tab) does not abort the rest. The user sees the count
   * that actually succeeded and the list refreshes to reflect
   * reality.
   */
  async function runBulkAction(hard: boolean) {
    const selected = entries.filter((e) => selectedIds.has(e.memory_id));
    if (selected.length === 0) return;

    if (bulkScopeInfo.isMulti) {
      showToast.error(
        t('browse.bulk.scopeMismatchTitle'),
        t('browse.bulk.scopeMismatch'),
      );
      return;
    }

    setPendingBulkType(hard ? 'delete' : 'archive');
    try {
      const results = await Promise.allSettled(
        selected.map((entry) =>
          memoryClient.entries.delete({
            memoryId: entry.memory_id,
            scope_type: entry.scope_type,
            scope_id: entry.scope_id,
            hard,
          }),
        ),
      );

      const succeeded = new Set<string>();
      const failures: Array<{ entry: MemoryEntry; error: unknown }> = [];
      results.forEach((res, i) => {
        if (res.status === 'fulfilled') {
          succeeded.add(selected[i].memory_id);
        } else {
          failures.push({ entry: selected[i], error: res.reason });
        }
      });

      // Keep only failures selected so the user can retry them.
      setSelectedIds((prev) => {
        const next = new Set(prev);
        for (const id of succeeded) next.delete(id);
        return next;
      });

      // Reset pagination and refresh from the server. The list
      // hook's own effect will repopulate `entries` on the next
      // successful fetch.
      setOffset(0);
      setEntries([]);
      queryClient.invalidateQueries({
        queryKey: memoryKeys.entries.lists(),
      });
      queryClient.invalidateQueries({
        queryKey: memoryKeys.projects.list(),
      });

      const count = succeeded.size;
      if (failures.length === 0) {
        showToast.success(
          hard
            ? t('browse.bulk.deleteSuccessTitle')
            : t('browse.bulk.archiveSuccessTitle'),
          hard
            ? t('browse.bulk.deleteSuccess', { count })
            : t('browse.bulk.archiveSuccess', { count }),
        );
      } else {
        showToast.error(
          t('browse.bulk.partialFailureTitle'),
          t('browse.bulk.partialFailure', {
            failed: failures.length,
            total: selected.length,
          }),
        );
        for (const f of failures) {
          console.error(
            '[bulk] failed for entry %s:',
            f.entry.memory_id,
            f.error,
          );
        }
      }
    } finally {
      setPendingBulkType(null);
      setBulkAction(null);
    }
  }

  async function handleBulkDeleteConfirm() {
    await runBulkAction(true);
  }

  // ---- Scope switching ------------------------------------------
  function pickScope(ref: MemoryScopeRef) {
    setActiveScope(ref);
    const params = new URLSearchParams(searchParams?.toString() ?? '');
    params.set('scope', `${ref.scope_type}:${ref.scope_id}`);
    router.replace(`/memory/browse?${params.toString()}`);
  }

  // ---- Handlers --------------------------------------------------
  function handleEdit(entry: MemoryEntry) {
    setEditingEntry(entry);
    setEditorOpen(true);
  }

  function handleCreate() {
    setEditingEntry(undefined);
    setEditorOpen(true);
  }

  async function handleDeleteConfirm() {
    if (!deletingEntry) return;
    try {
      await deleteMutation.mutateAsync({
        memoryId: deletingEntry.memory_id,
        scope_type: deletingEntry.scope_type,
        scope_id: deletingEntry.scope_id,
        hard: true,
      });
      setEntries((prev) =>
        prev.filter((e) => e.memory_id !== deletingEntry.memory_id),
      );
      setDeletingEntry(null);
    } catch {
      // Error surfaced in the dialog
    }
  }

  async function handlePromoteConfirm() {
    if (!promotingEntry) return;
    try {
      await promoteMutation.mutateAsync({
        params: {
          memoryId: promotingEntry.memory_id,
          scope_type: promotingEntry.scope_type,
          scope_id: promotingEntry.scope_id,
        },
        body: { target_scope_type: 'user', target_scope_id: 'default' },
      });
      setPromotingEntry(null);
    } catch {
      // Error surfaced in the dialog
    }
  }

  // ---- Keyboard shortcuts ---------------------------------------
  useKeyboardShortcuts([
    {
      keys: 'n',
      handler: () => {
        if (canWrite && activeScope) handleCreate();
      },
    },
  ]);

  // ---- Derived: project scopes ----------------------------------
  const projectScopes: MemoryScopeRef[] = useMemo(
    () =>
      (projectsQuery.data?.projects ?? []).map((p) => ({
        scope_type: MemoryScope.PROJECT,
        scope_id: p.project_id,
      })),
    [projectsQuery.data?.projects],
  );

  // ---- Derived: standalone-session scopes -----------------------
  // A chat is "standalone" when `project_id` is null/undefined OR
  // equals the legacy `"default_project"` sentinel (which the
  // backend uses as the auto-assigned bucket for chats that have
  // no real project). Only those chats appear under Sessions.
  //
  // `title` is carried alongside the scope ref for DISPLAY ONLY.
  // The scope ref itself stays `{scope_type, scope_id}` so the
  // rest of the page (pickScope, activeScope comparison, URL sync)
  // continues to work unchanged.
  const sessionScopes: Array<MemoryScopeRef & { title: string }> =
    useMemo(() => {
      const raw = chatsQuery.data as
        | { chats?: Array<Record<string, unknown>> }
        | undefined;
      const list = raw?.chats ?? [];
      const out: Array<MemoryScopeRef & { title: string }> = [];

      // Belt-and-suspenders project filter.
      //
      // The previous version only checked `chat.project_id` and
      // trusted it to be set on project chats. In practice the
      // backend's `/api/chats` response includes some rows where:
      //
      //   * `project_id` is missing entirely (older sessions
      //     written before the field was introduced, or rows
      //     migrated from the legacy layout), OR
      //   * `id` itself is a project id (`proj_*`) that leaked
      //     into the chats list during a past migration.
      //
      // Result: a project named `proj_a22a750c` appeared under
      // "Sessions", which is wrong -- Sessions is the STANDALONE
      // (no-project) section. Every chat inside a project must
      // appear ONLY under that project in the Projects section.
      //
      // The three additional guards below close that gap without
      // depending on backend behavior:
      //
      //   1. `id.startsWith('proj_')`     -- canonical project id
      //                                       prefix; defensively
      //                                       skip regardless of
      //                                       `project_id`.
      //   2. `id.startsWith('project_')`  -- alternative prefix
      //                                       used by some older
      //                                       migrations.
      //   3. `knownProjectIds.has(id)`    -- covers a project
      //                                       whose `id` does not
      //                                       follow the prefix
      //                                       convention but IS
      //                                       present in the
      //                                       Projects sidebar.
      const knownProjectIds = new Set(
        projectScopes.map((p) => p.scope_id),
      );

      for (const c of list) {
        const pid = c?.project_id;
        // Primary check: has a real project_id.
        if (pid && pid !== 'default_project') continue;

        const id =
          typeof c?.id === 'string' ? c.id.trim() : '';
        if (!id) continue;

        // Secondary checks: skip id values that look like (or ARE)
        // a project, in case `project_id` was missing/stale.
        if (id.startsWith('proj_')) continue;
        if (id.startsWith('project_')) continue;
        if (knownProjectIds.has(id)) continue;

        const rawTitle = typeof c?.title === 'string' ? c.title.trim() : '';
        // Truncate very long titles. Chat titles fall back to the
        // first user message in some sessions ("ما هي انواع الزهور
        // التي احبها" is a whole question, not a title), so the
        // sidebar would otherwise render multi-line prose where a
        // short label belongs. 48 chars keeps ~one full word
        // beyond the visible width while still distinguishing
        // similar-looking sessions.
        const truncatedTitle =
          rawTitle.length > 48
            ? `${rawTitle.slice(0, 48)}…`
            : rawTitle;
        const title = truncatedTitle || id;
        out.push({
          scope_type:
            CHAT_SCOPE_TYPE as unknown as MemoryScopeRef['scope_type'],
          scope_id: id,
          title,
        });
      }
      return out;
    }, [chatsQuery.data, projectScopes]);

  // ---- Render ---------------------------------------------------
  return (
    <div className="space-y-6">
      {/* ============ Header ============ */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 flex-wrap">

          <div className="flex items-center gap-2 ">

                   <BrainNetwork width="min(150px,100px)" />

                  <h2 className="text-lg font-semibold font-heading text-foreground">

                    {t('browse.title')}

                  </h2>
          </div>


          {activeScope && (
            <ScopeBadge
              scope_type={activeScope.scope_type}
              scope_id={
                activeScope.scope_type === 'user'
                  ? undefined
                  : activeScope.scope_id
              }
              size="sm"
            />
          )}
        </div>
        <button
          type="button"
          onClick={handleCreate}
          disabled={!canWrite || !activeScope}
          title={
            !canWrite
              ? t('errors.mode_read_only')
              : `${t('browse.empty.action')} (N)`
          }
          aria-label={t('browse.empty.action')}
          className={cn(
            'inline-flex h-8 items-center gap-1.5 rounded-md bg-primary px-3 text-xs font-medium text-primary-foreground transition-all',
            'hover:bg-primary/90 hover:scale-105',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2',
            'disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:scale-100',
          )}
        >
          <Plus size={12} aria-hidden="true" />
          {t('browse.empty.action')}
        </button>
      </div>

      {/* ============ Disabled notice ============ */}
      {!canRead && (
        <MemoryBanner
          tone="warning"
          message={t('errors.mode_disabled')}
          action={
            <Link href="/memory/settings" className="underline">
              {t('errors.withSettings')}
            </Link>
          }
        />
      )}

      {/* ============ Two-column body ============ */}
      <div className="grid grid-cols-1 md:grid-cols-[16rem_1fr] gap-6">
        {/* ---- Sidebar ---- */}
        <aside className="md:sticky md:top-24 md:self-start space-y-3">
          {/* Personal */}
          <SidebarCard
            icon={User}
            title={t('browse.scopeSidebar.personal')}
          >
            <ScopeButton
              active={
                activeScope?.scope_type === MemoryScope.USER &&
                activeScope.scope_id === 'default'
              }
              onClick={() =>
                pickScope({
                  scope_type: MemoryScope.USER,
                  scope_id: 'default',
                })
              }
              icon={User}
              label={t('scope.userDefault')}
            />
          </SidebarCard>

          {/* Projects */}
          <SidebarCard
            icon={FolderOpen}
            title={t('browse.scopeSidebar.projects')}
          >
            {projectsQuery.isLoading ? (
              <div className="space-y-1" aria-busy="true">
                {[0, 1, 2].map((i) => (
                  <div
                    key={i}
                    className="h-7 animate-pulse rounded-md bg-muted"
                  />
                ))}
              </div>
            ) : projectScopes.length === 0 ? (
              <p className="text-[11px] text-muted-foreground">
                {t('projects.empty.title')}
              </p>
            ) : (
              <div className="space-y-0.5">
                {projectScopes.map((ref) => {
                  // Look up the display name. `undefined` here means
                  // the catalog fetch has not resolved (or the
                  // project was deleted between the two queries);
                  // in that case we keep the id as the label so the
                  // entry is still clickable and identifiable.
                  const catalogName = projectNameById.get(ref.scope_id);
                  const displayName = catalogName ?? ref.scope_id;
                  // Show the id in `title` only when it differs from
                  // the visible label -- this way, hovering reveals
                  // the stable identifier for URL sharing or
                  // debugging, but the tooltip never echoes the
                  // visible text (which would be noise).
                  const tooltip =
                    displayName !== ref.scope_id ? ref.scope_id : undefined;
                  return (
                    <ScopeButton
                      key={ref.scope_id}
                      active={
                        activeScope?.scope_type === ref.scope_type &&
                        activeScope.scope_id === ref.scope_id
                      }
                      onClick={() => pickScope(ref)}
                      icon={FolderOpen}
                      label={displayName}
                      title={tooltip}
                      // Display names are prose, not code. Keep the
                      // monospace styling only when we fall back to
                      // showing the raw id (and on the Personal /
                      // Sessions labels, which preserve the
                      // pre-existing convention).
                      monospace={catalogName === undefined}
                    />
                  );
                })}
              </div>
            )}
          </SidebarCard>

          {/* Sessions (standalone chats only) */}
          <SidebarCard
            icon={MessageSquare}
            title={t('browse.scopeSidebar.sessions')}
          >
            {chatsQuery.isLoading ? (
              <div className="space-y-1" aria-busy="true">
                {[0, 1].map((i) => (
                  <div
                    key={i}
                    className="h-7 animate-pulse rounded-md bg-muted"
                  />
                ))}
              </div>
            ) : sessionScopes.length === 0 ? (
              <p className="text-[11px] text-muted-foreground">
                {t('browse.sessions.empty')}
              </p>
            ) : (
              <div className="space-y-0.5">
                {sessionScopes.map((ref) => (
                  <ScopeButton
                    key={ref.scope_id}
                    active={
                      activeScope?.scope_type === ref.scope_type &&
                      activeScope.scope_id === ref.scope_id
                    }
                    onClick={() => pickScope(ref)}
                    icon={MessageSquare}
                    label={ref.title}
                  />
                ))}
              </div>
            )}
          </SidebarCard>
        </aside>

        {/* ---- Main column ---- */}
        <div className="space-y-4 min-w-0">
          {!activeScope ? (
            <EmptyState
              icon={Brain}
              title={t('browse.empty.title')}
              description={t('scope.selectScope')}
              size="spacious"
            />
          ) : (
            <>
              <EntryFilters orientation="horizontal" />

              {/* Bulk-action toolbar (appears only when entries are selected) */}
              {selectedIds.size > 0 && canWrite && (
                <div className="flex flex-wrap items-center gap-2 rounded-md border border-primary/30 bg-primary/5 px-2 py-1.5">
                  <span className="text-xs font-medium text-foreground">
                    {t('browse.bulk.selected', {
                      count: selectedIds.size,
                    })}
                  </span>
                  <span className="text-[10px] font-mono text-muted-foreground">
                    · {bulkScopeInfo.label}
                  </span>
                  <div className="ms-auto flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => void runBulkAction(false)}
                      disabled={pendingBulkType !== null}
                      className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-card px-2 text-[11px] font-medium text-foreground hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
                      title={t('browse.bulk.archiveHint')}
                    >
                      <Archive size={11} aria-hidden="true" />
                      {t('browse.bulk.archiveButton')}
                    </button>
                    <button
                      type="button"
                      onClick={() => setBulkAction({ type: 'delete' })}
                      disabled={pendingBulkType !== null}
                      className="inline-flex h-7 items-center gap-1 rounded-md border border-destructive/40 bg-destructive/10 px-2 text-[11px] font-medium text-destructive hover:bg-destructive/20 disabled:cursor-not-allowed disabled:opacity-50"
                      title={t('browse.bulk.deleteHint')}
                    >
                      <Trash2 size={11} aria-hidden="true" />
                      {t('browse.bulk.deleteButton')}
                    </button>
                    <button
                      type="button"
                      onClick={handleClearSelection}
                      disabled={pendingBulkType !== null}
                      className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-[11px] text-muted-foreground hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {t('common.clear')}
                    </button>
                  </div>
                </div>
              )}

              <EntryList
                entries={entries}
                isLoading={isLoading}
                isLoadingMore={isLoadingMore}
                error={listQuery.error}
                hasMore={hasMore}
                onLoadMore={() =>
                  setOffset((o) => o + DEFAULT_PAGE_SIZE)
                }
                onRetry={() => listQuery.refetch()}
                onEdit={canWrite ? handleEdit : undefined}
                onDelete={
                  canWrite
                    ? (entry) => setDeletingEntry(entry)
                    : undefined
                }
                onPromote={
                  canWrite
                    ? (entry) => setPromotingEntry(entry)
                    : undefined
                }
                // Bulk selection -- shown only when the user can
                // write. Read-only deployments get no checkboxes,
                // matching the "disable, don't hide" rule from the
                // spec: the actions do not exist, so the selection
                // affordance does not either.
                selectedIds={canWrite ? selectedIds : undefined}
                onToggleSelection={
                  canWrite ? handleToggleSelection : undefined
                }
                onSelectAllOnPage={
                  canWrite ? handleSelectAllOnPage : undefined
                }
                onClearSelection={
                  canWrite ? handleClearSelection : undefined
                }
              />
            </>
          )}
        </div>
      </div>

      {/* ============ Dialogs ============ */}
      {activeScope && (
        <EntryEditor
          open={editorOpen}
          onOpenChange={(open) => {
            setEditorOpen(open);
            if (!open) setEditingEntry(undefined);
          }}
          mode={editingEntry ? 'edit' : 'create'}
          entry={editingEntry}
          scope={
            editingEntry
              ? {
                  scope_type: editingEntry.scope_type,
                  scope_id: editingEntry.scope_id,
                }
              : activeScope
          }
          onSaved={() => {
            if (offset === 0) {
              listQuery.refetch();
            } else {
              setOffset(0);
            }
          }}
        />
      )}

      <ConfirmDangerDialog
        open={deletingEntry !== null}
        onOpenChange={(open) => {
          if (!open) setDeletingEntry(null);
        }}
        title={t('entry.delete.hardTitle')}
        description={t('entry.delete.hardDescription')}
        confirmToken={HARD_DELETE_CONFIRM_TOKEN}
        confirmPlaceholder={t('entry.delete.hardConfirmPlaceholder')}
        confirmLabel={t('common.delete')}
        isPending={deleteMutation.isPending}
        onConfirm={handleDeleteConfirm}
      />

      <ConfirmDangerDialog
        open={promotingEntry !== null}
        onOpenChange={(open) => {
          if (!open) setPromotingEntry(null);
        }}
        title={t('entry.promote.title')}
        description={t('entry.promote.description')}
        confirmToken="COPY"
        confirmLabel={t('entry.actions.promote')}
        isPending={promoteMutation.isPending}
        onConfirm={handlePromoteConfirm}
      />

      {/* Bulk hard delete confirmation.
       *
       * The `open` gate uses `bulkAction?.type === 'delete'` so
       * the dialog is only rendered when the user explicitly
       * clicked "Delete permanently". Archive does NOT go through
       * this dialog -- it is reversible, so a single click is
       * sufficient. The dialog itself enforces the type-to-confirm
       * "DELETE" token, which is the guard against an accidental
       * bulk wipe.
       */}
      <ConfirmDangerDialog
        open={bulkAction?.type === 'delete'}
        onOpenChange={(open) => {
          if (!open) setBulkAction(null);
        }}
        title={t('browse.bulk.deleteTitle', {
          count: selectedIds.size,
        })}
        description={t('browse.bulk.deleteDescription', {
          count: selectedIds.size,
          scope: bulkScopeInfo.label,
        })}
        confirmToken={HARD_DELETE_CONFIRM_TOKEN}
        confirmLabel={t('browse.bulk.deleteConfirmButton', {
          count: selectedIds.size,
        })}
        isPending={pendingBulkType === 'delete'}
        onConfirm={handleBulkDeleteConfirm}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

interface SidebarCardProps {
  icon: React.ComponentType<{ size?: number; className?: string }>;
  title: string;
  children: React.ReactNode;
}

function SidebarCard({
  icon: Icon,
  title,
  children,
}: SidebarCardProps) {
  return (
    <div className="rounded-md border border-border/60 bg-card p-3">
      <div className="flex items-center gap-1.5 mb-2">
        <Icon
          size={11}
          className="text-muted-foreground"
          aria-hidden="true"
        />
        <h3 className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
          {title}
        </h3>
      </div>
      {children}
    </div>
  );
}

interface ScopeButtonProps {
  active: boolean;
  onClick: () => void;
  icon: React.ComponentType<{ size?: number; className?: string }>;
  label: string;
  /**
   * Optional hover tooltip. Used to surface the stable scope id
   * when the visible `label` is a human-readable display name
   * (e.g. a project's `name`). Ignored when omitted.
   */
  title?: string;
  /**
   * Whether to render the label in monospace. Defaults to `true`
   * for backward compatibility -- ids and pre-existing labels
   * (Personal, Sessions) all render in mono today. Callers
   * displaying a PROJECT NAME should pass `false` because
   * prose reads better in the proportional font.
   */
  monospace?: boolean;
}

function ScopeButton({
  active,
  onClick,
  icon: Icon,
  label,
  title,
  monospace = true,
}: ScopeButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-current={active ? 'true' : undefined}
      className={cn(
        'flex w-full items-center gap-1.5 rounded-md px-2 py-1.5 text-start text-[11px] transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-1',
        active
          ? 'bg-primary/10 font-medium text-primary'
          : 'text-muted-foreground hover:bg-muted hover:text-foreground',
      )}
    >
      <Icon size={11} aria-hidden="true" className="shrink-0" />
      <span className={cn('truncate', monospace && 'font-mono')}>
        {label}
      </span>
    </button>
  );
}
