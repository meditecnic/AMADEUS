"""Data location metadata and one-pass usage accounting (no link traversal)."""
import json
import os
from pathlib import Path
import stat
import threading
from typing import Literal

from app import db
from app.services import backup_attachments
from app.services.backups import BackupError

MARKER = "amadeus-data.json"


def location_file() -> Path | None:
    value = os.environ.get("AMADEUS_LOCATION_FILE")
    return Path(value) if value else None


def read_location() -> dict:
    path = location_file()
    if path is None or (not path.exists() and not path.is_symlink()):
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not Path(value["path"]).is_absolute():
            raise ValueError("invalid location path")
        previous = value.get("previous_path")
        if previous is not None and (not isinstance(previous, str) or not Path(previous).is_absolute()):
            raise ValueError("invalid previous path")
        return value
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BackupError("location_file_invalid", f"Cannot read location file: {exc}") from exc


def location() -> dict:
    file = location_file()
    record = read_location() if file else {}
    default = file.parent / "data" if file else Path(
        os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/share"))
    ) / "com.amadeus.desktop/data"
    previous = record.get("previous_path")
    return {"path": str(db.get_data_root()), "default_path": str(default),
            "source": ("file" if record else "default") if file else "env",
            "movable": file is not None, "previous_path": previous,
            "previous_exists": Path(previous).exists() if previous else False}


