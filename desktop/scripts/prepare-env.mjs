// desktop/scripts/prepare-env.mjs
/**
 * Builds the ENVIRONMENT layer for the OS/arch this script runs on:
 * a standalone CPython + every backend dependency (pinned, hash-checked) +
 * Playwright's Chromium. Platform-specific, so run it once per target
 * (see .github/workflows/desktop-release.yml).
 *
 * Output
 *   desktop/build/env/python           interpreter + site-packages
 *   desktop/build/env/browsers         Playwright Chromium (unless skipped)
 *   desktop/build/env-archive/*.tar.gz the same tree as one archive (the "lite" installer downloads this)
 *   desktop/build/env.json             {id, sha256, size, url, ...} read by the app at runtime
 *
 * The env id is a hash of everything that shapes the environment (lock file,
 * Python build, revision, flags). Same id = same bytes = no re-download on update.
 *
 * Env vars
 *   PELDRUN_ENV_URL_TEMPLATE   where the archive will be hosted, e.g.
 *                              https://github.com/OWNER/REPO/releases/download/env-{id}/{file}
 *   PELDRUN_SKIP_BROWSERS      1 = do not install Chromium (local testing only)
 *   PELDRUN_NO_TRIM            1 = keep test suites inside site-packages
 *   PELDRUN_NO_ARCHIVE         1 = skip the .tar.gz (dev-only)
 *   PELDRUN_NO_PROGRESS        1 = disable live \r progress (timing logs still printed)
 *   PELDRUN_PIP_INDEX_URL      override the PyPI index (e.g. a regional mirror)
 *   PELDRUN_PIP_TIMEOUT_MS     hard ceiling for one pip run (default 1800000 = 30 min)
 *   PELDRUN_ENV_SOURCE         package source: pip (default) | venv | venv+pip | skip
 *   PELDRUN_ENV_SOURCE_PATH    path to a developer venv when PELDRUN_ENV_SOURCE=venv
  *   PELDRUN_ENV_STRICT         1 = abort when the installed packages differ from the lock
 *                              (missing, wrong version, or not in the lock); 0 = only warn.
 *                              Default: 1 for the unverified sources, 0 for "pip".
 *   PELDRUN_ALLOW_UNVERIFIED_ARCHIVE
 *                              1 = allow building the .tar.gz from an unverified source
 *                              (local testing only; refused in CI regardless)
 *
 * Progress behaviour
 *   - Live progress bars use \r and only activate when stdout is a TTY.
 *   - Non-TTY (CI, redirected logs): timing logs are always printed, and
 *     progress lines are throttled to one every 5s so logs stay readable.
 *   - pip and playwright output is streamed line-by-line with [Ns] timestamps
 *     so a hang becomes obvious within seconds instead of staying silent.
 */

import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { Readable, Transform } from "node:stream";
import { pipeline } from "node:stream/promises";

const IS_WIN = process.platform === "win32";
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const DESKTOP = path.join(ROOT, "desktop");
const BUILD = path.join(DESKTOP, "build");
const ENV_DIR = path.join(BUILD, "env");
const ARCHIVE_DIR = path.join(BUILD, "env-archive");
const CACHE = path.join(DESKTOP, ".cache");
const config = JSON.parse(fs.readFileSync(path.join(DESKTOP, "env-config.json"), "utf8"));

const TRIPLES = {
  "linux-x64": "x86_64-unknown-linux-gnu",
  "linux-arm64": "aarch64-unknown-linux-gnu",
  "darwin-x64": "x86_64-apple-darwin",
  "darwin-arm64": "aarch64-apple-darwin",
  "win32-x64": "x86_64-pc-windows-msvc",
};
const KEY = `${process.platform}-${process.arch}`;
const TRIPLE = TRIPLES[KEY];
if (!TRIPLE) throw new Error(`Unsupported build platform: ${KEY}`);

/**
 * Source for the Python packages. Overrides the default "install from PyPI/mirror".
 *
 *   "pip"   (default) - install from the index URL (PyPI or PELDRUN_PIP_INDEX_URL)
 *   "venv"  - copy site-packages from an existing venv (requires PELDRUN_ENV_SOURCE_PATH)
 *   "skip"  - do not install packages; assume the embedded Python already has them
 *
 * The "venv" source bypasses --require-hashes entirely. Use it only as a
 * workaround when PyPI is unreachable (e.g. RU networks) and a developer venv
 * already contains the right packages. Version mismatches are logged; set
 * PELDRUN_ENV_STRICT=1 to abort on any mismatch.
 */
const ENV_SOURCE = process.env.PELDRUN_ENV_SOURCE || "pip";
const ENV_SOURCE_PATH = process.env.PELDRUN_ENV_SOURCE_PATH || "";

/**
 * Supply-chain policy.
 *
 * Only the default "pip" source is verified end to end: every package comes from
 * the hash-pinned lock and pip refuses anything else. The other sources copy or
 * assume packages that nobody hashed, so they are for local development only:
 *   - they can never run in CI;
 *   - they can only produce an archive when explicitly allowed;
 *   - their environments get a different id and an "-unverified" archive name, so
 *     they can never be mistaken for (or collide with) an official environment.
 */
const VALID_SOURCES = ["pip", "venv", "venv+pip", "skip"];
const UNVERIFIED = ENV_SOURCE !== "pip";
const IN_CI = ["true", "1"].includes(String(process.env.CI || "").toLowerCase()) || process.env.GITHUB_ACTIONS === "true";

