# PELDRUN Desktop - Phase 1 Inventory

Generated: 2026-12-15T17:59:09.629Z

## Summary

- Files under desktop/: 27
- Total size: 23.0 MB
- Files referencing Electron: 10

## Electron References

| File | Matches |
| --- | --- |
| desktop/README.md | 12 |
| desktop/package.json | 9 |
| desktop/audit/inventory.mjs | 6 |
| desktop/src/update.js | 5 |
| desktop/SECURITY.md | 3 |
| desktop/src/env.js | 3 |
| desktop/src/main.js | 3 |
| desktop/electron-builder.config.cjs | 2 |
| desktop/scripts/after-pack.cjs | 1 |
| desktop/scripts/smoke.mjs | 1 |

## desktop/package.json

### Scripts

| Name | Command |
| --- | --- |
| lock | `node scripts/lock-env.mjs` |
| prepare:env | `node scripts/prepare-env.mjs` |
| prepare:code | `node scripts/prepare-code.mjs` |
| prepare:frontend | `node scripts/prepare-frontend.mjs` |
| prepare:all | `npm run prepare:env && npm run prepare:code && npm run prepare:frontend` |
| dev | `electron .` |
| pack | `electron-builder --config electron-builder.config.cjs --dir` |
| dist | `electron-builder --config electron-builder.config.cjs --publish never` |
| smoke | `node scripts/smoke.mjs` |

### Dependencies

```json
{
  "electron-updater": "6.8.11"
}
```

### Dev Dependencies

```json
{
  "electron": "45.5.0",
  "electron-builder": "26.18.0"
}
```

## Ports (desktop/src/ports.json)

```json
{
  "backend": 18088,
  "frontend": 13088
}
```

## Environment Config (desktop/env-config.json)

```json
{
  "pbsTag": "20261124",
  "pythonMinor": "3.12",
  "envRevision": 1,
  "includeBrowsers": true
}
```

## Root Context

- Workflows: ci.yml, desktop-release.yml, memory-quality.yml
- Docker files: backend.Dockerfile, frontend.Dockerfile
- Patches: peldrun-repo-fixes.patch
- Start scripts: start-all.ps1, start-backend-debug.ps1, start-backend.ps1, start-frontend.ps1

## Full File List

| Path | Size |
| --- | --- |
| desktop/.cache/cpython-3.12.16+20261124-x86_64-pc-windows-msvc-install_only_stripped.tar.gz | 21.4 MB |
| desktop/.gitignore | 46 B |
| desktop/audit/inventory.mjs | 7.8 KB |
| desktop/build-resources/entitlements.mac.plist | 687 B |
| desktop/electron-builder.config.cjs | 2.8 KB |
| desktop/env-config.json | 99 B |
| desktop/locks/darwin-arm64.txt | 287.0 KB |
| desktop/locks/darwin-x64.txt | 287.0 KB |
| desktop/locks/linux-arm64.txt | 287.4 KB |
| desktop/locks/linux-x64.txt | 287.4 KB |
| desktop/locks/win32-x64.txt | 284.4 KB |
| desktop/package-lock.json | 126.0 KB |
| desktop/package.json | 1.1 KB |
| desktop/README.md | 18.1 KB |
| desktop/scripts/after-pack.cjs | 1.2 KB |
| desktop/scripts/backend-smoke.py | 1.8 KB |
| desktop/scripts/lock-env.mjs | 2.7 KB |
| desktop/scripts/prepare-code.mjs | 3.3 KB |
| desktop/scripts/prepare-env.mjs | 10.5 KB |
| desktop/scripts/prepare-frontend.mjs | 2.1 KB |
| desktop/scripts/smoke.mjs | 2.1 KB |
| desktop/SECURITY.md | 796 B |
| desktop/src/env.js | 6.2 KB |
| desktop/src/main.js | 15.0 KB |
| desktop/src/ports.json | 44 B |
| desktop/src/splash.html | 1.2 KB |
| desktop/src/update.js | 2.4 KB |
