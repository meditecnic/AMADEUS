from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from app import db
from app.services import backups


@pytest.fixture
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv('AMADEUS_DATA_DIR', str(tmp_path))
    monkeypatch.delenv('AMADEUS_DB_PATH', raising=False)
    db.reset_initialization_cache()
    yield tmp_path
    db.reset_initialization_cache()


def make_database(root, name='control.sqlite3', value='before'):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("CREATE TABLE schema_meta(key TEXT PRIMARY KEY, value TEXT);"
                                 f"INSERT INTO schema_meta VALUES('schema_version','{db.SCHEMA_VERSION}');"
                                 "CREATE TABLE sample(value TEXT);")
        connection.execute('INSERT INTO sample VALUES(?)', (value,))
        connection.commit()
    return path


def value_at(path):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute('SELECT value FROM sample').fetchone()[0]


@pytest.mark.parametrize('version', [None, '0.1.1', '0.2.0-rc.1'])
def test_manifest_uses_launcher_version_or_dev(data_root, monkeypatch, version):
    make_database(data_root)
    if version is None:
        monkeypatch.delenv('AMADEUS_APP_VERSION', raising=False)
    else:
        monkeypatch.setenv('AMADEUS_APP_VERSION', version)
    manifest = backups.create_backup()
    assert manifest['app_version'] == (version or 'dev')
    assert backups.list_backups()[0]['app_version'] == (version or 'dev')


def test_snapshot_includes_wal_and_only_product_data(data_root):
    path = make_database(data_root)
    config = data_root / 'auth/passcode.json'
    config.parent.mkdir()
    config.write_text('{}', encoding='utf-8')
    for relative in ['models/weights.bin', 'voice-pack/voice.bin', 'asset-pack/image.png', 'logs/backend.log']:
        target = data_root / relative
        target.parent.mkdir(parents=True)
        target.write_bytes(b'excluded')
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA wal_autocheckpoint=0')
        connection.execute("UPDATE sample SET value='in-wal'")
        connection.commit()
        manifest = backups.create_backup()
        directory = data_root / 'backups' / manifest['id']
        assert value_at(directory / 'control.sqlite3') == 'in-wal'
    assert {f['path'] for f in manifest['files']} == {'control.sqlite3', 'auth/passcode.json'}
    assert backups.list_backups()[0]['can_restore']
    (directory / 'control.sqlite3').write_bytes(b'changed')
    assert not backups.list_backups()[0]['can_restore']
    with pytest.raises(backups.BackupError, match='checksum mismatch'):
        backups.schedule_restore(manifest['id'])


def test_backup_completes_when_wal_disappears_during_estimate(data_root, monkeypatch):
    path = make_database(data_root)
    wal = path.with_name(path.name + '-wal')
    exists, stat = Path.exists, Path.stat
    wal_disappeared = False

    with closing(sqlite3.connect(path)) as connection:
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute("UPDATE sample SET value='in-wal'")
        connection.commit()
        assert wal.is_file()

        def stat_after_checkpoint(candidate, *args, **kwargs):
            nonlocal wal_disappeared
            if candidate == wal:
                connection.close()
                wal_disappeared = not os.path.exists(candidate)
            return stat(candidate, *args, **kwargs)

        # Let the existence probe succeed before the size lookup closes SQLite.
        def exists_before_checkpoint(candidate):
            return os.path.exists(candidate) if candidate == wal else exists(candidate)

        monkeypatch.setattr(Path, 'exists', exists_before_checkpoint)
        monkeypatch.setattr(Path, 'stat', stat_after_checkpoint)
        manifest = backups.create_backup('weekly')

    assert wal_disappeared
    snapshot = data_root / 'backups' / manifest['id'] / path.name
    assert value_at(snapshot) == 'in-wal'


