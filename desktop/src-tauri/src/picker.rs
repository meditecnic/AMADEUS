#[cfg(all(not(target_os = "windows"), unix))]
use std::io;
#[cfg(all(not(target_os = "windows"), unix))]
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};

use crate::ensure_main_window;

const PICK_PATH_DIRECTORY: &str = "directory";
const PICK_PATH_ZIP: &str = "zip";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PickerKind {
    Directory,
    Zip,
}

fn parse_picker_kind(kind: &str) -> Result<PickerKind, String> {
    match kind {
        PICK_PATH_DIRECTORY => Ok(PickerKind::Directory),
        PICK_PATH_ZIP => Ok(PickerKind::Zip),
        _ => Err(format!("invalid picker kind: {kind}")),
    }
}

#[cfg(target_os = "windows")]
mod win32_picker {
    use super::PickerKind;
    use std::ffi::c_void;

    const COINIT_APARTMENTTHREADED: u32 = 0x2;
    const S_OK: i32 = 0;
    const S_FALSE: i32 = 1;
    const RPC_E_CHANGED_MODE: i32 = 0x8001_0106u32 as i32;

    const BIF_RETURNONLYFSDIRS: u32 = 0x0000_0001;
    const BIF_NEWDIALOGSTYLE: u32 = 0x0000_0040;
    const BIF_USENEWUI: u32 = 0x0000_0050;

    const OFN_OVERWRITEPROMPT: u32 = 0x0000_0002;
    const OFN_FILEMUSTEXIST: u32 = 0x0000_1000;
    const OFN_PATHMUSTEXIST: u32 = 0x0000_0800;
    const OFN_NOCHANGEDIR: u32 = 0x0000_0008;
    const OFN_EXPLORER: u32 = 0x0008_0000;

    #[allow(non_camel_case_types, dead_code)]
    #[repr(C)]
    pub(super) struct BROWSEINFOW {
        hwnd_owner: *mut c_void,
        pidl_root: *const c_void,
        psz_display_name: *mut u16,
        lpsz_title: *const u16,
        ul_flags: u32,
        lpfn: Option<unsafe extern "system" fn(*mut c_void, u32, isize, isize) -> i32>,
        l_param: isize,
        i_image: i32,
    }

    #[allow(non_camel_case_types, dead_code)]
    #[repr(C)]
    pub(super) struct OPENFILENAMEW {
        l_struct_size: u32,
        hwnd_owner: *mut c_void,
        h_instance: *mut c_void,
        lpstr_filter: *const u16,
        lpstr_custom_filter: *mut u16,
        n_max_cust_filter: u32,
        n_filter_index: u32,
        lpstr_file: *mut u16,
        n_max_file: u32,
        lpstr_file_title: *mut u16,
        n_max_file_title: u32,
        lpstr_initial_dir: *const u16,
        lpstr_title: *const u16,
        flags: u32,
        n_file_offset: u16,
        n_file_extension: u16,
        lpstr_def_ext: *const u16,
        l_cust_data: isize,
        lpfn_hook: Option<unsafe extern "system" fn(*mut c_void, u32, usize, isize) -> usize>,
        lp_template_name: *const u16,
        pv_reserved: *mut c_void,
        dw_reserved: u32,
        flags_ex: u32,
    }

    #[link(name = "ole32")]
    extern "system" {
        fn CoInitializeEx(pv_reserved: *mut c_void, dw_co_init: u32) -> i32;
        fn CoUninitialize();
        fn CoTaskMemFree(pv: *mut c_void);
    }

    #[link(name = "shell32")]
    extern "system" {
        fn SHBrowseForFolderW(lpbi: *mut BROWSEINFOW) -> *mut c_void;
        fn SHGetPathFromIDListW(pidl: *const c_void, psz_path: *mut u16) -> i32;
    }

    #[link(name = "comdlg32")]
    extern "system" {
        fn GetOpenFileNameW(lpofn: *mut OPENFILENAMEW) -> i32;
        fn GetSaveFileNameW(lpofn: *mut OPENFILENAMEW) -> i32;
        fn CommDlgExtendedError() -> u32;
    }

