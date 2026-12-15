#!/usr/bin/env node
/**
 * PELDRUN Desktop - Phase 1 audit inventory (read-only).
 *
 * Scans the desktop packaging layer, detects Electron references, and
 * writes two reports under docs/desktop-audit/:
 *   - inventory.json  (machine-readable)
 *   - inventory.md    (human-readable summary)
 *
 * Usage (from the repository root):
 *   node desktop/audit/inventory.mjs
 *
 * This script never modifies application code. It only creates reports.
 * Requires Node.js 18+ and no third-party dependencies.
 */

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(SCRIPT_DIR, "..", "..");
const DESKTOP_DIR = path.join(REPO_ROOT, "desktop");
const OUT_DIR = path.join(REPO_ROOT, "docs", "desktop-audit");

// Generated, vendored, or oversized directories are listed but not descended into.
const SKIP_DIRS = new Set([
  "node_modules", ".git", "build", "dist", "dist-full", ".next",
  "out", "env-archive", "runtimes", "__pycache__", ".venv", ".turbo",
]);

// Text extensions eligible for the Electron reference scan.
const TEXT_EXTENSIONS = new Set([
  ".js", ".mjs", ".cjs", ".ts", ".json", ".html", ".yml", ".yaml",
  ".md", ".txt", ".toml", ".cfg", ".ps1", ".sh",
]);

// Files whose content is noise for the reference scan (locks, lockfile).
const SCAN_EXCLUDES = new Set(["package-lock.json"]);
const MAX_READ_BYTES = 2 * 1024 * 1024;

function toPosix(p) {
  return p.split(path.sep).join("/");
}

function humanSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Recursively collect file entries under dir, relative to the repo root. */
function walk(dir, files) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (!SKIP_DIRS.has(entry.name)) walk(full, files);
      continue;
    }
    if (!entry.isFile()) continue;
    const stat = fs.statSync(full);
    files.push({
      path: toPosix(path.relative(REPO_ROOT, full)),
      bytes: stat.size,
      ext: path.extname(entry.name).toLowerCase(),
    });
  }
}

/** Count whole-word "electron" matches in eligible text files. */
function scanElectronReferences(files) {
  const results = [];
  for (const file of files) {
    if (!TEXT_EXTENSIONS.has(file.ext)) continue;
    if (SCAN_EXCLUDES.has(path.basename(file.path))) continue;
    if (file.path.startsWith("desktop/locks/")) continue;
    if (file.bytes === 0 || file.bytes > MAX_READ_BYTES) continue;
    const content = fs.readFileSync(path.join(REPO_ROOT, file.path), "utf8");
    const matches = content.match(/\belectron\b/gi);
    if (matches) results.push({ file: file.path, matches: matches.length });
  }
  return results.sort((a, b) => b.matches - a.matches);
}

function readJsonIfExists(relPath) {
  const full = path.join(REPO_ROOT, relPath);
  if (!fs.existsSync(full)) return null;
  try {
    return JSON.parse(fs.readFileSync(full, "utf8"));
  } catch {
    return { parseError: true, path: relPath };
  }
}

function listDirIfExists(relPath) {
  const full = path.join(REPO_ROOT, relPath);
  if (!fs.existsSync(full)) return [];
  return fs.readdirSync(full).sort();
}

