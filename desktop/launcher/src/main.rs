// desktop/launcher/src/main.rs
// PELDRUN Launcher - Milestone 3 (decision D1, Option C).
//
// One stable public origin (http://127.0.0.1:13088) owned by this process, with
// a loopback reverse proxy in front of two services on dynamic internal ports:
//   /api and /api/*  -> backend
//   everything else  -> frontend
//
// Frontend mode is auto-detected:
//   - desktop/build/frontend/server.js present -> production standalone server
//   - otherwise                                -> Next.js dev server
//
// Storage root resolution:
//   1. PELDRUN_STORAGE_ROOT environment override (explicit opt-in)
//   2. per-OS user data directory: <userData>/PELDRUN/peldrun-home/storage
//
// Node is taken from PATH for this development scaffold. The packaged app ships
// a pinned Node runtime instead (decision D2).
//
// Children are contained by a Job Object on Windows and by process groups on
// POSIX, so a force-killed launcher cannot orphan the services.

mod job;
mod ports;
mod probe;
mod proxy;
mod security;
mod services;
mod single_instance;

use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use services::{spawn_service, stop_all, Service};

const PUBLIC_PORT: u16 = 13088;
const FRONTEND_ATTEMPTS: usize = 3;

#[derive(Clone, Copy)]
enum FrontendMode {
    Standalone,
    Development,
}

fn ok(msg: &str) {
    println!("[OK]   {}", msg);
}

// Owns every child we create. Cleanup is guaranteed on ANY exit path,
// including early returns and errors, because Drop always runs.
struct Supervisor {
    services: Vec<Service>,
    job: job::ProcessJob,
}

impl Supervisor {
    fn new() -> Result<Self, String> {
        Ok(Self {
            services: Vec::new(),
            job: job::ProcessJob::new()?,
        })
    }

    fn start(
        &mut self,
        name: &'static str,
        command: &mut Command,
        log_dir: &Path,
    ) -> Result<usize, String> {
        let service = spawn_service(name, command, log_dir)?;
        if let Err(message) = self.job.assign(&service.child) {
            println!("[WARN] {} is not contained by the launcher job: {}", name, message);
        }
        ok(&format!("{} started (pid {})", name, service.child.id()));
        self.services.push(service);
        Ok(self.services.len() - 1)
    }

    // Drop a failed attempt so it is not stopped twice and indices stay stable.
    fn discard(&mut self, index: usize) {
        if index < self.services.len() {
            let mut service = self.services.remove(index);
            stop_all(std::slice::from_mut(&mut service));
        }
    }
}

impl Drop for Supervisor {
    fn drop(&mut self) {
        stop_all(&mut self.services);
    }
}

// Walk up from the working directory (then the executable) to find the repo.
fn find_repo_root() -> Result<PathBuf, String> {
    let mut starts = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        starts.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            starts.push(parent.to_path_buf());
        }
    }
    for start in starts {
        for dir in start.ancestors() {
            if dir.join("backend").join("omweb").join("main.py").is_file()
                && dir.join("desktop").is_dir()
            {
                return Ok(dir.to_path_buf());
            }
        }
    }
    Err("Could not locate the repository root (expected backend/omweb/main.py).".to_string())
}

// Per-OS user data root, equivalent to Electron's app.getPath("userData")
// for the PELDRUN product name.
fn user_data_dir() -> Result<PathBuf, String> {
    if cfg!(windows) {
        let appdata = std::env::var("APPDATA")
            .map_err(|_| "APPDATA is not set; cannot resolve the user data directory.".to_string())?;
        Ok(PathBuf::from(appdata).join("PELDRUN"))
    } else if cfg!(target_os = "macos") {
        let home = std::env::var("HOME").map_err(|_| "HOME is not set.".to_string())?;
        Ok(PathBuf::from(home).join("Library").join("Application Support").join("PELDRUN"))
    } else {
        if let Ok(xdg) = std::env::var("XDG_CONFIG_HOME") {
            if !xdg.trim().is_empty() {
                return Ok(PathBuf::from(xdg).join("PELDRUN"));
            }
        }
        let home = std::env::var("HOME").map_err(|_| "HOME is not set.".to_string())?;
        Ok(PathBuf::from(home).join(".config").join("PELDRUN"))
    }
}