/** Strict by default for unverified sources; PELDRUN_ENV_STRICT=0/1 overrides. */
const STRICT_VERSIONS = process.env.PELDRUN_ENV_STRICT ? process.env.PELDRUN_ENV_STRICT === "1" : UNVERIFIED;

/** Distributions that ship with the interpreter and are intentionally absent from the lock. */
const BUNDLED_TOOLING = new Set(["pip", "setuptools", "wheel"]);

/** Runs before anything on disk is touched, so a refused build has no side effects. */
function enforceSourcePolicy() {
  if (!VALID_SOURCES.includes(ENV_SOURCE)) {
    throw new Error(`Unknown PELDRUN_ENV_SOURCE: ${ENV_SOURCE} (expected ${VALID_SOURCES.join("|")})`);
  }
  if (!UNVERIFIED) return;

  if (IN_CI) {
    throw new Error(
      `PELDRUN_ENV_SOURCE=${ENV_SOURCE} is refused in CI: its packages are not hash-verified. ` +
        "Unset PELDRUN_ENV_SOURCE to build from the lock with pip."
    );
  }
  const wantsArchive = process.env.PELDRUN_NO_ARCHIVE !== "1";
  if (wantsArchive && process.env.PELDRUN_ALLOW_UNVERIFIED_ARCHIVE !== "1") {
    throw new Error(
      `PELDRUN_ENV_SOURCE=${ENV_SOURCE} would produce an archive from unverified packages. ` +
        "For local testing set PELDRUN_NO_ARCHIVE=1 (no archive) or PELDRUN_ALLOW_UNVERIFIED_ARCHIVE=1. " +
        "Never publish such an archive."
    );
  }
  log("=".repeat(72));
  log(`WARNING: PELDRUN_ENV_SOURCE=${ENV_SOURCE}: packages are NOT hash-verified.`);
  log(`The result is marked unverified (own env id, "-unverified" archive). Strict check: ${STRICT_VERSIONS ? "on" : "off"}.`);
  log("=".repeat(72));
}

/** Windows: use the system bsdtar; Git-for-Windows' GNU tar misreads "C:\\..." as a remote host. */
const TAR = IS_WIN ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe") : "tar";

/**
 * Isolation. The embedded interpreter has the same version (and therefore the same
 * user-site path) as a Python already installed on the build machine. Without this,
 * pip sees those packages, prints "Requirement already satisfied" and installs NOTHING
 * into the environment.
 *
 * PYTHONUNBUFFERED=1: force Python to flush stdout/stderr line by line even when it
 * is piped (Windows default buffering would otherwise delay pip's "Collecting ..." lines).
 */
const PY_ENV = (() => {
  const tmp = os.tmpdir();
  const env = {
    ...process.env,
    PYTHONNOUSERSITE: "1",
    PYTHONUNBUFFERED: "1",
    // Force pip's temp directory to the OS temp location. Without these,
    // Python's tempfile.gettempdir() falls back to the current working
    // directory on Windows whenever TEMP/TMP are not inherited or point to
    // an unwritable path -- leaving pip-* temp folders scattered across the
    // project root on every run. os.tmpdir() is Node's cross-platform
    // detector (returns %LOCALAPPDATA%\Temp on Windows, /tmp on Unix).
    TMPDIR: tmp,
    TEMP: tmp,
    TMP: tmp,
    // On Windows, os.devnull is the device-namespace path "\\\\.\\nul". Some
    // pip versions stall reading that as a config file before emitting any
    // output. The plain "nul" alias is accepted by normal file APIs and is
    // safe to point pip at.
    PIP_CONFIG_FILE: IS_WIN ? "nul" : "/dev/null",
    PIP_REQUIRE_VIRTUALENV: "0",
  };
  for (const k of ["PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PIP_TARGET", "PIP_PREFIX"]) delete env[k];
  return env;
})();

// ---------------------------------------------------------------------------
// Progress + timing helpers
// ---------------------------------------------------------------------------

const START = Date.now();
const log = (msg) => {
  const t = ((Date.now() - START) / 1000).toFixed(1).padStart(6);
  console.log(`[${t}s] ${msg}`);
};

const TTY = !!process.stdout.isTTY && process.env.PELDRUN_NO_PROGRESS !== "1";
let _lastNonTtyProg = 0;

/** Live progress line. On TTY: overwrites the same line (\r). Otherwise: throttled to 5s. */
const prog = (msg, force = false) => {
  if (TTY) {
    const line = `  ${msg}`;
    process.stdout.write(`\r${line.padEnd(process.stdout.columns || 100)}`);
  } else {
    const now = Date.now();
    if (force || now - _lastNonTtyProg > 5000) {
      _lastNonTtyProg = now;
      console.log(`  ${msg}`);
    }
  }
};
const progEnd = () => { if (TTY) process.stdout.write("\n"); };

const fmtBytes = (n) => {
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1073741824) return `${(n / 1048576).toFixed(1)} MB`;
  return `${(n / 1073741824).toFixed(2)} GB`;
};

/** Short command description for logs. */
const shq = (cmd, args) => `${path.basename(cmd)} ${args.slice(0, 6).join(" ")}${args.length > 6 ? " …" : ""}`;

/** Sync run, with inherited stdio. Suitable for quick commands (tar extract, tar create). */
function run(cmd, args, opts = {}) {
  const t0 = Date.now();
  const r = spawnSync(cmd, args, { stdio: "inherit", ...opts });
  if (r.status !== 0) throw new Error(`Command failed (${r.status}): ${cmd} ${args.join(" ")}`);
  return Date.now() - t0;
}

