// desktop/launcher/src/probe.rs
// Minimal HTTP probing and readiness waiting (std only, no HTTP client crate).

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::process::Child;
use std::thread;
use std::time::{Duration, Instant};

const POLL_INTERVAL: Duration = Duration::from_millis(500);

// Issue a single GET and return the HTTP status code, if the server answered.
// extra_headers must already be CRLF-terminated lines, or an empty string.
pub fn status_with_headers(
    addr: SocketAddr,
    path: &str,
    read_timeout: Duration,
    extra_headers: &str,
) -> Option<u16> {
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(2)).ok()?;
    stream.set_read_timeout(Some(read_timeout)).ok()?;
    stream.set_write_timeout(Some(Duration::from_secs(5))).ok()?;
    let request = format!(
        "GET {} HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n{}\r\n",
        path, addr, extra_headers
    );
    stream.write_all(request.as_bytes()).ok()?;
    let mut buf = [0u8; 1024];
    let n = stream.read(&mut buf).ok()?;
    let head = String::from_utf8_lossy(&buf[..n]);
    let line = head.lines().next()?;
    let mut parts = line.split_whitespace();
    parts.next()?; // HTTP version token
    parts.next()?.parse::<u16>().ok()
}

// Poll until the service answers acceptably, or fail with a diagnostic.
pub fn wait_ready(
    name: &str,
    child: &mut Child,
    addr: SocketAddr,
    path: &str,
    accept: impl Fn(u16) -> bool,
    timeout: Duration,
    read_timeout: Duration,
    log_path: &Path,
) -> Result<Duration, String> {
    wait_ready_with_headers(name, child, addr, path, accept, timeout, read_timeout, log_path, "")
}

// Same wait loop, with extra request headers for services behind a guard.
// The child is checked on every iteration so a crash is reported immediately
// instead of waiting for the full timeout.
pub fn wait_ready_with_headers(
    name: &str,
    child: &mut Child,
    addr: SocketAddr,
    path: &str,
    accept: impl Fn(u16) -> bool,
    timeout: Duration,
    read_timeout: Duration,
    log_path: &Path,
    extra_headers: &str,
) -> Result<Duration, String> {
    let start = Instant::now();
    while start.elapsed() < timeout {
        if let Some(exit) = child.try_wait().map_err(|e| e.to_string())? {
            return Err(format!(
                "{} exited before becoming ready ({}). See log: {}",
                name,
                exit,
                log_path.display()
            ));
        }
        if let Some(code) = status_with_headers(addr, path, read_timeout, extra_headers) {
            if accept(code) {
                return Ok(start.elapsed());
            }
        }
        thread::sleep(POLL_INTERVAL);
    }
    Err(format!(
        "Timed out waiting for {} at http://{}{}. See log: {}",
        name,
        addr,
        path,
        log_path.display()
    ))
}