    struct ComApartmentGuard;

    impl ComApartmentGuard {
        fn init_apartment() -> Result<Option<Self>, String> {
            // SAFETY: pv_reserved must be null; COINIT_APARTMENTTHREADED is required by shell dialogs.
            let hr = unsafe { CoInitializeEx(std::ptr::null_mut(), COINIT_APARTMENTTHREADED) };
            if hr == S_OK || hr == S_FALSE {
                Ok(Some(Self))
            } else if hr == RPC_E_CHANGED_MODE {
                Ok(None)
            } else {
                Err(format!("COM initialization failed (0x{:08x})", hr as u32))
            }
        }
    }

    impl Drop for ComApartmentGuard {
        fn drop(&mut self) {
            // SAFETY: Balanced with successful CoInitializeEx returning S_OK or S_FALSE on this thread.
            unsafe { CoUninitialize() };
        }
    }

    struct PidlGuard(*mut c_void);

    impl Drop for PidlGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                // SAFETY: PIDL was allocated by SHBrowseForFolderW's shell allocator.
                unsafe { CoTaskMemFree(self.0) };
            }
        }
    }

    fn utf16_z_to_string(buf: &[u16]) -> Result<String, String> {
        let len = buf.iter().position(|&unit| unit == 0).unwrap_or(buf.len());
        String::from_utf16(&buf[..len]).map_err(|_| "selected path contains invalid UTF-16".into())
    }

    fn pick_directory(owner_hwnd: isize) -> Result<Option<String>, String> {
        let _com = ComApartmentGuard::init_apartment()?;
        let mut display_name = vec![0u16; 260];
        let title: Vec<u16> = "选择文件夹".encode_utf16().chain(Some(0)).collect();
        let mut info = BROWSEINFOW {
            hwnd_owner: owner_hwnd as *mut c_void,
            pidl_root: std::ptr::null(),
            psz_display_name: display_name.as_mut_ptr(),
            lpsz_title: title.as_ptr(),
            ul_flags: BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_USENEWUI,
            lpfn: None,
            l_param: 0,
            i_image: 0,
        };
        // SAFETY: All pointers in BROWSEINFOW reference stack/heap buffers alive across the modal call.
        let pidl = unsafe { SHBrowseForFolderW(&mut info) };
        if pidl.is_null() {
            return Ok(None);
        }
        let _pidl_guard = PidlGuard(pidl);
        let mut path_buf = vec![0u16; 1024];
        // SAFETY: path_buf is at least MAX_PATH (260) UTF-16 units wide and PIDL is valid.
        if unsafe { SHGetPathFromIDListW(pidl, path_buf.as_mut_ptr()) } == 0 {
            return Err("selected folder does not have a filesystem path".into());
        }
        let path = utf16_z_to_string(&path_buf)?;
        if path.is_empty() {
            Ok(None)
        } else {
            Ok(Some(path))
        }
    }

    fn pick_zip(owner_hwnd: isize) -> Result<Option<String>, String> {
        let _com = ComApartmentGuard::init_apartment()?;
        let filter: Vec<u16> = "Zip Archives\0*.zip\0All Files\0*.*\0\0"
            .encode_utf16()
            .collect();
        let title: Vec<u16> = "选择 Zip 压缩包".encode_utf16().chain(Some(0)).collect();
        let def_ext: Vec<u16> = "zip".encode_utf16().chain(Some(0)).collect();
        let mut file_buf = vec![0u16; 32768];
        let mut ofn = OPENFILENAMEW {
            l_struct_size: std::mem::size_of::<OPENFILENAMEW>() as u32,
            hwnd_owner: owner_hwnd as *mut c_void,
            h_instance: std::ptr::null_mut(),
            lpstr_filter: filter.as_ptr(),
            lpstr_custom_filter: std::ptr::null_mut(),
            n_max_cust_filter: 0,
            n_filter_index: 1,
            lpstr_file: file_buf.as_mut_ptr(),
            n_max_file: file_buf.len() as u32,
            lpstr_file_title: std::ptr::null_mut(),
            n_max_file_title: 0,
            lpstr_initial_dir: std::ptr::null(),
            lpstr_title: title.as_ptr(),
            flags: OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR,
            n_file_offset: 0,
            n_file_extension: 0,
            lpstr_def_ext: def_ext.as_ptr(),
            l_cust_data: 0,
            lpfn_hook: None,
            lp_template_name: std::ptr::null(),
            pv_reserved: std::ptr::null_mut(),
            dw_reserved: 0,
            flags_ex: 0,
        };
        // SAFETY: All pointers in OPENFILENAMEW remain valid and zero-terminated through GetOpenFileNameW.
        if unsafe { GetOpenFileNameW(&mut ofn) } == 0 {
            // SAFETY: CommDlgExtendedError reads the last common-dialog error on the calling thread.
            let err = unsafe { CommDlgExtendedError() };
            if err == 0 {
                return Ok(None);
            }
            return Err(format!("file dialog failed (0x{err:04x})"));
        }
        let path = utf16_z_to_string(&file_buf)?;
        if path.is_empty() {
            Ok(None)
        } else {
            Ok(Some(path))
        }
    }

    pub(super) fn pick_path(kind: PickerKind, owner_hwnd: isize) -> Result<Option<String>, String> {
        match kind {
            PickerKind::Directory => pick_directory(owner_hwnd),
            PickerKind::Zip => pick_zip(owner_hwnd),
        }
    }

    pub(super) fn save_file(
        owner_hwnd: isize,
        suggested_name: &str,
        filter_spec: &str,
        def_ext_spec: &str,
    ) -> Result<Option<String>, String> {
        let _com = ComApartmentGuard::init_apartment()?;
        let filter: Vec<u16> = filter_spec.encode_utf16().collect();
        let title: Vec<u16> = "导出另存为".encode_utf16().chain(Some(0)).collect();
        let def_ext: Vec<u16> = def_ext_spec.encode_utf16().chain(Some(0)).collect();
        let mut file_buf = vec![0u16; 32768];
        let suggested_utf16: Vec<u16> = suggested_name.encode_utf16().collect();
        let copy_len = suggested_utf16.len().min(file_buf.len().saturating_sub(1));
        file_buf[..copy_len].copy_from_slice(&suggested_utf16[..copy_len]);

        let mut ofn = OPENFILENAMEW {
            l_struct_size: std::mem::size_of::<OPENFILENAMEW>() as u32,
            hwnd_owner: owner_hwnd as *mut c_void,
            h_instance: std::ptr::null_mut(),
            lpstr_filter: filter.as_ptr(),
            lpstr_custom_filter: std::ptr::null_mut(),
            n_max_cust_filter: 0,
            n_filter_index: 1,
            lpstr_file: file_buf.as_mut_ptr(),
            n_max_file: file_buf.len() as u32,
            lpstr_file_title: std::ptr::null_mut(),
            n_max_file_title: 0,
            lpstr_initial_dir: std::ptr::null(),
            lpstr_title: title.as_ptr(),
            flags: OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_EXPLORER,
            n_file_offset: 0,
            n_file_extension: 0,
            lpstr_def_ext: def_ext.as_ptr(),
            l_cust_data: 0,
            lpfn_hook: None,
            lp_template_name: std::ptr::null(),
            pv_reserved: std::ptr::null_mut(),
            dw_reserved: 0,
            flags_ex: 0,
        };
        // SAFETY: All pointers in OPENFILENAMEW remain valid and zero-terminated through GetSaveFileNameW.
        if unsafe { GetSaveFileNameW(&mut ofn) } == 0 {
            // SAFETY: CommDlgExtendedError reads the last common-dialog error on the calling thread.
            let err = unsafe { CommDlgExtendedError() };
            if err == 0 {
                return Ok(None);
            }
            return Err(format!("save dialog failed (0x{err:04x})"));
        }
        let path = utf16_z_to_string(&file_buf)?;
        if path.is_empty() {
            Ok(None)
        } else {
            Ok(Some(path))
        }
    }
}

