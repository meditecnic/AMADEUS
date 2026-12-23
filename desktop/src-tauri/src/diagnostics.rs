use std::fs::File;
use std::io;
use std::path::Path;
use std::sync::Arc;

use tauri::Manager;
use tauri_plugin_opener::OpenerExt;

use crate::backend::BackendStartup;
use crate::backend_logs;
use crate::data_location::{
    ensure_no_links_in_chain, metadata_is_link_or_reparse, resolve_startup_runtime_dir,
};
use crate::ensure_main_window;
use crate::redaction::redact_sensitive;

const STARTUP_DIAG_MAX_LINES: usize = 80;
const STARTUP_DIAG_MAX_BYTES: usize = 8 * 1024;
const STARTUP_DIAG_READ_WINDOW_BYTES: u64 = 64 * 1024;

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub(crate) struct StartupDiagnostics {
    log_dir: String,
    runtime_dir: String,
    app_version: String,
    platform: String,
    startup_log_tail: String,
    stderr_log_tail: String,
    stdout_log_tail: String,
    last_error_summary: String,
}

fn read_log_window(path: &Path, window_bytes: u64) -> io::Result<String> {
    use std::io::{Read as _, Seek, SeekFrom};

    if window_bytes == 0 {
        return Ok(String::new());
    }
    ensure_no_links_in_chain(path)?;
    let mut file = match File::open(path) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(String::new()),
        Err(error) => return Err(error),
    };
    let meta = file.metadata()?;
    if metadata_is_link_or_reparse(&meta) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "refusing symlink or reparse point in path",
        ));
    }
    let len = meta.len();
    let seek_pos = len.saturating_sub(window_bytes);
    if seek_pos > 0 {
        file.seek(SeekFrom::Start(seek_pos))?;
    }
    let mut raw = Vec::new();
    file.take(window_bytes).read_to_end(&mut raw)?;
    if len >= backend_logs::MAX_BYTES && raw.last().is_some_and(|&b| b != b'\n') {
        // The writer stopped at its size cap mid-line; the dangling tail may hold a half-written secret.
        let keep = raw.iter().rposition(|&b| b == b'\n').map_or(0, |nl| nl + 1);
        raw.truncate(keep);
    }

    let mut valid_start = 0usize;
    if seek_pos > 0 {
        while valid_start < raw.len() && (raw[valid_start] & 0b1100_0000) == 0b1000_0000 {
            valid_start += 1;
        }
    }
    let decoded = String::from_utf8_lossy(&raw[valid_start..]);
    let mut text = decoded.replace("\r\n", "\n").replace('\r', "\n");
    if seek_pos > 0 {
        // Drop a potentially split first fragment so secrets straddling the window start cannot survive half-cut.
        if let Some(nl) = text.find('\n') {
            text = text[nl + 1..].to_string();
        } else if let Some(ws_end) = text
            .char_indices()
            .find(|&(_, ch)| ch.is_ascii_whitespace())
            .map(|(idx, ch)| idx + ch.len_utf8())
        {
            text = text[ws_end..].to_string();
        } else {
            text.clear();
        }
    }
    Ok(text)
}

fn bound_log_tail(text: &str, max_lines: usize, max_bytes: usize) -> String {
    if max_lines == 0 || max_bytes == 0 {
        return String::new();
    }
    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let trimmed = normalized.trim_end_matches('\n');
    if trimmed.is_empty() {
        return String::new();
    }

    let lines: Vec<&str> = trimmed.split('\n').collect();
    let mut start_idx = lines.len().saturating_sub(max_lines);
    let mut selected = lines[start_idx..].join("\n");

    while selected.len() > max_bytes && start_idx + 1 < lines.len() {
        start_idx += 1;
        selected = lines[start_idx..].join("\n");
    }

    if selected.len() > max_bytes {
        let mut byte_start = selected.len() - max_bytes;
        while byte_start < selected.len() && !selected.is_char_boundary(byte_start) {
            byte_start += 1;
        }
        selected = selected[byte_start..].to_string();
    }
    selected
}