function buildMarkdown(report) {
  const lines = [];
  lines.push("# PELDRUN Desktop - Phase 1 Inventory");
  lines.push("");
  lines.push(`Generated: ${report.generatedAt}`);
  lines.push("");
  lines.push("## Summary");
  lines.push("");
  lines.push(`- Files under desktop/: ${report.desktop.fileCount}`);
  lines.push(`- Total size: ${humanSize(report.desktop.totalBytes)}`);
  lines.push(`- Files referencing Electron: ${report.electronReferences.length}`);
  lines.push("");
  lines.push("## Electron References");
  lines.push("");
  lines.push("| File | Matches |");
  lines.push("| --- | --- |");
  for (const ref of report.electronReferences) {
    lines.push(`| ${ref.file} | ${ref.matches} |`);
  }
  lines.push("");
  lines.push("## desktop/package.json");
  lines.push("");
  if (report.packageJson) {
    lines.push("### Scripts");
    lines.push("");
    lines.push("| Name | Command |");
    lines.push("| --- | --- |");
    for (const [name, cmd] of Object.entries(report.packageJson.scripts ?? {})) {
      lines.push(`| ${name} | \`${cmd}\` |`);
    }
    lines.push("");
    lines.push("### Dependencies");
    lines.push("");
    lines.push("```json");
    lines.push(JSON.stringify(report.packageJson.dependencies ?? {}, null, 2));
    lines.push("```");
    lines.push("");
    lines.push("### Dev Dependencies");
    lines.push("");
    lines.push("```json");
    lines.push(JSON.stringify(report.packageJson.devDependencies ?? {}, null, 2));
    lines.push("```");
  } else {
    lines.push("Not found.");
  }
  lines.push("");
  lines.push("## Ports (desktop/src/ports.json)");
  lines.push("");
  lines.push("```json");
  lines.push(JSON.stringify(report.ports, null, 2));
  lines.push("```");
  lines.push("");
  lines.push("## Environment Config (desktop/env-config.json)");
  lines.push("");
  lines.push("```json");
  lines.push(JSON.stringify(report.envConfig, null, 2));
  lines.push("```");
  lines.push("");
  lines.push("## Root Context");
  lines.push("");
  lines.push(`- Workflows: ${report.rootContext.workflows.join(", ") || "none"}`);
  lines.push(`- Docker files: ${report.rootContext.dockerFiles.join(", ") || "none"}`);
  lines.push(`- Patches: ${report.rootContext.patches.join(", ") || "none"}`);
  lines.push(`- Start scripts: ${report.rootContext.startScripts.join(", ") || "none"}`);
  lines.push("");
  lines.push("## Full File List");
  lines.push("");
  lines.push("| Path | Size |");
  lines.push("| --- | --- |");
  for (const file of report.desktop.files) {
    lines.push(`| ${file.path} | ${humanSize(file.bytes)} |`);
  }
  lines.push("");
  return lines.join("\n");
}

function main() {
  if (!fs.existsSync(DESKTOP_DIR)) {
    console.error("ERROR: desktop/ directory not found. Run this script from the repository root.");
    process.exit(1);
  }

  const files = [];
  walk(DESKTOP_DIR, files);
  files.sort((a, b) => a.path.localeCompare(b.path));

  const pkg = readJsonIfExists("desktop/package.json");
  const report = {
    generatedAt: new Date().toISOString(),
    desktop: {
      fileCount: files.length,
      totalBytes: files.reduce((sum, f) => sum + f.bytes, 0),
      files,
    },
    electronReferences: scanElectronReferences(files),
    packageJson: pkg && !pkg.parseError
      ? { name: pkg.name, version: pkg.version, scripts: pkg.scripts, dependencies: pkg.dependencies, devDependencies: pkg.devDependencies }
      : pkg,
    ports: readJsonIfExists("desktop/src/ports.json"),
    envConfig: readJsonIfExists("desktop/env-config.json"),
    rootContext: {
      workflows: listDirIfExists(".github/workflows"),
      dockerFiles: listDirIfExists("docker"),
      patches: listDirIfExists("patches"),
      startScripts: fs.readdirSync(REPO_ROOT).filter((n) => /^start-.*\.(ps1|sh)$/.test(n)).sort(),
      hasDockerCompose: fs.existsSync(path.join(REPO_ROOT, "docker-compose.yml")),
      hasBackend: fs.existsSync(path.join(REPO_ROOT, "backend")),
      hasFrontend: fs.existsSync(path.join(REPO_ROOT, "frontend")),
      hasConfig: fs.existsSync(path.join(REPO_ROOT, "config")),
    },
  };

  fs.mkdirSync(OUT_DIR, { recursive: true });
  fs.writeFileSync(path.join(OUT_DIR, "inventory.json"), JSON.stringify(report, null, 2));
  fs.writeFileSync(path.join(OUT_DIR, "inventory.md"), buildMarkdown(report));

  console.log("Inventory complete.");
  console.log(`  Files scanned:        ${report.desktop.fileCount}`);
  console.log(`  Electron references:  ${report.electronReferences.length} file(s)`);
  console.log(`  Reports written to:   docs/desktop-audit/inventory.{json,md}`);
}

main();
