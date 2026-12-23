use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
#[cfg(all(test, windows))]
use std::process::Command;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc,
};

use tauri::{Manager, RunEvent};

mod backend_logs;
mod backend;
use backend::{
    fail_backend_startup, generate_local_token, start_backend, stop_backend_and_release_lock,
    BackendProcess, BackendStartup,
};

mod instance;
mod picker;
#[cfg(test)]
use picker::save_dialog_spec;
use picker::{save_path_native, try_acquire_picker_guard};
use instance::{acquire_instance_lock, backend_runtime_dir};

mod redaction;
mod updater;
mod data_location;
mod diagnostics;
use data_location::{
    backend_data_dir, ensure_no_links_in_chain, metadata_is_link_or_reparse,
    resolve_startup_runtime_dir,
};





fn ensure_main_window_label(label: &str) -> Result<(), String> {
    if label == "main" {
        Ok(())
    } else {
        Err("unauthorized window".into())
    }
}

pub(crate) fn ensure_main_window(window: &tauri::WebviewWindow) -> Result<(), String> {
    ensure_main_window_label(window.label())
}

const MAX_EXPORT_SAVE_BYTES: usize = 512 * 1024 * 1024;
static EXPORT_TMP_SEQ: AtomicU64 = AtomicU64::new(1);

fn decode_base64(input: &str) -> Result<Vec<u8>, String> {
    let filtered: Vec<u8> = input
        .bytes()
        .filter(|b| !b.is_ascii_whitespace())
        .collect();
    if filtered.is_empty() {
        return Ok(Vec::new());
    }
    if filtered.len() % 4 != 0 {
        return Err("invalid base64 length".into());
    }
    let pad = filtered
        .iter()
        .rev()
        .take(2)
        .take_while(|&&b| b == b'=')
        .count();
    let estimated = (filtered.len() / 4) * 3 - pad;
    if estimated > MAX_EXPORT_SAVE_BYTES {
        return Err("export payload exceeds size limit".into());
    }
    let val = |b: u8| -> Option<u8> {
        match b {
            b'A'..=b'Z' => Some(b - b'A'),
            b'a'..=b'z' => Some(b - b'a' + 26),
            b'0'..=b'9' => Some(b - b'0' + 52),
            b'+' => Some(62),
            b'/' => Some(63),
            _ => None,
        }
    };
    let mut out = Vec::with_capacity(estimated);
    let chunks = filtered.len() / 4;
    for (idx, chunk) in filtered.chunks_exact(4).enumerate() {
        let is_last = idx + 1 == chunks;
        let a = val(chunk[0]).ok_or("invalid base64 character")?;
        let b = val(chunk[1]).ok_or("invalid base64 character")?;
        match (chunk[2], chunk[3]) {
            (b'=', b'=') if is_last => {
                out.push((a << 2) | (b >> 4));
            }
            (c_byte, b'=') if is_last && c_byte != b'=' => {
                let c = val(c_byte).ok_or("invalid base64 character")?;
                out.push((a << 2) | (b >> 4));
                out.push((b << 4) | (c >> 2));
            }
            (c_byte, d_byte) if c_byte != b'=' && d_byte != b'=' => {
                let c = val(c_byte).ok_or("invalid base64 character")?;
                let d = val(d_byte).ok_or("invalid base64 character")?;
                out.push((a << 2) | (b >> 4));
                out.push((b << 4) | (c >> 2));
                out.push((c << 6) | d);
            }
            _ => return Err("invalid base64 padding".into()),
        }
    }
    Ok(out)
}

fn is_windows_reserved_stem(stem: &str) -> bool {
    let upper = stem.trim().to_ascii_uppercase();
    matches!(
        upper.as_str(),
        "CON"
            | "PRN"
            | "AUX"
            | "NUL"
            | "COM1"
            | "COM2"
            | "COM3"
            | "COM4"
            | "COM5"
            | "COM6"
            | "COM7"
            | "COM8"
            | "COM9"
            | "LPT1"
            | "LPT2"
            | "LPT3"
            | "LPT4"
            | "LPT5"
            | "LPT6"
            | "LPT7"
            | "LPT8"
            | "LPT9"
    )
}

