// frontend/src/app/integrations/page.tsx

"use client";

/**
 * Integrations page — MCP OAuth providers only.
 *
 * HISTORY: this page used to host both the GitHub Source Control
 * integration AND the MCP OAuth providers. The GitHub part was
 * moved to `/source-control` so that page is the single home for
 * everything Git-related (connect, tokens, panel behavior, etc.).
 *
 * What remains here is a curated, provider-neutral surface for
 * MCP OAuth clients — Google Workspace, Microsoft 365, and any
 * other provider that does NOT support Dynamic Client
 * Registration and therefore needs pre-registered credentials.
 *
 * The page intentionally reuses the visual language of the
 * `/source-control` and `/settings/runtime` pages: ambient
 * blurred backgrounds, a sticky header with an icon, an info
 * banner when content moved, and content wrapped in
 * `bg-gigbg` cards with a thin gradient top border.
 */

import React from "react";
import Link from "next/link";
import { motion } from "framer-motion";
import {
  ArrowLeft,
  ChevronRight,
  ExternalLink,
  Info,
  Key,
  Link2,
  Shield,
} from "lucide-react";

import { Icon } from "@/components/Icon/Icon";
import { McpOAuthProvidersSection } from "@/features/mcp-oauth/McpOAuthProvidersSection";

// ----------------------------------------------------------------------
// Motion preset — kept identical to `/source-control` and
// `/settings/runtime` so pages feel like one family.
// ----------------------------------------------------------------------

const FADE_UP = {
  initial: { opacity: 0, y: 20 },
  animate: { opacity: 1, y: 0 },
  transition: { duration: 0.5, ease: [0.16, 1, 0.3, 1] as const },
};

// ----------------------------------------------------------------------
// Page
// ----------------------------------------------------------------------

export default function IntegrationsPage() {
  return (
    <div className="h-full w-full overflow-y-auto bg-background text-foreground font-sans flex flex-col relative">
      {/* Ambient background — identical pattern to /source-control and
          /settings/runtime. The three blurred blobs sit at the same
          corners and use the same opacities. */}
      <div className="pointer-events-none absolute inset-0 overflow-hidden">
        <div className="absolute -top-40 -left-40 w-[500px] h-[500px] rounded-full bg-primary/5 blur-3xl" />
        <div className="absolute top-1/3 -right-40 w-[400px] h-[400px] rounded-full bg-cyan-500/5 blur-3xl" />
        <div className="absolute bottom-0 left-1/3 w-[450px] h-[450px] rounded-full bg-indigo-500/5 blur-3xl" />
      </div>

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
            <div className="p-2 rounded bg-primary/10">
              <Icon name="google" size={32} />
            </div>
            <div>
              <h1 className="text-base font-semibold font-heading tracking-wide">
                Integrations
              </h1>
              <p className="text-[10px] text-muted-foreground">
                MCP OAuth providers · pre-registered credentials
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            <Link
              href="/source-control"
              className="inline-flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground transition-colors px-2 py-1 rounded hover:bg-muted"
              title="GitHub and Source Control settings have moved to a dedicated page"
            >
              GitHub &amp; Source Control
              <ChevronRight size={12} />
            </Link>
          </div>
        </div>
      </motion.header>

      <main className="max-w-7xl w-full mx-auto p-6 space-y-6 flex-1 relative">
        {/* ═══ Info banner: GitHub moved ═══ */}
        <motion.div
          {...FADE_UP}
          className="flex items-start gap-3 p-4 rounded-md border border-cyan-500/30 bg-cyan-500/10 text-cyan-700 dark:text-cyan-300 text-xs"
        >
          <Info size={16} className="shrink-0 mt-0.5" />
          <div className="space-y-1">
            <div className="font-semibold">
              GitHub moved to a dedicated page
            </div>
            <div className="opacity-90 text-[11px]">
              Source Control (GitHub connection, OAuth tokens, panel
              behavior) now lives on its own page.{" "}
              <Link
                href="/source-control"
                className="underline font-medium hover:opacity-80 inline-flex items-center gap-1"
              >
                Open Source Control
                <ExternalLink size={10} />
              </Link>
              . This page is dedicated to MCP OAuth providers.
            </div>
          </div>
        </motion.div>

        {/* ═══ Info cards ═══ */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          <InfoCard
            icon={<Link2 size={18} className="text-primary" />}
            accent="#3b82f6"
            title="What it does"
            description="MCP servers that do not support Dynamic Client Registration need pre-registered OAuth credentials. Configure them once here."
            delay={0}
          />
          <InfoCard
            icon={<Shield size={18} className="text-emerald-500" />}
            accent="#10b981"
            title="Where secrets live"
            description="Client IDs and secrets are stored in the same local vault used by Source Control. Nothing leaves your machine."
            delay={0.05}
          />
          <InfoCard
            icon={<Key size={18} className="text-amber-500" />}
            accent="#f59e0b"
            title="Auto-inheritance"
            description="Every MCP server from a provider inherits the credentials automatically — configure once, use everywhere."
            delay={0.1}
          />
        </div>

        {/* ═══ Main MCP section ═══ */}
        {/*
            The section wraps `McpOAuthProvidersSection` in the same
            visual container used by `/source-control` and
            `/settings/runtime`: a `bg-gigbg` card with a thin
            gradient border on top. The component itself is left
            completely unchanged — it owns its own state, refresh
            logic, and per-provider UI.
        */}
        <motion.section
          {...FADE_UP}
          transition={{ ...FADE_UP.transition, delay: 0.15 }}
          className="relative p-5 rounded-md bg-gigbg shadow-sm space-y-5"
        >
          <div className="pointer-events-none absolute top-0 left-0 right-0 h-[2px] rounded-t-md bg-gradient-to-r from-transparent via-primary/60 to-transparent" />

          <div className="flex items-center gap-3">
            <div className="p-2 rounded bg-primary/10">
              <Icon name="google" size={24} />
            </div>
            <div>
              <h2 className="text-md text-black dark:text-white font-semibold font-heading uppercase tracking-wider">
                MCP OAuth Providers
              </h2>
              <p className="text-[11px] text-muted-foreground">
                Pre-registered OAuth clients for MCP servers
              </p>
            </div>
          </div>

          <McpOAuthProvidersSection />
        </motion.section>
      </main>
    </div>
  );
}

// ----------------------------------------------------------------------
// Building blocks
// ----------------------------------------------------------------------

function InfoCard({
  icon,
  accent,
  title,
  description,
  delay = 0,
}: {
  icon: React.ReactNode;
  accent: string;
  title: string;
  description: string;
  delay?: number;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.5, delay, ease: [0.16, 1, 0.3, 1] }}
      whileHover={{ y: -4, transition: { duration: 0.2 } }}
      className="group relative p-5 rounded-md border border-card bg-card overflow-hidden shadow-sm hover:shadow-lg hover:border-primary/30 transition-all"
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
      <div className="relative flex items-start justify-between gap-3">
        <div className="flex-1 space-y-2 min-w-0">
          <span
            className="text-[10px] font-semibold uppercase tracking-wider block"
            style={{ color: accent }}
          >
            {title}
          </span>
          <p className="text-[11px] text-muted-foreground leading-snug">
            {description}
          </p>
        </div>
        <div
          className="p-2.5 rounded-sm shrink-0 ml-2"
          style={{ color: accent }}
        >
          {icon}
        </div>
      </div>
    </motion.div>
  );
}
