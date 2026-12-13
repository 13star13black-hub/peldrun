// src/components/chat/chat-thread/UserMessageBubble.tsx
"use client";

import React, { useMemo, useState } from "react";
import {
  Copy,
  Check,
  ChevronDown,
  ChevronUp,
  BookmarkPlus,
} from "lucide-react";
import { MarkdownRenderer } from "../markdown-renderer";
import type { AttachedUserFile } from "./types";
import { parsePromptAndAttachments } from "./utils";
import { AttachedFileCard } from "./AttachedFileCard";

import {
  EntryEditor,
  type ScopeOption,
} from "@/features/memory/components/EntryEditor";
import { useMemoryMode } from "@/features/memory/hooks/useMemoryMode";
import { MemoryScope } from "@/features/memory/types/enums";

export interface UserMessageBubbleProps {
  prompt: string;
  files?: AttachedUserFile[];
  timestamp?: string;
  copyId: string;
  copiedSection: string | null;
  onCopy: (text: string, id: string) => void;
  onSelectFile?: (name: string) => void;
  /**
   * Chat identifier, used to derive the default write scope when
   * this chat is NOT inside a project. Optional -- when neither
   * `chatId` nor `projectId` is provided, the save button is not
   * rendered at all.
   */
  chatId?: string;
  /**
   * Project identifier, when the chat belongs to a project. Takes
   * precedence over `chatId` when deriving the default write scope,
   * mirroring the backend's `_derive_scope` contract:
   *
   *   * project chat  -> scope = (PROJECT, projectId)
   *   * standalone chat -> scope = (CHAT, chatId)
   *
   * This guarantees that a memory saved via this button lands in the
   * SAME scope as an auto-extracted memory from the same turn, so
   * retrieval (which uses `mode="context"`) actually sees it.
   *
   * Why the save must go to PROJECT (not CHAT) inside a project:
   * per-turn retrieval for a project chat resolves to
   * `[user:default, project:<id>]` and NEVER includes the chat's own
   * `chat:<id>`. Saving to `chat:<id>` from inside a project would
   * therefore produce a memory that NO reader can see -- it would
   * silently disappear from every future retrieval, including the
   * current chat's next turn.
   */
  projectId?: string;
}