// An explicit override always wins, so existing data can be inspected without
// copying it. Never point two running instances at the same storage root:
// concurrent writers can corrupt the SQLite databases.
fn resolve_storage_root() -> Result<PathBuf, String> {
    if let Ok(value) = std::env::var("PELDRUN_STORAGE_ROOT") {
        if !value.trim().is_empty() {
            return Ok(PathBuf::from(value.trim()));
        }
    }
    Ok(user_data_dir()?.join("peldrun-home").join("storage"))
}

// Node runtime resolution (decision D2).
//
// The packaged app ships a pinned Node inside the environment directory. The
// system Node is a development fallback only, and it is reported loudly: a
// release build must never depend on whatever the user happens to have in PATH.
fn embedded_node_path(root: &Path) -> PathBuf {
    let base = root.join("desktop").join("build").join("env").join("node");
    if cfg!(windows) {
        base.join("node.exe")
    } else {
        base.join("bin").join("node")
    }
}

fn node_version(node: &Path) -> Result<String, String> {
    let output = Command::new(node)
        .arg("--version")
        .output()
        .map_err(|e| format!("Cannot run Node at {}: {}", node.display(), e))?;
    if !output.status.success() {
        return Err(format!("Node at {} did not report its version.", node.display()));
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

fn resolve_node(root: &Path) -> Result<(PathBuf, String), String> {
    let embedded = embedded_node_path(root);
    if embedded.is_file() {
        let version = node_version(&embedded)?;
        return Ok((embedded, version));
    }
    let system = PathBuf::from("node");
    let version = node_version(&system).map_err(|_| {
        "Node runtime not found. Run: node desktop/scripts/prepare-env.mjs".to_string()
    })?;
    println!(
        "[WARN] Embedded Node is missing; using system Node {} from PATH. Development only: a packaged build must ship the pinned runtime (D2).",
        version
    );
    Ok((system, version))
}

// The backend binds an OS-assigned port itself and reports it through a file,
// which removes any port reservation race.
//
// The ASGI guard below is injected by the launcher, not by the repository: it
// rejects any request that did not come through the launcher proxy, so a local
// process cannot bypass the session checks by dialling the internal port.
fn backend_command(
    root: &Path,
    python: &Path,
    storage: &Path,
    browsers: &Path,
    port_file: &Path,
    internal_token: &str,
) -> Command {
    let mut lines: Vec<String> = Vec::new();
    lines.push("import asyncio, os, socket, uvicorn".to_string());
    if cfg!(windows) {
        lines.push("asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())".to_string());
    }
    lines.push("sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)".to_string());
    lines.push("sock.bind(('127.0.0.1', 0))".to_string());
    lines.push("port = sock.getsockname()[1]".to_string());
    lines.push("sock.listen(2048)".to_string());
    lines.push("with open(os.environ['PELDRUN_PORT_FILE'], 'w', encoding='utf-8') as fh:".to_string());
    lines.push("    fh.write(str(port))".to_string());
    lines.push("from omweb.main import app as _app".to_string());
    lines.push("_TOKEN = os.environ['PELDRUN_INTERNAL_TOKEN'].encode('utf-8')".to_string());
    lines.push("class _Guard:".to_string());
    lines.push("    def __init__(self, app):".to_string());
    lines.push("        self.app = app".to_string());
    lines.push("    async def __call__(self, scope, receive, send):".to_string());
    lines.push("        if scope['type'] == 'lifespan':".to_string());
    lines.push("            await self.app(scope, receive, send)".to_string());
    lines.push("            return".to_string());
    lines.push("        headers = scope.get('headers') or []".to_string());
    lines.push("        ok = any(n == b'x-peldrun-internal' and v == _TOKEN for n, v in headers)".to_string());
    lines.push("        if not ok:".to_string());
    lines.push("            if scope['type'] == 'websocket':".to_string());
    lines.push("                await send({'type': 'websocket.close', 'code': 1008})".to_string());
    lines.push("                return".to_string());
    lines.push("            body = b'403 Forbidden: PELDRUN internal guard, missing launcher token'".to_string());
    lines.push("            await send({'type': 'http.response.start', 'status': 403, 'headers': [(b'content-type', b'text/plain; charset=utf-8'), (b'content-length', str(len(body)).encode('ascii'))]})".to_string());
    lines.push("            await send({'type': 'http.response.body', 'body': body})".to_string());
    lines.push("            return".to_string());
    lines.push("        await self.app(scope, receive, send)".to_string());
    lines.push("config = uvicorn.Config(_Guard(_app), log_level='info', interface='asgi3')".to_string());
    lines.push("uvicorn.Server(config).run(sockets=[sock])".to_string());
    let code = format!("{}\n", lines.join("\n"));

    let mut cmd = Command::new(python);
    cmd.arg("-c")
        .arg(code)
        .current_dir(root.join("backend"))
        // Isolation: never let user-site or foreign Python config leak in.
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .env_remove("VIRTUAL_ENV")
        .env("PYTHONNOUSERSITE", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONUNBUFFERED", "1")
        .env("PELDRUN_STORAGE_ROOT", storage)
        .env("PLAYWRIGHT_BROWSERS_PATH", browsers)
        .env("PELDRUN_PORT_FILE", port_file)
        .env("PELDRUN_INTERNAL_TOKEN", internal_token);
    cmd
}

fn frontend_command(
    root: &Path,
    node: &Path,
    mode: FrontendMode,
    port: u16,
    backend_port: u16,
) -> Command {
    let backend_url = format!("http://127.0.0.1:{}", backend_port);
    let mut cmd = Command::new(node);
    match mode {
        FrontendMode::Standalone => {
            let dir = root.join("desktop").join("build").join("frontend");
            cmd.arg(dir.join("server.js"))
                .current_dir(&dir)
                .env("NODE_ENV", "production")
                .env("PORT", port.to_string())
                .env("HOSTNAME", "127.0.0.1")
                .env("NEXT_TELEMETRY_DISABLED", "1")
                // The proxy intercepts /api, but server-side fetches may still
                // read this variable at runtime.
                .env("PELDRUN_BACKEND_URL", backend_url);
        }
        FrontendMode::Development => {
            let dir = root.join("frontend");
            cmd.arg(dir.join("node_modules").join("next").join("dist").join("bin").join("next"))
                .arg("dev")
                .arg("-p")
                .arg(port.to_string())
                .arg("-H")
                .arg("127.0.0.1")
                .current_dir(&dir)
                .env("NEXT_TELEMETRY_DISABLED", "1")
                .env("PELDRUN_BACKEND_URL", backend_url);
        }
    }
    cmd
}

// Open the default browser. Only a loopback URL is ever passed here.
//
// The URL carries the one-time bootstrap ticket, so it must never appear in an
// error message or a log line. Windows uses ShellExecuteW directly: no
// intermediate cmd.exe process and no shell parsing of the query string.
const BROWSER_HINT: &str =
    "Could not open the default browser automatically. Open the PELDRUN address shown above manually.";

#[cfg(windows)]
fn open_browser(url: &str) -> Result<(), String> {
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    use windows_sys::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

    fn wide(value: &str) -> Vec<u16> {
        value.encode_utf16().chain(std::iter::once(0)).collect()
    }

    let operation = wide("open");
    let target = wide(url);
    let result = unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            operation.as_ptr(),
            target.as_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            SW_SHOWNORMAL,
        )
    };
    // ShellExecute returns a value above 32 on success; anything else is an error.
    if result as isize > 32 {
        Ok(())
    } else {
        Err(BROWSER_HINT.to_string())
    }
}

#[cfg(not(windows))]
fn open_browser(url: &str) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let program = "open";
    #[cfg(not(target_os = "macos"))]
    let program = "xdg-open";

    let status = Command::new(program)
        .arg(url)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status();
    match status {
        Ok(s) if s.success() => Ok(()),
        _ => Err(BROWSER_HINT.to_string()),
    }
}

