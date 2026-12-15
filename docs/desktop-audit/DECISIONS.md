# PELDRUN Desktop - Architecture Decisions (Phase 1 Audit)

Status legend: ACCEPTED (agreed direction), PROPOSED (needs owner approval),
DEFERRED (design postponed), OPEN (owner decision required).

## Decision Log

| Date | Decision | Outcome |
| --- | --- | --- |
| 2026-12-16 | D1 Ports/Origin | ACCEPTED: Option C target; Option A interim scaffold |
| 2026-12-16 | D2 Node runtime | ACCEPTED: ship pinned Node 22 LTS with the package |
| 2026-12-16 | D7 Build Node version | ACCEPTED: pin CI to Node 22 LTS |
| 2026-12-16 | D8 Verification order | ACCEPTED: Windows x64 first |

## D1 - Ports and Origin Strategy [ACCEPTED]

Decision: Option C is the release target. The launcher owns one stable public
origin (http://127.0.0.1:13088) and reverse-proxies:
  /api/*  -> backend  (dynamically bound loopback port)
  other   -> frontend (dynamically bound loopback port)
Backend and frontend bind OS-assigned free ports on 127.0.0.1 only.
Option A (fixed ports) is allowed ONLY as a temporary Phase 2 bring-up scaffold.

Why C:
- The browser origin stays stable, so cookies and localStorage survive every
  launch and every upgrade. The public port remains 13088 to preserve data for
  users migrating from the Electron build.
- Internal dynamic ports eliminate collisions with other software.
- The baked-in backend URL becomes irrelevant: the launcher intercepts /api
  before requests reach Next.js.
- The proxy is the single enforcement point for the session token and
  Origin/Host validation (Phase 3).

Requirements on the proxy:
- MUST stream SSE and long-lived responses without buffering.
- MUST support WebSocket upgrades if used by the app.
- If the stable public port is occupied, fail with a clear message (it cannot
  move without losing the origin).

## D2 - Node Runtime for the Frontend [ACCEPTED]

Decision: distribute an exact Node.js 22 LTS version per platform/arch as a new
environment component, downloaded and sha256-verified with the same machinery
as the Python environment. The env id formula is extended to include the Node
version. The frontend command becomes: <node-runtime>/node server.js with
PORT/HOSTNAME now dynamic per D1.

Rejected alternatives: require system Node (breaks zero-prerequisite install);
static export (loses SSR/API routes); keep Electron as a Node host (defeats the
transition).

## D3 - Updater Replacement [REMOVAL ACCEPTED / DESIGN DEFERRED]

electron-updater is removed at cutover. Interim alpha builds: no auto-update;
manual download of new releases. Full per-OS update design is a later phase
(plan section 8): Windows installer-based, macOS bundle replacement with
notarization, Linux per package type.

## D4 - Download / Network Stack [ACCEPTED REQUIREMENT]

The Rust replacement must: honor OS proxy settings on Windows/macOS; use the OS
certificate store (corporate CAs); retry with backoff and verify sha256 BEFORE
extraction; extract safely (reject path traversal, private temp dir); never
replace a runtime in use. PAC support may be deferred with a clear error.

## D5 - File Disposition Map [ACCEPTED PLAN - EXECUTED IN PHASE 2+]

| Path | Disposition | Notes |
| --- | --- | --- |
| desktop/src/main.js | REMOVE at cutover | supervisor logic ported to Rust |
| desktop/src/env.js | REMOVE at cutover | download/verify/extract ported to Rust |
| desktop/src/update.js | REMOVE at cutover | see D3 |
| desktop/src/splash.html | REMOVE at cutover | native splash replaces it |
| desktop/src/ports.json | REPLACE | becomes launcher configuration (D1) |
| desktop/electron-builder.config.cjs | REMOVE at cutover | native packagers replace it |
| desktop/scripts/after-pack.cjs | REMOVE at cutover | electron-builder specific |
| desktop/package.json | TRANSFORM | drop Electron deps; keep build scripts |
| desktop/package-lock.json | REGENERATE | after dependency removal |
| desktop/scripts/prepare-env.mjs | KEEP (extend) | add Node runtime per D2 |
| desktop/scripts/prepare-code.mjs | KEEP | unchanged |
| desktop/scripts/prepare-frontend.mjs | KEEP (modify) | backend URL coupling removed (D1-C) |
| desktop/scripts/lock-env.mjs | KEEP | requires uv |
| desktop/scripts/backend-smoke.py | KEEP | cross-platform backend health gate |
| desktop/scripts/smoke.mjs | KEEP (adapt) | launch Rust launcher instead of Electron |
| desktop/locks/*.txt | KEEP | hash-pinned deps per platform |
| desktop/env-config.json | KEEP (extend) | add Node version pin per D2 |
| desktop/build-resources/entitlements.mac.plist | KEEP | reuse for launcher signing |
| desktop/SECURITY.md | KEEP (revise) | Electron toolchain findings |
| desktop/README.md | REWRITE at cutover | reflect launcher architecture |
| desktop/.gitignore | KEEP | verify coverage for new artifacts |
| desktop/audit/inventory.mjs | KEEP | audit tooling |
| desktop/.cache/* | GENERATED | never committed |

## D6 - Security Findings Actions [ACCEPTED]

1. config/config.toml contains real-looking api_key values. Owner must rotate
   and remove them; decide on git history cleanup before public release.
2. Backend writes next to its own code; keep the writable-copy-in-userData
   pattern for the launcher; revisit in the security phase.
3. Backend has no auth and permissive CORS today; session token + Origin/Host
   enforcement is Phase 3 scope, enforced at the launcher proxy (D1-C).

## D7 - Build Toolchain Node Version [ACCEPTED]

Pin CI builds to Node 22 LTS. Local Node 24 is allowed, but prepare-frontend
must be verified once on Node 22 before release.

## D8 - Verification Order [ACCEPTED]

Windows x64 is the primary launcher verification target (the development
machine). Linux and macOS follow via CI and real-hardware gates. No platform is
declared supported without a real install/run test.

## D9 - License Mismatch [OPEN - OWNER DECISION]

desktop/package.json declares Apache-2.0; the repository README declares MIT.
The owner must pick one before release.
