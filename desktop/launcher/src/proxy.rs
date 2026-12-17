// desktop/launcher/src/proxy.rs
// Loopback reverse proxy (decision D1, Option C).
//
// The launcher owns the single public origin; internal service ports are
// dynamic. Routing happens per request, so one keep-alive browser connection
// can carry both page traffic and API traffic.
//
// Design notes:
//   * Bodies are streamed in fixed-size chunks and flushed immediately, so SSE
//     and long-lived responses are never buffered.
//   * Content-Length and Transfer-Encoding are passed through unchanged and the
//     body framing is copied verbatim, so no re-framing bugs are possible.
//   * Hop-by-hop headers are stripped, including every header named in
//     Connection, and client-supplied X-Forwarded-* is removed before stamping.
//   * A 101 response turns the connection into a raw byte tunnel (WebSocket).
//   * One fresh upstream connection per request: loopback connects are cheap
//     and this removes stale pooled-connection failures.

use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Shutdown, SocketAddr, TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use crate::security::{Decision, Session, COOKIE_NAME};

const MAX_HEAD_BYTES: usize = 64 * 1024;
const MAX_HEAD_LINES: usize = 200;
const COPY_BUF: usize = 16 * 1024;
const IDLE_TIMEOUT: Duration = Duration::from_secs(60);
const WRITE_TIMEOUT: Duration = Duration::from_secs(30);
const HEAD_TIMEOUT: Duration = Duration::from_secs(300);
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Clone, Copy)]
pub struct Routes {
    pub backend: SocketAddr,
    pub frontend: SocketAddr,
}

pub struct Proxy {
    shutdown: Arc<AtomicBool>,
}

impl Proxy {
    // The caller binds the listener so a busy public port fails before any
    // service is started.
    pub fn start(listener: TcpListener, routes: Routes, session: Arc<Session>) -> Self {
        let shutdown = Arc::new(AtomicBool::new(false));
        let flag = shutdown.clone();
        thread::spawn(move || {
            let _ = listener.set_nonblocking(true);
            while !flag.load(Ordering::Relaxed) {
                match listener.accept() {
                    Ok((stream, _peer)) => {
                        let session = session.clone();
                        thread::spawn(move || {
                            let _ = serve(stream, routes, session);
                        });
                    }
                    Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                        thread::sleep(Duration::from_millis(50));
                    }
                    Err(_) => thread::sleep(Duration::from_millis(200)),
                }
            }
        });
        Self { shutdown }
    }

    pub fn stop(&self) {
        self.shutdown.store(true, Ordering::Relaxed);
    }
}

struct Head {
    line: String,
    headers: Vec<(String, String)>,
}

struct Request {
    method: String,
    target: String,
    path: String,
    host: String,
    headers: Vec<(String, String)>,
    chunked: bool,
    body_len: u64,
    wants_upgrade: bool,
    keep_alive: bool,
}

fn header<'a>(headers: &'a [(String, String)], name: &str) -> Option<&'a str> {
    headers
        .iter()
        .find(|(n, _)| n.eq_ignore_ascii_case(name))
        .map(|(_, v)| v.as_str())
}

fn has_token(headers: &[(String, String)], name: &str, token: &str) -> bool {
    match header(headers, name) {
        Some(value) => value.split(',').any(|t| t.trim().eq_ignore_ascii_case(token)),
        None => false,
    }
}

fn connection_tokens(headers: &[(String, String)]) -> Vec<String> {
    match header(headers, "connection") {
        Some(value) => value
            .split(',')
            .map(|t| t.trim().to_ascii_lowercase())
            .filter(|t| !t.is_empty())
            .collect(),
        None => Vec::new(),
    }
}

fn is_hop_by_hop(name: &str) -> bool {
    const HOP: [&str; 8] = [
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "upgrade",
    ];
    HOP.iter().any(|h| name.eq_ignore_ascii_case(h))
}