fn sanitize_suggested_filename(raw: &str) -> String {
    let leaf = raw.rsplit(&['/', '\\'][..]).next().unwrap_or("");
    let cleaned: String = leaf
        .chars()
        .map(|ch| {
            if ch.is_control() || matches!(ch, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*') {
                '_'
            } else {
                ch
            }
        })
        .collect();
    let trimmed = cleaned.trim().trim_end_matches(&['.', ' '][..]);
    if trimmed.is_empty() || trimmed == "." || trimmed == ".." {
        return "amadeus-export.zip".to_string();
    }
    let stem = trimmed.split('.').next().unwrap_or("");
    if is_windows_reserved_stem(stem) {
        return "amadeus-export.zip".to_string();
    }
    if trimmed.encode_utf16().count() <= 200 {
        return trimmed.to_string();
    }
    let (base, ext) = match trimmed.rfind('.') {
        Some(dot) if dot > 0 && trimmed.len() - dot <= 16 => (&trimmed[..dot], &trimmed[dot..]),
        _ => (trimmed, ""),
    };
    let max_base_units = 200usize.saturating_sub(ext.encode_utf16().count());
    let mut short = String::new();
    let mut used = 0usize;
    for ch in base.chars() {
        let w = ch.len_utf16();
        if used + w > max_base_units {
            break;
        }
        short.push(ch);
        used += w;
    }
    let short_trimmed = short.trim_end_matches(&['.', ' '][..]);
    if short_trimmed.is_empty() {
        "amadeus-export.zip".to_string()
    } else {
        format!("{short_trimmed}{ext}")
    }
}

fn normalize_compare_path(path: &Path) -> String {
    let resolved = if path.exists() {
        fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf())
    } else if let (Some(parent), Some(name)) = (path.parent(), path.file_name()) {
        if parent.exists() {
            fs::canonicalize(parent)
                .map(|p| p.join(name))
                .unwrap_or_else(|_| path.to_path_buf())
        } else {
            path.to_path_buf()
        }
    } else {
        path.to_path_buf()
    };
    let raw = resolved.to_string_lossy();
    let stripped = if let Some(rest) = raw.strip_prefix(r"\\?\UNC\") {
        format!(r"\\{rest}")
    } else if let Some(rest) = raw.strip_prefix(r"\\?\") {
        rest.to_string()
    } else {
        raw.into_owned()
    };
    if cfg!(windows) {
        let mut s = stripped.replace('/', "\\");
        while s.len() > 3 && s.ends_with('\\') {
            s.pop();
        }
        s.to_lowercase()
    } else {
        let mut s = stripped;
        while s.len() > 1 && s.ends_with('/') {
            s.pop();
        }
        s
    }
}

fn path_overlaps_protected(target_file: &Path, protected_dirs: &[PathBuf]) -> bool {
    let target_norm = normalize_compare_path(target_file);
    let sep = if cfg!(windows) { '\\' } else { '/' };
    for dir in protected_dirs {
        if dir.as_os_str().is_empty() {
            continue;
        }
        let dir_norm = normalize_compare_path(dir);
        if dir_norm.is_empty() {
            continue;
        }
        if target_norm == dir_norm {
            return true;
        }
        let prefix = if dir_norm.ends_with(sep) {
            dir_norm
        } else {
            format!("{dir_norm}{sep}")
        };
        if target_norm.starts_with(&prefix) {
            return true;
        }
    }
    false
}

fn collect_protected_export_dirs(app: &tauri::AppHandle) -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(local_dir) = app.path().app_local_data_dir() {
        dirs.push(local_dir);
    }
    if let Ok(app_dir) = app.path().app_data_dir() {
        dirs.push(app_dir);
    }
    if let Ok(runtime_dir) = resolve_startup_runtime_dir(app) {
        dirs.push(runtime_dir);
    }
    if let Ok(data_dir) = backend_data_dir(app) {
        dirs.push(data_dir);
    }
    if let Ok(res_dir) = app.path().resource_dir() {
        dirs.push(res_dir);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            dirs.push(parent.to_path_buf());
        }
    }
    if let Some(appdata) = std::env::var_os("APPDATA").filter(|v| !v.is_empty()) {
        dirs.push(PathBuf::from(appdata).join("Amadeus"));
    }
    for key in [
        "SystemRoot",
        "WINDIR",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramW6432",
    ] {
        if let Some(val) = std::env::var_os(key).filter(|v| !v.is_empty()) {
            dirs.push(PathBuf::from(val));
        }
    }
    dirs
}