def test_failed_snapshot_and_space_leave_no_partial(data_root, monkeypatch):
    make_database(data_root)
    make_database(data_root, 'worldlines/sg/history.sqlite3')
    real_connect = sqlite3.connect
    calls = 0

    def fail_second_snapshot(*args, **kwargs):
        nonlocal calls
        if kwargs.get('uri') and args and 'mode=ro' in str(args[0]):
            calls += 1
            if calls == 2:
                raise OSError('injected snapshot failure')
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, 'connect', fail_second_snapshot)
    with pytest.raises(backups.BackupError, match='injected snapshot failure'):
        backups.create_backup()
    assert list((data_root / 'backups').iterdir()) == []
    monkeypatch.setattr(backups.shutil, 'disk_usage', lambda _: SimpleNamespace(free=0))
    with pytest.raises(backups.BackupError) as error:
        backups.create_backup()
    assert error.value.code == 'insufficient_space'
    assert list((data_root / 'backups').iterdir()) == []


@pytest.mark.parametrize('reason', ['manual', 'weekly', 'pre-upgrade', 'pre-restore'])
def test_retention_per_reason(data_root, reason):
    make_database(data_root)
    for _ in range(5):
        backups.create_backup(reason)
    assert len(backups.list_backups()) == (5 if reason == 'manual' else 3)


def test_restore_is_deferred_and_restores_config(data_root):
    path = make_database(data_root)
    config = data_root / 'auth/passcode.json'
    config.parent.mkdir()
    config.write_text('{"saved":true}', encoding='utf-8')
    manifest = backups.create_backup()
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE sample SET value='after'")
        connection.commit()
    config.unlink()
    make_database(data_root, 'worldlines/beta/memory.sqlite3')
    assert backups.schedule_restore(manifest['id']) == {'restart_required': True}
    assert value_at(path) == 'after'
    with pytest.raises(backups.BackupError) as error:
        backups.delete_backup(manifest['id'])
    assert error.value.status == 409
    (data_root / '.migration-v12.complete').write_text('{}', encoding='utf-8')
    assert backups.apply_pending_restore() is None
    assert value_at(path) == 'before'
    assert json.loads(config.read_text(encoding='utf-8')) == {'saved': True}
    assert not (data_root / 'worldlines/beta/memory.sqlite3').exists()
    assert not (data_root / '.migration-v12.complete').exists()
    assert any(item['reason'] == 'pre-restore' for item in backups.list_backups())


def test_restore_failure_rolls_back_all_originals(data_root, monkeypatch):
    path = make_database(data_root)
    manifest = backups.create_backup()
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE sample SET value='after'")
        connection.commit()
    original_bytes = path.read_bytes()
    backups.schedule_restore(manifest['id'])
    real_copyfile = backups.shutil.copyfile

    def broken_copyfile(src, dst, *args, **kwargs):
        real_copyfile(src, dst, *args, **kwargs)
        if Path(dst) == path:
            raise OSError('injected install failure')

    monkeypatch.setattr(backups.shutil, 'copyfile', broken_copyfile)
    assert 'injected install failure' in backups.apply_pending_restore()
    assert path.read_bytes() == original_bytes
    result = json.loads((data_root / 'restore-result.json').read_text(encoding='utf-8'))
    assert result['status'] == 'restore_failed'
    assert not (data_root / 'restore-request.json').exists()


@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
def test_failed_move_preserves_unmoved_sidecar(data_root, monkeypatch, suffix):
    path = make_database(data_root)
    selected = backups.create_backup()
    pre_restore = backups.create_backup("pre-restore")
    sidecar = path.with_name(path.name + suffix)
    sidecar.write_bytes(b"unmoved original")
    original = path.read_bytes()
    backups.schedule_restore(selected["id"])
    create_backup = backups.create_backup
    replace = backups.os.replace

    def created(reason, **kwargs):
        if reason == "pre-restore":
            return pre_restore
        return create_backup(reason, **kwargs)

    def fail_sidecar_move(source, target):
        if source == sidecar:
            raise OSError("injected sidecar move failure")
        return replace(source, target)

    monkeypatch.setattr(backups, "create_backup", created)
    monkeypatch.setattr(backups.os, "replace", fail_sidecar_move)
    assert "injected sidecar move failure" in backups.apply_pending_restore()
    assert path.read_bytes() == original
    assert sidecar.read_bytes() == b"unmoved original"