fn contains_ascii_ci(haystack: &str, needle: &str) -> bool {
    if needle.is_empty() || needle.len() > haystack.len() {
        return false;
    }
    haystack
        .to_ascii_lowercase()
        .contains(&needle.to_ascii_lowercase())
}

fn extract_last_error_summary(
    startup_state_err: Option<&str>,
    startup_tail: &str,
    stdout_tail: &str,
    stderr_tail: &str,
) -> String {
    let startup_line = startup_tail
        .lines()
        .map(str::trim)
        .rfind(|line| !line.is_empty())
        .map(|line| {
            line.strip_prefix("AMADEUS_BACKEND_FAILED ")
                .unwrap_or(line)
                .trim()
                .to_string()
        })
        .filter(|line| !line.is_empty())
        .or_else(|| {
            startup_state_err
                .map(str::trim)
                .filter(|line| !line.is_empty())
                .map(str::to_string)
        });

    let stdout_line = stdout_tail
        .lines()
        .map(str::trim)
        .rfind(|line| line.starts_with("AMADEUS_BACKEND_FAILED "))
        .map(str::to_string);

    let stderr_line = stderr_tail
        .lines()
        .map(str::trim)
        .rfind(|line| {
            !line.is_empty()
                && !line.chars().all(|c| c == '-' || c == '=' || c == '*')
                && (contains_ascii_ci(line, "error")
                    || contains_ascii_ci(line, "exception")
                    || contains_ascii_ci(line, "winerror")
                    || contains_ascii_ci(line, "errno")
                    || contains_ascii_ci(line, "eaddrinuse")
                    || contains_ascii_ci(line, "failed")
                    || contains_ascii_ci(line, "locked")
                    || contains_ascii_ci(line, "denied")
                    || line.contains("拒绝")
                    || line.contains("占用"))
        })
        .or_else(|| {
            stderr_tail
                .lines()
                .map(str::trim)
                .rfind(|line| !line.is_empty() && !line.chars().all(|c| c == '-' || c == '='))
        })
        .map(str::to_string);

    let mut parts: Vec<String> = Vec::new();
    let is_generic_wait_err = startup_line.as_deref().map_or(false, |s| {
        matches!(
            s,
            "stdout EOF before READY"
                | "stdout closed before READY"
                | "stdout read failed before READY"
        )
    });

    if is_generic_wait_err && (stderr_line.is_some() || stdout_line.is_some()) {
        for candidate in [stderr_line, stdout_line, startup_line] {
            if let Some(msg) = candidate {
                if !msg.is_empty() && !parts.iter().any(|existing| existing.contains(&msg)) {
                    parts.push(msg);
                }
            }
        }
    } else {
        for candidate in [startup_line, stderr_line] {
            if let Some(msg) = candidate {
                if !msg.is_empty() && !parts.iter().any(|existing| existing.contains(&msg)) {
                    parts.push(msg);
                }
            }
        }
    }

    parts.join("; ")
}

fn read_redacted_log_tail_with_limits(
    path: &Path,
    extra_secrets: &[&str],
    window_bytes: u64,
    max_lines: usize,
    max_bytes: usize,
) -> io::Result<String> {
    let window = read_log_window(path, window_bytes)?;
    if window.is_empty() {
        return Ok(String::new());
    }
    let redacted = redact_sensitive(&window, extra_secrets);
    Ok(bound_log_tail(&redacted, max_lines, max_bytes))
}

fn read_redacted_log_tail(path: &Path, extra_secrets: &[&str]) -> String {
    match read_redacted_log_tail_with_limits(
        path,
        extra_secrets,
        STARTUP_DIAG_READ_WINDOW_BYTES,
        STARTUP_DIAG_MAX_LINES,
        STARTUP_DIAG_MAX_BYTES,
    ) {
        Ok(content) => content,
        Err(error) => redact_sensitive(&format!("[unavailable: {error}]"), extra_secrets),
    }
}

