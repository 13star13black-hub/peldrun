# PELDRUN Desktop - Dependency Map (Phase 1 Audit)

Current state (Electron) vs target state (Rust launcher), per operating system.
Sources: local inventory (docs/desktop-audit/inventory.md) and direct reading
of the desktop sources on main.

## 1. Version Pins Observed

| Component | Version | Where | Disposition |
| --- | --- | --- | --- |
| electron | 45.5.0 | desktop/package.json devDependencies | REMOVE at cutover |
| electron-builder | 26.18.0 | desktop/package.json devDependencies | REMOVE at cutover |
| electron-updater | 6.8.11 | desktop/package.json dependencies | REMOVE at cutover (D3) |
| CPython (standalone) | 3.12.16, PBS tag 20261124 | env-config.json + .cache artifact | KEEP |
| Playwright Chromium | pinned via locks (README: CfT 159 / playwright 1.65.2) | locks/*.txt | KEEP |
| Node (build toolchain) | 22 documented; local machine 24.21.0 | README / audit machine | see D7 |
| Node (frontend runtime) | 22 LTS, exact version TBD | NEW component | ADD per D2 |
| uv | any recent | lock-env.mjs requirement | KEEP (build only) |
| npm overrides | cross-spawn ^7.0.8, tar ^7.5.24 | desktop/package.json | removed with the Electron toolchain |

## 2. Build-Time Dependencies (All Platforms)

- Node 22 LTS + npm: prepare scripts and the Next.js standalone build.
- uv: regenerates locks when backend/requirements.txt changes.
- System tar: Windows uses System32\tar.exe (bsdtar); Git-for-Windows GNU tar
  misreads "C:..." as a remote host.
- Network at build time: GitHub releases (CPython, env archives) and Google
  Fonts (next/font/google downloads during next build).
- Build isolation: PYTHONNOUSERSITE=1, PIP_CONFIG_FILE=os.devnull;
  PYTHONPATH/PYTHONHOME/VIRTUAL_ENV/PIP_TARGET/PIP_PREFIX stripped.

## 3. Runtime Dependencies Per OS

### Windows x64
- Current: Electron shell (PELDRUN.exe); Python env embedded (full) or
  downloaded (lite); Chromium inside the env; frontend runs on Electron-as-Node;
  NSIS per-user install; tree kill via taskkill /pid /T /F; unsigned builds
  trigger SmartScreen.
- Target: Rust launcher.exe; same Python env; NEW pinned Node runtime; same
  Chromium; NSIS or WiX installer; Authenticode signing (optional in alpha,
  required for production); process-tree cleanup via Job Objects or taskkill
  equivalent; single-instance via named mutex or lock file.

### macOS arm64 / x64
- Current: Electron .app; dmg + zip; hardenedRuntime + entitlements;
  notarization via CI secrets; arm64 update channel; ad-hoc codesign of env
  Mach-O binaries (upstream untested).
- Target: launcher .app bundle; Python env + Node runtime per architecture;
  Developer ID signing + notarization; updater design per D3.

### Linux x64 / arm64
- Current: AppImage + deb; executableName peldrun; AppImage may need
  --no-sandbox on Ubuntu 24.04 (AppArmor); tray support varies by desktop
  environment; Chromium may need system libraries (playwright install-deps
  requires root).
- Target: launcher AppImage + deb (rpm only if in scope); .desktop entry;
  tray via StatusNotifier with a documented fallback; POSIX process groups.

## 4. Packaging and Signing Matrix

| OS | Current packager | Target packager | Signing | Update channel |
| --- | --- | --- | --- | --- |
| Windows | electron-builder NSIS | NSIS script or cargo-wix | Authenticode | GitHub Releases + new manifest (D3) |
| macOS | electron-builder dmg/zip | cargo-bundle + create-dmg/productbuild | Developer ID + notarize | TBD (D3) |
| Linux | electron-builder AppImage/deb | cargo-deb + AppImage tooling | checksums only | per package type (D3) |

## 5. CI Matrix (Current Workflow, per desktop README)

Runners: Linux x64 + arm64, macOS arm64 + Intel, Windows x64. Each builds
env + code + frontend + installers, then runs the packaged app in smoke mode.
Target change: replace Electron build/smoke steps with cargo build + launcher
smoke; keep the env-archive upload keyed by env id.

## 6. Known Gaps

- win32-arm64: unsupported today; deferred to a separate support phase.
- Windows and macOS: never tested upstream; first real tests happen in this
  transition (Windows first, per D8).
- Linux tray: not uniform across desktop environments; must be tested per DE.
- Corporate proxy / PAC: untested upstream; required by D4.
- .deb packages do not self-update; policy must differ per package type.