def test_interrupted_restore_rolls_back_on_restart(data_root):
    path = make_database(data_root)
    original = path.read_bytes()
    selected = backups.create_backup()
    rollback = backups.create_backup('pre-restore')
    saved = data_root / 'backups' / rollback['id'] / 'originals/control.sqlite3'
    saved.parent.mkdir()
    path.replace(saved)
    path.write_bytes(b'incomplete restore')
    backups.atomic_json(data_root / 'restore-request.json', {
        'id': selected['id'], 'phase': 'applying', 'rollback_id': rollback['id'],
        'originals': ['control.sqlite3'],
    })
    assert 'interrupted' in backups.apply_pending_restore()
    assert path.read_bytes() == original


def test_cleanup_failure_does_not_undo_committed_restore(data_root, monkeypatch):
    path = make_database(data_root)
    selected = backups.create_backup()
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE sample SET value='after'")
        connection.commit()
    backups.schedule_restore(selected['id'])
    unlink = Path.unlink

    def fail_old_cleanup(self, *args, **kwargs):
        if 'originals' in self.parts:
            raise PermissionError('injected cleanup sharing violation')
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fail_old_cleanup)
    assert backups.apply_pending_restore() is None
    assert value_at(path) == 'before'
    assert not (data_root / 'restore-request.json').exists()
    assert json.loads((data_root / 'restore-result.json').read_text(encoding='utf-8'))['status'] == 'ok'


@pytest.mark.parametrize('backup_id', ['..', '../control.sqlite3', 'anything', '20261106T000000000000Z-manual/..'])
def test_invalid_ids(data_root, backup_id):
    for function in [backups.load_manifest, backups.schedule_restore, backups.delete_backup]:
        with pytest.raises(backups.BackupError) as error:
            function(backup_id)
        assert error.value.status == 400


def test_manifest_cannot_write_arbitrary_files(data_root):
    make_database(data_root)
    manifest = backups.create_backup()
    path = data_root / 'backups' / manifest['id'] / 'manifest.json'
    manifest['files'][0]['path'] = '../control.sqlite3'
    path.write_text(json.dumps(manifest), encoding='utf-8')
    with pytest.raises(backups.BackupError):
        backups.schedule_restore(manifest['id'])


def test_backup_api_and_active_turn(app_client, monkeypatch):
    from app.routers import chat_ws

    monkeypatch.setattr(chat_ws, 'sessions', {'test': SimpleNamespace(active_task=SimpleNamespace(done=lambda: False))})
    assert app_client.post('/api/data/backups').status_code == 409
    monkeypatch.setattr(chat_ws, 'sessions', {})
    response = app_client.post('/api/data/backups')
    assert response.status_code == 200
    manifest = response.json()
    assert len(manifest['files']) == 6
    backup_id = manifest['id']
    assert app_client.get('/api/data/backups').json()[0]['can_restore']
    assert app_client.delete('/api/data/backups/' + backup_id).status_code == 200
    assert app_client.get('/api/data/backups').json() == []


def test_cancel_pending_restore_releases_backup(data_root):
    make_database(data_root)
    backup_id = backups.create_backup()["id"]
    backups.schedule_restore(backup_id)
    with pytest.raises(backups.BackupError) as error:
        backups.delete_backup(backup_id)
    assert error.value.code == "restore_pending"
    assert backups.cancel_restore() == {"cancelled": True}
    assert backups.delete_backup(backup_id) == {"status": "success"}
    with pytest.raises(backups.BackupError) as error:
        backups.cancel_restore()
    assert error.value.status == 409 and error.value.code == "restore_not_pending"


