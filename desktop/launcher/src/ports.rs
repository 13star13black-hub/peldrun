// desktop/launcher/src/ports.rs
// Port helpers for decision D1 (Option C).

use std::net::{Ipv4Addr, TcpListener};
use std::path::Path;
use std::process::Child;
use std::time::{Duration, Instant};

// Ipv4Addr, not [u8; 4]: only this type implements ToSocketAddrs with a port,
// and it also converts into SocketAddr for the probe call sites.
pub const LOOPBACK: Ipv4Addr = Ipv4Addr::new(127, 0, 0, 1);

// The public port is part of the browser origin: moving it would wipe
// localStorage and cookies for existing users, so it can never float.
pub fn bind_public(port: u16) -> Result<TcpListener, String> {
    TcpListener::bind((LOOPBACK, port)).map_err(|e| {
        format!(
            "Cannot bind the public port {} on 127.0.0.1 ({}). PELDRUN keeps this port fixed to preserve the browser origin. Close the program using it and start again.",
            port, e
        )
    })
}

// Reserve an OS-assigned free port, then release it so the child can bind it.
// Used for Next.js, which cannot bind port 0 itself. The caller retries if the
// child loses the race.
pub fn reserve_loopback() -> Result<u16, String> {
    let listener = TcpListener::bind((LOOPBACK, 0))
        .map_err(|e| format!("Cannot reserve a loopback port: {}", e))?;
    let port = listener
        .local_addr()
        .map_err(|e| format!("Cannot read the reserved port: {}", e))?
        .port();
    drop(listener);
    Ok(port)
}

// The backend binds port 0 itself and reports the real port through this file,
// so the backend has no reservation race at all.
pub fn read_port_file(path: &Path, child: &mut Child, timeout: Duration) -> Result<u16, String> {
    let start = Instant::now();
    while start.elapsed() < timeout {
        if let Some(exit) = child.try_wait().map_err(|e| e.to_string())? {
            return Err(format!(
                "backend exited before reporting its port ({}); port file: {}",
                exit,
                path.display()
            ));
        }
        if let Ok(text) = std::fs::read_to_string(path) {
            if let Ok(port) = text.trim().parse::<u16>() {
                if port > 0 {
                    return Ok(port);
                }
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    Err(format!(
        "Timed out waiting for the backend port file: {}",
        path.display()
    ))
}
