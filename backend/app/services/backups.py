"""SQLite online snapshots and restore-before-opening startup protocol."""
from contextlib import closing, suppress
from datetime import datetime, timezone
import errno
from functools import partial
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
import time

from app import db
from app.security.passcode import atomic_json
from app.services import backup_attachments

REASONS = {"manual", "pre-upgrade", "weekly", "pre-restore"}
ID_PATTERN = re.compile(r"[0-9]{8}T[0-9]{12}Z-(manual|pre-upgrade|weekly|pre-restore)")
CONFIG_FILES = {"auth/passcode.json"}
UPGRADE_JOURNAL = "upgrade-backup.json"
_lock = threading.RLock()
upgrade_backup_id: str | None = None


class BackupError(RuntimeError):
    def __init__(self, code: str, detail: str, status: int = 500):
        super().__init__(detail)
        self.code, self.status = code, status


def _root() -> Path:
    return db.get_data_root()


def _local(base: Path, relative: str) -> Path:
    path = base / relative
    if Path(relative).is_absolute() or ".." in Path(relative).parts or "\\" in relative:
        raise BackupError("invalid_backup", "Invalid file path", 400)
    if not path.resolve().is_relative_to(base.resolve()) or any(
        part.is_symlink() for part in [path, *path.parents] if part != base.parent
    ):
        raise BackupError("invalid_backup", "Symbolic links are not supported", 400)
    return path


def database_files() -> set[str]:
    paths = {_root() / "diagnostics.sqlite3", _root() / "amadeus.db"}
    paths.add(Path(db._resolve_path("steins_gate", "control")))
    for worldline in ("steins_gate", "beta"):
        paths.update(Path(db._resolve_path(worldline, kind)) for kind in ("history", "memory"))
    return {path.relative_to(_root()).as_posix() for path in paths if path.is_relative_to(_root())}


def _directory(backup_id: str) -> Path:
    if not ID_PATTERN.fullmatch(backup_id):
        raise BackupError("invalid_backup_id", "Invalid backup id", 400)
    return _local(_root(), f"backups/{backup_id}")


def _check_stop(stop: threading.Event | None) -> None:
    if stop is not None and stop.is_set():
        raise BackupError("backup_stopped", "Weekly backup stopped during shutdown", 409)


def _hash(path: Path, stop: threading.Event | None = None) -> str:
    with path.open("rb") as handle:
        if stop is None:
            return hashlib.file_digest(handle, "sha256").hexdigest()
        digest = hashlib.sha256()
        while chunk := handle.read(1024 * 1024):
            _check_stop(stop)
            digest.update(chunk)
        _check_stop(stop)
        return digest.hexdigest()


def _schema(connection: sqlite3.Connection) -> int | None:
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='schema_meta'").fetchone():
        row = connection.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
        return int(row[0]) if row else None
    return connection.execute("PRAGMA user_version").fetchone()[0]


def _snapshot(source: Path, target: Path, stop: threading.Event | None = None) -> int | None:
    started = time.monotonic()

    def progress(*_):
        _check_stop(stop)
        if time.monotonic() - started > 30:
            raise BackupError("backup_busy", "Database remained busy for 30 seconds; retry later", 409)

    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as src:
        version = _schema(src)
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=256, progress=progress)
        return version


def load_manifest(backup_id: str, *, verify: bool = True) -> dict:
    directory = _directory(backup_id)
    if not directory.is_dir():
        raise BackupError("backup_not_found", "Backup does not exist", 404)
    try:
        manifest = json.loads(_local(directory, "manifest.json").read_text(encoding="utf-8"))
        if (manifest["format"] != 1 or manifest["id"] != backup_id
                or not (manifest["files"] or manifest.get("unreadable"))):
            raise ValueError("unsupported or empty manifest")
        seen = set()
        for item in manifest["files"]:
            relative = item["path"]
            if relative not in database_files() | CONFIG_FILES or relative in seen:
                raise ValueError("unexpected or duplicate file")
            seen.add(relative)
            path = _local(directory, relative)
            if relative in database_files() and (item["schema_version"] or 0) > db.SCHEMA_VERSION:
                raise ValueError("backup uses a newer database schema")
            if path.name != "diagnostics.sqlite3" and (item["schema_version"] or db.SCHEMA_VERSION) < db.FIRST_RELEASED_SCHEMA:
                raise ValueError("backup predates v0.1.0")
        paths = [item["path"] for item in manifest.get("attachments") or []]
        if len(set(paths)) != len(paths) or not all(map(backup_attachments.valid, manifest.get("attachments") or [])):
            raise ValueError("unexpected or duplicate file")
        if verify:
            _check_copies(directory, manifest)
        if verify and manifest.get("unreadable"):
            raise ValueError("snapshot contains unreadable databases; originals retained for rollback")
        return manifest
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BackupError("invalid_backup", f"Backup validation failed: {exc}", 400) from exc