@pytest.mark.parametrize("phase", ["applying", "rolling_back", "complete", None])
def test_cancel_never_removes_started_or_unknown_journal(data_root, phase):
    path = data_root / "restore-request.json"
    backups.atomic_json(path, {"id": "retained", "phase": phase})
    with pytest.raises(backups.BackupError) as error:
        backups.cancel_restore()
    assert error.value.status == 409 and error.value.code == "restore_in_progress"
    assert path.exists()


def test_cancel_restore_http_envelopes(app_client):
    response = app_client.delete("/api/data/restore")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "restore_not_pending"
    path = db.get_data_root() / "restore-request.json"
    backups.atomic_json(path, {"id": "pending", "phase": "pending"})
    assert app_client.delete("/api/data/restore").json() == {"cancelled": True}


def test_status_names_the_pending_restore_until_it_is_cancelled(data_root):
    make_database(data_root)
    manifest = backups.create_backup()
    assert backups.pending_restore_id() is None
    backups.schedule_restore(manifest['id'])
    assert backups.pending_restore_id() == manifest['id']
    backups.cancel_restore()
    assert backups.pending_restore_id() is None


def test_data_status_reports_the_pending_restore_over_http(app_client):
    def pending():
        return app_client.get("/api/data/status").json()["restore_pending"]

    assert pending() is None
    path = db.get_data_root() / "restore-request.json"
    backups.atomic_json(path, {"id": "chosen-backup", "phase": "pending"})
    assert pending() == "chosen-backup"
    backups.atomic_json(path, {"id": "chosen-backup", "phase": "applying"})
    assert pending() is None
    backups.atomic_json(path, {"id": "chosen-backup", "phase": "pending"})
    assert app_client.delete("/api/data/restore").json() == {"cancelled": True}
    assert pending() is None


def _setup_interrupted_split_brain_restore(data_root):
    control = make_database(data_root, "control.sqlite3", value="backup_A")
    extra = make_database(data_root, "worldlines/beta/memory.sqlite3", value="extra_A")
    selected = backups.create_backup()
    backup_control_bytes = control.read_bytes()
    extra_bytes = extra.read_bytes()
    extra.unlink()

    with closing(sqlite3.connect(control)) as connection:
        connection.execute("UPDATE sample SET value='live_B'")
        connection.commit()
    history = make_database(data_root, "worldlines/sg/history.sqlite3", value="live_B")
    rollback = backups.create_backup("pre-restore")

    originals_dir = data_root / "backups" / rollback["id"] / "originals"
    saved_control = originals_dir / "control.sqlite3"
    saved_history = originals_dir / "worldlines/sg/history.sqlite3"
    saved_control.parent.mkdir(parents=True, exist_ok=True)
    saved_history.parent.mkdir(parents=True, exist_ok=True)
    control.replace(saved_control)
    history.replace(saved_history)

    control.write_bytes(backup_control_bytes)
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_bytes(extra_bytes)

    journal = data_root / "restore-request.json"
    backups.atomic_json(journal, {
        "id": selected["id"],
        "phase": "applying",
        "rollback_id": rollback["id"],
        "originals": ["control.sqlite3", "worldlines/sg/history.sqlite3"],
    })
    return selected, rollback, originals_dir, journal, control, history, extra


def _enter_recovery_client():
    from fastapi.testclient import TestClient
    from app.main import app

    return TestClient(
        app,
        base_url="http://localhost",
        headers={"host": "localhost", "origin": "http://localhost:1420"},
        raise_server_exceptions=False,
    )


