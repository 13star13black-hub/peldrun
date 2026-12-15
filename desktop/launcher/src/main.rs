// PELDRUN Launcher - Milestone 2 (Phase 2, step 2.3).
//
// Scope: supervise BOTH local services and open the default browser.
// This is still the temporary "Option A" scaffold from decision D1 (fixed
// ports). The reverse proxy with dynamic internal ports (Option C) is a later
// milestone.
//
// Frontend mode is auto-detected:
//   - desktop/build/frontend/server.js present -> production standalone server
//   - otherwise                                -> Next.js dev server
//
// Storage root resolution:
//   1. PELDRUN_STORAGE_ROOT environment override (explicit opt-in)
//   2. per-OS user data directory, matching the packaged app layout:
//      <userData>/PELDRUN/peldrun-home/storage
//
// Node is taken from PATH for this development scaffold. The packaged app will
// ship a pinned Node runtime instead (decision D2).
//
// Known limitation: force-closing the console window can orphan children.
// Always stop with Enter for now; Job Objects will address this later.

mod probe;
mod services;

use std::net::{SocketAddr, TcpListener};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use services::{spawn_service, stop_all, Service};

const BACKEND_PORT: u16 = 18088;
const FRONTEND_PORT: u16 = 13088;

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
}

impl Supervisor {
    fn new() -> Self {
        Self { services: Vec::new() }
    }