fn is_api_path(path: &str) -> bool {
    path == "/api" || path.starts_with("/api/")
}

// Read one CRLF-terminated line with a hard cap, so a peer cannot make us
// allocate without bound.
fn read_line<R: BufRead>(reader: &mut R, cap: usize) -> io::Result<Vec<u8>> {
    let mut buf: Vec<u8> = Vec::new();
    let mut limited = (&mut *reader).take((cap as u64) + 1);
    limited.read_until(b'\n', &mut buf)?;
    if buf.len() > cap {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "header line too long"));
    }
    if !buf.is_empty() && !buf.ends_with(b"\n") {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "unterminated header line"));
    }
    Ok(buf)
}

fn trim_eol(raw: &[u8]) -> String {
    let text = String::from_utf8_lossy(raw);
    text.trim_end_matches(|c| c == '\r' || c == '\n').to_string()
}

// None means a clean EOF between requests (normal keep-alive close).
fn read_head<R: BufRead>(reader: &mut R) -> io::Result<Option<Head>> {
    let first = read_line(reader, MAX_HEAD_BYTES)?;
    if first.is_empty() {
        return Ok(None);
    }
    let mut total = first.len();
    let line = trim_eol(&first);
    let mut headers: Vec<(String, String)> = Vec::new();

    for _ in 0..MAX_HEAD_LINES {
        let raw = read_line(reader, MAX_HEAD_BYTES)?;
        if raw.is_empty() {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "connection closed inside the headers",
            ));
        }
        total += raw.len();
        if total > MAX_HEAD_BYTES {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "headers too large"));
        }
        let text = trim_eol(&raw);
        if text.is_empty() {
            return Ok(Some(Head { line, headers }));
        }
        match text.find(':') {
            Some(idx) => {
                let name = text[..idx].trim().to_string();
                let value = text[idx + 1..].trim().to_string();
                if name.is_empty() {
                    return Err(io::Error::new(io::ErrorKind::InvalidData, "empty header name"));
                }
                headers.push((name, value));
            }
            None => {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "malformed header line"));
            }
        }
    }
    Err(io::Error::new(io::ErrorKind::InvalidData, "too many header lines"))
}

fn status_code(line: &str) -> io::Result<u16> {
    let mut parts = line.splitn(3, ' ');
    let _version = parts.next().unwrap_or("");
    let code = parts.next().unwrap_or("");
    code.parse::<u16>()
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "malformed status line"))
}

fn parse_request(head: Head, public_port: u16) -> Result<Request, (u16, &'static str)> {
    let mut parts = head.line.split_whitespace();
    let method = parts.next().unwrap_or("").to_string();
    let target = parts.next().unwrap_or("").to_string();
    let version = parts.next().unwrap_or("").to_string();

    if method.is_empty() || target.is_empty() {
        return Err((400, "Bad Request"));
    }
    if version != "HTTP/1.1" && version != "HTTP/1.0" {
        return Err((505, "HTTP Version Not Supported"));
    }
    // This is a reverse proxy, never a forward proxy: origin-form only.
    if !target.starts_with('/') {
        return Err((400, "Bad Request"));
    }

    let headers = head.headers;
    let chunked = has_token(&headers, "transfer-encoding", "chunked");
    let lengths: Vec<&str> = headers
        .iter()
        .filter(|(n, _)| n.eq_ignore_ascii_case("content-length"))
        .map(|(_, v)| v.trim())
        .collect();

    // Ambiguous framing is the classic request-smuggling vector: reject it.
    if chunked && !lengths.is_empty() {
        return Err((400, "Bad Request"));
    }
    if lengths.len() > 1 && lengths.iter().any(|v| *v != lengths[0]) {
        return Err((400, "Bad Request"));
    }
    let body_len = if chunked {
        0
    } else if let Some(first) = lengths.first() {
        match first.parse::<u64>() {
            Ok(n) => n,
            Err(_) => return Err((400, "Bad Request")),
        }
    } else {
        0
    };

    let keep_alive = if version == "HTTP/1.1" {
        !has_token(&headers, "connection", "close")
    } else {
        has_token(&headers, "connection", "keep-alive")
    };
    let wants_upgrade =
        has_token(&headers, "connection", "upgrade") && header(&headers, "upgrade").is_some();
    let host = header(&headers, "host")
        .unwrap_or("")
        .trim()
        .to_string();
    let host = if host.is_empty() {
        format!("127.0.0.1:{}", public_port)
    } else {
        host
    };
    let path = target.split('?').next().unwrap_or("").to_string();

    Ok(Request {
        method,
        target,
        path,
        host,
        headers,
        chunked,
        body_len,
        wants_upgrade,
        keep_alive,
    })
}