#[cfg(target_os = "windows")]
fn pick_path_native(kind: PickerKind, owner_hwnd: isize) -> Result<Option<String>, String> {
    win32_picker::pick_path(kind, owner_hwnd)
}

#[cfg(all(not(target_os = "windows"), unix))]
fn run_picker_command(program: &str, args: &[&str]) -> io::Result<Option<String>> {
    let output = Command::new(program).args(args).output()?;
    if !output.status.success() {
        return Ok(None);
    }
    let path = String::from_utf8_lossy(&output.stdout)
        .trim_end_matches(&['\r', '\n'][..])
        .to_string();
    if path.is_empty() {
        Ok(None)
    } else {
        Ok(Some(path))
    }
}

#[cfg(target_os = "macos")]
fn pick_path_native(kind: PickerKind, _owner_hwnd: isize) -> Result<Option<String>, String> {
    let script = match kind {
        PickerKind::Directory => r#"POSIX path of (choose folder with prompt "选择文件夹")"#,
        PickerKind::Zip => {
            r#"POSIX path of (choose file of type {"public.zip-archive", "zip"} with prompt "选择 Zip 压缩包")"#
        }
    };
    match run_picker_command("osascript", &["-e", script]) {
        Ok(result) => Ok(result),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.to_string()),
    }
}

