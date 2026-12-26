use std::path::PathBuf;
use std::sync::Arc;

use tauri::{Manager, RunEvent};

mod backend;
mod backend_logs;
mod data_location;
mod diagnostics;
mod export;
mod instance;
mod picker;
mod redaction;
mod trial;
mod updater;

use backend::{
    fail_backend_startup, generate_local_token, start_backend, stop_backend_and_release_lock,
    BackendProcess, BackendStartup,
};
use data_location::backend_data_dir;
use instance::{acquire_instance_lock, backend_runtime_dir};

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

fn show_startup_error(message: &str) {
    #[cfg(windows)]
    unsafe {
        #[link(name = "user32")]
        extern "system" {
            fn MessageBoxW(window: isize, text: *const u16, caption: *const u16, flags: u32)
                -> i32;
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
    let context = tauri::generate_context!();
    trial::isolate(&context.config().identifier);
    tauri::Builder::default()
        // Tauri initializes plugins during build, before creating configured WebViews.
        // A rejected second instance must not create a controller and then process::exit.
        .plugin(
            tauri::plugin::Builder::<_, ()>::new("instance-lock")
                .setup(|app, _| {
                    let data_override = std::env::var_os("AMADEUS_DATA_DIR").map(PathBuf::from);
                    let runtime_dir = backend_runtime_dir(
                        data_override.as_deref(),
                        &app.path().app_local_data_dir()?,
                    );
                    match acquire_instance_lock(&runtime_dir) {
                        Ok(lock) => {
                            app.manage(lock);
                        }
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
                .build(),
        )
        // Spawn the backend right after acquiring the single-instance lock so Python
        // initialization overlaps with WebView2 controller creation instead of waiting for it.
        .plugin(
            tauri::plugin::Builder::<_, ()>::new("backend-bootstrap")
                .setup(|app, _| {
                    let startup = Arc::new(BackendStartup::default());
                    app.manage(Arc::clone(&startup));
                    let data_override = std::env::var_os("AMADEUS_DATA_DIR").map(PathBuf::from);
                    let runtime_dir = backend_runtime_dir(
                        data_override.as_deref(),
                        &app.path().app_local_data_dir()?,
                    );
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
                        .and_then(|token| {
                            start_backend(app, &data_dir, &logs, token, Arc::clone(&startup))
                        });
                    match result {
                        Ok(backend) => {
                            app.manage(backend);
                        }
                        Err(error) => fail_backend_startup(
                            &startup,
                            &logs,
                            format!("unable to start backend: {error}"),
                        ),
                    }
                    Ok(())
                })
                .build(),
        )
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
            export::save_export_file
        ])
        .setup(|app| {
            if let Some(window) = app.get_webview_window("main") {
                if trial::name(&app.config().identifier).is_some() {
                    window.set_title(app.config().product_name.as_deref().unwrap_or("Amadeus"))?;
                }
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
        .build(context)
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
    #[cfg(target_os = "macos")]
    use std::fs;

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
}