fn copy_exact<R: Read, W: Write>(reader: &mut R, writer: &mut W, mut left: u64) -> io::Result<()> {
    let mut buf = [0u8; COPY_BUF];
    while left > 0 {
        let want = std::cmp::min(left as usize, COPY_BUF);
        let got = reader.read(&mut buf[..want])?;
        if got == 0 {
            return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "body ended early"));
        }
        writer.write_all(&buf[..got])?;
        writer.flush()?;
        left -= got as u64;
    }
    Ok(())
}

fn copy_to_end<R: Read, W: Write>(reader: &mut R, writer: &mut W) -> io::Result<()> {
    let mut buf = [0u8; COPY_BUF];
    loop {
        let got = reader.read(&mut buf)?;
        if got == 0 {
            return Ok(());
        }
        writer.write_all(&buf[..got])?;
        writer.flush()?;
    }
}

// Copy chunked framing verbatim, flushing every chunk so streaming stays live.
fn copy_chunks<R: BufRead, W: Write>(reader: &mut R, writer: &mut W) -> io::Result<()> {
    loop {
        let line = read_line(reader, 8192)?;
        if line.is_empty() {
            return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "missing chunk size"));
        }
        writer.write_all(&line)?;
        let text = String::from_utf8_lossy(&line);
        let size_text = text.trim().split(';').next().unwrap_or("");
        let size = usize::from_str_radix(size_text, 16)
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "bad chunk size"))?;

        if size == 0 {
            loop {
                let trailer = read_line(reader, 8192)?;
                if trailer.is_empty() {
                    return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "missing chunk terminator"));
                }
                writer.write_all(&trailer)?;
                writer.flush()?;
                if String::from_utf8_lossy(&trailer).trim().is_empty() {
                    return Ok(());
                }
            }
        }

        copy_exact(reader, writer, size as u64)?;
        let mut crlf = [0u8; 2];
        reader.read_exact(&mut crlf)?;
        writer.write_all(&crlf)?;
        writer.flush()?;
    }
}

fn error_response(writer: &mut TcpStream, code: u16, reason: &str) -> io::Result<()> {
    let body = if code == 401 {
        "401 Unauthorized\nPELDRUN session cookie is missing or stale. Start PELDRUN again from the launcher.\n".to_string()
    } else {
        format!("{} {}\n", code, reason)
    };
    // Error pages get the same hardening as proxied responses, and must never
    // be cached: a stored 401 would outlive a successful bootstrap.
    let head = format!(
        "HTTP/1.1 {} {}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {}\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\nContent-Security-Policy: frame-ancestors 'self'\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        code,
        reason,
        body.len()
    );
    writer.write_all(head.as_bytes())?;
    writer.write_all(body.as_bytes())?;
    writer.flush()
}

fn write_raw_head<W: Write>(writer: &mut W, head: &Head) -> io::Result<()> {
    let mut out = String::new();
    out.push_str(&head.line);
    out.push_str("\r\n");
    for (name, value) in &head.headers {
        out.push_str(name);
        out.push_str(": ");
        out.push_str(value);
        out.push_str("\r\n");
    }
    out.push_str("\r\n");
    writer.write_all(out.as_bytes())?;
    writer.flush()
}

