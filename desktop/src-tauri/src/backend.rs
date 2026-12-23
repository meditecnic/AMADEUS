use std::fs;
#[cfg(not(windows))]
use std::fs::File;
#[cfg(not(windows))]
use std::io::Read;
use std::io::{self, BufRead, BufReader, Write};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use tauri::Manager;

use crate::backend_logs::CappedLog;
use crate::instance::InstanceLock;

const BACKEND_READY_TIMEOUT: Duration = Duration::from_secs(120);
const READY_PREFIX: &str = "AMADEUS_BACKEND_READY ";

#[derive(Clone, serde::Serialize)]
pub(crate) struct LocalBackend {
    version: u8,
    http_origin: String,
    ws_origin: String,
    token: String,
}

pub(crate) fn generate_local_token() -> io::Result<String> {
    let mut bytes = [0u8; 32];
    #[cfg(windows)]
    unsafe {
        #[link(name = "bcrypt")]
        extern "system" {
            fn BCryptGenRandom(algorithm: isize, buffer: *mut u8, length: u32, flags: u32) -> i32;
        }
        // BCRYPT_USE_SYSTEM_PREFERRED_RNG; NTSTATUS success is non-negative.
        if BCryptGenRandom(0, bytes.as_mut_ptr(), bytes.len() as u32, 0x2) < 0 {
            return Err(io::Error::new(
                io::ErrorKind::Other,
                "local token generation failed",
            ));
        }
    }
    #[cfg(not(windows))]
    File::open("/dev/urandom")?.read_exact(&mut bytes)?;
    Ok(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}

#[tauri::command]
pub(crate) async fn get_local_backend(
    window: tauri::WebviewWindow,
    backend: tauri::State<'_, Arc<BackendStartup>>,
) -> Result<LocalBackend, String> {
    if window.label() != "main" {
        return Err("local backend is only available to the main window".into());
    }
    let startup = Arc::clone(backend.inner());
    tauri::async_runtime::spawn_blocking(move || {
        let mut result = startup.result.lock().unwrap();
        while result.is_none() {
            result = startup.ready.wait(result).unwrap();
        }
        result.as_ref().unwrap().clone()
    })
    .await
    .map_err(|_| "local backend startup wait failed".to_string())?
}

#[derive(Default)]
pub(crate) struct BackendStartup {
    result: Mutex<Option<Result<LocalBackend, String>>>,
    active_token: Mutex<Option<String>>,
    ready: Condvar,
}

impl BackendStartup {
    fn set_active_token(&self, token: &str) {
        *self.active_token.lock().unwrap() = Some(token.to_string());
    }

    pub(crate) fn active_token(&self) -> Option<String> {
        self.active_token.lock().unwrap().clone()
    }

    pub(crate) fn last_error(&self) -> Option<String> {
        match self.result.lock().unwrap().as_ref() {
            Some(Err(reason)) => Some(reason.clone()),
            _ => None,
        }
    }

    fn finish(&self, result: Result<LocalBackend, String>) {
        *self.result.lock().unwrap() = Some(result);
        self.ready.notify_all();
    }
}

fn parse_backend_ready(line: &str, child_pid: u32) -> Result<u16, String> {
    let json = line
        .strip_prefix(READY_PREFIX)
        .ok_or("READY prefix missing")?;
    let value: serde_json::Value = serde_json::from_str(json).map_err(|_| "READY invalid JSON")?;
    if value["version"].as_u64() != Some(1) {
        return Err("READY version mismatch".into());
    }
    if value["pid"].as_u64() != Some(child_pid as u64) {
        return Err("READY pid mismatch".into());
    }
    match value["port"].as_u64() {
        Some(port) if (1..=65535).contains(&port) => Ok(port as u16),
        _ => Err("READY port out of range".into()),
    }
}

fn read_backend_stdout(
    stdout: impl io::Read,
    mut log: impl Write,
    pid: u32,
    sender: mpsc::Sender<Result<u16, String>>,
) {
    let mut reader = BufReader::new(stdout);
    let mut line = Vec::new();
    let mut sender = Some(sender);
    loop {
        line.clear();
        match reader.read_until(b'\n', &mut line) {
            Ok(0) => break,
            Ok(_) => {
                // Always drain stdout, even if the log file can no longer be written.
                let _ = log.write_all(&line);
                if line.starts_with(READY_PREFIX.as_bytes()) {
                    if let Some(sender) = sender.take() {
                        let result = std::str::from_utf8(&line)
                            .map_err(|_| "READY invalid JSON".to_string())
                            .and_then(|line| parse_backend_ready(line, pid));
                        let _ = sender.send(result);
                    }
                }
            }
            Err(_) => {
                if let Some(sender) = sender.take() {
                    let _ = sender.send(Err("stdout read failed before READY".into()));
                }
                return;
            }
        }
    }
    if let Some(sender) = sender {
        let _ = sender.send(Err("stdout EOF before READY".into()));
    }
}

pub(crate) fn fail_backend_startup(startup: &BackendStartup, logs: &Path, reason: String) {
    let _ = fs::create_dir_all(logs);
    let _ = writeln!(
        CappedLog::open(&logs.join("backend-startup.log")),
        "AMADEUS_BACKEND_FAILED {reason}"
    );
    startup.finish(Err(reason));
}

#[cfg(windows)]
fn create_backend_job() -> io::Result<std::os::windows::io::OwnedHandle> {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use windows_sys::Win32::System::JobObjects::{
        CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    // An unnamed, non-inheritable handle belongs only to this desktop process.
    let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
    if raw.is_null() {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: CreateJobObjectW returned a new valid handle; OwnedHandle closes it.
    let job = unsafe { OwnedHandle::from_raw_handle(raw) };
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    let configured = unsafe {
        SetInformationJobObject(
            job.as_raw_handle(),
            JobObjectExtendedLimitInformation,
            (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
            std::mem::size_of_val(&limits) as u32,
        )
    };
    if configured == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(job)
}

#[cfg(windows)]
fn assign_backend_job(job: &std::os::windows::io::OwnedHandle, child: &Child) -> io::Result<()> {
    use std::os::windows::io::AsRawHandle;
    // SAFETY: Both borrowed handles remain valid throughout the call.
    if unsafe {
        windows_sys::Win32::System::JobObjects::AssignProcessToJobObject(
            job.as_raw_handle(),
            child.as_raw_handle(),
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

pub(crate) struct BackendProcess {
    child: Mutex<Option<Child>>,
    #[cfg(windows)]
    _job: std::os::windows::io::OwnedHandle,
}

impl BackendProcess {
    pub(crate) fn stop(&self) {
        // Hold the lock through shutdown: concurrent event/startup callbacks wait
        // for this stop to finish, then see None instead of stopping twice.
        let mut slot = self.child.lock().expect("backend process lock poisoned");
        if let Some(mut child) = slot.take() {
            let _ = writeln!(io::stderr(), "AMADEUS_DESKTOP_BACKEND_STOP begin");
            // Closing the private pipe asks the backend to run its normal shutdown.
            drop(child.stdin.take());
            let deadline = Instant::now() + Duration::from_secs(5);
            while Instant::now() < deadline {
                if matches!(child.try_wait(), Ok(Some(_))) {
                    break;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            if !matches!(child.try_wait(), Ok(Some(_))) {
                let _ = child.kill();
                let _ = child.wait();
            }
            let _ = writeln!(io::stderr(), "AMADEUS_DESKTOP_BACKEND_STOP end");
        }
    }
}

pub(crate) fn stop_backend_and_release_lock(app: &tauri::AppHandle) {
    if let Some(backend) = app.try_state::<Arc<BackendProcess>>() {
        backend.stop();
    }
    if let Some(lock) = app.try_state::<InstanceLock>() {
        lock.release();
    }
}

#[tauri::command]
pub(crate) async fn restart_app(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<(), String> {
    if window.label() != "main" {
        return Err("restart is only available to the main window".into());
    }
    let handle = app.clone();
    tauri::async_runtime::spawn_blocking(move || stop_backend_and_release_lock(&handle))
        .await
        .map_err(|_| "backend shutdown failed".to_string())?;
    app.restart();
}

pub(crate) fn start_backend(
    app: &tauri::AppHandle,
    data_dir: &Path,
    logs: &Path,
    token: String,
    startup: Arc<BackendStartup>,
) -> Result<Arc<BackendProcess>, Box<dyn std::error::Error>> {
    startup.set_active_token(&token);
    let logs = logs.to_path_buf();
    let stdout_log = CappedLog::open(&logs.join("backend-stdout.log"));
    let mut stderr_log = CappedLog::open(&logs.join("backend-stderr.log"));
    let backend = app
        .path()
        .resource_dir()?
        .join("backend/amadeus-backend.exe");
    let mut command = Command::new(backend);
    command
        .env("AMADEUS_DATA_DIR", &data_dir)
        .env(
            "AMADEUS_APP_VERSION",
            app.package_info().version.to_string(),
        )
        .env("AMADEUS_LOCAL_API_TOKEN", &token)
        .env("AMADEUS_PARENT_PID", std::process::id().to_string())
        .env("BACKEND_PORT", "0")
        .env("PYTHON_DOTENV_DISABLED", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    command.env_remove("AMADEUS_LOCATION_FILE");
    if std::env::var_os("AMADEUS_DATA_DIR")
        .filter(|value| !value.is_empty())
        .is_none()
    {
        command.env(
            "AMADEUS_LOCATION_FILE",
            app.path().app_local_data_dir()?.join("data-location.json"),
        );
    }
    command.env("AMADEUS_INSTALL_DIR", app.path().resource_dir()?);
    #[cfg(windows)]
    command.creation_flags(0x0800_0000);
    #[cfg(windows)]
    let job = create_backend_job()?;
    let mut child = command.spawn()?;
    #[cfg(windows)]
    if let Err(error) = assign_backend_job(&job, &child) {
        // Never leave an uncontained backend running after a setup failure.
        let _ = child.kill();
        let _ = child.wait();
        return Err(error.into());
    }
    let started = Instant::now();
    let pid = child.id();
    let stdout = child
        .stdout
        .take()
        .expect("stdout was configured as a pipe");
    let mut stderr = child
        .stderr
        .take()
        .expect("stderr was configured as a pipe");
    std::thread::spawn(move || {
        let _ = io::copy(&mut stderr, &mut stderr_log);
    });
    let backend = Arc::new(BackendProcess {
        child: Mutex::new(Some(child)),
        #[cfg(windows)]
        _job: job,
    });
    let (sender, receiver) = mpsc::channel();
    std::thread::spawn(move || read_backend_stdout(stdout, stdout_log, pid, sender));
    let process = Arc::clone(&backend);
    std::thread::spawn(move || {
        let result = receiver.recv_timeout(BACKEND_READY_TIMEOUT.saturating_sub(started.elapsed()));
        let result = match result {
            Ok(result) => result,
            Err(mpsc::RecvTimeoutError::Timeout) => Err("READY timeout after 120 seconds".into()),
            Err(mpsc::RecvTimeoutError::Disconnected) => Err("stdout closed before READY".into()),
        };
        match result {
            Ok(port) => startup.finish(Ok(LocalBackend {
                version: 1,
                http_origin: format!("http://127.0.0.1:{port}"),
                ws_origin: format!("ws://127.0.0.1:{port}"),
                token,
            })),
            Err(reason) => {
                fail_backend_startup(&startup, &logs, reason);
                process.stop();
            }
        }
    });
    Ok(backend)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(windows)]
    fn lifetime_probe() -> (Child, std::os::windows::io::OwnedHandle) {
        let job = create_backend_job().unwrap();
        let mut child = Command::new("cmd.exe")
            .args(["/C", "more >NUL"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(0x0800_0000)
            .spawn()
            .unwrap();
        if let Err(error) = assign_backend_job(&job, &child) {
            let _ = child.kill();
            let _ = child.wait();
            panic!("assign probe to job: {error}");
        }
        (child, job)
    }

    #[cfg(windows)]
    #[test]
    fn closing_job_terminates_a_child_with_stdin_still_open() {
        let (mut child, job) = lifetime_probe();
        assert!(child.try_wait().unwrap().is_none());
        drop(job);
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline && child.try_wait().unwrap().is_none() {
            std::thread::sleep(Duration::from_millis(20));
        }
        let exited = child.try_wait().unwrap().is_some();
        if !exited {
            let _ = child.kill();
        }
        let _ = child.wait();
        assert!(exited, "closing the job left the child alive");
    }

    #[cfg(windows)]
    #[test]
    fn concurrent_stops_close_stdin_and_finish_only_once() {
        let (child, job) = lifetime_probe();
        let backend = Arc::new(BackendProcess {
            child: Mutex::new(Some(child)),
            _job: job,
        });
        let other = Arc::clone(&backend);
        let started = Instant::now();
        let stopping = std::thread::spawn(move || other.stop());
        backend.stop();
        stopping.join().unwrap();
        backend.stop();
        assert!(backend.child.lock().unwrap().is_none());
        assert!(
            started.elapsed() < Duration::from_secs(4),
            "stdin EOF did not stop the probe"
        );
    }

    #[test]
    fn ready_parser_checks_version_pid_and_port() {
        assert_eq!(
            parse_backend_ready(
                "AMADEUS_BACKEND_READY {\"version\":1,\"port\":54321,\"pid\":42}\n",
                42
            ),
            Ok(54321)
        );
        for (json, expected) in [
            (
                r#"{"version":2,"port":54321,"pid":42}"#,
                "READY version mismatch",
            ),
            (
                r#"{"version":1,"port":54321,"pid":43}"#,
                "READY pid mismatch",
            ),
            (
                r#"{"version":1,"port":0,"pid":42}"#,
                "READY port out of range",
            ),
            (
                r#"{"version":1,"port":65536,"pid":42}"#,
                "READY port out of range",
            ),
            ("{broken", "READY invalid JSON"),
        ] {
            assert_eq!(
                parse_backend_ready(&format!("{READY_PREFIX}{json}"), 42),
                Err(expected.into())
            );
        }
        assert_eq!(
            parse_backend_ready(r#"{"version":1,"port":54321,"pid":42}"#, 42),
            Err("READY prefix missing".into())
        );
    }

    #[test]
    fn stdout_is_preserved_and_only_first_ready_counts() {
        let output = b"access log\nAMADEUS_BACKEND_READY {\"version\":1,\"port\":1234,\"pid\":42}\nAMADEUS_BACKEND_READY broken\nmore logs\n";
        let (sender, receiver) = mpsc::channel();
        let mut log = Vec::new();
        read_backend_stdout(&output[..], &mut log, 42, sender);
        assert_eq!(log, output);
        assert_eq!(receiver.recv().unwrap(), Ok(1234));
        assert!(receiver.recv().is_err());
    }

    #[test]
    fn stdout_eof_is_failure_even_when_log_writes_fail() {
        struct BrokenLog;
        impl Write for BrokenLog {
            fn write(&mut self, _: &[u8]) -> io::Result<usize> {
                Err(io::ErrorKind::Other.into())
            }
            fn flush(&mut self) -> io::Result<()> {
                Ok(())
            }
        }
        let mut output = &b"access log\nmore logs\n"[..];
        let (sender, receiver) = mpsc::channel();
        read_backend_stdout(&mut output, BrokenLog, 42, sender);
        assert!(output.is_empty());
        assert_eq!(
            receiver.recv().unwrap(),
            Err("stdout EOF before READY".into())
        );
    }
}