def _check_copies(directory: Path, manifest: dict) -> None:
    for item in manifest["files"]:
        path = _local(directory, item["path"])
        if path.stat().st_size != item["size"] or _hash(path) != item["sha256"]:
            raise ValueError(f"checksum mismatch: {item['path']}")


def _directories() -> list[Path]:
    """Newest first."""
    base = _root() / "backups"
    return [path for path in (sorted(base.iterdir(), reverse=True) if base.exists() else [])
            if ID_PATTERN.fullmatch(path.name) and path.is_dir()]


def list_backups() -> list[dict]:
    result = []
    places = backup_attachments.kept(_root()), backup_attachments.in_use(_root())
    for directory in _directories():
        item = {"id": directory.name, "time": None, "reason": directory.name.split("Z-", 1)[1],
                "size": 0, "app_version": None, "can_restore": False, "attachments": None}
        try:
            manifest = load_manifest(directory.name, verify=False)
            item.update(time=manifest["created_at"], app_version=manifest["app_version"],
                        size=sum(f["size"] for f in manifest["files"]))
            if (files := manifest.get("attachments")) is not None:
                item["attachments"] = {"count": backup_attachments.count(files),
                                       "missing": backup_attachments.count(backup_attachments.lost(files, *places))}
            load_manifest(directory.name)
            item["can_restore"] = True
        except (BackupError, KeyError, TypeError) as exc:
            item["detail"] = str(exc)
        result.append(item)
    return result


def attachments_bytes() -> int:
    """What the images and files in the backups take on the disk beyond those the conversations use anyway."""
    return backup_attachments.bytes_of_their_own(backup_attachments.kept(_root()))


def _listed_attachments(directory: Path) -> list[dict]:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest["format"] != 1:
        raise ValueError("A backup of another format lists its files in its own way")
    return manifest.get("attachments") or []


def _known_attachments() -> dict[str, dict]:
    known = {}
    for directory in _directories():
        with suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
            known.update({item["path"]: item for item in _listed_attachments(directory)
                          if backup_attachments.valid(item) and item["sha256"]})
    return known