/**
 * Like run(), but for long-running commands that emit useful progress (pip, playwright).
 * Streams stdout/stderr line-by-line with timestamps, and enforces a hard time ceiling
 * so a network hang fails loudly instead of staying silent for half an hour.
 */
function runStreaming(cmd, args, opts = {}) {
  const { env = PY_ENV, timeoutMs = 30 * 60 * 1000, label = null } = opts;
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    const prefix = () => `[${((Date.now() - t0) / 1000).toFixed(1).padStart(6)}s]`;
    log(`${label || "run"}: ${shq(cmd, args)}`);
    const child = spawn(cmd, args, { env });

    let lineCount = 0;
    const pump = (stream, name) => {
      if (!stream) return;
      let buf = "";
      stream.setEncoding("utf8");
      stream.on("data", (chunk) => {
        buf += chunk;
        // split on both \r\n and lone \r (pip's progress bar uses \r)
        const parts = buf.split(/\r\n|\n|\r/);
        buf = parts.pop() || "";
        for (const line of parts) {
          if (line.trim()) {
            lineCount++;
            console.log(`  ${prefix()} ${name === "err" ? "! " : ""}${line}`);
          }
        }
      });
      stream.on("end", () => {
        if (buf.trim()) {
          lineCount++;
          console.log(`  ${prefix()} ${name === "err" ? "! " : ""}${buf}`);
        }
      });
    };
    pump(child.stdout, "out");
    pump(child.stderr, "err");

    let finished = false;
    const finish = (fn, arg) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      clearInterval(heartbeat);
      fn(arg);
    };

    // Heartbeat: confirm the child is alive even when it emits zero output.
    // Useful to distinguish "pip is working silently" from "pip is stuck".
    const heartbeatMs = Number(process.env.PELDRUN_HEARTBEAT_MS || 15000);
    const heartbeat = setInterval(() => {
      const s = ((Date.now() - t0) / 1000).toFixed(0);
      log(`${label || "run"}: still running after ${s}s, ${lineCount} output lines so far`);
    }, heartbeatMs);

    const killTree = () => {
      try { child.kill(); } catch {}
      if (IS_WIN) {
        try { spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" }); } catch {}
      }
    };

    const timer = setTimeout(() => {
      log(`! ${label || "run"}: exceeded ${(timeoutMs / 1000).toFixed(0)}s — killing (${lineCount} lines received so far)`);
      killTree();
      finish(reject, new Error(`${label || "run"} timed out after ${timeoutMs / 1000}s`));
    }, timeoutMs);

    // If the user hits Ctrl+C, take the child down with us.
    const onSigInt = () => { killTree(); };
    process.once("SIGINT", onSigInt);

    child.on("error", (e) => finish(reject, e));
    child.on("exit", (code, signal) => {
      process.off("SIGINT", onSigInt);
      const secs = ((Date.now() - t0) / 1000).toFixed(1);
      if (code === 0) {
        log(`${label || "run"}: done in ${secs}s (${lineCount} output lines)`);
        finish(resolve);
      } else {
        finish(reject, new Error(`${label || "run"} exited ${code ?? signal} after ${secs}s`));
      }
    });
  });
}

/** Streaming sha256 (chunked) — never loads a large file fully into RAM. */
const sha256 = (file) => {
  const h = createHash("sha256");
  const fd = fs.openSync(file, "r");
  const buf = Buffer.allocUnsafe(1024 * 1024);
  try {
    let n;
    while ((n = fs.readSync(fd, buf, 0, buf.length, null)) > 0) {
      h.update(buf.subarray(0, n));
    }
  } finally {
    fs.closeSync(fd);
  }
  return h.digest("hex");
};

/** Small-file helper (SHA256SUMS ~ tens of KB). Kept as-is. */
async function fetchBuffer(url) {
  const res = await fetch(url, { redirect: "follow" });
  if (!res.ok) throw new Error(`Download failed ${res.status}: ${url}`);
  return Buffer.from(await res.arrayBuffer());
}

/**
 * Streaming download with a live progress bar.
 * Writes to <dest>.part and atomically renames on success, so an interrupted
 * download never leaves a corrupt file in the cache.
 */
async function downloadFile(url, dest, label) {
  log(`Downloading ${label} ...`);
  const res = await fetch(url, { redirect: "follow" });
  if (!res.ok) throw new Error(`Download failed ${res.status}: ${url}`);
  if (!res.body) throw new Error(`Empty response body: ${url}`);

  const total = Number(res.headers.get("content-length") || 0);
  const tmp = dest + ".part";
  const t0 = Date.now();
  let done = 0;
  let lastDraw = 0;

  const counter = new Transform({
    transform(chunk, _enc, cb) {
      done += chunk.length;
      const now = Date.now();
      const isLast = total > 0 && done >= total;
      if (now - lastDraw >= 200 || isLast) {
        lastDraw = now;
        const elapsed = (now - t0) / 1000;
        const rate = elapsed > 0 ? done / elapsed : 0;
        const pct = total ? ` (${((done / total) * 100).toFixed(1)}%)` : "";
        const tot = total ? ` / ${fmtBytes(total)}` : "";
        const eta = total && rate > 0 ? ` ETA ${((total - done) / rate).toFixed(0)}s` : "";
        prog(`${label}: ${fmtBytes(done)}${tot}${pct} | ${fmtBytes(rate)}/s${eta}`, isLast);
      }
      cb(null, chunk);
    },
  });

  try {
    await pipeline(Readable.fromWeb(res.body), counter, fs.createWriteStream(tmp));
  } catch (e) {
    fs.rmSync(tmp, { force: true });
    throw e;
  }
  progEnd();
  fs.rmSync(dest, { force: true });
  fs.renameSync(tmp, dest);
  log(`Downloaded ${label}: ${fmtBytes(done)} in ${((Date.now() - t0) / 1000).toFixed(1)}s`);
}

