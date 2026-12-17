// desktop/launcher/src/security.rs
// Local session security (plan section 3), enforced at the proxy per D1-C.
//
// Threat model:
//   * A remote page must not drive the local services even though the browser
//     can reach loopback: Origin is compared exactly, and unsafe methods must
//     carry an allowed Origin.
//   * DNS rebinding resolves an attacker hostname to 127.0.0.1: the Host check
//     rejects it because the authority is not an allowed loopback authority.
//   * The session token never appears in a URL, a log line, or a forwarded
//     header. Only a single-use bootstrap ticket is placed in a URL, and it is
//     exchanged for an HttpOnly cookie on the first navigation.

use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Instant;

pub const COOKIE_NAME: &str = "__peldrun_session";
// Shared secret between the proxy and the backend's injected ASGI guard.
// It never reaches the browser and is never logged.
pub const INTERNAL_HEADER: &str = "x-peldrun-internal";
pub const BOOTSTRAP_PATH: &str = "/__peldrun_bootstrap";
// Long enough to survive a slow first launch (dev-mode route compilation),
// and single use anyway: it is consumed on the first navigation.
const TICKET_TTL_SECS: u64 = 600;
// The token rotates on every launcher run; the cookie only needs to survive a
// browser restart within the same run.
const COOKIE_MAX_AGE_SECS: u64 = 86_400;

pub enum Decision {
    Allow,
    Bootstrap,
    Reject(u16, &'static str),
}

pub struct Session {
    token: String,
    ticket: String,
    internal_token: String,
    ticket_used: AtomicBool,
    started: Instant,
    public_port: u16,
}

fn random_hex(bytes: usize) -> Result<String, String> {
    let mut buf = vec![0u8; bytes];
    getrandom::getrandom(&mut buf)
        .map_err(|e| format!("Cannot read the OS random source: {}", e))?;
    let mut out = String::with_capacity(bytes * 2);
    for byte in buf {
        out.push_str(&format!("{:02x}", byte));
    }
    Ok(out)
}

// Length-independent, branch-free comparison for secrets.
fn secret_eq(a: &str, b: &str) -> bool {
    let (a, b) = (a.as_bytes(), b.as_bytes());
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for i in 0..a.len() {
        diff |= a[i] ^ b[i];
    }
    diff == 0
}

fn header<'a>(headers: &'a [(String, String)], name: &str) -> Option<&'a str> {
    headers
        .iter()
        .find(|(n, _)| n.eq_ignore_ascii_case(name))
        .map(|(_, v)| v.as_str())
}

fn query_param<'a>(target: &'a str, key: &str) -> Option<&'a str> {
    let query = target.split_once('?').map(|(_, q)| q)?;
    for pair in query.split('&') {
        if let Some((k, v)) = pair.split_once('=') {
            if k == key {
                return Some(v);
            }
        }
    }
    None
}

fn cookie_value(headers: &[(String, String)], name: &str) -> Option<String> {
    for (header_name, value) in headers {
        if !header_name.eq_ignore_ascii_case("cookie") {
            continue;
        }
        for pair in value.split(';') {
            let pair = pair.trim();
            if let Some((k, v)) = pair.split_once('=') {
                if k.trim() == name {
                    return Some(v.trim().to_string());
                }
            }
        }
    }
    None
}

// Exact authority comparison. Anything carrying userinfo, a path or a query is
// rejected outright instead of being "cleaned up".
fn host_allowed(host: &str, port: u16) -> bool {
    let host = host.trim();
    if host.contains('@') || host.contains('/') || host.contains('\\') {
        return false;
    }
    let lower = host.to_ascii_lowercase();
    lower == format!("127.0.0.1:{}", port) || lower == format!("localhost:{}", port)
}

// Origin must be a bare scheme + authority, never "null" (opaque origin).
fn origin_allowed(origin: &str, port: u16) -> bool {
    let origin = origin.trim();
    if origin.is_empty() || origin.eq_ignore_ascii_case("null") {
        return false;
    }
    let rest = match origin.strip_prefix("http://") {
        Some(rest) => rest,
        None => return false,
    };
    if rest.contains('/') || rest.contains('?') || rest.contains('#') || rest.contains('@') {
        return false;
    }
    let lower = rest.to_ascii_lowercase();
    lower == format!("127.0.0.1:{}", port) || lower == format!("localhost:{}", port)
}

impl Session {
    pub fn new(public_port: u16) -> Result<Self, String> {
        Ok(Self {
            token: random_hex(32)?,
            ticket: random_hex(32)?,
            internal_token: random_hex(32)?,
            ticket_used: AtomicBool::new(false),
            started: Instant::now(),
            public_port,
        })
    }

    // Used only to hand the browser to the OS. Never print this value.
    pub fn bootstrap_url(&self) -> String {
        format!(
            "http://127.0.0.1:{}{}?ticket={}",
            self.public_port, BOOTSTRAP_PATH, self.ticket
        )
    }

    pub fn set_cookie(&self) -> String {
        format!(
            "{}={}; Path=/; HttpOnly; SameSite=Strict; Max-Age={}",
            COOKIE_NAME, self.token, COOKIE_MAX_AGE_SECS
        )
    }

    // For the launcher's own readiness probes, which have no browser cookie.
    pub fn cookie_header(&self) -> String {
        format!("{}={}", COOKIE_NAME, self.token)
    }

    pub fn internal_token(&self) -> &str {
        &self.internal_token
    }

    // CRLF-terminated header line, ready to append to a forwarded request.
    pub fn internal_header_line(&self) -> String {
        format!("{}: {}\r\n", INTERNAL_HEADER, self.internal_token)
    }

    pub fn check(&self, method: &str, target: &str, headers: &[(String, String)]) -> Decision {
        // 1. Host allowlist defeats DNS rebinding.
        match header(headers, "host") {
            Some(host) if host_allowed(host, self.public_port) => {}
            _ => return Decision::Reject(421, "Misdirected Request"),
        }

        // 2. Any Origin present must be ours. This also kills cross-origin
        //    preflights, so no CORS permission is ever granted.
        if let Some(origin) = header(headers, "origin") {
            if !origin_allowed(origin, self.public_port) {
                return Decision::Reject(403, "Forbidden");
            }
        }

        // 3. Unsafe methods require an allowed Origin (CSRF defence).
        let safe = method == "GET" || method == "HEAD" || method == "OPTIONS";
        if !safe {
            match header(headers, "origin") {
                Some(origin) if origin_allowed(origin, self.public_port) => {}
                _ => return Decision::Reject(403, "Forbidden"),
            }
        }

        let path = target.split('?').next().unwrap_or("");

        // 4. One-time bootstrap exchange.
        if path == BOOTSTRAP_PATH {
            if method != "GET" {
                return Decision::Reject(405, "Method Not Allowed");
            }
            let fresh = self.started.elapsed().as_secs() <= TICKET_TTL_SECS;
            let matches = match query_param(target, "ticket") {
                Some(ticket) => secret_eq(ticket, &self.ticket),
                None => false,
            };
            if !fresh || !matches {
                return Decision::Reject(403, "Forbidden");
            }
            // Exactly one winner, even with concurrent requests.
            if self
                .ticket_used
                .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
                .is_err()
            {
                return Decision::Reject(403, "Forbidden");
            }
            return Decision::Bootstrap;
        }

        // 5. Everything else needs the session cookie.
        match cookie_value(headers, COOKIE_NAME) {
            Some(value) if secret_eq(&value, &self.token) => Decision::Allow,
            _ => Decision::Reject(401, "Unauthorized"),
        }
    }
}
