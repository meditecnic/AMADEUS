use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use tauri::Manager;

use crate::instance::backend_runtime_dir;

#[cfg(windows)]
const FILE_ATTRIBUTE_REPARSE_POINT_MASK: u32 = 0x0400;

pub(crate) fn backend_data_dir(app: &tauri::AppHandle) -> tauri::Result<PathBuf> {
    if let Some(path) = std::env::var_os("AMADEUS_DATA_DIR").filter(|value| !value.is_empty()) {
        return Ok(PathBuf::from(path));
    }
    Ok(resolve_data_location(
        &app.path().app_local_data_dir()?.join("data"),
    )?)
}

fn resolve_data_location(default: &Path) -> io::Result<PathBuf> {
    let file = default.parent().unwrap().join("data-location.json");
    let invalid = |path: &Path, detail: &str| {
        io::Error::new(
            io::ErrorKind::InvalidData,
            format!("data_location_missing: {}: {detail}", path.display()),
        )
    };
    match fs::symlink_metadata(&file) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(default.to_path_buf()),
        Err(error) => return Err(invalid(&file, &error.to_string())),
        Ok(meta) if metadata_is_link_or_reparse(&meta) => {
            return Err(invalid(&file, "refusing symlink or reparse point"));
        }
        Ok(_) => {}
    }
    let text = fs::read_to_string(&file).map_err(|e| invalid(&file, &e.to_string()))?;
    let value: serde_json::Value =
        serde_json::from_str(&text).map_err(|e| invalid(&file, &e.to_string()))?;
    let path = value["path"]
        .as_str()
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .ok_or_else(|| invalid(&file, "invalid absolute path"))?;
    let path_meta = match fs::symlink_metadata(&path) {
        Ok(meta) => meta,
        Err(_) => return Err(invalid(&path, "directory does not exist")),
    };
    if metadata_is_link_or_reparse(&path_meta) {
        return Err(invalid(&path, "refusing symlink or reparse point"));
    }
    if !path_meta.is_dir() {
        return Err(invalid(&path, "directory does not exist"));
    }
    let marker_path = path.join("amadeus-data.json");
    let marker_meta =
        fs::symlink_metadata(&marker_path).map_err(|e| invalid(&path, &e.to_string()))?;
    if metadata_is_link_or_reparse(&marker_meta) || !marker_meta.is_file() {
        return Err(invalid(
            &path,
            "refusing symlink or non-regular data marker",
        ));
    }
    let marker = fs::read_to_string(&marker_path).map_err(|e| invalid(&path, &e.to_string()))?;
    let marker: serde_json::Value =
        serde_json::from_str(&marker).map_err(|e| invalid(&path, &e.to_string()))?;
    if marker["format"].as_u64() != Some(1) {
        return Err(invalid(&path, "unsupported data marker"));
    }
    Ok(path)
}

pub(crate) fn metadata_is_link_or_reparse(meta: &fs::Metadata) -> bool {
    if meta.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        (meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT_MASK) != 0
    }
    #[cfg(not(windows))]
    {
        false
    }
}

fn check_chain_with<F>(path: &Path, mut is_link: F) -> io::Result<()>
where
    F: FnMut(&Path) -> io::Result<bool>,
{
    for ancestor in path.ancestors() {
        if ancestor.as_os_str().is_empty() || ancestor.parent().is_none() {
            continue;
        }
        match is_link(ancestor) {
            Ok(true) => {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "refusing symlink or reparse point in path",
                ));
            }
            Ok(false) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error),
        }
    }
    Ok(())
}

pub(crate) fn ensure_no_links_in_chain(path: &Path) -> io::Result<()> {
    check_chain_with(path, |ancestor| {
        let meta = fs::symlink_metadata(ancestor)?;
        Ok(metadata_is_link_or_reparse(&meta))
    })
}