def test_recovery_cancel_overwrites_split_brain_targets_and_removes_extras(data_root, monkeypatch):
    _, _, originals_dir, journal, control, history, extra = _setup_interrupted_split_brain_restore(data_root)
    real_replace = backups.os.replace

    def block_startup_rollback(source, target):
        if "originals" in Path(source).parts:
            raise PermissionError("injected startup lock")
        return real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(backups.os, "replace", block_startup_rollback)
        with _enter_recovery_client() as client:
            patch.undo()
            assert client.get("/api/data/status").json()["available"] is False
            response = client.delete("/api/data/restore")

    assert response.status_code == 200
    assert response.json() == {"cancelled": True}
    assert value_at(control) == "live_B"
    assert value_at(history) == "live_B"
    assert not extra.exists()
    assert not originals_dir.exists()
    assert not journal.exists()


@pytest.mark.parametrize("action", ["cancel", "schedule"])
def test_recovery_restore_endpoints_fail_closed_on_locked_file(data_root, monkeypatch, action):
    selected, _, originals_dir, journal, _, _, _ = _setup_interrupted_split_brain_restore(data_root)
    journal_before = journal.read_text(encoding="utf-8")
    real_replace = backups.os.replace

    def block_rollback(source, target):
        if "originals" in Path(source).parts:
            raise PermissionError("injected file lock")
        return real_replace(source, target)

    monkeypatch.setattr(backups.os, "replace", block_rollback)
    with _enter_recovery_client() as client:
        assert client.get("/api/data/status").json()["available"] is False
        if action == "cancel":
            response = client.delete("/api/data/restore")
        else:
            response = client.post(f"/api/data/backups/{selected['id']}/restore")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] in {"restore_in_progress", "restore_pending"}
    assert journal.exists()
    assert journal.read_text(encoding="utf-8") == journal_before
    assert (originals_dir / "control.sqlite3").exists()
    assert (originals_dir / "worldlines/sg/history.sqlite3").exists()


@pytest.mark.parametrize("action", ["cancel", "schedule"])
@pytest.mark.parametrize("corrupt_body", ["{corrupt", "[]"])
def test_corrupt_restore_journal_returns_structured_backup_error(data_root, action, corrupt_body):
    make_database(data_root)
    selected = backups.create_backup()
    journal = data_root / "restore-request.json"

    with _enter_recovery_client() as client:
        journal.write_text(corrupt_body, encoding="utf-8")
        if action == "cancel":
            response = client.delete("/api/data/restore")
        else:
            response = client.post(f"/api/data/backups/{selected['id']}/restore")

    assert response.status_code == 409
    payload = response.json()
    assert isinstance(payload.get("detail"), dict)
    assert isinstance(payload["detail"].get("code"), str) and payload["detail"]["code"]
    assert journal.read_text(encoding="utf-8") == corrupt_body


def _has_sample(path):
    with closing(sqlite3.connect(path)) as connection:
        return bool(connection.execute("SELECT 1 FROM sqlite_master WHERE name='sample'").fetchone())


def _status_after_start():
    with _enter_recovery_client() as client:
        return client.get("/api/data/status").json()