fn write_request_head<W: Write>(
    writer: &mut W,
    req: &Request,
    internal_header: Option<&str>,
) -> io::Result<()> {
    let mut out = format!("{} {} HTTP/1.1\r\n", req.method, req.target);
    let dropped = connection_tokens(&req.headers);
    let has_host = header(&req.headers, "host").is_some();

    for (name, value) in &req.headers {
        let lower = name.to_ascii_lowercase();
        // Strip client-supplied forwarding headers before we stamp our own.
        if lower.starts_with("x-forwarded-") || lower == "expect" {
            continue;
        }
        // Reserved for launcher-to-service signalling; never trust the client.
        if lower.starts_with("x-peldrun-") {
            continue;
        }
        // The session cookie is ours alone: upstreams must never see it.
        if lower == "cookie" {
            let prefix = format!("{}=", COOKIE_NAME);
            let kept: Vec<&str> = value
                .split(';')
                .map(|p| p.trim())
                .filter(|p| !p.is_empty() && !p.starts_with(&prefix))
                .collect();
            if kept.is_empty() {
                continue;
            }
            out.push_str(&format!("Cookie: {}\r\n", kept.join("; ")));
            continue;
        }
        if req.wants_upgrade {
            // Connection and Upgrade must survive an upgrade handshake.
            if lower == "keep-alive"
                || lower == "proxy-connection"
                || lower == "proxy-authenticate"
                || lower == "proxy-authorization"
                || lower == "te"
                || lower == "trailer"
            {
                continue;
            }
        } else if is_hop_by_hop(name) || dropped.iter().any(|d| *d == lower) {
            continue;
        }
        out.push_str(name);
        out.push_str(": ");
        out.push_str(value);
        out.push_str("\r\n");
    }

    if !has_host {
        out.push_str(&format!("Host: {}\r\n", req.host));
    }
    if !req.wants_upgrade {
        // No upstream pooling: one request per upstream connection.
        out.push_str("Connection: close\r\n");
    }
    out.push_str(&format!(
        "X-Forwarded-For: 127.0.0.1\r\nX-Forwarded-Proto: http\r\nX-Forwarded-Host: {}\r\n",
        req.host
    ));
    // Only the backend receives the internal guard token. Client-supplied
    // x-peldrun-* headers were already stripped above, so it cannot be forged.
    if let Some(line) = internal_header {
        out.push_str(line);
    }
    out.push_str("\r\n");
    writer.write_all(out.as_bytes())?;
    writer.flush()
}

fn forward_request_body(
    client: &mut BufReader<TcpStream>,
    upstream: &mut TcpStream,
    req: &Request,
) -> io::Result<()> {
    if req.chunked {
        copy_chunks(client, upstream)
    } else if req.body_len > 0 {
        copy_exact(client, upstream, req.body_len)
    } else {
        Ok(())
    }
}

// After a 101 both sides own a raw byte stream. Drain whatever the buffered
// readers already consumed, then splice the sockets in both directions.
fn tunnel(
    client: &mut BufReader<TcpStream>,
    client_writer: &mut TcpStream,
    upstream: &mut BufReader<TcpStream>,
) -> io::Result<()> {
    let pending_client = client.buffer().to_vec();
    if !pending_client.is_empty() {
        upstream.get_mut().write_all(&pending_client)?;
    }
    let pending_upstream = upstream.buffer().to_vec();
    if !pending_upstream.is_empty() {
        client_writer.write_all(&pending_upstream)?;
        client_writer.flush()?;
    }

    client.get_mut().set_read_timeout(None)?;
    upstream.get_mut().set_read_timeout(None)?;

    let mut client_read = client.get_mut().try_clone()?;
    let mut upstream_write = upstream.get_mut().try_clone()?;
    let worker = thread::spawn(move || {
        let _ = io::copy(&mut client_read, &mut upstream_write);
        let _ = upstream_write.shutdown(Shutdown::Write);
    });

    let mut upstream_read = upstream.get_mut().try_clone()?;
    let mut client_write = client_writer.try_clone()?;
    let _ = io::copy(&mut upstream_read, &mut client_write);
    let _ = client_write.shutdown(Shutdown::Write);
    let _ = worker.join();
    Ok(())
}