// ---------------------------------------------------------------------------
// Windows-safe env dir reset
// ---------------------------------------------------------------------------

function sleepSync(ms) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
}

/**
 * On Windows, a stray python.exe from a previously interrupted run keeps open
 * handles inside ENV_DIR, so rmSync fails with EPERM/EBUSY. Kill only processes
 * whose executable lives inside ENV_DIR (never touch the system Python).
 */
function killOrphansInEnv() {
  if (!fs.existsSync(ENV_DIR)) return;
  if (IS_WIN) {
    const escaped = ENV_DIR.replace(/'/g, "''"); // PowerShell single-quote escape
    const ps = [
      `$killed = @()`,
      `Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |`,
      `  Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -like '${escaped}*') } |`,
      `  ForEach-Object {`,
      `    try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop; $killed += "$($_.ProcessId)" } catch {}`,
      `  }`,
      `if ($killed.Count -gt 0) { Write-Output ("Killed orphan python PIDs: " + ($killed -join ', ')) }`,
    ].join(" ");
    const r = spawnSync("powershell", ["-NoProfile", "-Command", ps], { encoding: "utf8" });
    if (r.stdout && r.stdout.trim()) log(r.stdout.trim());
  } else {
    const r = spawnSync("bash", ["-c",
      `for p in /proc/[0-9]*; do exe=$(readlink "$p/exe" 2>/dev/null || true); case "$exe" in ${ENV_DIR}/*) kill -9 "$(basename "$p")" 2>/dev/null || true;; esac; done`
    ], { encoding: "utf8" });
    if (r.stdout && r.stdout.trim()) log(r.stdout.trim());
  }
}

/**
 * Wipe ENV_DIR with Windows-safe retries; if it is still blocked after several
 * attempts, rename it aside (Windows allows renaming while handles are open)
 * and create a fresh empty directory so the build can proceed.
 */
function prepareEnvDir() {
  if (!fs.existsSync(ENV_DIR)) {
    fs.mkdirSync(ENV_DIR, { recursive: true });
    return;
  }

  killOrphansInEnv();

  for (let i = 1; i <= 5; i++) {
    try {
      fs.rmSync(ENV_DIR, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
      fs.mkdirSync(ENV_DIR, { recursive: true });
      log("Cleared old env directory");
      return;
    } catch (e) {
      if (!["EPERM", "EBUSY", "ENOTEMPTY"].includes(e.code)) throw e;
      log(`Clearing env dir failed (${e.code}, attempt ${i}/5), retrying in ${i * 500}ms...`);
      sleepSync(i * 500);
    }
  }

  const stale = `${ENV_DIR}.stale-${Date.now()}`;
  log(`Cannot delete ${ENV_DIR}; renaming to ${path.basename(stale)} and starting fresh.`);
  fs.renameSync(ENV_DIR, stale);
  fs.mkdirSync(ENV_DIR, { recursive: true });
  log(`Old env left at ${stale} -- safe to delete after this run.`);
}

// ---------------------------------------------------------------------------

/**
 * Remove leftover pip-* temp directories from the project root that were
 * left behind by previously interrupted runs (pip cannot always clean up
 * on Ctrl+C, and without TEMP/TMP set it defaults to the current
 * directory). Only matches pip's specific naming patterns, and only inside
 * the project root -- never touches user files.
 */
function cleanLeftoverPipDirs() {
  const patterns = [
    /^pip-build-tracker-/,
    /^pip-install-/,
    /^pip-unpack-/,
    /^pip-ephem-wheel-cache-/,
    /^pip-req-build-/,
  ];
  let removed = 0;
  let entries;
  try { entries = fs.readdirSync(ROOT, { withFileTypes: true }); } catch { return; }
  for (const e of entries) {
    if (!e.isDirectory()) continue;
    if (!patterns.some((re) => re.test(e.name))) continue;
    try {
      fs.rmSync(path.join(ROOT, e.name), { recursive: true, force: true, maxRetries: 3, retryDelay: 100 });
      removed++;
    } catch { /* best effort */ }
  }
  if (removed > 0) log(`Cleaned ${removed} leftover pip temp dir(s) from ${ROOT}`);
}

async function stagePython() {
  const prefix = `https://github.com/astral-sh/python-build-standalone/releases/download/${config.pbsTag}`;

  log("Fetching SHA256SUMS from python-build-standalone...");
  const sums = (await fetchBuffer(`${prefix}/SHA256SUMS`)).toString("utf8");

  const minor = config.pythonMinor.replace(".", "\\.");
  const re = new RegExp(
    `^([0-9a-f]{64})\\s+(cpython-${minor}\\.\\d+\\+${config.pbsTag}-${TRIPLE}-install_only_stripped\\.tar\\.gz)$`,
    "m"
  );
  const m = sums.match(re);
  if (!m) throw new Error(`No CPython ${config.pythonMinor} asset for ${TRIPLE} in release ${config.pbsTag}`);
  const [, expected, asset] = m;

  fs.mkdirSync(CACHE, { recursive: true });
  const archive = path.join(CACHE, asset);

  if (fs.existsSync(archive)) {
    log(`Checking cached ${asset} (${fmtBytes(fs.statSync(archive).size)}) ...`);
    const got = sha256(archive);
    if (got === expected) {
      log(`Cache hit: ${asset}`);
    } else {
      log(`Cache mismatch (got ${got.slice(0, 12)}… expected ${expected.slice(0, 12)}…), re-downloading`);
      await downloadFile(`${prefix}/${encodeURIComponent(asset)}`, archive, asset);
    }
  } else {
    await downloadFile(`${prefix}/${encodeURIComponent(asset)}`, archive, asset);
  }

  const got = sha256(archive);
  if (got !== expected) throw new Error(`Checksum mismatch for ${asset}`);
  log("Checksum verified ✓");

  // Resolve the interpreter path first so we can decide whether to reuse.
  const py = IS_WIN ? path.join(ENV_DIR, "python", "python.exe") : path.join(ENV_DIR, "python", "bin", "python3");

  // ENV_SOURCE=skip means "do not touch the installed environment": the caller
  // is adding browsers or rebuilding the archive on top of an existing tree.
  // Wiping ENV_DIR here would destroy the packages and then installLock (skip)
  // would leave the env empty, so reuse it in place when the interpreter exists.
  if (ENV_SOURCE === "skip" && fs.existsSync(py)) {
    log("Extracting Python... (skipped: ENV_SOURCE=skip, reusing existing env)");
    return { py, asset };
  }

  prepareEnvDir();
  log("Extracting Python...");
  const ms = run(TAR, ["-xzf", archive, "-C", ENV_DIR]);
  log(`Extracted in ${(ms / 1000).toFixed(1)}s`);

  if (!fs.existsSync(py)) throw new Error(`Interpreter not found after extract: ${py}`);
  return { py, asset };
}

/** Filter a pip lock file down to the given package names (normalized). */
function filterLock(lockFile, keepNames) {
  const text = fs.readFileSync(lockFile, "utf8");
  const lines = text.split(/\r?\n/);
  const out = [];
  let keep = false;
  for (const line of lines) {
    const m = line.match(/^([A-Za-z0-9_.-]+)==/);
    if (m) {
      const norm = m[1].toLowerCase().replace(/_/g, "-");
      keep = keepNames.has(norm);
    }
    if (keep) out.push(line);
  }
  return out.join("\n") + "\n";
}

/** Parse a pip lock file (name==version lines) into Map<normalized-name, version>. */
function parseLockVersions(lockFile) {
  const text = fs.readFileSync(lockFile, "utf8");
  const versions = new Map();
  for (const line of text.split(/\r?\n/)) {
    const m = line.match(/^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+-]+)/);
    // PEP 503 normalization: collapse any run of [-_.] into a single '-'.
    // "jaraco.classes" and "jaraco-classes" must map to the same key.
    if (m) versions.set(m[1].toLowerCase().replace(/[-_.]+/g, "-"), m[2]);
  }
  return versions;
}