pub(crate) fn resolve_startup_runtime_dir(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let default_root = app.path().app_local_data_dir().map_err(|e| e.to_string())?;
    let data_override = std::env::var_os("AMADEUS_DATA_DIR").map(PathBuf::from);
    Ok(backend_runtime_dir(data_override.as_deref(), &default_root))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(windows)]
    use std::process::Command;

    use crate::tests::unique_test_dir;

    #[test]
    fn missing_or_invalid_location_never_creates_empty_data() {
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let base =
            std::env::temp_dir().join(format!("amadeus-location-{}-{nonce}", std::process::id()));
        fs::create_dir_all(&base).unwrap();
        let default = base.join("data");
        let target = base.join("missing-target");
        let file = base.join("data-location.json");
        assert_eq!(resolve_data_location(&default).unwrap(), default);
        assert!(!default.exists());
        fs::write(&file, serde_json::json!({"path": target}).to_string()).unwrap();
        let error = resolve_data_location(&default).unwrap_err().to_string();
        assert!(error.contains("data_location_missing"));
        assert!(error.contains(&target.display().to_string()));
        assert!(!target.exists());
        assert!(!default.exists());
        fs::create_dir_all(&target).unwrap();
        assert!(resolve_data_location(&default).is_err());
        fs::write(target.join("amadeus-data.json"), r#"{"format":1}"#).unwrap();
        assert_eq!(resolve_data_location(&default).unwrap(), target);
        for broken in ["{broken", r#"{"path":"relative"}"#, r#"{}"#] {
            fs::write(&file, broken).unwrap();
            assert!(resolve_data_location(&default).is_err());
            assert!(!default.exists());
        }
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn check_chain_with_walks_ancestors_allows_missing_leaf_and_rejects_links() {
        let missing_leaf = PathBuf::from("alpha").join("beta").join("missing.log");
        check_chain_with(&missing_leaf, |anc| {
            if anc == missing_leaf.as_path() {
                Err(io::Error::new(io::ErrorKind::NotFound, "missing leaf"))
            } else {
                Ok(false)
            }
        })
        .expect("missing leaf under clean ancestors should succeed");

        let blocked_ancestor = PathBuf::from("alpha").join("logs");
        let under_link = blocked_ancestor.join("backend.log");
        let err =
            check_chain_with(&under_link, |anc| Ok(anc == blocked_ancestor.as_path())).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidInput);

        let err_leaf =
            check_chain_with(&under_link, |anc| Ok(anc == under_link.as_path())).unwrap_err();
        assert_eq!(err_leaf.kind(), io::ErrorKind::InvalidInput);
    }

    #[test]
    fn nsis_escaped_data_location_roundtrips_and_rejects_reparse_points() {
        let root = unique_test_dir("nsis-roundtrip");
        let local_app = root.join("com.amadeus.desktop");
        let default_data = local_app.join("data");
        let custom_data = root.join("自定义 数据").join("AmadeusData");
        fs::create_dir_all(&local_app).unwrap();
        fs::create_dir_all(&custom_data).unwrap();

        // Simulate exact UTF-8 without BOM files written by NSIS hooks
        let marker_bytes = br#"{"format":1}"#;
        fs::write(custom_data.join("amadeus-data.json"), marker_bytes).unwrap();
        let escaped_custom = custom_data
            .to_string_lossy()
            .replace('\\', "\\\\")
            .replace('"', "\\\"");
        let location_raw = format!("{{\"path\":\"{escaped_custom}\"}}");
        assert!(!location_raw.as_bytes().starts_with(&[0xEF, 0xBB, 0xBF]));
        fs::write(
            local_app.join("data-location.json"),
            location_raw.as_bytes(),
        )
        .unwrap();

        assert_eq!(resolve_data_location(&default_data).unwrap(), custom_data);

        #[cfg(windows)]
        {
            let junc_target = root.join("junc-target");
            fs::create_dir_all(&junc_target).unwrap();
            fs::write(junc_target.join("amadeus-data.json"), marker_bytes).unwrap();
            let junc_data = root.join("junc-data");
            let status = Command::new("cmd")
                .args(["/C", "mklink", "/J"])
                .arg(&junc_data)
                .arg(&junc_target)
                .output()
                .unwrap();
            assert!(status.status.success(), "mklink /J failed");
            let escaped_junc = junc_data.to_string_lossy().replace('\\', "\\\\");
            fs::write(
                local_app.join("data-location.json"),
                format!("{{\"path\":\"{escaped_junc}\"}}"),
            )
            .unwrap();
            let err = resolve_data_location(&default_data)
                .unwrap_err()
                .to_string();
            assert!(
                err.contains("symlink or reparse point"),
                "unexpected error: {err}"
            );
            let _ = fs::remove_dir(&junc_data);
        }

        fs::remove_dir_all(root).unwrap();
    }
}