@pytest.mark.parametrize("damage", ["malformed", "unknown_phase", "locked"])
def test_unreadable_restore_journal_keeps_half_swapped_data_closed(data_root, monkeypatch, damage):
    _, _, originals_dir, journal, control, history, _ = _setup_interrupted_split_brain_restore(data_root)
    written = journal.read_text(encoding="utf-8")
    if damage == "malformed":
        journal.write_text("[]", encoding="utf-8")
    elif damage == "unknown_phase":
        journal.write_text(written.replace("applying", "later"), encoding="utf-8")
    real_read = Path.read_text

    def locked_read(self, *args, **kwargs):
        if damage == "locked" and self == journal:
            raise PermissionError("injected file lock")
        return real_read(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", locked_read)
        status = _status_after_start()

    assert status["available"] is False
    assert status["status"] == "restore_failed"
    assert journal.exists()
    assert (originals_dir / "control.sqlite3").exists()

    journal.write_text(written, encoding="utf-8")
    assert _status_after_start()["available"] is True
    assert value_at(control) == "live_B"
    assert value_at(history) == "live_B"


def test_corrupt_journal_after_half_swap_can_only_be_left_by_a_whole_restore(data_root, monkeypatch):
    _, rollback, originals_dir, journal, control, history, extra = _setup_interrupted_split_brain_restore(data_root)
    journal.write_text("{corrupt", encoding="utf-8")

    with _enter_recovery_client() as client:
        assert client.delete("/api/data/restore").status_code == 409
        assert client.post(f"/api/data/backups/{rollback['id']}/restore").status_code == 200
        assert client.delete("/api/data/restore").status_code == 409

    real_copy = backups.shutil.copyfile

    def full_disk(source, target, *args, **kwargs):
        if Path(target) == control:
            raise OSError("injected full disk")
        return real_copy(source, target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(backups.shutil, "copyfile", full_disk)
        assert _status_after_start()["available"] is False

    assert _status_after_start()["available"] is True
    assert value_at(control) == "live_B"
    assert value_at(history) == "live_B"
    assert not _has_sample(extra)
    assert (originals_dir / "control.sqlite3").exists()
    assert not journal.exists()


def test_corrupt_journal_before_any_swap_does_not_lock_the_user_out(data_root):
    control = make_database(data_root, "control.sqlite3", value="live")
    (data_root / "restore-request.json").write_text("{corrupt", encoding="utf-8")

    status = _status_after_start()

    assert status["available"] is True
    assert status["status"] == "restore_failed"
    assert value_at(control) == "live"


def test_missing_original_comes_back_from_the_copy_taken_before_the_restore(data_root):
    _, _, originals_dir, journal, control, history, extra = _setup_interrupted_split_brain_restore(data_root)
    (originals_dir / "control.sqlite3").unlink()

    assert _status_after_start()["available"] is True
    assert value_at(control) == "live_B"
    assert value_at(history) == "live_B"
    assert not _has_sample(extra)
    assert not journal.exists()


def test_missing_original_without_a_copy_keeps_the_data_closed(data_root):
    _, rollback, originals_dir, journal, _, _, _ = _setup_interrupted_split_brain_restore(data_root)
    (originals_dir / "control.sqlite3").unlink()
    (data_root / "backups" / rollback["id"] / "control.sqlite3").unlink()

    assert _status_after_start()["available"] is False
    assert journal.exists()
    assert (originals_dir / "worldlines/sg/history.sqlite3").exists()


def _crash_restore(data_root, monkeypatch, *, at):
    """Kill a real restore right before it copies the file `at`."""
    selected = backups.create_backup()
    for path in (data_root / "control.sqlite3", data_root / "worldlines/sg/history.sqlite3"):
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("UPDATE sample SET value='live_B'")
            connection.commit()
    backups.schedule_restore(selected["id"])
    real_copy = backups.shutil.copyfile

    class Killed(BaseException):
        pass

    def die(source, target, *args, **kwargs):
        if Path(target) == data_root / at:
            raise Killed
        return real_copy(source, target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(backups.shutil, "copyfile", die)
        with pytest.raises(Killed):
            backups.apply_pending_restore()


def test_second_try_after_a_partial_rollback_recognises_files_already_returned(data_root, monkeypatch):
    control = make_database(data_root, "control.sqlite3", value="backup_A")
    history = make_database(data_root, "worldlines/sg/history.sqlite3", value="backup_A")
    _crash_restore(data_root, monkeypatch, at="worldlines/sg/history.sqlite3")
    snapshots = [path for path in (data_root / "backups").glob("*-pre-restore/*.sqlite3")]
    assert snapshots
    real_replace = backups.os.replace

    def lock_history(source, target):
        if Path(target) == history:
            raise PermissionError("injected file lock")
        return real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(backups.os, "replace", lock_history)
        assert _status_after_start()["available"] is False
    assert value_at(control) == "live_B"
    for path in snapshots:
        path.unlink()

    assert _status_after_start()["available"] is True
    assert value_at(control) == "live_B"
    assert value_at(history) == "live_B"