/** Enumerate installed distributions in an interpreter's site-packages. */
function listInstalledVersions(py) {
  const r = spawnSync(py, ["-c",
    "import importlib.metadata as m; print('\\n'.join(f'{d.metadata[\"Name\"]}=={d.version}' for d in m.distributions()))"
  ], { encoding: "utf8", env: PY_ENV });
  if (r.status !== 0) return null;
  const versions = new Map();
  for (const line of (r.stdout || "").split(/\r?\n/)) {
    const m = line.match(/^([A-Za-z0-9_.-]+)==(.+)$/);
    // PEP 503 normalization: collapse any run of [-_.] into a single '-'.
    // "jaraco.classes" and "jaraco-classes" must map to the same key.
    if (m) versions.set(m[1].toLowerCase().replace(/[-_.]+/g, "-"), m[2]);
  }
  return versions;
}

/**
 * Compare installed versions against the lock file. Logs the first few
 * mismatches. With PELDRUN_ENV_STRICT=1, any mismatch aborts the build.
 */
function verifyVersionsMatchLock(py, lockFile) {
  const expected = parseLockVersions(lockFile);
  const installed = listInstalledVersions(py);
  if (!installed) {
    log("version check: could not enumerate installed packages, skipping");
    return;
  }

  const missing = [];
  const mismatched = [];
  const extra = [];
  for (const [name, version] of expected) {
    const got = installed.get(name);
    if (!got) missing.push(`${name}==${version}`);
    else if (got !== version) mismatched.push(`${name}: expected=${version} got=${got}`);
  }
  // The lock is the complete closure (installed with --no-deps), so every other
  // distribution is foreign, for example one carried over from a developer venv.
  for (const [name, version] of installed) {
    if (!expected.has(name) && !BUNDLED_TOOLING.has(name)) extra.push(`${name}==${version}`);
  }

  if (missing.length === 0 && mismatched.length === 0 && extra.length === 0) {
    log(`version check: all ${expected.size} packages match the lock, nothing else is installed`);
    return;
  }

  log(`version check: ${missing.length} missing, ${mismatched.length} mismatched, ${extra.length} not in the lock (lock has ${expected.size})`);
  for (const m of missing.slice(0, 10)) log(`  MISSING: ${m}`);
  for (const m of mismatched.slice(0, 10)) log(`  MISMATCH: ${m}`);
  for (const m of extra.slice(0, 10)) log(`  EXTRA: ${m}`);
  if (missing.length > 10) log(`  ... and ${missing.length - 10} more missing`);
  if (mismatched.length > 10) log(`  ... and ${mismatched.length - 10} more mismatched`);
  if (extra.length > 10) log(`  ... and ${extra.length - 10} more not in the lock`);

  if (STRICT_VERSIONS) {
    throw new Error("The environment does not match the lock (strict mode, PELDRUN_ENV_STRICT=0 disables): see above");
  }
  log("version check: continuing anyway (set PELDRUN_ENV_STRICT=1 to abort)");
}

