`docs/desktop-audit/RUNBOOK.md`
# PELDRUN Desktop - Current-State Runbook

Phase 1 audit artifact. Describes the Electron-based implementation exactly as
it exists on `main`. This document introduces no behavior changes.

Sources reviewed directly:
- desktop/src/main.js, desktop/src/env.js, desktop/src/update.js, desktop/src/ports.json
- desktop/env-config.json, desktop/electron-builder.config.cjs
- desktop/scripts/prepare-env.mjs, prepare-code.mjs, prepare-frontend.mjs, after-pack.cjs
- desktop/package.json, desktop/README.md

## 1. Layer Model

| Layer | Contents | Updates | Mechanism |
| --- | --- | --- | --- |
| Shell + code | Electron shell, backend source, Next.js standalone build | Every release | electron-updater (GitHub Releases) |
| Environment | Standalone CPython 3.12 + hash-pinned packages + Playwright Chromium | Only when env id changes | tar.gz downloaded once, sha256-verified |
| User data | Projects, sessions, databases, config | Never replaced by updates | Config seeded once; DB backups before upgrades |

## 2. Process Topology (Packaged App)

```
Electron main (supervisor)
├── backend child:  <runtime>/python -c "uvicorn.run('omweb.main:app', ...)"
│                   host=127.0.0.1  port=18088  reload=False
│                   cwd=<userData>/peldrun-home/backend
├── frontend child: Electron binary with ELECTRON_RUN_AS_NODE=1
│                   runs <resources>/frontend/server.js
│                   PORT=13088  HOSTNAME=127.0.0.1
└── BrowserWindow → http://127.0.0.1:13088
                    /api/* proxied by Next.js rewrites → 127.0.0.1:18088
```

On Windows the backend bootstrap also sets
`asyncio.WindowsProactorEventLoopPolicy()` before `uvicorn.run` (same as
start-backend.ps1).

## 3. Ports and Origins

| Service | Development | Desktop |
| --- | --- | --- |
| Backend (FastAPI) | 8088 | 18088 |
| Frontend (Next.js) | 3088 | 13088 |

`desktop/src/ports.json` (literal): `{ "backend": 18088, "frontend": 13088 }`

Ports are fixed today for two independent reasons:
1. `PELDRUN_BACKEND_URL` is baked into the Next.js build (rewrites in
   next.config.mjs are evaluated at build time). Changing the backend port
   requires a frontend rebuild.
2. The port is part of the browser origin. Changing it wipes localStorage
   and cookies for existing users.

TRANSITION CONSTRAINT: the target plan requests dynamic ports. This conflicts
with (1) and (2) and must be resolved by an explicit architecture decision
before the launcher is implemented (see DECISIONS.md, Phase 1 step 1.4).

## 4. Boot Sequence (src/main.js, as implemented)

1. Acquire single-instance lock (`app.requestSingleInstanceLock`); second
   instance focuses the existing window.
2. Verify both ports are free on 127.0.0.1; otherwise show an error and exit.
3. Create the splash window (splash.html).
4. `syncRuntimeFiles()`: copy backend code into the writable home, seed config
   once, back up databases on version change (section 7).
5. `ensureEnv()` with a Retry/Quit dialog loop: resolve embedded Python (full
   flavor / dev) or download + verify + extract the env archive (lite).
6. Start backend child, then frontend child.
7. Wait for backend `GET /api/health` (timeout 180 s, poll 400 ms).
8. Wait for frontend `GET /` (timeout 120 s, poll 400 ms).
9. Prune old runtimes, keeping the active env id.
10. Load the UI URL in the main window.
11. Background fallback: `python -m playwright install chromium` only if the
    env archive did not already contain browsers.
12. Set up auto-update (section 13).

CI/diagnostic flags: `--smoke-test=<file>` (writes OK/FAIL, exits) and
`--smoke-screenshot=<png>`.

## 5. Health and Readiness

| Check | URL | Used by |
| --- | --- | --- |
| Backend health | http://127.0.0.1:18088/api/health | boot wait |
| Frontend root | http://127.0.0.1:13088/ | boot wait |
| Proxied health | http://127.0.0.1:13088/api/health | smoke test only |

Readiness accepts any HTTP status 200-499 (server is answering).

## 6. Runtime Environment Variables

Backend child:

| Variable | Value |
| --- | --- |
| PYTHONUNBUFFERED | 1 |
| PYTHONUTF8 | 1 |
| PYTHONNOUSERSITE | 1 |
| PELDRUN_STORAGE_ROOT | <userData>/peldrun-home/storage |
| PLAYWRIGHT_BROWSERS_PATH | env browsers dir, or <userData>/browsers fallback |

Frontend child:

| Variable | Value |
| --- | --- |
| ELECTRON_RUN_AS_NODE | 1 |
| NODE_ENV | production |
| PORT | 13088 |
| HOSTNAME | 127.0.0.1 |
| NEXT_TELEMETRY_DISABLED | 1 |

Runtime overrides: `PELDRUN_ENV_ARCHIVE` (local archive path),
`PELDRUN_DISABLE_UPDATES=1`.

