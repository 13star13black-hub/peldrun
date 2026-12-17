// Child process supervision: per-service logs, spawning, and tree shutdown.

use std::fs::{self, File, OpenOptions};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};

pub struct Service {
    pub name: &'static str,
    pub child: Child,
    pub log_path: PathBuf,
}

// Rotate the previous log to .1 and open a fresh append-mode log file.
fn open_log(log_dir: &Path, name: &str) -> Result<(File, PathBuf), String> {
    fs::create_dir_all(log_dir)
        .map_err(|e| format!("Cannot create {}: {}", log_dir.display(), e))?;
    let path = log_dir.join(format!("{}.log", name));
    let previous = log_dir.join(format!("{}.log.1", name));
    if path.exists() {
        let _ = fs::rename(&path, &previous);
    }
    let file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .map_err(|e| format!("Cannot open {}: {}", path.display(), e))?;
    Ok((file, path))
}

// Spawn a service with stdout/stderr redirected to its own log file.
pub fn spawn_service(
    name: &'static str,
    command: &mut Command,
    log_dir: &Path,
) -> Result<Service, String> {
    let (log, log_path) = open_log(log_dir, name)?;
    let stderr = log.try_clone().map_err(|e| e.to_string())?;
    #[cfg(unix)]
    unsafe {
        use std::os::unix::process::CommandExt;
        command.pre_exec(|| {
            libc::setpgid(0, 0);
            Ok(())
        });
    }

    let child = command
        .stdin(Stdio::null())
        .stdout(Stdio::from(log))
        .stderr(Stdio::from(stderr))
        .spawn()
        .map_err(|e| format!("Failed to start {}: {}", name, e))?;
    Ok(Service { name, child, log_path })
}

// Stop services in reverse start order with a graceful shutdown phase.
pub fn stop_all(services: &mut [Service]) {
    for service in services.iter_mut().rev() {
        println!("Stopping {} (process tree)...", service.name);
        #[cfg(unix)]
        unsafe {
            libc::kill(-(service.child.id() as i32), libc::SIGTERM);
        }
        #[cfg(windows)]
        {
            let pid = service.child.id().to_string();
            let _ = Command::new("taskkill")
                .args(["/PID", pid.as_str(), "/T", "/F"])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
    }

    #[cfg(unix)]
    std::thread::sleep(std::time::Duration::from_secs(2));

    for service in services.iter_mut().rev() {
        #[cfg(unix)]
        unsafe {
            libc::kill(-(service.child.id() as i32), libc::SIGKILL);
        }
        let _ = service.child.kill();
        let _ = service.child.wait();
    }
}