// Returns true when the browser connection may carry another request.
fn exchange(
    client: &mut BufReader<TcpStream>,
    client_writer: &mut TcpStream,
    upstream: &mut BufReader<TcpStream>,
    req: &Request,
    internal_header: Option<&str>,
) -> io::Result<bool> {
    upstream.get_mut().set_read_timeout(Some(HEAD_TIMEOUT))?;
    write_request_head(upstream.get_mut(), req, internal_header)?;
    forward_request_body(client, upstream.get_mut(), req)?;

    // Relay interim 1xx responses, then take the final head.
    let head = loop {
        match read_head(upstream)? {
            Some(h) => {
                let code = status_code(&h.line)?;
                if (100..200).contains(&code) && code != 101 {
                    write_raw_head(client_writer, &h)?;
                    continue;
                }
                break h;
            }
            None => {
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "upstream closed without a response",
                ));
            }
        }
    };

    let status = status_code(&head.line)?;
    let upgrading = status == 101;
    let chunked = has_token(&head.headers, "transfer-encoding", "chunked");
    let length = header(&head.headers, "content-length").and_then(|v| v.trim().parse::<u64>().ok());
    let bodiless = req.method == "HEAD" || status == 204 || status == 304;
    let close_delimited = !upgrading && !bodiless && !chunked && length.is_none();
    let keep_client = req.keep_alive && !close_delimited && !upgrading;

    // Always answer HTTP/1.1: an upstream may reply with HTTP/1.0.
    let reason = head.line.splitn(3, ' ').nth(2).unwrap_or("").to_string();
    let mut out = format!("HTTP/1.1 {} {}\r\n", status, reason);
    let dropped = connection_tokens(&head.headers);
    for (name, value) in &head.headers {
        let lower = name.to_ascii_lowercase();
        if upgrading {
            if lower == "keep-alive"
                || lower == "proxy-connection"
                || lower == "proxy-authenticate"
                || lower == "proxy-authorization"
                || lower == "te"
                || lower == "trailer"
            {
                continue;
            }
        } else if is_hop_by_hop(name) || dropped.iter().any(|d| *d == lower) {
            continue;
        }
        out.push_str(name);
        out.push_str(": ");
        out.push_str(value);
        out.push_str("\r\n");
    }
    if !upgrading {
        out.push_str(if keep_client {
            "Connection: keep-alive\r\n"
        } else {
            "Connection: close\r\n"
        });
        // Hardening defaults, added only when the upstream did not set them.
        // frame-ancestors 'self' blocks external clickjacking while still
        // allowing the app to frame its own same-origin routes.
        if header(&head.headers, "x-content-type-options").is_none() {
            out.push_str("X-Content-Type-Options: nosniff\r\n");
        }
        if header(&head.headers, "referrer-policy").is_none() {
            out.push_str("Referrer-Policy: no-referrer\r\n");
        }
        if header(&head.headers, "content-security-policy").is_none() {
            out.push_str("Content-Security-Policy: frame-ancestors 'self'\r\n");
        }
    }
    out.push_str("\r\n");
    client_writer.write_all(out.as_bytes())?;
    client_writer.flush()?;

    if upgrading {
        tunnel(client, client_writer, upstream)?;
        return Ok(false);
    }

    // Long-lived streams must not inherit the head timeout.
    upstream.get_mut().set_read_timeout(None)?;
    if bodiless {
        return Ok(keep_client);
    }
    if chunked {
        copy_chunks(upstream, client_writer)?;
    } else if let Some(n) = length {
        copy_exact(upstream, client_writer, n)?;
    } else {
        copy_to_end(upstream, client_writer)?;
    }
    Ok(keep_client)
}