#[cfg(all(not(target_os = "windows"), unix, not(target_os = "macos")))]
fn pick_path_native(kind: PickerKind, _owner_hwnd: isize) -> Result<Option<String>, String> {
    let zenity_args: &[&str] = match kind {
        PickerKind::Directory => &["--file-selection", "--directory", "--title=选择文件夹"],
        PickerKind::Zip => &[
            "--file-selection",
            "--title=选择 Zip 压缩包",
            "--file-filter=Zip Archives (*.zip) | *.zip *.ZIP",
            "--file-filter=All Files | *",
        ],
    };
    match run_picker_command("zenity", zenity_args) {
        Ok(result) => return Ok(result),
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.to_string()),
    }

    let kdialog_args: &[&str] = match kind {
        PickerKind::Directory => &["--getexistingdirectory"],
        PickerKind::Zip => &["--getopenfilename", "", "*.zip|Zip Archives (*.zip)"],
    };
    match run_picker_command("kdialog", kdialog_args) {
        Ok(result) => Ok(result),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.to_string()),
    }
}

#[cfg(not(any(target_os = "windows", unix)))]
fn pick_path_native(_kind: PickerKind, _owner_hwnd: isize) -> Result<Option<String>, String> {
    Ok(None)
}

static PICKER_IN_FLIGHT: AtomicBool = AtomicBool::new(false);

pub(crate) struct PickerSingleFlightGuard;

impl Drop for PickerSingleFlightGuard {
    fn drop(&mut self) {
        PICKER_IN_FLIGHT.store(false, Ordering::Release);
    }
}

pub(crate) fn try_acquire_picker_guard() -> Option<PickerSingleFlightGuard> {
    if PICKER_IN_FLIGHT
        .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .is_ok()
    {
        Some(PickerSingleFlightGuard)
    } else {
        None
    }
}

#[tauri::command]
pub(crate) async fn pick_path(
    window: tauri::WebviewWindow,
    kind: String,
) -> Result<Option<String>, String> {
    ensure_main_window(&window)?;
    let parsed = parse_picker_kind(&kind)?;
    #[cfg(target_os = "windows")]
    let owner_hwnd: isize = window.hwnd().ok().map(|h| h.0 as isize).unwrap_or(0);
    #[cfg(not(target_os = "windows"))]
    let owner_hwnd: isize = 0;

    let Some(guard) = try_acquire_picker_guard() else {
        return Ok(None);
    };
    tauri::async_runtime::spawn_blocking(move || {
        // Hold the single-flight guard inside the OS picker thread until the modal returns or unwinds.
        let _guard = guard;
        std::thread::spawn(move || {
            let _thread_guard = _guard;
            pick_path_native(parsed, owner_hwnd)
        })
        .join()
        .map_err(|_| "native path picker thread panicked".to_string())?
    })
    .await
    .map_err(|_| "native path picker task failed".to_string())?
}