export function UserMessageBubble({
  prompt,
  files = [],
  timestamp,
  copyId,
  copiedSection,
  onCopy,
  onSelectFile,
  chatId,
  projectId,
}: UserMessageBubbleProps) {
  const [isExpanded, setIsExpanded] = useState(false);
  const [saveDialogOpen, setSaveDialogOpen] = useState(false);

  const { displayText, attachedFiles } = parsePromptAndAttachments(
    prompt,
    files,
  );

  // ---- Memory mode gate ------------------------------------------
  //
  // `canRead` controls whether the "Save to memory" button is
  // rendered at all: when memory is disabled, the action has no
  // target and showing a permanently-broken button is worse than
  // not showing it. When memory is `read_only`, the button renders
  // but stays disabled with a tooltip explaining why -- the user
  // can see it exists and understands what to fix.
  const { canRead, canWrite } = useMemoryMode();

  // ---- Default target scope ------------------------------------
  //
  // Mirrors `peldrun.memory.domain.scope.resolve_scope` (backend)
  // and `trigger_router._derive_scope` so a manual save targets the
  // SAME scope as an auto-extracted memory from the same turn.
  //
  // Project chats MUST save to `project:<id>` -- never `chat:<id>` --
  // because per-turn retrieval for a project chat never includes the
  // chat's own scope. Saving to `chat:<id>` from inside a project
  // produces a memory that no reader can see (a silent no-op).
  //
  // Standalone chats save to `chat:<id>`, which per-turn retrieval
  // DOES include (as part of the context set). The `user:default`
  // scope is intentionally NOT the default: user-scope memories are
  // cross-project durable facts (name, role, global preferences) and
  // should be saved via an explicit user action, not implicitly by
  // clicking "Save to memory" from an arbitrary chat message.
  const defaultScope = useMemo<{
    scope_type: MemoryScope;
    scope_id: string;
  } | null>(() => {
    if (projectId) {
      return {
        scope_type: MemoryScope.PROJECT,
        scope_id: projectId,
      };
    }
    if (chatId) {
      return {
        scope_type: MemoryScope.CHAT,
        scope_id: chatId,
      };
    }
    return null;
  }, [chatId, projectId]);

  // ---- Scope options for the save dialog -----------------------
  //
  // The options mirror the backend's read/write contract:
  //
  //   * Project chat: PROJECT (this project) + USER (personal).
  //     Chat scope is deliberately NOT offered because a chat
  //     inside a project has no standalone chat-scope memory --
  //     saving one would be invisible to every reader, including
  //     the current chat's next turn.
  //
  //   * Standalone chat: CHAT (this chat) + USER (personal).
  //     Project scope is deliberately NOT offered because there
  //     is no project to write to.
  //
  // Personal is ALWAYS offered because it is the only scope
  // that survives chat deletion and stays visible from every
  // context -- exactly the class of durable user facts
  // (preferences, name, role) the "Save to memory" button most
  // often captures.
  const availableScopes = useMemo<ScopeOption[]>(() => {
    const opts: ScopeOption[] = [];
    if (projectId) {
      // Inside a project: ONLY the project scope is offered.
      // Personal (user:default) is deliberately excluded to
      // preserve the "isolated inside projects" contract that
      // `user_scope_in_projects='isolated'` enforces on the
      // READ side. Without this gate, a manual "Save to
      // Personal" click would write a memory that the current
      // project can never retrieve -- silently useless -- AND
      // would surface in /memory/browse > Personal as a
      // cross-project leakage the user explicitly wanted to
      // prevent.
      //
      // Users who NEED to save a personal fact can still do
      // it from a standalone chat (see the `else if` branch)
      // or from /memory/browse with Personal selected in the
      // sidebar. Both are unambiguous and outside a project.
      opts.push({
        scope_type: MemoryScope.PROJECT,
        scope_id: projectId,
        label_key: 'entry.create.scope.this_project',
        description_key: 'entry.create.scope.this_project_description',
      });
    } else if (chatId) {
      // Standalone chat: both chat and user scopes are
      // offered. This mirrors the read-side contract --
      // `resolve_scope_refs(chat_id=..., project_id=None)`
      // returns `[user:default, chat:<id>]`, so a memory in
      // EITHER scope will be visible from this chat's next
      // turn.
      opts.push({
        scope_type: MemoryScope.CHAT,
        scope_id: chatId,
        label_key: 'entry.create.scope.this_chat',
        description_key: 'entry.create.scope.this_chat_description',
      });
      opts.push({
        scope_type: MemoryScope.USER,
        scope_id: 'default',
        label_key: 'entry.create.scope.personal',
        description_key: 'entry.create.scope.personal_description',
      });
    }
    return opts;
  }, [chatId, projectId]);

  const isLongText =
    displayText.length > 220 || displayText.split("\n").length > 4;

  // ---- Save handler ---------------------------------------------
  //
  // Opening the dialog is all this handler does; the actual save
  // is handled by `EntryEditor`'s internal mutations. This keeps
  // the button logic trivial and lets the editor own its entire
  // form/validation/mutation lifecycle (as it does for every
  // other save flow in the feature).
  const openSaveDialog = () => setSaveDialogOpen(true);

  return (
    <>
      <div className="group flex flex-col items-end space-y-2 w-full">
        {attachedFiles.length > 0 && (
          <div className="flex flex-wrap gap-2.5 justify-end max-w-[90%]">
            {attachedFiles.map((file, idx) => (
              <AttachedFileCard
                key={`${file.name}-${idx}`}
                file={file}
                onSelectFile={onSelectFile}
              />
            ))}
          </div>
        )}

        {displayText && (
          <div className="w-auto max-w-[90%] sm:max-w-[85%] rounded-3xl  bg-user_message text-t_user_message p-3.5 sm:p-4 transition-all relative">
            <div
              className={`overflow-hidden transition-all duration-200 ${
                isLongText && !isExpanded ? "max-h-24 relative" : "max-h-none"
              }`}
            >
              <MarkdownRenderer content={displayText} />
              {isLongText && !isExpanded && (
                <div className="absolute bottom-0 left-0 right-0 h-10 bg-gradient-to-t from-user_message/90 to-transparent pointer-events-none" />
              )}
            </div>

            {isLongText && (
              <div className="flex justify-start pt-2">
                <button
                  type="button"
                  onClick={() => setIsExpanded(!isExpanded)}
                  className="w-6 h-6 rounded-full bg-background border border-border shadow-xs flex items-center justify-center text-muted-foreground hover:text-foreground cursor-pointer transition-transform hover:scale-105 active:scale-95"
                  title={isExpanded ? "Collapse message" : "Expand message"}
                >
                  {isExpanded ? (
                    <ChevronUp size={14} />
                  ) : (
                    <ChevronDown size={14} />
                  )}
                </button>
              </div>
            )}
          </div>
        )}

        <div className="date_timestamp flex items-center gap-2 px-1 text-[10px] text-muted-foreground font-mono opacity-0 group-hover:opacity-100 transition-opacity duration-200">
          {timestamp && <span>{timestamp}</span>}

          <button
            type="button"
            onClick={() => onCopy(displayText || prompt, copyId)}
            className="p-1 hover:text-foreground text-muted-foreground transition-all cursor-pointer rounded"
            title="Copy prompt"
          >
            {copiedSection === copyId ? (
              <Check size={11} className="text-emerald-500" />
            ) : (
              <Copy size={11} />
            )}
          </button>

          {/* ---- Save to memory ---- */}
          {defaultScope && canRead && (
            <button
              type="button"
              onClick={openSaveDialog}
              disabled={!canWrite}
              className="p-1 hover:text-foreground text-muted-foreground transition-all cursor-pointer rounded disabled:cursor-not-allowed disabled:opacity-40"
              title={
                canWrite
                  ? `Save this message to ${defaultScope.scope_type} memory`
                  : "Memory is read-only -- switch to read & write to save"
              }
              aria-label="Save message to memory"
            >
              <BookmarkPlus size={11} />
            </button>
          )}
        </div>
      </div>

      {/* ---- Save-to-memory dialog ---- */}
      {defaultScope && canWrite && (
        <EntryEditor
          open={saveDialogOpen}
          onOpenChange={setSaveDialogOpen}
          mode="create"
          scope={defaultScope}
          allowScopeSelection={availableScopes.length > 1}
          availableScopes={availableScopes}
          initialContent={displayText}
        />
      )}
    </>
  );
}

export default UserMessageBubble;