fn serve(stream: TcpStream, routes: Routes, session: Arc<Session>) -> io::Result<()> {
    stream.set_nodelay(true)?;
    stream.set_write_timeout(Some(WRITE_TIMEOUT))?;
    let mut writer = stream.try_clone()?;
    let mut client = BufReader::with_capacity(COPY_BUF, stream);

    loop {
        client.get_mut().set_read_timeout(Some(IDLE_TIMEOUT))?;
        let head = match read_head(&mut client) {
            Ok(Some(h)) => h,
            Ok(None) => return Ok(()),
            Err(e) => {
                let _ = error_response(&mut writer, 400, "Bad Request");
                return Err(e);
            }
        };

        let public_port = client
            .get_ref()
            .local_addr()
            .map(|a| a.port())
            .unwrap_or(0);
        let req = match parse_request(head, public_port) {
            Ok(r) => r,
            Err((code, reason)) => {
                let _ = error_response(&mut writer, code, reason);
                return Ok(());
            }
        };

        match session.check(&req.method, &req.target, &req.headers) {
            Decision::Allow => {}
            Decision::Bootstrap => {
                // Exchange the one-time ticket for the session cookie, then
                // leave the ticket behind with a redirect to the app root.
                let head = format!(
                    "HTTP/1.1 302 Found\r\nLocation: /\r\nSet-Cookie: {}\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                    session.set_cookie()
                );
                writer.write_all(head.as_bytes())?;
                writer.flush()?;
                return Ok(());
            }
            Decision::Reject(code, reason) => {
                let _ = error_response(&mut writer, code, reason);
                return Ok(());
            }
        }

        let to_backend = is_api_path(&req.path);
        let target = if to_backend {
            routes.backend
        } else {
            routes.frontend
        };
        let internal_header = if to_backend {
            Some(session.internal_header_line())
        } else {
            None
        };

        let upstream = match TcpStream::connect_timeout(&target, CONNECT_TIMEOUT) {
            Ok(s) => s,
            Err(e) => {
                let _ = error_response(&mut writer, 502, "Bad Gateway");
                return Err(e);
            }
        };
        upstream.set_nodelay(true)?;
        upstream.set_write_timeout(Some(WRITE_TIMEOUT))?;
        let mut upstream = BufReader::with_capacity(COPY_BUF, upstream);

        // The client may already be waiting for our go-ahead on a large upload.
        if has_token(&req.headers, "expect", "100-continue") {
            writer.write_all(b"HTTP/1.1 100 Continue\r\n\r\n")?;
            writer.flush()?;
        }

        let keep = exchange(
            &mut client,
            &mut writer,
            &mut upstream,
            &req,
            internal_header.as_deref(),
        )?;
        let _ = upstream.get_mut().shutdown(Shutdown::Both);
        if !keep {
            return Ok(());
        }
    }
}

// The launcher has no browser cookie, so its own readiness probe presents the
// session cookie explicitly. A failure here means the public data path is broken.
pub fn verify_public_routes(addr: SocketAddr, cookie: &str) -> Result<(), String> {
    let headers = format!("Cookie: {}\r\n", cookie);
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        let api = crate::probe::status_with_headers(
            addr,
            "/api/health",
            Duration::from_secs(20),
            &headers,
        );
        let ui = crate::probe::status_with_headers(addr, "/", Duration::from_secs(20), &headers);
        let ui_ok = match ui {
            Some(code) => (200..500).contains(&code),
            None => false,
        };
        if api == Some(200) && ui_ok {
            return Ok(());
        }
        if Instant::now() > deadline {
            return Err(format!(
                "Public routes are not ready through the proxy (api={:?}, ui={:?})",
                api, ui
            ));
        }
        thread::sleep(Duration::from_millis(500));
    }
}