/**
 * Copy site-packages from a developer venv into the embedded environment.
 * Skips pip/setuptools/wheel so the embedded Python keeps its own copies
 * (they ship with it and are not listed in the lock), and skips editable-
 * install .pth markers that would point outside the embedded env.
 */
function copySitePackagesFromVenv(py) {
  if (!ENV_SOURCE_PATH) throw new Error("PELDRUN_ENV_SOURCE=venv requires PELDRUN_ENV_SOURCE_PATH");
  const srcPy = IS_WIN
    ? path.join(ENV_SOURCE_PATH, "Scripts", "python.exe")
    : path.join(ENV_SOURCE_PATH, "bin", "python3");
  if (!fs.existsSync(srcPy)) throw new Error(`Source venv python not found: ${srcPy}`);

  // Require matching major.minor to avoid ABI mismatch on compiled wheels.
  const pyVer = (bin, env) => spawnSync(bin, ["-c",
    "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
  ], { encoding: "utf8", env }).stdout.trim();
  const vEnv = pyVer(py, PY_ENV);
  const vSrc = pyVer(srcPy, { ...process.env, PYTHONNOUSERSITE: "1" });
  if (vEnv !== vSrc) {
    throw new Error(`Python version mismatch: embedded=${vEnv} venv=${vSrc} — refusing to copy compiled wheels`);
  }
  log(`copy: python version match (${vEnv})`);

  // Resolve site-packages paths on both interpreters.
  const sitePath = (bin, env) => spawnSync(bin, ["-c",
    "import sysconfig; print(sysconfig.get_paths()['purelib'])"
  ], { encoding: "utf8", env }).stdout.trim();
  const dst = sitePath(py, PY_ENV);
  const src = sitePath(srcPy, { ...process.env, PYTHONNOUSERSITE: "1" });
  if (!fs.existsSync(src)) throw new Error(`Source site-packages not found: ${src}`);
  log(`copy: ${src} -> ${dst}`);

  // Skip packages that ship with the embedded Python; overwriting pip with the
  // venv's pip can break the embedded interpreter's own installer.
  const SKIP_PREFIXES = ["pip", "setuptools", "wheel", "_distutils_hack", "pkg_resources"];
  const SKIP_EXACT = new Set(["_virtualenv.pth", "_virtualenv.py", "distutils-precedence.pth"]);
  const isSkipped = (name) => {
    const low = name.toLowerCase();
    if (SKIP_EXACT.has(low)) return true;
    if (low.startsWith("__editable__")) return true;      // editable installs
    if (low.endsWith(".egg-link")) return true;          // legacy editable installs
    return SKIP_PREFIXES.some((p) => low === p || low.startsWith(p + "-") || low.startsWith(p + "_"));
  };

  const t0 = Date.now();
  const entries = fs.readdirSync(src, { withFileTypes: true });
  let copied = 0, skipped = 0;
  for (const e of entries) {
    if (isSkipped(e.name)) { skipped++; continue; }
    const sp = path.join(src, e.name);
    const dp = path.join(dst, e.name);
    fs.cpSync(sp, dp, { recursive: true, force: true });
    copied++;
    if (copied % 50 === 0) prog(`copy: ${copied} entries (${skipped} skipped) ...`);
  }
  progEnd();
  log(`copy: ${copied} entries copied, ${skipped} skipped, in ${((Date.now() - t0) / 1000).toFixed(1)}s`);
}