def _drop_unneeded_attachments() -> None:
    """Files go once no backup lists them. While one cannot say what it lists, all stay."""
    try:
        needed = {item["path"] for directory in _directories() for item in _listed_attachments(directory)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return
    backup_attachments.drop_all_but(_root(), needed)


def _protected() -> dict[str, str]:
    """Backups a pending restore, its rollback, an unfinished upgrade or a manual rescue still needs, with why.

    Raises OSError when a journal is there but cannot be read: what it protects is then unknown.
    """
    protected: dict[str, str] = {}
    request = _journal("restore-request.json")
    if isinstance(request, dict):
        for value in (request.get("id"), request.get("rollback_id")):
            if isinstance(value, str):
                protected[value] = "pending_restore"
    upgrade = _upgrade_id(_journal(UPGRADE_JOURNAL))
    if upgrade:
        protected.setdefault(upgrade, "pending_upgrade")
    for originals in _local(_root(), "backups").glob("*/originals"):
        protected.setdefault(originals.parent.name, "rescue")
    return protected


def _journal(name: str) -> object:
    """A journal's content; None when it is absent or not JSON. Any other read failure is raised."""
    try:
        return json.loads((_root() / name).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def _upgrade_backup_id() -> str | None:
    try:
        return _upgrade_id(_journal(UPGRADE_JOURNAL))
    except OSError:
        return None


def _upgrade_id(journal: object) -> str | None:
    if not isinstance(journal, dict) or journal.get("schema_version") != db.SCHEMA_VERSION:
        return None
    backup_id = journal.get("id")
    return backup_id if isinstance(backup_id, str) and ID_PATTERN.fullmatch(backup_id) else None


def _prune(reason: str, protected: set[str]) -> None:
    if reason == "manual":
        return
    matches = [p for p in sorted((_root() / "backups").iterdir(), reverse=True)
               if ID_PATTERN.fullmatch(p.name) and p.name.endswith("-" + reason)]
    for path in matches[3:]:
        if path.name not in protected and not path.is_symlink():
            shutil.rmtree(path)


def _check_reply_snapshots(staging: Path) -> None:
    for directory in (staging / "worldlines").glob("*"):
        history, memory = directory / "history.sqlite3", directory / "memory.sqlite3"
        if not history.exists() or not memory.exists():
            continue
        with closing(sqlite3.connect(history.as_uri() + "?immutable=1", uri=True)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='staged_replies'").fetchone():
                continue
            if conn.execute("SELECT 1 FROM staged_replies LIMIT 1").fetchone():
                raise BackupError("backup_busy", "Reply replacement in progress", 409)
            conn.execute("ATTACH DATABASE ? AS mem", (memory.as_uri() + "?immutable=1",))
            if conn.execute(
                """SELECT 1 FROM mem.conversation_erasure_requests r WHERE action='regenerate'
                   AND (state='pending' OR NOT EXISTS (
                       SELECT 1 FROM conversation_erasure_commits c WHERE c.request_id=r.request_id))
                   LIMIT 1"""
            ).fetchone():
                raise BackupError("backup_busy", "Reply replacement in progress", 409)


def create_backup(reason: str = "manual", *, salvage: bool = False, stop: threading.Event | None = None) -> dict:
    with _lock:
        _check_stop(stop)
        if reason not in REASONS:
            raise ValueError("unsupported backup reason")
        root = _root()
        root.mkdir(parents=True, exist_ok=True)
        files = sorted(name for name in database_files() | CONFIG_FILES if _local(root, name).exists())
        estimate = 0
        for name in files:
            estimate += _local(root, name).stat().st_size
            wal = Path(str(root / name) + "-wal")
            with suppress(FileNotFoundError):
                estimate += wal.stat().st_size
        needed = int(estimate * 1.2)
        if shutil.disk_usage(root).free < needed:
            raise BackupError("insufficient_space", f"Backup requires {needed} bytes of free space")
        base = _local(root, "backups")
        base.mkdir(exist_ok=True)
        now = datetime.now(timezone.utc)
        backup_id = now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + reason
        staging = Path(tempfile.mkdtemp(prefix=".tmp-", dir=base))
        manifest = {"format": 1, "id": backup_id, "created_at": now.isoformat(),
                    "app_version": os.environ.get("AMADEUS_APP_VERSION") or "dev",
                    "reason": reason, "files": [], "attachments": [], "unreadable": []}
        # The app is not up yet, and what comes next leaves the attachments alone: better a backup without them than no start.
        starting = reason in ("pre-upgrade", "pre-restore")
        try:
            for relative in files:
                _check_stop(stop)
                source, target = _local(root, relative), staging / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                version = None
                if relative in database_files():
                    try:
                        version = _snapshot(source, target, stop)
                    except sqlite3.DatabaseError:
                        if not salvage:
                            raise
                        target.unlink(missing_ok=True)
                        manifest["unreadable"].append(relative)
                        continue
                else:
                    shutil.copyfile(source, target)
                manifest["files"].append({"path": relative, "schema_version": version,
                                          "size": target.stat().st_size, "sha256": _hash(target, stop)})
            if reason in ("manual", "weekly"):
                _check_reply_snapshots(staging)
            try:
                manifest["attachments"] = backup_attachments.keep(
                    root, _history_snapshots(staging), _known_attachments(), partial(_hash, stop=stop), starting=starting)
            except (OSError, sqlite3.Error) as exc:
                if not starting:
                    raise
                logging.getLogger(__name__).warning("A backup without the attachments (%s)", type(exc).__name__)
                manifest["attachments"] = None
            atomic_json(staging / "manifest.json", manifest)
            _check_copies(staging, manifest)
            _check_stop(stop)
            os.replace(staging, base / backup_id)
        except Exception as exc:
            shutil.rmtree(staging)
            _drop_unneeded_attachments()
            if isinstance(exc, BackupError):
                raise
            full = isinstance(exc, OSError) and exc.errno == errno.ENOSPC
            raise BackupError("insufficient_space" if full else "backup_failed", f"Backup failed: {exc}") from exc
        if (manifest["unreadable"] or manifest["attachments"] is None
                or backup_attachments.lost(manifest["attachments"], backup_attachments.kept(root))):
            logging.getLogger(__name__).warning("Rotation postponed: the new backup is not whole")
            return manifest
        try:
            protected = _protected()
        except OSError:
            logging.getLogger(__name__).warning("Rotation postponed: a restore or upgrade journal could not be read")
        else:
            _prune(reason, set(protected) | {backup_id})
        _drop_unneeded_attachments()
        return manifest


def _history_snapshots(directory: Path) -> dict[str, Path]:
    """The history copies in a backup, by the attachments folder of their worldline."""
    paths = {}
    for folder, worldline in zip(backup_attachments.FOLDERS, ("steins_gate", "beta"), strict=True):
        source = Path(db._resolve_path(worldline, "history"))
        if source.is_relative_to(_root()) and (copy := directory / source.relative_to(_root())).exists():
            paths[folder] = copy
    return paths


def _read_restore_request(request_path: Path) -> dict:
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError("invalid_restore_request", f"Restore journal is unreadable or corrupt: {exc}", 409) from exc
    if not isinstance(request, dict):
        raise BackupError("invalid_restore_request", "Restore journal is malformed", 409)
    if request.get("phase") not in ("pending", "applying"):
        raise BackupError("restore_in_progress", "Restore journal is in an unknown phase", 409)
    return request


def _rollback_originals(request: dict) -> None:
    rollback_id = request.get("rollback_id")
    originals = request.get("originals")
    if not isinstance(rollback_id, str) or not isinstance(originals, list) or not all(
        isinstance(item, str) for item in originals
    ):
        raise BackupError("invalid_restore_request", "Restore rollback metadata is invalid", 409)
    snapshot = _directory(rollback_id)
    rollback_dir = snapshot / "originals"
    names = sorted(database_files() | CONFIG_FILES)
    if not set(originals).issubset(name + suffix for name in names for suffix in ("", "-wal", "-shm")):
        raise BackupError("invalid_restore_request", "Restore rollback lists unexpected files", 409)
    stamps = request.get("stamps")
    stamps = stamps if isinstance(stamps, dict) else {}

    def in_place(item: str) -> bool:
        """The original itself, not yet moved or already returned: moving keeps size and time, copying does not."""
        target = _local(_root(), item)
        return item in stamps and target.exists() and _stamp(target) == stamps[item]

    for name in names:
        items = (name, name + "-wal", name + "-shm")
        # SQLite rebuilds -shm; without its -wal the main file alone would drop the latest writes.
        if any(item in originals and not _local(rollback_dir, item).exists() and not in_place(item)
               for item in items[:2]):
            _return_from_snapshot(snapshot, name)
            continue
        for item in items:
            saved, target = _local(rollback_dir, item), _local(_root(), item)
            if saved.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(saved, target)
            elif not in_place(item):
                target.unlink(missing_ok=True)
    if rollback_dir.exists():
        shutil.rmtree(rollback_dir)


def _stamp(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_size, info.st_mtime_ns]


def _return_from_snapshot(snapshot: Path, name: str) -> None:
    """Put back a file whose set-aside original is gone from the copy taken just before the restore."""
    manifest = load_manifest(snapshot.name, verify=False)
    kept = next((item for item in manifest["files"] if item["path"] == name), None)
    source, target = _local(snapshot, name), _local(_root(), name)
    if kept is None or not source.exists() or _hash(source) != kept["sha256"]:
        raise BackupError("original_lost", f"The original of {name} is gone and has no copy", 409)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(target.name + ".returning")
    shutil.copyfile(source, staged)
    for suffix in ("-wal", "-shm"):
        _local(_root(), name + suffix).unlink(missing_ok=True)
    os.replace(staged, target)


def _left_half_swapped(request_path: Path) -> bool:
    """Whether the data stays a mix of two points in time, which only a whole restore can then replace.

    Raises while waiting or another try could still put the user's own files back.
    """
    from app.services import data_startup

    recovering = not data_startup.available()
    try:
        request = _read_restore_request(request_path)
    except BackupError as exc:
        if not recovering or isinstance(exc.__cause__, OSError):
            raise
        return True
    if request["phase"] == "pending":
        return bool(request.get("mixed"))
    if recovering:
        try:
            _rollback_originals(request)
            return False
        except BackupError:
            return True
        except OSError:
            logging.getLogger(__name__).warning("Could not finish rolling back interrupted restore")
    raise BackupError("restore_pending", "An interrupted rollback must finish first", 409)


def _recover_interrupted_request(request: dict) -> bool:
    from app.services import data_startup

    # Only retry file moves in recovery mode, before normal database use.
    if data_startup.available():
        return False
    try:
        _rollback_originals(request)
    except (BackupError, OSError, TypeError):
        logging.getLogger(__name__).warning("Could not finish rolling back interrupted restore")
        return False
    return True


def schedule_restore(backup_id: str) -> dict:
    with _lock:
        request_path = _root() / "restore-request.json"
        load_manifest(backup_id)
        request: dict[str, str | bool] = {"id": backup_id, "phase": "pending"}
        if request_path.exists() and _left_half_swapped(request_path):
            request["mixed"] = True
        atomic_json(request_path, request)
        return {"restart_required": True}


def pending_restore_id() -> str | None:
    """The backup a restore is scheduled to, while it can still be cancelled."""
    request_path = _root() / "restore-request.json"
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(request, dict) or request.get("phase") != "pending":
        return None
    backup_id = request.get("id")
    return backup_id if isinstance(backup_id, str) else None


def cancel_restore() -> dict:
    with _lock:
        request_path = _root() / "restore-request.json"
        if not request_path.exists():
            raise BackupError("restore_not_pending", "No pending restore", 409)
        request = _read_restore_request(request_path)
        if request.get("mixed") or request["phase"] != "pending" and not _recover_interrupted_request(request):
            raise BackupError("restore_in_progress", "Restore or rollback already started", 409)
        request_path.unlink()
        return {"cancelled": True}


def delete_backup(backup_id: str) -> dict:
    with _lock:
        directory = _directory(backup_id)
        reason = _protected().get(backup_id)
        if reason == "pending_restore":
            raise BackupError("restore_pending", "This backup is scheduled for restore or rollback", 409)
        if reason == "pending_upgrade":
            raise BackupError("upgrade_pending", "An unfinished upgrade still needs this backup", 409)
        if not directory.is_dir():
            raise BackupError("backup_not_found", "Backup does not exist", 404)
        shutil.rmtree(directory)
        _drop_unneeded_attachments()
        return {"status": "success"}


def clear_automatic_backups() -> dict:
    """Delete every automatic backup except one still needed (see `_protected`); manual ones stay."""
    with _lock:
        protected = _protected()
        base = _root() / "backups"
        cleared, kept, failed = 0, [], []
        for directory in sorted(base.iterdir(), reverse=True) if base.exists() else []:
            if not ID_PATTERN.fullmatch(directory.name) or not directory.is_dir() or directory.is_symlink():
                continue
            if directory.name in protected:
                kept.append({"id": directory.name, "reason": protected[directory.name]})
            elif directory.name.endswith("-manual"):
                kept.append({"id": directory.name, "reason": "manual"})
            else:
                try:
                    shutil.rmtree(directory)
                except OSError:
                    failed.append({"id": directory.name, "reason": "in_use"})
                    continue
                cleared += 1
        _drop_unneeded_attachments()
        return {"cleared": cleared, "kept": kept, "failed": failed}


def _restore_files(manifest: dict, source: Path) -> None:
    for item in manifest["files"]:
        relative = item["path"]
        target = _local(_root(), relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_local(source, relative), target)
        if _hash(target) != item["sha256"]:
            raise BackupError("restore_checksum_failed", f"Restored checksum mismatch: {relative}")


def apply_pending_restore() -> str | None:
    """Run before opening ANY database. Persist a journal before moving files.

    Unreadable databases cannot use SQLite backup: retain their original bytes
    by renaming them into the pre-restore snapshot, never by copying a live DB.
    """
    with _lock:
        request_path = _root() / "restore-request.json"
        if not request_path.exists():
            return None
        try:
            request = _read_restore_request(request_path)
        except BackupError as exc:
            # With originals set aside, files may be half swapped: the journal stays, so no database opens over them.
            if not isinstance(exc.__cause__, OSError) and not any(_local(_root(), "backups").glob("*/originals")):
                request_path.unlink(missing_ok=True)
            return _record_failed_restore(str(exc))
        try:
            interrupted = request["phase"] == "applying"
            control = Path(db._resolve_path("steins_gate", "control"))
            if not interrupted:
                manifest = load_manifest(request["id"])
                # Read before listing the originals: closing this connection can remove the store's -wal file.
                spent = _search_ledger(control)
                rollback = create_backup("pre-restore", salvage=True)
                backup_attachments.give_back(_root(), manifest.get("attachments") or [], _hash)
                originals = sorted(database_files() | CONFIG_FILES)
                paths = [p for name in originals for p in (name, name + "-wal", name + "-shm")
                         if _local(_root(), p).exists()]
                request.update(phase="applying", rollback_id=rollback["id"], originals=paths,
                               stamps={p: _stamp(_local(_root(), p)) for p in paths})
                atomic_json(request_path, request)
            rollback_dir = _directory(request["rollback_id"]) / "originals"
            if interrupted:
                raise BackupError("restore_interrupted", "Previous restore was interrupted; rolling back")
            for relative in request["originals"]:
                target = _local(rollback_dir, relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(_local(_root(), relative), target)
            _restore_files(manifest, _directory(request["id"]))
            _keep_search_ledger(control, spent)
            if _upgrade_backup_id() not in (None, request["id"]):
                (_root() / UPGRADE_JOURNAL).unlink()
            # Old migration markers must never suppress initialization of restored data.
            for marker in _root().glob(".migration-v*.complete"):
                marker.unlink()
            atomic_json(_root() / "restore-result.json", {"status": "ok", "detail": None})
            request_path.unlink()
            # Keep unreadable originals for possible manual salvage after recovery.
            # Once committed, cleanup failure must never start a partial rollback.
            try:
                for relative in request["originals"]:
                    if not any(relative == name or relative in {name + "-wal", name + "-shm"}
                               for name in rollback["unreadable"]):
                        _local(rollback_dir, relative).unlink(missing_ok=True)
                if not rollback["unreadable"]:
                    shutil.rmtree(rollback_dir)
            except OSError:
                logging.getLogger(__name__).warning("Restored successfully; old file cleanup deferred")
            return None
        except Exception as exc:
            detail = str(exc)
            try:
                if request["phase"] == "applying":
                    _rollback_originals(request)
                if request.get("mixed"):
                    atomic_json(request_path, {"id": request["id"], "phase": "pending", "mixed": True})
                else:
                    request_path.unlink(missing_ok=True)
            except Exception as rollback_error:
                detail += f"; rollback incomplete: {rollback_error}; retry on next startup"
            return _record_failed_restore(detail)


def _record_failed_restore(detail: str) -> str:
    try:
        atomic_json(_root() / "restore-result.json", {"status": "restore_failed", "detail": detail})
    except OSError:
        logging.getLogger(__name__).warning("The failed restore could not be written down")
    return detail


def _search_ledger(control: Path) -> list[tuple]:
    try:
        with closing(sqlite3.connect(control.as_uri() + "?mode=ro", uri=True)) as connection:
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='search_ledger'").fetchone():
                return []
            return connection.execute(
                "SELECT provider_id,capability,period_key,units,calls,exhausted_until,exhausted_key FROM search_ledger"
            ).fetchall()
    except sqlite3.Error:
        return []


def _keep_search_ledger(control: Path, spent: list[tuple]) -> None:
    """A restore never gives back search allowance the services have already counted."""
    if not spent:
        return
    if not control.exists():
        db._initialize_sync(str(control), db.CONTROL_SCHEMA, "control")
    with closing(sqlite3.connect(control)) as connection:
        connection.execute(db.CONTROL_SEARCH_LEDGER)
        for provider, capability, period, units, calls, until, keys in spent:
            row = connection.execute(
                "SELECT units,calls,exhausted_until,exhausted_key FROM search_ledger "
                "WHERE provider_id=? AND capability=? AND period_key=?", (provider, capability, period),
            ).fetchone() or (0, 0, None, None)
            merged = ",".join(dict.fromkeys(tag for tag in f"{row[3] or ''},{keys or ''}".split(",") if tag))
            connection.execute(
                "INSERT OR REPLACE INTO search_ledger(provider_id,capability,period_key,units,calls,exhausted_until,exhausted_key) "
                "VALUES(?,?,?,?,?,?,?)",
                (provider, capability, period, max(units, row[0]), max(calls, row[1]),
                 max(filter(None, (until, row[2])), default=None), merged or None),
            )
        connection.commit()


def existing_databases() -> list[Path]:
    return [_local(_root(), name) for name in sorted(database_files()) if _local(_root(), name).exists()]


def cleanup_staging() -> None:
    """Discard unpublished snapshots left by a terminated process, before DB use."""
    with _lock:
        for path in _local(_root(), "backups").glob(".tmp-*"):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
        backup_attachments.clear_unfinished(_root())


def backup_before_upgrade() -> None:
    """Called inside the migration lock, before any initialization writes."""
    global upgrade_backup_id
    upgrade_backup_id = None
    from app.services.diagnostics import DIAGNOSTIC_STORAGE_VERSION

    needs_upgrade = False
    for path in existing_databases():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
            version = _schema(connection)
        target = DIAGNOSTIC_STORAGE_VERSION if path.name == "diagnostics.sqlite3" else db.SCHEMA_VERSION
        if target == db.SCHEMA_VERSION and version is not None and version < db.FIRST_RELEASED_SCHEMA:
            raise RuntimeError(f"{path.name} predates v0.1.0 (schema {version}) and cannot be upgraded")
        if version is None or version < target:
            needs_upgrade = True
    if needs_upgrade:
        upgrade_backup_id = _upgrade_backup_id()
        if not _reusable(upgrade_backup_id):
            upgrade_backup_id = create_backup("pre-upgrade")["id"]
            atomic_json(_root() / UPGRADE_JOURNAL, {"id": upgrade_backup_id, "schema_version": db.SCHEMA_VERSION})


def _reusable(backup_id: str | None) -> bool:
    """An interrupted upgrade retries from the backup it took first, not a half-upgraded copy."""
    if backup_id is None:
        return False
    try:
        load_manifest(backup_id)
    except BackupError:
        return False
    return True


def upgrade_finished() -> None:
    with _lock:
        (_root() / UPGRADE_JOURNAL).unlink(missing_ok=True)


def weekly_backup_if_due(stop: threading.Event | None = None) -> None:
    """Best effort background work; callers skip this on a fresh installation."""
    try:
        _check_stop(stop)
        base = _root() / "backups"
        now = datetime.now(timezone.utc)
        dates = []
        for path in base.iterdir() if base.exists() else []:
            if ID_PATTERN.fullmatch(path.name) and not path.name.endswith("-manual"):
                try:
                    manifest = load_manifest(path.name, verify=False)
                    created_at = datetime.fromisoformat(manifest["created_at"])
                    if created_at <= now:
                        dates.append(created_at)
                except (BackupError, ValueError, KeyError, TypeError):
                    continue
        if not dates or (now - max(dates)).total_seconds() >= 7 * 86400:
            create_backup("weekly", stop=stop)
    except BackupError as exc:
        if exc.code != "backup_stopped":
            logging.getLogger(__name__).warning("Weekly backup failed: %s", type(exc).__name__)
    except Exception as exc:
        logging.getLogger(__name__).warning("Weekly backup failed: %s", type(exc).__name__)
