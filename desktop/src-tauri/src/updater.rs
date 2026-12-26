use std::sync::atomic::{AtomicBool, Ordering};

use tauri::Manager;
use tauri_plugin_updater::UpdaterExt;

use crate::{backend::stop_backend_and_release_lock, trial};

/// Set once the update hook has stopped the backend. If the installer then fails to launch, the app is still
/// open without a backend, and the page asks this to tell the user to reopen it.
static BACKEND_STOPPED_FOR_UPDATE: AtomicBool = AtomicBool::new(false);

/// After a failed install: whether the update hook had stopped the backend. If it had, its cleanup also hid the
/// window (on Windows), so this shows it again for the page's reopen notice.
#[tauri::command]
pub(crate) fn backend_stopped_for_update(window: tauri::WebviewWindow) -> bool {
    if window.label() != "main" || !BACKEND_STOPPED_FOR_UPDATE.load(Ordering::SeqCst) {
        return false;
    }
    let _ = window.unminimize();
    let _ = window.show();
    let _ = window.set_focus();
    true
}

#[tauri::command]
pub(crate) async fn check_update(
    webview: tauri::Webview,
) -> Result<Option<serde_json::Value>, String> {
    if webview.label() != "main" {
        return Err("updates are only available to the main window".into());
    }
    let app = webview.app_handle().clone();
    // The feed holds the real app: its installer must not be offered to a trial copy.
    if trial::name(&app.config().identifier).is_some() {
        return Ok(None);
    }
    // The hook belongs to the Update created by this check.
    let updater = webview
        .updater_builder()
        .on_before_exit(move || {
            BACKEND_STOPPED_FOR_UPDATE.store(true, Ordering::SeqCst);
            stop_backend_and_release_lock(&app);
            app.cleanup_before_exit();
        })
        .build()
        .map_err(|error| error.to_string())?;
    let Some(update) = updater.check().await.map_err(|error| error.to_string())? else {
        return Ok(None);
    };
    Ok(Some(serde_json::json!({
        "currentVersion": update.current_version,
        "version": update.version,
        "body": update.body,
        "date": update.raw_json.get("pub_date"),
        "rawJson": update.raw_json,
        "rid": webview.resources_table().add(update),
    })))
}