fn run() -> Result<(), String> {
    println!("PELDRUN Launcher - milestone 3 (public origin + reverse proxy)");

    // Single instance. The OS releases this guard when the process dies, even
    // on a force kill, so a crashed run can never block the next launch.
    // NOTE: bind to a named variable, not `_`, or the guard drops immediately.
    let user_data = user_data_dir()?;
    let _instance_guard = single_instance::acquire(&user_data)?;

    let root = find_repo_root()?;
    ok(&format!("Repository root: {}", root.display()));

    // Windows-first per decision D8; cross-platform interpreter paths come later.
    let python = root.join("desktop").join("build").join("env").join("python").join("python.exe");
    if !python.is_file() {
        return Err("Embedded Python not found. Run: node desktop/scripts/prepare-env.mjs".to_string());
    }
    ok("Embedded Python runtime found");

    if !root.join("backend").join("omweb").join("main.py").is_file() {
        return Err("backend/omweb/main.py not found".to_string());
    }
    ok("Backend source found");

    let (node, node_ver) = resolve_node(&root)?;
    ok(&format!("Node runtime {} at {}", node_ver, node.display()));

    let standalone = root.join("desktop").join("build").join("frontend").join("server.js");
    let dev_bin = root.join("frontend").join("node_modules").join("next").join("dist").join("bin").join("next");
    let mode = if standalone.is_file() {
        FrontendMode::Standalone
    } else if dev_bin.is_file() {
        FrontendMode::Development
    } else {
        return Err("Frontend not found. Run 'npm ci' in frontend/, or build the standalone server.".to_string());
    };
    ok(match mode {
        FrontendMode::Standalone => "Frontend mode: production standalone",
        FrontendMode::Development => "Frontend mode: development (next dev)",
    });

    // Claim the public origin before starting anything: it cannot move.
    let public_listener = ports::bind_public(PUBLIC_PORT)?;
    let public_addr = SocketAddr::from((ports::LOOPBACK, PUBLIC_PORT));
    let app_url = format!("http://127.0.0.1:{}", PUBLIC_PORT);
    ok(&format!("Public origin reserved: {}", app_url));

    // One strong session token per run, plus a separate one-time bootstrap
    // ticket. Neither value is ever logged.
    let session = std::sync::Arc::new(security::Session::new(PUBLIC_PORT)?);
    ok("Local session token generated (value is never logged)");

    let storage = resolve_storage_root()?;
    std::fs::create_dir_all(&storage)
        .map_err(|e| format!("Cannot create storage dir {}: {}", storage.display(), e))?;
    ok(&format!("Storage root: {}", storage.display()));

    // Launcher scratch space stays in the repository workspace.
    let dev_data = root.join("desktop").join("launcher").join(".dev-data");
    let log_dir = dev_data.join("logs");
    std::fs::create_dir_all(&dev_data)
        .map_err(|e| format!("Cannot create {}: {}", dev_data.display(), e))?;
    let port_file = dev_data.join("backend.port");
    let _ = std::fs::remove_file(&port_file);

    let env_browsers = root.join("desktop").join("build").join("env").join("browsers");
    let browsers = if env_browsers.is_dir() {
        env_browsers
    } else {
        root.join(".playwright-browsers")
    };

    // Everything spawned from here on is cleaned up automatically on exit.
    let mut supervisor = Supervisor::new()?;

    println!("Starting backend on an OS-assigned loopback port ...");
    let backend_idx = supervisor.start(
        "backend",
        &mut backend_command(&root, &python, &storage, &browsers, &port_file, session.internal_token()),
        &log_dir,
    )?;
    let backend_port = ports::read_port_file(
        &port_file,
        &mut supervisor.services[backend_idx].child,
        Duration::from_secs(60),
    )?;
    let backend_addr = SocketAddr::from((ports::LOOPBACK, backend_port));
    ok(&format!("Backend internal port: {}", backend_port));

    let backend_log = supervisor.services[backend_idx].log_path.clone();
    let elapsed = probe::wait_ready_with_headers(
        "backend",
        &mut supervisor.services[backend_idx].child,
        backend_addr,
        "/api/health",
        |code| code == 200,
        Duration::from_secs(180),
        Duration::from_secs(3),
        &backend_log,
        &session.internal_header_line(),
    )?;
    ok(&format!("Backend is healthy after {:.1}s", elapsed.as_secs_f64()));

    let (frontend_timeout, read_timeout) = match mode {
        FrontendMode::Standalone => (Duration::from_secs(120), Duration::from_secs(5)),
        // The dev server compiles routes on the first request, so allow more time.
        FrontendMode::Development => (Duration::from_secs(300), Duration::from_secs(30)),
    };

    let mut frontend_idx = 0usize;
    let mut frontend_port = 0u16;
    let mut last_error = String::new();
    for attempt in 1..=FRONTEND_ATTEMPTS {
        let port = ports::reserve_loopback()?;
        println!("Starting frontend on 127.0.0.1:{} (attempt {}) ...", port, attempt);
        let idx = supervisor.start(
            "frontend",
            &mut frontend_command(&root, &node, mode, port, backend_port),
            &log_dir,
        )?;
        let log = supervisor.services[idx].log_path.clone();
        let addr = SocketAddr::from((ports::LOOPBACK, port));
        match probe::wait_ready(
            "frontend",
            &mut supervisor.services[idx].child,
            addr,
            "/",
            |code| (200..500).contains(&code),
            frontend_timeout,
            read_timeout,
            &log,
        ) {
            Ok(elapsed) => {
                frontend_idx = idx;
                frontend_port = port;
                ok(&format!("Frontend is ready after {:.1}s", elapsed.as_secs_f64()));
                break;
            }
            Err(message) => {
                supervisor.discard(idx);
                println!("[WARN] frontend attempt {} failed: {}", attempt, message);
                last_error = message;
            }
        }
    }
    if frontend_port == 0 {
        return Err(last_error);
    }
    let frontend_addr = SocketAddr::from((ports::LOOPBACK, frontend_port));
    ok(&format!("Frontend internal port: {}", frontend_port));
    // Symmetric diagnostics: the security tests need both internal ports.
    let _ = std::fs::write(dev_data.join("frontend.port"), frontend_port.to_string());

    let proxy = proxy::Proxy::start(
        public_listener,
        proxy::Routes {
            backend: backend_addr,
            frontend: frontend_addr,
        },
        session.clone(),
    );
    ok("Reverse proxy is listening on the public origin");

    // The public path is the real data path, so a failure here is fatal.
    // The launcher has no browser cookie, so it presents the session cookie.
    let frontend_log = supervisor.services[frontend_idx].log_path.clone();
    if let Err(message) = proxy::verify_public_routes(public_addr, &session.cookie_header()) {
        return Err(format!("{}. See log: {}", message, frontend_log.display()));
    }
    ok("Public / and /api/health verified through the proxy with the session cookie");

    // The browser gets the one-time bootstrap URL; the console shows only the
    // clean origin so no secret reaches the terminal or a log file.
    match open_browser(&session.bootstrap_url()) {
        Ok(()) => ok(&format!("Opened default browser at {}", app_url)),
        Err(message) => println!("[WARN] {}", message),
    }

    println!();
    println!("PELDRUN is running at {}", app_url);
    println!("Press Enter here to stop all services and exit.");

    // Watch for Enter or Ctrl+C on background threads while monitoring children.
    let (tx, rx) = mpsc::channel();
    let tx_ctrlc = tx.clone();
    ctrlc::set_handler(move || {
        let _ = tx_ctrlc.send(());
    })
    .map_err(|e| format!("Failed to set Ctrl-C handler: {}", e))?;

    thread::spawn(move || {
        let mut line = String::new();
        let _ = std::io::stdin().read_line(&mut line);
        let _ = tx.send(());
    });

    loop {
        if rx.recv_timeout(Duration::from_millis(200)).is_ok() {
            break;
        }
        for service in supervisor.services.iter_mut() {
            if let Some(exit) = service.child.try_wait().map_err(|e| e.to_string())? {
                proxy.stop();
                return Err(format!(
                    "{} stopped unexpectedly ({}). See log: {}",
                    service.name,
                    exit,
                    service.log_path.display()
                ));
            }
        }
    }

    // Stop accepting new connections before tearing the services down.
    proxy.stop();
    Ok(())
}

fn main() {
    match run() {
        Ok(()) => {
            ok("All services stopped. No orphan processes should remain.");
        }
        Err(message) => {
            eprintln!("[FAIL] {}", message);
            std::process::exit(1);
        }
    }
}