#[cfg(any(target_os = "windows", test))]
pub(crate) fn save_dialog_spec(suggested_name: &str) -> (&'static str, &'static str) {
    let lower = suggested_name.to_ascii_lowercase();
    if lower.ends_with(".json") {
        (
            "JSON Files (*.json)\0*.json\0All Files (*.*)\0*.*\0\0",
            "json",
        )
    } else if lower.ends_with(".md") {
        (
            "Markdown Files (*.md)\0*.md\0All Files (*.*)\0*.*\0\0",
            "md",
        )
    } else {
        (
            "Zip Archives (*.zip)\0*.zip\0JSON Files (*.json)\0*.json\0All Files (*.*)\0*.*\0\0",
            "zip",
        )
    }
}

#[cfg(target_os = "windows")]
pub(crate) fn save_path_native(
    suggested_name: &str,
    owner_hwnd: isize,
) -> Result<Option<String>, String> {
    let (filter_spec, def_ext) = save_dialog_spec(suggested_name);
    win32_picker::save_file(owner_hwnd, suggested_name, filter_spec, def_ext)
}

#[cfg(target_os = "macos")]
pub(crate) fn save_path_native(
    suggested_name: &str,
    _owner_hwnd: isize,
) -> Result<Option<String>, String> {
    let safe_name = suggested_name.replace('\\', "").replace('"', "");
    let script = format!(
        r#"POSIX path of (choose file name with prompt "导出另存为" default name "{safe_name}")"#
    );
    match run_picker_command("osascript", &["-e", &script]) {
        Ok(result) => Ok(result),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.to_string()),
    }
}

#[cfg(all(not(target_os = "windows"), unix, not(target_os = "macos")))]
pub(crate) fn save_path_native(
    suggested_name: &str,
    _owner_hwnd: isize,
) -> Result<Option<String>, String> {
    let filename_arg = format!("--filename={suggested_name}");
    let zenity_args = [
        "--file-selection",
        "--save",
        "--confirm-overwrite",
        "--title=导出另存为",
        &filename_arg,
    ];
    match run_picker_command("zenity", &zenity_args) {
        Ok(result) => return Ok(result),
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.to_string()),
    }
    match run_picker_command("kdialog", &["--getsavefilename", suggested_name]) {
        Ok(result) => Ok(result),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.to_string()),
    }
}

#[cfg(not(any(target_os = "windows", unix)))]
pub(crate) fn save_path_native(
    _suggested_name: &str,
    _owner_hwnd: isize,
) -> Result<Option<String>, String> {
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn picker_single_flight_guard_rejects_overlap_and_releases_on_drop() {
        let guard = try_acquire_picker_guard().expect("first picker guard must succeed");
        assert!(
            try_acquire_picker_guard().is_none(),
            "concurrent picker guard must be rejected"
        );
        drop(guard);
        let reacquired = try_acquire_picker_guard().expect("picker guard must release on drop");
        drop(reacquired);
    }

    #[test]
    fn parse_picker_kind_accepts_only_directory_and_zip() {
        assert_eq!(parse_picker_kind("directory"), Ok(PickerKind::Directory));
        assert_eq!(parse_picker_kind("zip"), Ok(PickerKind::Zip));
        assert!(parse_picker_kind("file").is_err());
        assert!(parse_picker_kind("").is_err());
    }

    #[cfg(all(target_arch = "x86_64", target_os = "windows"))]
    #[test]
    fn win32_picker_ffi_structs_match_x64_abi() {
        assert_eq!(std::mem::size_of::<win32_picker::BROWSEINFOW>(), 64);
        assert_eq!(std::mem::size_of::<win32_picker::OPENFILENAMEW>(), 152);
    }
}
