<!-- desktop/docs/security.md -->
# PELDRUN Desktop - Local Security Model

Status: Phase 3 implemented and verified on Windows x64 (2026-12-17).
Scope: the Rust launcher and its reverse proxy. The application backend and
frontend sources are unchanged.

## 1. Topology

    browser --> http://127.0.0.1:13088  (launcher proxy, the only public origin)
                  |-- /api, /api/*  --> backend  on a dynamic loopback port
                  |-- everything    --> frontend on a dynamic loopback port

* All sockets bind 127.0.0.1 only. Nothing is reachable from the network.
* The public port is fixed: it is part of the browser origin, so moving it would
  wipe localStorage and cookies (decision D1, Option C).
* Internal ports are OS-assigned and change on every run.

## 2. Secrets

| Secret | Lifetime | Where it lives | Never appears in |
| --- | --- | --- | --- |
| Session token (32 random bytes) | One launcher run | HttpOnly cookie in the browser | URLs, logs, upstream requests |
| Bootstrap ticket (32 random bytes) | Single use, 600 s cap | First navigation URL only | Logs, console output, error text |
| Internal guard token (32 random bytes) | One launcher run | Launcher env + proxy request header | Browser, logs |

All three come from the OS CSPRNG (`getrandom`). Comparisons are constant time.

Cookie attributes: `Path=/; HttpOnly; SameSite=Strict; Max-Age=86400`, host-only
for 127.0.0.1. `Secure` is intentionally omitted: the origin is plain HTTP on
loopback, and setting it would stop the cookie from being sent at all.

## 3. Enforcement

Proxy checks, in order, before any request is routed:

| # | Check | Failure |
| --- | --- | --- |
| 1 | Host is exactly 127.0.0.1:13088 or localhost:13088 | 421 |
| 2 | Any Origin present is an allowed loopback origin | 403 |
| 3 | Unsafe methods carry an allowed Origin | 403 |
| 4 | Bootstrap path: valid, unexpired, unused ticket | 403 / 405 |
| 5 | Valid session cookie | 401 |

Additional properties:

* Hop-by-hop headers are stripped, including every header named in `Connection`.
* Client-supplied `X-Forwarded-*` and `x-peldrun-*` headers are removed before
  the proxy stamps its own, so the guard token cannot be forged.
* The session cookie is removed from the forwarded request.
* The internal guard token is added only to backend-bound requests.
* Responses gain `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`
  and `Content-Security-Policy: frame-ancestors 'self'` when absent.
* Bodies are streamed, never buffered; chunked framing is copied verbatim.
* Request framing with both Content-Length and Transfer-Encoding is rejected.

Backend guard: the launcher injects a small ASGI wrapper into the command it
generates. It rejects any request without the internal header, including
WebSocket upgrades. No file under `backend/` is modified.

## 4. Verified Tests (Windows x64)

| Test | Expected | Observed |
| --- | --- | --- |
| Public API without cookie | 401 | 401 |
| Forged Host header (DNS rebinding) | 421 | 421 |
| Foreign Origin | 403 | 403 |
| POST without Origin | 403 | 403 |
| Wrong bootstrap ticket | 403 | 403 |
| Direct dial of the backend internal port | 403 | 403 |
| Bypass through the Next.js rewrite | blocked | 500: the baked rewrite destination is a dead port, and the backend guard would return 403 in any case |
| Browser UI, project create/save, agent chat (SSE) | works | works |
| Force close of the launcher console | no orphan processes | none |
| Second launcher instance | refused | refused |

## 5. Residual Risks

1. The frontend internal port has no guard. It serves the application shell
   only; data requires the API, which is guarded. Its `/api` rewrite cannot be
   used as a bypass because the rewritten request still lacks the guard token.
2. The bootstrap ticket travels in the browser command line for a few
   milliseconds. It is single use and is consumed by the first navigation, so a
   later reader finds it already invalid.
3. A process running as the same user can read the launcher environment. Local
   same-user processes are inside the trust boundary of this design.
4. No script-level Content Security Policy is applied yet. Adding one requires
   a separate pass over the Next.js inline script and eval usage.
5. Backend CORS remains permissive, but cross-origin requests are rejected by
   the proxy before they reach it, so no CORS permission is ever granted.

## 6. Owner Actions Before Release

* Rotate and remove the real-looking `api_key` values in `config/config.toml`
  and decide on git history cleanup (decision D6).
* Resolve the Apache-2.0 / MIT license mismatch (decision D9).