def is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def walk_files(root: Path, *, reject_links: bool = False):
    """Yield relative regular files; skip all Windows reparse points as well."""
    stack = [root]
    while stack:
        directory = stack.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue  # WAL/SHM files can disappear while computing live usage.
                if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                    if reject_links:
                        raise BackupError("move_link_unsupported", f"Remove linked entry before moving: {entry.name}")
                    continue
                path = Path(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    stack.append(path)
                elif stat.S_ISREG(info.st_mode):
                    yield path.relative_to(root), info.st_size


UsageCategory = Literal[
    "conversations_memory", "attachments", "voice_models", "voice_cache", "saved_voices", "speech_models",
    "embedding_models", "asset_pack", "pi_components", "logs", "backups", "other",
]


def disk_usage() -> dict:
    category_keys: tuple[UsageCategory, ...] = (
        "conversations_memory", "attachments", "voice_models", "voice_cache", "saved_voices", "speech_models",
        "embedding_models", "asset_pack", "pi_components", "logs", "backups", "other",
    )
    categories: dict[UsageCategory, int] = dict.fromkeys(category_keys, 0)
    prefixes: dict[str, UsageCategory] = {
        "voice-pack": "voice_models", "voice_cache": "voice_cache", "asset-pack": "asset_pack",
        "pi-agent": "pi_components", "logs": "logs", "backups": "backups", "attachments": "attachments",
    }
    for relative, size in walk_files(db.get_data_root()):
        parts = relative.parts
        if parts[:2] == ("backups", "files") and _counted_as_attachment(relative):
            continue
        category: UsageCategory
        if relative.name.endswith((".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".db", ".db-wal", ".db-shm")) and parts[0] != "backups":
            category = "conversations_memory"
        elif parts[:2] == ("attachments", "saved_voices"):
            category = "saved_voices"
        elif parts[:2] == ("models", "speech"):
            category = "speech_models"
        else:
            category = prefixes.get(parts[0], "other")
        categories[category] += size
    return {"categories": categories, "total_bytes": sum(categories.values())}


def _counted_as_attachment(relative: Path) -> bool:
    """A file kept for the backups that a conversation still uses is one file on the disk."""
    try:
        return (db.get_data_root() / relative).stat().st_nlink > 1
    except FileNotFoundError:
        return True


def _volume(path: Path) -> tuple[int | None, str | None]:
    if os.name != "nt":
        return None, None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    kernel.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    kernel.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                                           ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                           ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
    volume, filesystem = ctypes.create_unicode_buffer(32768), ctypes.create_unicode_buffer(256)
    if not kernel.GetVolumePathNameW(str(path), volume, len(volume)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.GetVolumeInformationW(volume.value, None, 0, None, None, None, filesystem, len(filesystem)):
        raise ctypes.WinError(ctypes.get_last_error())
    return kernel.GetDriveTypeW(volume.value), filesystem.value


def _sync_roots() -> list[Path]:
    roots = [Path(value) for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
             if (value := os.environ.get(key))]
    for key in ("APPDATA", "LOCALAPPDATA"):
        if not os.environ.get(key):
            continue
        try:
            info = json.loads((Path(os.environ[key]) / "Dropbox/info.json").read_text(encoding="utf-8"))
            roots.extend(Path(account["path"]) for account in info.values()
                         if isinstance(account, dict) and isinstance(account.get("path"), str))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return roots


def check_target(raw: str) -> dict:
    import math
    import shutil
    import sys
    import tempfile

    result = {"ok": False, "errors": [], "warnings": [],
              "needed_bytes": math.ceil(disk_usage()["total_bytes"] * 1.2), "free_bytes": 0}

    def error(code, message):
        result["errors"].append({"code": code, "message": message})

    path = Path(raw)
    if not raw.strip() or not path.is_absolute():
        error("path_not_absolute", "Choose an absolute directory path")
        return result
    created = []
    try:
        target, current = path.resolve(), db.get_data_root()
        if target.is_relative_to(current) or current.is_relative_to(target):
            error("path_overlap", "Current and target directories must not contain each other")
        protected = [Path(sys.executable).parent] if getattr(sys, "frozen", False) else [Path(__file__).resolve().parents[3]]
        protected.extend(Path(v) for key in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)",
                                             "ProgramW6432", "AMADEUS_INSTALL_DIR") if (v := os.environ.get(key)))
        if target == target.parent or any(target.is_relative_to(p.resolve()) for p in protected):
            error("system_directory", "System and application installation directories cannot hold user data")
        if any(p.exists() and is_link(p) for p in (path, *path.parents)):
            error("path_link", "Target path must not traverse symbolic links or junctions")
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            error("target_not_empty", "Target must be an empty directory or a new directory")
        if result["errors"]:
            return result
        cursor = target
        while not cursor.exists():
            created.append(cursor)
            cursor = cursor.parent
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=target) as probe:
            probe.write(b"amadeus-write-check")
            probe.flush()
            os.fsync(probe.fileno())
        result["free_bytes"] = shutil.disk_usage(target).free
        if result["free_bytes"] < result["needed_bytes"]:
            error("insufficient_space", "Target needs 1.2 times the current data size")
        drive, filesystem = _volume(target)
        if filesystem and filesystem.upper() == "FAT32":
            error("filesystem_fat32", "FAT32 cannot store model files larger than 4 GB")
        warnings = result["warnings"]
        if any(target.is_relative_to(root.resolve()) for root in _sync_roots()):
            warnings.append({"code": "sync_directory", "message": "Sync software can corrupt SQLite databases"})
        if raw.startswith(("\\\\", "//")) or drive == 4:
            warnings.append({"code": "network_drive", "message": "Network drives can corrupt SQLite databases"})
        if drive == 2:
            warnings.append({"code": "removable_drive", "message": "Removing this drive makes your data unavailable"})
    except (OSError, ValueError, RuntimeError) as exc:
        error("path_unwritable", f"Cannot prepare target directory: {exc}")
    finally:
        for directory in created:  # leaf first; never remove pre-existing directories
            try:
                directory.rmdir()
            except OSError:
                pass
        result["ok"] = not result["errors"]
    return result


def _linked_again(source: Path, target: Path, name: str) -> bool:
    """A file a conversation and the backups share stays one file at the new place."""
    other = backup_attachments.other_name(name)
    if other is None or not (target / other).exists():
        return False
    try:
        if not (source / other).samefile(source / name):
            return False
        os.link(target / other, target / name)
    except OSError:
        return False
    return True


def copy_and_switch(raw: str) -> dict:
    """Called only after admission closes and all application writers drain."""
    from datetime import datetime, timezone
    import shutil
    import tempfile

    from app.security.passcode import atomic_json
    from app.services import backups

    source, target = db.get_data_root(), Path(raw).resolve()
    file = location_file()
    if file is None:
        raise BackupError("location_not_movable", "Desktop-managed data location required", 409)
    staging = None
    published = False
    created_target = not target.exists()
    try:
        target.mkdir(parents=True, exist_ok=True)
        if any(target.iterdir()):
            raise OSError("Target is no longer empty")
        staging = Path(tempfile.mkdtemp(prefix=".amadeus-move-", dir=target))
        databases = backups.database_files()
        for relative, _ in walk_files(source, reject_links=True):
            name = relative.as_posix()
            if name in {"desktop.lock", MARKER} or any(name == database + suffix
                    for database in databases for suffix in ("-wal", "-shm", "-journal")):
                continue
            original, copied = source / relative, staging / relative
            copied.parent.mkdir(parents=True, exist_ok=True)
            if name in databases:
                fd, snapshot_name = tempfile.mkstemp(prefix=".sqlite-snapshot-", dir=copied.parent)
                os.close(fd)
                snapshot = Path(snapshot_name)
                backups._snapshot(original, snapshot)
                expected = backups._hash(snapshot)
                os.replace(snapshot, copied)
            else:
                expected = backups._hash(original)
                if not _linked_again(source, staging, name):
                    shutil.copy2(original, copied)
            if backups._hash(copied) != expected:
                raise BackupError("move_checksum_failed", f"Checksum mismatch: {relative}")
        moved_at = datetime.now(timezone.utc).isoformat()
        atomic_json(staging / MARKER, {"format": 1, "moved_at": moved_at, "source_path": str(source)})
        # Target is reserved and empty apart from staging. Rename on the same volume.
        if set(target.iterdir()) != {staging}:
            raise OSError("Target changed during copy")
        staged_name = staging.name
        # Rename through a sibling so the directory becomes visible in one operation.
        holding = target.parent / staged_name
        if holding.exists():
            raise OSError("Staging publish path already exists")
        os.replace(staging, holding)
        staging = holding
        target.rmdir()
        os.replace(staging, target)
        staging, published = None, True
        atomic_json(file, {"path": str(target), "previous_path": str(source), "moved_at": moved_at})
        # Its refresh token is spent the first time the copy is used; the one left behind would end that sign-in.
        (source / "auth" / "chatgpt.bin").unlink(missing_ok=True)
        return {"restart_required": True, "path": str(target)}
    except Exception as exc:
        try:
            if staging is not None:
                shutil.rmtree(staging)
            if published:
                shutil.rmtree(target)
            if not created_target:
                target.mkdir(exist_ok=True)
            elif target.exists() and not any(target.iterdir()):
                target.rmdir()
        except OSError as cleanup:
            raise BackupError("move_cleanup_failed", f"Move failed: {exc}; partial target cleanup failed: {cleanup}") from exc
        if isinstance(exc, BackupError):
            raise
        raise BackupError("move_failed", f"Move failed; original data retained: {exc}") from exc


def validate_startup() -> None:
    """Fail before any backend writer if desktop-selected data became unavailable."""
    try:
        record = read_location()
    except BackupError as exc:
        raise RuntimeError(f"data_location_missing: {location_file()}: {exc}") from exc
    if not record:
        return
    path = Path(record["path"])
    try:
        if path.resolve() != db.get_data_root() or not path.is_dir():
            raise ValueError("Selected directory is missing or differs from backend data root")
        marker = json.loads((path / MARKER).read_text(encoding="utf-8"))
        if marker["format"] != 1:
            raise ValueError("Unsupported data marker")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"data_location_missing: {path}: {exc}") from exc