async function installLock(py) {
  const lock = path.join(DESKTOP, "locks", `${KEY}.txt`);
  if (!fs.existsSync(lock)) throw new Error(`Missing lock file ${lock} — run "npm run lock" (needs uv)`);

  if (ENV_SOURCE === "skip") {
    log("installLock: skipped (PELDRUN_ENV_SOURCE=skip), verifying what is already installed");
    verifyVersionsMatchLock(py, lock);
    assertIsolated(py);
    return lock;
  }

  if (ENV_SOURCE === "venv") {
    log(`installLock: copying from venv ${ENV_SOURCE_PATH} (offline only)`);
    copySitePackagesFromVenv(py);
    verifyVersionsMatchLock(py, lock);
    assertIsolated(py);
    return lock;
  }

  if (ENV_SOURCE === "venv+pip") {
    log(`installLock: hybrid — copy from venv, then pip-install only missing/mismatched`);
    copySitePackagesFromVenv(py);

    // Compute the exact diff between what the lock wants and what's now installed.
    const expected = parseLockVersions(lock);
    const installed = listInstalledVersions(py) || new Map();
    const toInstall = new Set();
    for (const [name, version] of expected) {
      const got = installed.get(name);
      if (!got || got !== version) toInstall.add(name);
    }

    if (toInstall.size === 0) {
      log("hybrid: venv matches lock perfectly, nothing to fetch from the index");
      assertIsolated(py);
      return lock;
    }

    log(`hybrid: ${toInstall.size} of ${expected.size} packages need download (missing or mismatched)`);

    // Preserve pip's hash blocks by filtering the original lock, not rewriting it.
    const filtered = path.join(BUILD, ".hybrid-reqs.txt");
    fs.writeFileSync(filtered, filterLock(lock, toInstall));

    const indexUrl = process.env.PELDRUN_PIP_INDEX_URL || "";
    const indexArgs = indexUrl ? ["--index-url", indexUrl] : [];
    const timeoutMs = Number(process.env.PELDRUN_PIP_TIMEOUT_MS || 30 * 60 * 1000);
    const verbose = (() => {
      const v = process.env.PELDRUN_PIP_VERBOSE;
      if (v === "0") return [];
      if (v === "2" || v === "vv") return ["-vv"];
      return ["-v"];
    })();

    await runStreaming(
      py,
      [
        "-m", "pip", "install",
        "--disable-pip-version-check",
        "--no-warn-script-location",
        "--require-hashes", "--no-deps",
        "--no-input",
        "--progress-bar", "off",
        "--timeout", process.env.PELDRUN_PIP_SOCKET_TIMEOUT || "30",
        "--retries", process.env.PELDRUN_PIP_RETRIES || "1",
        ...verbose,
        ...indexArgs,
        "-r", filtered,
      ],
      { label: "pip-diff", timeoutMs }
    );

    verifyVersionsMatchLock(py, lock);
    assertIsolated(py);
    return lock;
  }

  if (ENV_SOURCE !== "pip") {
    throw new Error(`Unknown PELDRUN_ENV_SOURCE: ${ENV_SOURCE} (expected pip|venv|skip)`);
  }

  const lockText = fs.readFileSync(lock, "utf8");
  const pkgCount = (lockText.match(/^[A-Za-z0-9_.-]+==/gm) || []).length;

  // Optional mirror: lets you route around a slow/blocked pypi.org.
  const indexUrl = process.env.PELDRUN_PIP_INDEX_URL || "";
  const indexArgs = indexUrl ? ["--index-url", indexUrl] : [];
  log(`pip: ${pkgCount} pinned packages from ${path.basename(lock)}${indexUrl ? ` via ${indexUrl}` : ""}`);

  const timeoutMs = Number(process.env.PELDRUN_PIP_TIMEOUT_MS || 30 * 60 * 1000);
  // pip 26+ buffers default-mode output until the first resolution completes,
  // which under a slow link means minutes of silence. -v emits setup messages
  // ("Looking in indexes", per-package fetches) immediately, so progress is
  // visible in the streamed log even when the network is slow.
  // Values: "0" = no flag, "2"/"vv" = -vv, otherwise -v.
  const verbose = (() => {
    const v = process.env.PELDRUN_PIP_VERBOSE;
    if (v === "0") return [];
    if (v === "2" || v === "vv") return ["-vv"];
    return ["-v"];
  })();

  await runStreaming(
    py,
    [
      "-m", "pip", "install",
      "--disable-pip-version-check",
      "--no-warn-script-location",
      "--require-hashes", "--no-deps",
      "--no-input",
      "--progress-bar", "off",  // we stream line-by-line; \r bars look ugly in logs
      "--timeout", process.env.PELDRUN_PIP_SOCKET_TIMEOUT || "30",
      "--retries", process.env.PELDRUN_PIP_RETRIES || "1",
      ...verbose,
      ...indexArgs,
      ...(indexUrl ? ["--trusted-host", new URL(indexUrl).hostname] : []),
      "-r", lock,
    ],
    { label: "pip", timeoutMs }
  );
  assertIsolated(py);
  return lock;
}

/** Fail the build if the packages did not land inside the environment we are about to archive. */
function assertIsolated(py) {
  const r = spawnSync(py, ["-c", "import fastapi, sys; print(fastapi.__file__)"], { encoding: "utf8", env: PY_ENV });
  const where = (r.stdout || "").trim();
  const norm = (p) => path.resolve(p).toLowerCase();
  if (r.status !== 0 || !norm(where).startsWith(norm(ENV_DIR))) {
    throw new Error(
      `Packages are not inside the embedded environment (fastapi resolved to: ${where || r.stderr}). ` +
        "Something on this machine leaked into the build; delete desktop/build and retry."
    );
  }
  log(`Isolation OK: fastapi @ ${where}`);
}

async function installBrowsers(py) {
  if (!config.includeBrowsers || process.env.PELDRUN_SKIP_BROWSERS === "1") {
    log("browsers: skipped (PELDRUN_SKIP_BROWSERS=1 or includeBrowsers=false)");
    return false;
  }
  const dir = path.join(ENV_DIR, "browsers");
  const timeoutMs = Number(process.env.PELDRUN_PIP_TIMEOUT_MS || 30 * 60 * 1000);
  await runStreaming(
    py,
    ["-m", "playwright", "install", "chromium"],
    { env: { ...PY_ENV, PLAYWRIGHT_BROWSERS_PATH: dir }, label: "playwright", timeoutMs }
  );
  const ok = fs.existsSync(dir);
  log(`browsers: ${ok ? "installed" : "NOT installed"}`);
  return ok;
}

/** Drop bundled test suites; large (pandas, matplotlib, numpy ...) and never imported at runtime. */
function trimSitePackages(py) {
  if (process.env.PELDRUN_NO_TRIM === "1") {
    log("trim: skipped (PELDRUN_NO_TRIM=1)");
    return;
  }
  const purelib = spawnSync(py, ["-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"], {
    encoding: "utf8",
    env: PY_ENV,
  }).stdout.trim();
  log(`trim: walking ${purelib} ...`);

  let removed = 0;
  let scanned = 0;
  const t0 = Date.now();
  const walk = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      if (!e.isDirectory()) continue;
      scanned++;
      const p = path.join(dir, e.name);
      if (e.name === "tests" || e.name === "test") {
        fs.rmSync(p, { recursive: true, force: true });
        removed++;
      } else if (e.name !== "__pycache__") {
        walk(p);
      }
      if (scanned % 250 === 0) prog(`trim: ${scanned} dirs scanned, ${removed} test dirs removed`);
    }
  };
  walk(purelib);
  progEnd();
  log(`trim: removed ${removed} test dirs (scanned ${scanned} in ${((Date.now() - t0) / 1000).toFixed(1)}s)`);
}