fn validate_and_write_export_target(
    selected_path: &Path,
    contents: &[u8],
    protected_dirs: &[PathBuf],
) -> Result<PathBuf, String> {
    if selected_path.as_os_str().is_empty() || !selected_path.is_absolute() {
        return Err("target path must be an absolute file path".into());
    }
    let Some(file_name) = selected_path.file_name().and_then(|n| n.to_str()) else {
        return Err("target path is missing a valid filename".into());
    };
    let trimmed_leaf = file_name.trim_end_matches(&['.', ' '][..]);
    if trimmed_leaf.is_empty() || is_windows_reserved_stem(trimmed_leaf.split('.').next().unwrap_or("")) {
        return Err("target filename is invalid or reserved".into());
    }
    let Some(parent) = selected_path.parent() else {
        return Err("target path is missing parent directory".into());
    };
    ensure_no_links_in_chain(selected_path).map_err(|e| e.to_string())?;
    let parent_meta = fs::symlink_metadata(parent).map_err(|e| e.to_string())?;
    if metadata_is_link_or_reparse(&parent_meta) || !parent_meta.is_dir() {
        return Err("target parent directory does not exist or is a link".into());
    }
    match fs::symlink_metadata(selected_path) {
        Ok(meta) => {
            if metadata_is_link_or_reparse(&meta) {
                return Err("refusing symlink or reparse point in path".into());
            }
            if meta.is_dir() {
                return Err("target path cannot be a directory".into());
            }
        }
        Err(err) if err.kind() == io::ErrorKind::NotFound => {}
        Err(err) => return Err(err.to_string()),
    }
    if path_overlaps_protected(selected_path, protected_dirs) {
        return Err("refusing to write inside protected runtime directory".into());
    }

    let seq = EXPORT_TMP_SEQ.fetch_add(1, Ordering::Relaxed);
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let temp_path = parent.join(format!(
        ".amadeus-export-{}-{nonce}-{seq}.tmp",
        std::process::id()
    ));
    let write_res = (|| -> io::Result<()> {
        let mut temp_file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temp_path)?;
        temp_file.write_all(contents)?;
        temp_file.sync_all()?;
        drop(temp_file);

        ensure_no_links_in_chain(selected_path)?;
        match fs::symlink_metadata(selected_path) {
            Ok(meta) => {
                if metadata_is_link_or_reparse(&meta) {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidInput,
                        "refusing symlink or reparse point in path",
                    ));
                }
                if meta.is_dir() {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidInput,
                        "target path cannot be a directory",
                    ));
                }
            }
            Err(err) if err.kind() == io::ErrorKind::NotFound => {}
            Err(err) => return Err(err),
        }
        fs::rename(&temp_path, selected_path)
    })();

    if let Err(err) = write_res {
        let _ = fs::remove_file(&temp_path);
        return Err(err.to_string());
    }
    Ok(selected_path.to_path_buf())
}

#[tauri::command]
async fn save_export_file(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    suggested_name: String,
    data_base64: String,
) -> Result<Option<String>, String> {
    ensure_main_window(&window)?;
    let contents = decode_base64(&data_base64)?;
    let clean_name = sanitize_suggested_filename(&suggested_name);
    let protected_dirs = collect_protected_export_dirs(&app);
    #[cfg(target_os = "windows")]
    let owner_hwnd: isize = window.hwnd().ok().map(|h| h.0 as isize).unwrap_or(0);
    #[cfg(not(target_os = "windows"))]
    let owner_hwnd: isize = 0;

    let Some(guard) = try_acquire_picker_guard() else {
        return Ok(None);
    };
    tauri::async_runtime::spawn_blocking(move || {
        let _guard = guard;
        std::thread::spawn(move || {
            let _thread_guard = _guard;
            let Some(chosen) = save_path_native(&clean_name, owner_hwnd)? else {
                return Ok(None);
            };
            let saved = validate_and_write_export_target(
                Path::new(&chosen),
                &contents,
                &protected_dirs,
            )?;
            Ok(Some(saved.to_string_lossy().into_owned()))
        })
        .join()
        .map_err(|_| "native save dialog thread panicked".to_string())?
    })
    .await
    .map_err(|_| "native save dialog task failed".to_string())?
}