_previous_lock = threading.Lock()


def delete_previous() -> dict:
    import shutil
    from app.security.passcode import atomic_json
    from app.services import data_startup

    with _previous_lock:
        if not data_startup.available() or data_startup.current_status()["status"] != "ok":
            raise BackupError("data_unavailable", "Current data must be healthy before deleting old data", 409)
        file, record = location_file(), read_location()
        if file is None:
            raise BackupError("location_not_movable", "Desktop-managed location required", 409)
        previous = record.get("previous_path")
        if previous is None:
            raise BackupError("previous_not_found", "No previous data directory is recorded", 404)
        current, old = db.get_data_root(), Path(previous)
        resolved = old.resolve()
        if (Path(record["path"]).resolve() != current or resolved == resolved.parent
                or resolved.is_relative_to(current) or current.is_relative_to(resolved)
                or any(p.exists() and is_link(p) for p in (old, *old.parents))):
            raise BackupError("previous_path_unsafe", "Recorded previous directory is not safe to delete", 409)
        if not old.is_dir():
            raise BackupError("previous_not_found", "Previous directory does not exist; record retained", 404)
        recognized = (old / "control.sqlite3").is_file() and not is_link(old / "control.sqlite3")
        marker = old / MARKER
        if marker.is_file() and not is_link(marker):
            try:
                recognized |= json.loads(marker.read_text(encoding="utf-8"))["format"] == 1
            except (OSError, ValueError, KeyError, TypeError):
                pass
        if not recognized:
            raise BackupError("previous_unrecognized", "Previous directory is not recognized as AMADEUS data", 409)
        try:
            if not (current / "control.sqlite3").is_file():
                raise ValueError("Current control database is missing")
            data_startup.check_databases()
        except Exception as exc:
            raise BackupError("data_unavailable", f"Current data check failed: {exc}", 409) from exc
        try:
            shutil.rmtree(old)
        except OSError as exc:
            raise BackupError("previous_delete_failed", f"Old data deletion may be partial; record retained: {exc}") from exc
        record["previous_path"] = None
        try:
            atomic_json(file, record)
        except OSError as exc:
            raise BackupError("previous_record_failed", f"Old data deleted, but could not clear its record: {exc}") from exc
        return {"status": "success"}
