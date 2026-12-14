// Path: frontend/src/components/chat/chat-thread.tsx
"use client";

/**
 * Backward-compatibility shim for the chat-thread module.
 *
 * The original monolithic implementation has been split into the
 * `./chat-thread/` sub-folder for maintainability. This file
 * re-exports the folder's barrel so existing imports keep working
 * without changes:
 *
 *   import { ChatThread } from "@/components/chat/chat-thread";
 *   import type { ChatTurn, AttachedUserFile } from "@/components/chat/chat-thread";
 *
 * IMPORTANT — module resolution shadowing
 * ---------------------------------------
 * This file is a `.tsx` sibling of the `chat-thread/` folder, and
 * TypeScript resolves `@/components/chat/chat-thread` to THIS FILE
 * first (explicit `.tsx` before a folder's `index.ts`). The barrel
 * at `./chat-thread/index.ts` is therefore only visible to internal
 * consumers inside the folder.
 *
 * Because this shim USED to re-export a hand-curated list of names
 * from `./chat-thread/ChatThread` and `./chat-thread/types`, any
 * addition to the barrel (e.g. `ArtifactOperation`) was silently
 * invisible to external consumers — the exact bug this file now
 * fixes.
 *
 * Switching to `export *` makes the barrel the single source of
 * truth: whatever the barrel exports, this shim exports. Drift
 * between the two becomes structurally impossible.
 *
 * The default export is handled separately because `export *` does
 * NOT re-export a module's default binding. The barrel re-exports
 * `default` from `./ChatThread`, so we forward it explicitly below.
 */

export * from "./chat-thread/index";
export { default } from "./chat-thread/ChatThread";