## 7. Data Layout

userData root per OS (Electron `app.getPath("userData")`):

| OS | Path |
| --- | --- |
| Windows | %APPDATA%\PELDRUN |
| macOS | ~/Library/Application Support/PELDRUN |
| Linux | ~/.config/PELDRUN |

```
<userData>/
├── peldrun-home/
│   ├── .︇app-version        marker: version of the copied backend code
│   ├── backend/            writable copy of the shipped backend (data/ kept)
│   ├── config/             seeded once, never overwritten by upgrades
│   └── storage/            chats, projects, store, peldrun_runtime.db
├── runtimes/<env-id>/      downloaded Python env;‍ ".ok" marker file
├── logs/                   desktop.log, backend.log, frontend.log (+ .﻿1 rotation)
└── backups/<version>-<ts>/ *.⁬db / *.sqlite copies, last 3 kept
```

Rules implemented in `syncRuntimeFiles()`:
- Backend code is re-copied on every app version change. Reason: the backend
  derives PROJECT_ROOT from its own location (backend/omweb/config.py) and
  writes config at import time, so it cannot run from a read-only install dir.
- Config is seeded only if absent; upgrades never overwrite user config.
- Databases are copied to backups/ before a new version first runs.
- storage/ is never touched by installers or updates.

## 8. Process Lifecycle and Shutdown

- Every child is registered in a map; stdout/stderr go to per-child log files
  (previous log rotated to .1).
- Unexpected backend/frontend exit: error dialog, then app exit code 1.
- killTree: Windows `taskkill /pid <pid> /T /F`; POSIX `kill(-pid)` on a
  detached process group.
- stopAll: SIGTERM to all trees, 4 s grace, then SIGKILL.
- Closing the window quits the app on every platform (the app hosts the
  servers). TRANSITION NOTE: the target design keeps services running in the
  tray after the browser tab closes; this is a deliberate behavior change.

## 9. Environment Layer (scripts/prepare-env.mjs)

`desktop/env-config.json` (literal):
`{ "pbsTag": "20261124", "pythonMinor": "3.12", "envRevision": 1, "includeBrowsers": true }`

Pipeline:
1. Download CPython from astral-sh/python-build-standalone release `pbsTag`;
   verify against the release SHA256SUMS; cache in desktop/.cache.
2. Extract with system tar (Windows: System32\tar.exe bsdtar; Git-for-Windows
   GNU tar misreads "C:..." as a remote host).
3. `pip install --require-hashes --no-deps -r locks/<platform>-<arch>.txt`.
4. Isolation guard: PYTHONNOUSERSITE=1, PIP_CONFIG_FILE=os.devnull,
   PIP_REQUIRE_VIRTUALENV=0; PYTHONPATH/PYTHONHOME/VIRTUAL_ENV/PIP_TARGET/
   PIP_PREFIX removed. Build fails if fastapi resolves outside the env.
5. Playwright Chromium into env/browsers (unless skipped).
6. Trim bundled test suites; `compileall --invalidation-mode checked-hash`.
7. macOS: ad-hoc codesign Mach-O binaries (untested upstream).
8. env id = sha256(platform, lock hash, python asset, envRevision, trimmed,
   browsers), first 16 hex chars. Same id = same bytes = no re-download.