    fn start(
        &mut self,
        name: &'static str,
        command: &mut Command,
        log_dir: &Path,
    ) -> Result<(), String> {
        let service = spawn_service(name, command, log_dir)?;
        ok(&format!("{} started (pid {})", name, service.child.id()));
        self.services.push(service);
        Ok(())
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

// Bind-test the port, then release it. We never terminate whoever owns it.
fn ensure_port_free(port: u16) -> Result<(), String> {
    match TcpListener::bind(("127.0.0.1", port)) {
        Ok(listener) => {
            drop(listener);
            Ok(())
        }
        Err(_) => Err(format!(
            "Port {} is already in use. Close the other instance first. This launcher never kills other processes.",
            port
        )),
    }
}

fn find_node() -> Result<String, String> {
    let output = Command::new("node")
        .arg("--version")
        .output()
        .map_err(|_| "Node.js was not found in PATH. Install Node.js or run the packaged build.".to_string())?;
    if !output.status.success() {
        return Err("Node.js did not report its version correctly.".to_string());
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

fn backend_command(root: &Path, python: &Path, storage: &Path, browsers: &Path) -> Command {
    let proactor = if cfg!(windows) {
        "asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())\n"
    } else {
        ""
    };
    let code = format!(
        "import asyncio, uvicorn\n{}uvicorn.run('omweb.main:app', host='127.0.0.1', port={}, reload=False)\n",
        proactor, BACKEND_PORT
    );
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
        .env("PLAYWRIGHT_BROWSERS_PATH", browsers);
    cmd
}

fn frontend_command(root: &Path, mode: FrontendMode) -> Command {
    let mut cmd = Command::new("node");
    match mode {
        FrontendMode::Standalone => {
            let dir = root.join("desktop").join("build").join("frontend");
            cmd.arg(dir.join("server.js"))
                .current_dir(&dir)
                .env("NODE_ENV", "production")
                .env("PORT", FRONTEND_PORT.to_string())
                .env("HOSTNAME", "127.0.0.1")
                .env("NEXT_TELEMETRY_DISABLED", "1");
        }
        FrontendMode::Development => {
            let dir = root.join("frontend");
            cmd.arg(dir.join("node_modules").join("next").join("dist").join("bin").join("next"))
                .arg("dev")
                .arg("-p")
                .arg(FRONTEND_PORT.to_string())
                .arg("-H")
                .arg("127.0.0.1")
                .current_dir(&dir)
                .env("NEXT_TELEMETRY_DISABLED", "1")
                .env("PELDRUN_BACKEND_URL", format!("http://127.0.0.1:{}", BACKEND_PORT));
        }
    }
    cmd
}

// Open the default browser. Only a loopback URL is ever passed here.
fn open_browser(url: &str) -> Result<(), String> {
    #[cfg(windows)]
    let status = Command::new("cmd")
        .args(["/C", "start", "", url])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    #[cfg(target_os = "macos")]
    let status = Command::new("open").arg(url).status();
    #[cfg(all(unix, not(target_os = "macos")))]
    let status = Command::new("xdg-open").arg(url).status();

    match status {
        Ok(s) if s.success() => Ok(()),
        _ => Err(format!("Could not open the browser automatically. Open {} manually.", url)),
    }
}

fn run() -> Result<(), String> {
    println!("PELDRUN Launcher - milestone 2 (backend + frontend supervisor)");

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

    let node_version = find_node()?;
    ok(&format!("Node.js {} (development scaffold)", node_version));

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

    ensure_port_free(BACKEND_PORT)?;
    ensure_port_free(FRONTEND_PORT)?;
    ok(&format!("Ports {} and {} are free", BACKEND_PORT, FRONTEND_PORT));

    let storage = resolve_storage_root()?;
    std::fs::create_dir_all(&storage)
        .map_err(|e| format!("Cannot create storage dir {}: {}", storage.display(), e))?;
    ok(&format!("Storage root: {}", storage.display()));

    // Launcher logs stay in the repository workspace, separate from user data.
    let log_dir = root.join("desktop").join("launcher").join(".dev-data").join("logs");
    let env_browsers = root.join("desktop").join("build").join("env").join("browsers");
    let browsers = if env_browsers.is_dir() {
        env_browsers
    } else {
        root.join(".playwright-browsers")
    };

    let backend_addr = SocketAddr::from(([127, 0, 0, 1], BACKEND_PORT));
    let frontend_addr = SocketAddr::from(([127, 0, 0, 1], FRONTEND_PORT));
    let app_url = format!("http://127.0.0.1:{}", FRONTEND_PORT);

    // Everything spawned from here on is cleaned up automatically on exit.
    let mut supervisor = Supervisor::new();

    println!("Starting backend on 127.0.0.1:{} ...", BACKEND_PORT);
    supervisor.start("backend", &mut backend_command(&root, &python, &storage, &browsers), &log_dir)?;
    let backend_log = supervisor.services[0].log_path.clone();
    let elapsed = probe::wait_ready(
        "backend",
        &mut supervisor.services[0].child,
        backend_addr,
        "/api/health",
        |code| code == 200,
        Duration::from_secs(180),
        Duration::from_secs(3),
        &backend_log,
    )?;
    ok(&format!("Backend is healthy after {:.1}s", elapsed.as_secs_f64()));

    println!("Starting frontend on 127.0.0.1:{} ...", FRONTEND_PORT);
    supervisor.start("frontend", &mut frontend_command(&root, mode), &log_dir)?;
    let frontend_log = supervisor.services[1].log_path.clone();
    let (frontend_timeout, read_timeout) = match mode {
        FrontendMode::Standalone => (Duration::from_secs(120), Duration::from_secs(5)),
        // The dev server compiles routes on the first request, so allow more time.
        FrontendMode::Development => (Duration::from_secs(300), Duration::from_secs(30)),
    };
    let elapsed = probe::wait_ready(
        "frontend",
        &mut supervisor.services[1].child,
        frontend_addr,
        "/",
        |code| (200..500).contains(&code),
        frontend_timeout,
        read_timeout,
        &frontend_log,
    )?;
    ok(&format!("Frontend is ready after {:.1}s", elapsed.as_secs_f64()));

    // The UI depends on /api being proxied to the backend, so verify that path.
    match probe::wait_ready(
        "frontend proxy",
        &mut supervisor.services[1].child,
        frontend_addr,
        "/api/health",
        |code| code == 200,
        Duration::from_secs(90),
        Duration::from_secs(30),
        &frontend_log,
    ) {
        Ok(_) => ok("API proxy verified (/api/health through the frontend)"),
        Err(message) => println!("[WARN] {}", message),
    }

    match open_browser(&app_url) {
        Ok(()) => ok(&format!("Opened default browser at {}", app_url)),
        Err(message) => println!("[WARN] {}", message),
    }

    println!();
    println!("PELDRUN is running at {}", app_url);
    println!("Press Enter here to stop all services and exit.");

    // Watch for Enter on a background thread while monitoring the children.
    let (tx, rx) = mpsc::channel();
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
                return Err(format!(
                    "{} stopped unexpectedly ({}). See log: {}",
                    service.name,
                    exit,
                    service.log_path.display()
                ));
            }
        }
    }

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