function precompile(py) {
  // checked-hash pycs stay valid when installers or file copies change mtimes.
  const stdlib = spawnSync(py, ["-c", "import sysconfig; print(sysconfig.get_paths()['stdlib'])"], {
    encoding: "utf8",
    env: PY_ENV,
  }).stdout.trim();

  log("compileall: compiling stdlib (checked-hash) — this can take a few minutes on Windows...");
  const t0 = Date.now();
  const r = spawnSync(py, ["-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "checked-hash", stdlib], {
    stdio: "inherit",
    env: PY_ENV,
  });
  if (r.status !== 0) console.warn("compileall reported files that do not compile (legacy Python 2 files in packages; harmless)");
  log(`compileall: done in ${((Date.now() - t0) / 1000).toFixed(1)}s`);
}

/**
 * macOS: Apple Silicon refuses unsigned arm64 Mach-O files. Wheels and the
 * standalone interpreter normally carry ad-hoc signatures already; re-signing
 * ad hoc makes that certain. Best effort, UNTESTED here (needs a Mac).
 */
function adHocSignMacBinaries() {
  if (process.platform !== "darwin") return;
  log("codesign: ad-hoc signing Mach-O binaries...");
  const t0 = Date.now();
  const MAGIC = new Set(["feedface", "feedfacf", "cafebabe", "cffaedfe", "cefaedfe", "bebafeca"]);
  let signed = 0, failed = 0;
  const walk = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, e.name);
      if (e.isSymbolicLink()) continue;
      if (e.isDirectory()) { walk(p); continue; }
      if (!e.isFile() || fs.statSync(p).size < 4) continue;
      const fd = fs.openSync(p, "r");
      const buf = Buffer.alloc(4);
      fs.readSync(fd, buf, 0, 4, 0);
      fs.closeSync(fd);
      if (!MAGIC.has(buf.toString("hex"))) continue;
      const r = spawnSync("codesign", ["--force", "--sign", "-", p], { stdio: "ignore" });
      r.status === 0 ? signed++ : failed++;
    }
  };
  walk(ENV_DIR);
  log(`codesign: signed ${signed}, failed ${failed} in ${((Date.now() - t0) / 1000).toFixed(1)}s`);
}

// ---------------------------------------------------------------------------

enforceSourcePolicy();
log(`Building environment for ${KEY} (${TRIPLE})`);
log(`Python ${process.version} on ${os.type()} ${os.release()}`);

cleanLeftoverPipDirs();

const { py, asset } = await stagePython();
const lockFile = await installLock(py);
const hasBrowsers = await installBrowsers(py);
trimSitePackages(py);
precompile(py);
adHocSignMacBinaries();

const id = createHash("sha256")
  .update(
    JSON.stringify({
      key: KEY,
      lock: sha256(lockFile),
      python: asset,
      revision: config.envRevision,
      trimmed: process.env.PELDRUN_NO_TRIM !== "1",
      browsers: hasBrowsers,
      // Official ("pip") ids are unchanged; every other source gets an id of its own.
      ...(UNVERIFIED ? { source: ENV_SOURCE } : {}),
    })
  )
  .digest("hex")
  .slice(0, 16);

const info = {
  id,
  platform: KEY,
  python: IS_WIN ? "python/python.exe" : "python/bin/python3",
  hasBrowsers,
  source: ENV_SOURCE,
  verified: !UNVERIFIED,
  file: `peldrun-env-${id}-${KEY}${UNVERIFIED ? "-unverified" : ""}.tar.gz`,
  sha256: null,
  size: null,
  url: null,
};

if (process.env.PELDRUN_NO_ARCHIVE !== "1") {
  fs.rmSync(ARCHIVE_DIR, { recursive: true, force: true });
  fs.mkdirSync(ARCHIVE_DIR, { recursive: true });
  const out = path.join(ARCHIVE_DIR, info.file);

  const entries = fs.readdirSync(ENV_DIR);
  log(`archive: creating ${info.file} from ${entries.length} top-level entries (single-threaded gzip — usually the slowest step)...`);
  const t0 = Date.now();
  run(TAR, ["-czf", out, "-C", ENV_DIR, ...entries]);
  info.sha256 = sha256(out);
  info.size = fs.statSync(out).size;
  fs.writeFileSync(`${out}.sha256`, `${info.sha256}  ${info.file}\n`);
  log(`archive: done in ${((Date.now() - t0) / 1000).toFixed(1)}s, ${fmtBytes(info.size)}`);

  const template = process.env.PELDRUN_ENV_URL_TEMPLATE || "";
  info.url = template ? template.replace("{id}", id).replace("{file}", info.file) : null;
}

fs.writeFileSync(path.join(BUILD, "env.json"), JSON.stringify(info, null, 2));
log(`Environment ${id} staged for ${KEY}${info.size ? ` (${fmtBytes(info.size)} archive)` : ""}`);
log(`Total: ${((Date.now() - START) / 1000).toFixed(1)}s`);