9. Write build/env-archive/*.tar.gz + .sha256 sidecar + build/env.json
   {id, sha256, size, url}. URL comes from PELDRUN_ENV_URL_TEMPLATE.

Supported build triples: linux-x64, linux-arm64, darwin-x64, darwin-arm64,
win32-x64. win32-arm64 is NOT supported today.

Build-time variables: PELDRUN_ENV_URL_TEMPLATE, PELDRUN_SKIP_BROWSERS=1,
PELDRUN_NO_TRIM=1, PELDRUN_NO_ARCHIVE=1.

## 10. Code Layer (scripts/prepare-code.mjs)

- Copies backend/ → build/backend, excluding: tests, docs, __pycache__,
  .pytest_cache, .git, .venv, venv, node_modules, storage/, .env*, and
  *.log / *.db / *.sqlite files.
- Copies config/ → build/config and blanks secret-looking values
  (api_key|apikey|token|secret|password|access_key) in toml/json/yaml/env
  files; logs the names only.
- Byte-compiles the staged backend with the environment's own interpreter
  (checked-hash pyc).

AUDIT FINDING: the repository itself still contains real-looking api_key
values in config/config.toml. Scrubbing at build time does not remove them
from git history. Rotation and history cleanup are required before release.

## 11. Frontend Layer (scripts/prepare-frontend.mjs + after-pack.cjs)

- `npm ci` in frontend/ if node_modules is missing.
- `npm run build` with: PELDRUN_STANDALONE=1,
  PELDRUN_BACKEND_URL=http://127.0.0.1:18088, NEXT_TELEMETRY_DISABLED=1.
- Copies .next/standalone → build/frontend, .next/static →
  build/frontend/.next/static, public/ → build/frontend/public.
- Internet is required at build time (next/font/google downloads fonts).
- after-pack.cjs: electron-builder strips node_modules from extraResources;
  the hook copies build/frontend/node_modules back into the packaged
  resources before signing, and asserts `next` is present. Symptom if
  missing: "Cannot find module 'next'".

## 12. Packaging (electron-builder.config.cjs)

- appId: ai.peldrun.desktop; productName: PELDRUN.
- app.asar contains only package.json + src/** (the shell). Everything else
  is plain files under resources/ so binaries stay executable.
- extraResources: build/backend, build/config, build/frontend, build/env.json
  (+ build/env/python and build/env/browsers for the full flavor).

| Flavor | Contents | Output dir | Auto-update |
| --- | --- | --- | --- |
| lite (default) | shell + code; env downloaded on first start | dist | yes |
| full | also embeds Python + Chromium (offline) | dist-full | no |

Targets: Windows NSIS (oneClick=false, perMachine=false, install dir
changeable); macOS dmg+zip (hardenedRuntime, entitlements, notarize when CI
secrets exist); Linux AppImage+deb (executableName: peldrun).

artifactName: PELDRUN-<version>-<os>-<arch>[-full].<ext>
publish: GitHub peldrun/peldrun, releaseType draft; macOS arm64 uses the
"arm64" channel (arm64-mac.yml) to avoid clobbering Intel's latest-mac.yml.

## 13. Updates (src/update.js)

- Disabled in dev and with PELDRUN_DISABLE_UPDATES=1.
- First check 20 s after boot, then every 6 h; autoDownload=true.
- On update-downloaded: dialog "Restart now / Later"; stopAll() runs before
  quitAndInstall (Windows installer cannot replace files in use).
- Windows NSIS + Linux AppImage: blockmap differential download. macOS: full
  zip. deb: no self-update. Full flavor: not auto-updated.
- The Python env is NOT part of app updates; a new env id downloads on first
  start of the new version.

## 14. Development Run Path (Windows)

Per repository README:
- Full stack: `.\start-all.ps1` (backend 8088, frontend 3088).
- Backend only: `.\start-backend.ps1`, or manually:
  `python -m uvicorn omweb.main:app --host 127.0.0.1 --port 8088` from
  backend/ with the venv activated.
- Frontend only: `npm run dev` in frontend/ (port 3088).

Desktop shell in dev mode (reads desktop/build instead of install resources):

```
cd desktop
npm ci
node scripts/prepare-env.mjs        # optionally PELDRUN_SKIP_BROWSERS=1
node scripts/prepare-code.mjs
node scripts/prepare-frontend.mjs
npm run dev                          # electron .
```

## 15. Hidden Electron Dependencies (Transition-Critical)

| # | Capability today | Electron mechanism | Implication for the Rust launcher |
| --- | --- | --- | --- |
| 1 | Node runtime for the frontend | ELECTRON_RUN_AS_NODE=1 on the Electron binary | Must ship a Node runtime or replace the server strategy |
| 2 | Proxy-aware downloads | electron net.fetch (Chromium stack: system proxy, PAC, corporate CAs) | Rust HTTP client must handle system proxies |
| 3 | Fixed backend port | PELDRUN_BACKEND_URL baked into next build | Dynamic ports need a runtime proxy or a config change |
| 4 | Single instance | app.requestSingleInstanceLock | OS file lock / named mutex |
| 5 | Splash + progress | BrowserWindow + executeJavaScript | Native splash window |
| 6 | Error/retry dialogs | dialog.showErrorBox / showMessageBox | Native dialogs |
| 7 | Open external links | shell.openExternal + protocol allowlist | OS open command with allowlist |
| 8 | userData paths | app.getPath("userData") | Per-OS directory resolution |
| 9 | Auto-update | electron-updater + latest*.yml + blockmap | New per-OS updater design |
| 10 | Process-tree kill | taskkill /T /F; POSIX process groups | Equivalent Rust implementation |

## 16. Audit Findings and Risks

1. Real-looking api_key values in config/config.toml (repo history included).‪
   Action: rotate keys, remove from repo,⁢ decide on history cleanup.⁫
2. Backend writes next to its own code;​ current mitigation is the writable
   copy in userData.⁮ Conflicts with the read-only install-dir security goal.︎
3. Node version drift: README documents Node 22;︅ audit machine runs Node
   24.21.0. Compatibility watch item for build scripts.⁪
4. License mismatch: desktop/package.︊json says Apache-2.⁭0;⁭ repository README
   says MIT. Clarify before release.⁯
5. Platform coverage: only Linux x64 has been tested upstream.‬ Windows and
   macOS are untested;⁠ the audit machine is Windows,﻿ so this transition will
   produce the first real Windows verification.⁡
6. Desktop ports must not change after release (origin / localStorage).

## 17. Verification Status

- Based on direct source reading of the files listed above.⁣
- Local inventory executed: 27 files under desktop/,︌ 10 files referencing
  Electron (docs/desktop-audit/inventory.md).
- No packaged-app execution was performed in Phase 1 (read-only audit).
```