fn collect_startup_diagnostics(
    runtime_dir: &Path,
    app_version: &str,
    startup_state_err: Option<&str>,
    extra_secrets: &[&str],
) -> StartupDiagnostics {
    let log_dir = runtime_dir.join("logs");
    let startup_log_tail =
        read_redacted_log_tail(&log_dir.join("backend-startup.log"), extra_secrets);
    let stderr_log_tail =
        read_redacted_log_tail(&log_dir.join("backend-stderr.log"), extra_secrets);
    let stdout_log_tail =
        read_redacted_log_tail(&log_dir.join("backend-stdout.log"), extra_secrets);
    let raw_summary = extract_last_error_summary(
        startup_state_err,
        &startup_log_tail,
        &stdout_log_tail,
        &stderr_log_tail,
    );
    let last_error_summary = redact_sensitive(&raw_summary, extra_secrets);
    StartupDiagnostics {
        log_dir: redact_sensitive(&log_dir.to_string_lossy(), extra_secrets),
        runtime_dir: redact_sensitive(&runtime_dir.to_string_lossy(), extra_secrets),
        app_version: app_version.to_string(),
        platform: format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH),
        startup_log_tail,
        stderr_log_tail,
        stdout_log_tail,
        last_error_summary,
    }
}

#[tauri::command]
pub(crate) async fn get_startup_diagnostics(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<StartupDiagnostics, String> {
    ensure_main_window(&window)?;
    let runtime_dir = resolve_startup_runtime_dir(&app)?;
    let app_version = app.package_info().version.to_string();
    let (active_token, last_error) = match app.try_state::<Arc<BackendStartup>>() {
        Some(startup) => (startup.active_token(), startup.last_error()),
        None => (None, None),
    };
    tauri::async_runtime::spawn_blocking(move || {
        let extra_secrets: Vec<&str> = active_token.as_deref().into_iter().collect();
        Ok(collect_startup_diagnostics(
            &runtime_dir,
            &app_version,
            last_error.as_deref(),
            &extra_secrets,
        ))
    })
    .await
    .map_err(|_| "startup diagnostics collection failed".to_string())?
}

#[tauri::command]
pub(crate) async fn open_startup_log_dir(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<(), String> {
    ensure_main_window(&window)?;
    let runtime_dir = resolve_startup_runtime_dir(&app)?;
    tauri::async_runtime::spawn_blocking(move || {
        let log_dir = runtime_dir.join("logs");
        ensure_no_links_in_chain(&runtime_dir).map_err(|e| e.to_string())?;
        ensure_no_links_in_chain(&log_dir).map_err(|e| e.to_string())?;
        let target = if log_dir.is_dir() {
            log_dir
        } else if runtime_dir.is_dir() {
            runtime_dir
        } else {
            return Err("startup log directory does not exist".into());
        };
        ensure_no_links_in_chain(&target).map_err(|e| e.to_string())?;
        app.opener()
            .open_path(target.to_string_lossy().as_ref(), None::<&str>)
            .map_err(|e| e.to_string())
    })
    .await
    .map_err(|_| "open startup log directory task failed".to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::path::PathBuf;

    use crate::tests::unique_test_dir;

    #[test]
    fn read_log_tail_enforces_line_and_byte_caps_and_utf8_boundaries() {
        let root = unique_test_dir("tail");
        fs::create_dir_all(&root).unwrap();
        let path = root.join("backend-stderr.log");
        assert_eq!(
            read_redacted_log_tail_with_limits(
                &path,
                &[],
                STARTUP_DIAG_READ_WINDOW_BYTES,
                80,
                8192
            )
            .unwrap(),
            ""
        );

        let mut content = String::new();
        for idx in 0..120 {
            content.push_str(&format!("line-{idx:03} 中文日志内容 测试边界\r\n"));
        }
        fs::write(&path, &content).unwrap();

        let capped_lines = read_redacted_log_tail_with_limits(
            &path,
            &[],
            STARTUP_DIAG_READ_WINDOW_BYTES,
            10,
            8192,
        )
        .unwrap();
        assert_eq!(capped_lines.lines().count(), 10);
        assert!(capped_lines.contains("line-119"));
        assert!(!capped_lines.contains("line-109"));

        let capped_bytes =
            read_redacted_log_tail_with_limits(&path, &[], STARTUP_DIAG_READ_WINDOW_BYTES, 80, 96)
                .unwrap();
        assert!(capped_bytes.len() <= 96);
        assert!(capped_bytes.contains("line-119"));
        assert!(!capped_bytes.contains("line-000"));

        // Single huge multi-byte line exercises byte-level UTF-8 tail truncation.
        let huge_path = root.join("huge.log");
        let huge = "日志".repeat(200);
        fs::write(&huge_path, huge).unwrap();
        let tail = read_redacted_log_tail_with_limits(
            &huge_path,
            &[],
            STARTUP_DIAG_READ_WINDOW_BYTES,
            80,
            64,
        )
        .unwrap();
        assert!(tail.len() <= 64);
        assert!(!tail.is_empty());

        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn read_redacted_log_tail_redacts_secrets_straddling_tail_and_window_boundaries() {
        let root = unique_test_dir("boundary");
        fs::create_dir_all(&root).unwrap();
        let live_token = "9f8e7d6c5b4a392817263544556677889900aabbccddeeff0011223344556677";

        // > 12 KiB log where secrets straddle the 8 KiB tail boundary across multi-line and single-line spans.
        let log_path = root.join("large-boundary.log");
        let mut content = String::new();
        for idx in 0..90 {
            content.push_str(&format!(
                "prefix_line_{idx:03}_safe_padding_value_0123456789abcdef\n"
            ));
        }
        content.push_str(&format!(
            "auth Authorization: Bearer secret_8k_boundary_token_xyz sk-secret8kboundarytoken123 token={live_token} {}\n",
            "tail_span_".repeat(820)
        ));
        assert!(content.len() > 12 * 1024);
        fs::write(&log_path, &content).unwrap();

        let tail = read_redacted_log_tail_with_limits(
            &log_path,
            &[live_token],
            STARTUP_DIAG_READ_WINDOW_BYTES,
            STARTUP_DIAG_MAX_LINES,
            STARTUP_DIAG_MAX_BYTES,
        )
        .unwrap();
        assert!(tail.len() <= STARTUP_DIAG_MAX_BYTES);
        for forbidden in [
            "secret_8k_boundary_token_xyz",
            "sk-secret8kboundarytoken123",
            "secret8kboundarytoken123",
            live_token,
            &live_token[24..],
        ] {
            assert!(!tail.contains(forbidden), "leaked {forbidden:?} in tail");
        }
        assert!(tail.contains("tail_span_"));

        // Seek boundary inside a secret splits off its prefix; window drop discards the partial first line.
        let small_path = root.join("window-split.log");
        let split_doc = format!(
            "{} Authorization: Bearer split_window_secret_99999999\n{}\n",
            "pad_".repeat(20),
            "safe_after_line_".repeat(14),
        );
        fs::write(&small_path, &split_doc).unwrap();
        let small_tail =
            read_redacted_log_tail_with_limits(&small_path, &[], 256, 80, 8192).unwrap();
        assert!(!small_tail.contains("split_window_secret_99999999"));
        assert!(!small_tail.contains("99999999"));
        assert!(small_tail.contains("safe_after_line_"));

        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn read_redacted_log_tail_rejects_symlinks_in_leaf_or_ancestor() {
        let root = unique_test_dir("symlink");
        fs::create_dir_all(&root).unwrap();
        let target = root.join("target.log");
        let link = root.join("backend-stdout.log");
        fs::write(&target, "secret\n").unwrap();
        std::os::unix::fs::symlink(&target, &link).unwrap();
        let err = read_redacted_log_tail_with_limits(
            &link,
            &[],
            STARTUP_DIAG_READ_WINDOW_BYTES,
            80,
            8192,
        )
        .unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidInput);

        let real_dir = root.join("real_logs");
        fs::create_dir_all(&real_dir).unwrap();
        let dir_link = root.join("logs_link");
        std::os::unix::fs::symlink(&real_dir, &dir_link).unwrap();
        let err_parent = read_redacted_log_tail_with_limits(
            &dir_link.join("nonexistent.log"),
            &[],
            STARTUP_DIAG_READ_WINDOW_BYTES,
            80,
            8192,
        )
        .unwrap_err();
        assert_eq!(err_parent.kind(), io::ErrorKind::InvalidInput);

        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn extract_last_error_summary_enriches_generic_eof_with_stderr_and_stdout() {
        let summary = extract_last_error_summary(
            Some("stdout EOF before READY"),
            "AMADEUS_BACKEND_FAILED stdout EOF before READY",
            "starting uvicorn\nAMADEUS_BACKEND_FAILED OSError\n",
            "Traceback (most recent call last):\nOSError: [WinError 10048] Only one usage\n",
        );
        assert!(summary.contains("[WinError 10048]"));
        assert!(summary.contains("AMADEUS_BACKEND_FAILED OSError"));
        assert!(summary.contains("stdout EOF before READY"));
    }

    #[test]
    fn collect_startup_diagnostics_redacts_secrets_and_paths() {
        let root = unique_test_dir("collect");
        let logs = root.join("logs");
        fs::create_dir_all(&logs).unwrap();
        let live_token = "9f8e7d6c5b4a392817263544556677889900aabbccddeeff0011223344556677";
        fs::write(
            logs.join("backend-startup.log"),
            format!("AMADEUS_BACKEND_FAILED token={live_token}\n"),
        )
        .unwrap();
        fs::write(
            logs.join("backend-stderr.log"),
            "OSError: sk-secretkey123456789 Authorization: Bearer secret-bearer\n",
        )
        .unwrap();
        fs::write(
            logs.join("backend-stdout.log"),
            format!("AMADEUS_BACKEND_FAILED {live_token}\n"),
        )
        .unwrap();

        let app_version = env!("CARGO_PKG_VERSION");
        let diag = collect_startup_diagnostics(
            &root,
            app_version,
            Some("stdout EOF before READY"),
            &[live_token],
        );
        assert_eq!(diag.app_version, app_version);
        assert_eq!(
            diag.log_dir,
            redact_sensitive(&logs.to_string_lossy(), &[live_token])
        );
        assert_eq!(
            diag.runtime_dir,
            redact_sensitive(&root.to_string_lossy(), &[live_token])
        );
        for field in [
            &diag.startup_log_tail,
            &diag.stderr_log_tail,
            &diag.stdout_log_tail,
            &diag.last_error_summary,
        ] {
            assert!(!field.contains(live_token));
            assert!(!field.contains("sk-secretkey123456789"));
            assert!(!field.contains("secret-bearer"));
        }

        let home_diag = collect_startup_diagnostics(
            Path::new("/home/alice_ci/amadeus-nonexistent"),
            app_version,
            None,
            &[],
        );
        assert!(!home_diag.log_dir.contains("alice_ci"));
        assert!(!home_diag.runtime_dir.contains("alice_ci"));
        assert_eq!(
            home_diag.log_dir.replace('\\', "/"),
            "/home/<USER>/amadeus-nonexistent/logs"
        );

        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn read_log_window_drops_unbroken_delimiterless_oversize_fragment() {
        let root = unique_test_dir("delimiterless");
        fs::create_dir_all(&root).unwrap();

        let unbroken_path = root.join("unbroken.log");
        fs::write(&unbroken_path, "A".repeat(128)).unwrap();
        assert_eq!(read_log_window(&unbroken_path, 64).unwrap(), "");

        let token_path = root.join("unbroken-secret.log");
        let x_pad = "X".repeat(80);
        let unbroken_secret = [
            x_pad.as_str(),
            "api_key=",
            "unbrokenSecret123456",
            "sk-",
            "tailPart9999",
        ]
        .concat();
        fs::write(&token_path, unbroken_secret).unwrap();
        assert_eq!(read_log_window(&token_path, 64).unwrap(), "");
        let token_tail =
            read_redacted_log_tail_with_limits(&token_path, &[], 64, 80, 8192).unwrap();
        assert_eq!(token_tail, "");

        let long_ws_path = root.join("long-ws.log");
        fs::write(&long_ws_path, format!("{} SAFE_TAIL", "A".repeat(9000))).unwrap();
        assert_eq!(read_log_window(&long_ws_path, 8192).unwrap(), "SAFE_TAIL");

        let cut_long_path = root.join("cut-secret-long-ws.log");
        let p_pad = "P".repeat(20);
        let y_pad = "Y".repeat(8180);
        let cut_doc = [
            "prefix_",
            p_pad.as_str(),
            "sk-",
            "cutSecret8888",
            y_pad.as_str(),
            " SAFE_TAIL",
        ]
        .concat();
        fs::write(&cut_long_path, cut_doc).unwrap();
        let cut_window = read_log_window(&cut_long_path, 8192).unwrap();
        assert_eq!(cut_window, "SAFE_TAIL");
        let cut_tail =
            read_redacted_log_tail_with_limits(&cut_long_path, &[], 8192, 80, 8192).unwrap();
        assert_eq!(cut_tail, "SAFE_TAIL");

        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn read_log_window_drops_partial_last_line_when_log_hit_size_cap() {
        let root = unique_test_dir("capped");
        fs::create_dir_all(&root).unwrap();
        let cap = backend_logs::MAX_BYTES as usize;

        let capped_file = |name: &str, tail: &str| -> PathBuf {
            let pad = cap - tail.len();
            let mut body = String::with_capacity(cap);
            while body.len() + 100 <= pad {
                body.push_str(&"p".repeat(99));
                body.push('\n');
            }
            let rest = pad - body.len();
            if rest > 0 {
                body.push_str(&"q".repeat(rest - 1));
                body.push('\n');
            }
            body.push_str(tail);
            let path = root.join(name);
            fs::write(&path, body).unwrap();
            assert_eq!(fs::metadata(&path).unwrap().len(), backend_logs::MAX_BYTES);
            path
        };

        let cut = capped_file("cut.log", "SAFE_LINE ok\n\"token\": \"cutSecretFrag");
        let window = read_log_window(&cut, STARTUP_DIAG_READ_WINDOW_BYTES).unwrap();
        assert!(
            window.ends_with("SAFE_LINE ok\n"),
            "complete lines must survive"
        );
        assert!(!window.contains("cutSecretFrag"));
        let tail = read_redacted_log_tail(&cut, &[]);
        assert!(tail.ends_with("SAFE_LINE ok"));
        assert!(!tail.contains("cutSecretFrag") && !tail.contains("token"));

        let raw_cut = capped_file("raw-cut.log", "SAFE_LINE ok\nsk-proj12345");
        let raw_tail = read_redacted_log_tail(&raw_cut, &[]);
        assert!(raw_tail.ends_with("SAFE_LINE ok"));
        assert!(!raw_tail.contains("sk-proj"));

        let complete = capped_file("complete.log", "SAFE_LINE ok\nLAST_LINE\n");
        let complete_window = read_log_window(&complete, STARTUP_DIAG_READ_WINDOW_BYTES).unwrap();
        assert!(complete_window.ends_with("SAFE_LINE ok\nLAST_LINE\n"));

        let no_newline = root.join("no-newline.log");
        fs::write(&no_newline, "x".repeat(cap)).unwrap();
        assert_eq!(read_log_window(&no_newline, cap as u64).unwrap(), "");

        let under_cap = root.join("under-cap.log");
        fs::write(&under_cap, "line1\nlast line still writing").unwrap();
        assert_eq!(
            read_log_window(&under_cap, STARTUP_DIAG_READ_WINDOW_BYTES).unwrap(),
            "line1\nlast line still writing"
        );

        fs::remove_dir_all(root).unwrap();
    }
}