fn show_startup_error(message: &str) {
    #[cfg(windows)]
    unsafe {
        #[link(name = "user32")]
        extern "system" {
            fn MessageBoxW(window: isize, text: *const u16, caption: *const u16, flags: u32) -> i32;
        }
        let text: Vec<u16> = message.encode_utf16().chain(Some(0)).collect();
        let caption: Vec<u16> = "Amadeus".encode_utf16().chain(Some(0)).collect();
        MessageBoxW(0, text.as_ptr(), caption.as_ptr(), 0x10);
    }
    #[cfg(not(windows))]
    eprintln!("{message}");
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        // Tauri initializes plugins during build, before creating configured WebViews.
        // A rejected second instance must not create a controller and then process::exit.
        .plugin(tauri::plugin::Builder::<_, ()>::new("instance-lock")
            .setup(|app, _| {
                let data_override = std::env::var_os("AMADEUS_DATA_DIR").map(PathBuf::from);
                let runtime_dir = backend_runtime_dir(data_override.as_deref(), &app.path().app_local_data_dir()?);
                match acquire_instance_lock(&runtime_dir) {
                    Ok(lock) => { app.manage(lock); }
                    Err(error) => {
                        if cfg!(windows) && error.raw_os_error() == Some(32) {
                            show_startup_error("Amadeus 已经在运行。");
                        } else {
                            show_startup_error("无法锁定数据目录，Amadeus 无法启动。");
                        }
                        std::process::exit(1);
                    }
                }
                Ok(())
            })
            .build())
        // Spawn the backend right after acquiring the single-instance lock so Python
        // initialization overlaps with WebView2 controller creation instead of waiting for it.
        .plugin(tauri::plugin::Builder::<_, ()>::new("backend-bootstrap")
            .setup(|app, _| {
                let startup = Arc::new(BackendStartup::default());
                app.manage(Arc::clone(&startup));
                let data_override = std::env::var_os("AMADEUS_DATA_DIR").map(PathBuf::from);
                let runtime_dir = backend_runtime_dir(data_override.as_deref(), &app.path().app_local_data_dir()?);
                let logs = runtime_dir.join("logs");
                backend_logs::rotate(&logs);
                let data_dir = match backend_data_dir(app) {
                    Ok(path) => path,
                    Err(error) => {
                        fail_backend_startup(&startup, &logs, error.to_string());
                        return Ok(());
                    }
                };
                let result = generate_local_token()
                    .map_err(Into::into)
                    .and_then(|token| start_backend(app, &data_dir, &logs, token, Arc::clone(&startup)));
                match result {
                    Ok(backend) => { app.manage(backend); }
                    Err(error) => fail_backend_startup(&startup, &logs,
                        format!("unable to start backend: {error}")),
                }
                Ok(())
            })
            .build())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            backend::get_local_backend,
            backend::restart_app,
            updater::check_update,
            updater::backend_stopped_for_update,
            diagnostics::get_startup_diagnostics,
            diagnostics::open_startup_log_dir,
            picker::pick_path,
            save_export_file
        ])
        .setup(|app| {
            if let Some(window) = app.get_webview_window("main") {
                let handle = app.handle().clone();
                window.on_window_event(move |event| {
                    if let tauri::WindowEvent::Destroyed = event {
                        // The main window is the only window: once the user has closed it, end the process here.
                        // An exit request left to the event loop can go unnoticed when no further message
                        // arrives, leaving desktop.exe idle with no window and the instance lock held ([463]).
                        stop_backend_and_release_lock(&handle);
                        std::process::exit(0);
                    }
                });
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Amadeus")
        .run(|app, event| {
            if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
                if let Some(backend) = app.try_state::<Arc<BackendProcess>>() {
                    backend.stop();
                }
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    pub(crate) fn unique_test_dir(tag: &str) -> PathBuf {
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        #[cfg(target_os = "macos")]
        let base = fs::canonicalize(std::env::temp_dir()).unwrap_or_else(|_| std::env::temp_dir());
        #[cfg(not(target_os = "macos"))]
        let base = std::env::temp_dir();
        base.join(format!("amadeus-diag-{tag}-{}-{nonce}", std::process::id()))
    }

    #[test]
    fn ensure_main_window_label_allows_only_main() {
        assert!(ensure_main_window_label("main").is_ok());
        assert!(ensure_main_window_label("").is_err());
        assert!(ensure_main_window_label("settings").is_err());
        assert!(ensure_main_window_label("MAIN").is_err());
    }

    #[test]
    fn decode_base64_handles_rfc4648_vectors_and_rejects_corrupt_inputs() {
        assert_eq!(decode_base64("").unwrap(), b"");
        assert_eq!(decode_base64("Zg==").unwrap(), b"f");
        assert_eq!(decode_base64("Zm8=").unwrap(), b"fo");
        assert_eq!(decode_base64("Zm9v").unwrap(), b"foo");
        assert_eq!(decode_base64("Zm9vYg==").unwrap(), b"foob");
        assert_eq!(decode_base64("Zm9vYmE=").unwrap(), b"fooba");
        assert_eq!(decode_base64("Zm9vYmFy").unwrap(), b"foobar");
        assert_eq!(decode_base64("UEsFBg==\r\n").unwrap(), &[0x50, 0x4b, 0x05, 0x06]);

        for bad in ["abc", "====", "Zm=v", "Zm9v====", "Zm9$"] {
            assert!(decode_base64(bad).is_err(), "expected error for {bad:?}");
        }
    }

    #[test]
    fn sanitize_suggested_filename_and_dialog_spec_normalize_inputs() {
        assert_eq!(
            sanitize_suggested_filename("amadeus-20261118-conversations-all.zip"),
            "amadeus-20261118-conversations-all.zip"
        );
        assert_eq!(
            sanitize_suggested_filename("../../evil/path:name?.json"),
            "path_name_.json"
        );
        assert_eq!(sanitize_suggested_filename("CON.zip"), "amadeus-export.zip");
        assert_eq!(sanitize_suggested_filename("..."), "amadeus-export.zip");
        let long_name = format!("{}.zip", "a".repeat(260));
        let capped = sanitize_suggested_filename(&long_name);
        assert!(capped.ends_with(".zip"));
        assert!(capped.encode_utf16().count() <= 200);

        assert_eq!(save_dialog_spec("export.zip").1, "zip");
        assert_eq!(save_dialog_spec("memory.JSON").1, "json");
        assert_eq!(save_dialog_spec("notes.md").1, "md");
    }

    #[test]
    fn validate_and_write_export_target_writes_atomically_and_guards_protected_and_links() {
        let root = unique_test_dir("save-export");
        let export_dir = root.join("exports");
        let protected_dir = root.join("com.amadeus.desktop");
        let sibling_allowed = root.join("com.amadeus.desktop-exports");
        fs::create_dir_all(&export_dir).unwrap();
        fs::create_dir_all(protected_dir.join("data")).unwrap();
        fs::create_dir_all(&sibling_allowed).unwrap();

        let protected = vec![protected_dir.clone()];

        // 1. Atomic write & overwrite with zero temp residue
        let dest = export_dir.join("amadeus-export.zip");
        let saved = validate_and_write_export_target(&dest, b"PK\x05\x06v1", &protected).unwrap();
        assert_eq!(saved, dest);
        assert_eq!(fs::read(&dest).unwrap(), b"PK\x05\x06v1");
        validate_and_write_export_target(&dest, b"PK\x05\x06v2-replaced", &protected).unwrap();
        assert_eq!(fs::read(&dest).unwrap(), b"PK\x05\x06v2-replaced");
        let entries: Vec<String> = fs::read_dir(&export_dir)
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        assert_eq!(entries, vec!["amadeus-export.zip"]);

        // 2. Sibling folder sharing prefix is allowed
        let sibling_file = sibling_allowed.join("ok.zip");
        assert!(validate_and_write_export_target(&sibling_file, b"ok", &protected).is_ok());

        // 3. Protected runtime directory and relative/directory/reserved paths are rejected
        assert!(validate_and_write_export_target(
            &protected_dir.join("data").join("overwrite.zip"),
            b"bad",
            &protected
        )
        .is_err());
        assert!(validate_and_write_export_target(Path::new("relative.zip"), b"bad", &protected).is_err());
        assert!(validate_and_write_export_target(&export_dir, b"bad", &protected).is_err());
        assert!(validate_and_write_export_target(&export_dir.join("NUL.zip"), b"bad", &protected).is_err());

        // 4. Windows NTFS junction in ancestor chain is rejected
        #[cfg(windows)]
        {
            let outside = root.join("outside");
            fs::create_dir_all(&outside).unwrap();
            let junc = root.join("junction-dir");
            let status = Command::new("cmd")
                .args(["/C", "mklink", "/J"])
                .arg(&junc)
                .arg(&outside)
                .output()
                .unwrap();
            assert!(status.status.success(), "mklink /J failed");
            let through_junc = junc.join("escape.zip");
            let err = validate_and_write_export_target(&through_junc, b"escape", &protected).unwrap_err();
            assert!(err.contains("symlink or reparse point"), "unexpected error: {err}");
            assert!(!outside.join("escape.zip").exists());
            let _ = fs::remove_dir(&junc);
        }

        fs::remove_dir_all(root).unwrap();
    }

}
