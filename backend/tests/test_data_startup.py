from contextlib import closing
import os
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from app import db
from app.main import app
from app.services import backups, data_startup
from test_backups import data_root, make_database, value_at


async def test_startup_restores_missing_summary_boundary(data_root):
    assert await data_startup.initialize() == (True, False)
    history = data_root / "worldlines" / "sg" / "history.sqlite3"
    with closing(sqlite3.connect(history)) as conn:
        conn.execute("ALTER TABLE memory_summaries DROP COLUMN through_message_id")
        conn.commit()
    db.reset_initialization_cache()
    assert await data_startup.initialize() == (True, True)
    with closing(sqlite3.connect(history)) as conn:
        conn.execute("SELECT through_message_id FROM memory_summaries")


async def test_good_databases(data_root):
    assert await data_startup.initialize() == (True, False)
    assert data_startup.current_status() == {'status': 'ok', 'detail': None}
    db.reset_initialization_cache()
    assert await data_startup.initialize() == (True, True)
    assert backups.list_backups() == []


async def test_startup_removes_only_staging_before_restore_or_open(data_root, monkeypatch):
    make_database(data_root)
    selected = backups.create_backup()
    base = data_root / 'backups'
    for name in ['.tmp-interrupted-one', '.tmp-interrupted-two']:
        partial = base / name / 'worldlines/sg'
        partial.mkdir(parents=True)
        (partial / 'history.sqlite3').write_bytes(b'interrupted snapshot')
    unrelated = base / 'unrelated'
    unrelated.mkdir()
    (unrelated / 'keep.txt').write_text('keep', encoding='utf-8')
    (base / '.tmp-file').write_text('not a directory', encoding='utf-8')
    restore = backups.apply_pending_restore
    check = data_startup.check_databases

    def assert_clean():
        assert not any(path.is_dir() for path in base.glob('.tmp-*'))

    def restore_after_cleanup():
        assert_clean()
        return restore()

    def check_after_cleanup():
        assert_clean()
        return check()

    monkeypatch.setattr(backups, 'apply_pending_restore', restore_after_cleanup)
    monkeypatch.setattr(data_startup, 'check_databases', check_after_cleanup)
    assert await data_startup.initialize() == (True, True)
    assert_clean()
    assert backups.load_manifest(selected['id'])['id'] == selected['id']
    assert (unrelated / 'keep.txt').read_text(encoding='utf-8') == 'keep'
    assert (base / '.tmp-file').is_file()


def test_corruption_keeps_recovery_api_and_existing_ws_error(data_root, monkeypatch):
    from app.security import local_transport

    path = make_database(data_root)
    path.write_bytes(path.read_bytes()[:100])  # All connections are closed.
    monkeypatch.setattr(local_transport, 'LOCAL_API_TOKEN', b'test-local-token')
    headers = {'authorization': 'Bearer test-local-token', 'origin': 'http://localhost:1420'}
    with TestClient(app, base_url='http://localhost') as client:
        assert client.get('/api/data/status').status_code == 401
        assert client.get('/health', headers=headers).json() == {'status': 'ok'}
        state = client.get('/api/data/status', headers=headers).json()
        assert state['status'] == 'corrupt'
        assert state['available'] is False
        assert state['detail']
        assert state['backups'] == []
        response = client.get('/api/providers', headers=headers)
        assert response.status_code == 503
        assert response.json()['detail']['code'] == 'data_unavailable'
        assert client.get('/api/data/backups', headers=headers).json() == []
        with client.websocket_connect('/ws/chat', headers={'origin': 'http://localhost:1420', 'host': 'localhost'},
                subprotocols=['amadeus.local.v1', 'amadeus.token.test-local-token']) as websocket:
            assert websocket.receive_json() == {'type': 'error', 'message': 'Server error'}
            assert websocket.receive()['code'] == 1000


def test_recover_truncated_database_after_restart(data_root, monkeypatch):
    import app.main as main

    monkeypatch.setattr(main.sidecar_supervisor, 'ensure_available', AsyncMock(return_value=SimpleNamespace(url=None)))
    monkeypatch.setattr(main.sidecar_supervisor, 'close', AsyncMock())
    path = make_database(data_root)
    selected = backups.create_backup()
    corrupted = path.read_bytes()[:100]
    path.write_bytes(corrupted)
    with TestClient(app, base_url='http://localhost') as client:
        assert client.get('/api/data/status').json()['status'] == 'corrupt'
        response = client.post('/api/data/backups/' + selected['id'] + '/restore')
        assert response.json() == {'restart_required': True}
        assert path.read_bytes() == corrupted
    with TestClient(app, base_url='http://localhost') as client:
        assert client.get('/api/data/status').json()['status'] == 'ok'
        assert client.get('/api/providers').status_code == 200
        assert value_at(path) == 'before'
    saved = list((data_root / 'backups').glob('*-pre-restore/originals/control.sqlite3'))
    assert len(saved) == 1 and saved[0].read_bytes() == corrupted


async def test_quick_check_failure_even_when_database_opens(data_root):
    path = make_database(data_root)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('UPDATE sample SET value=NULL')
        connection.execute('PRAGMA writable_schema=ON')
        connection.execute("UPDATE sqlite_master SET sql='CREATE TABLE sample(value TEXT NOT NULL)' WHERE name='sample'")
        connection.commit()
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute('SELECT value FROM sample').fetchone() == (None,)
        assert connection.execute('PRAGMA quick_check').fetchall() != [('ok',)]
    assert await data_startup.initialize() == (False, True)
    assert 'quick_check' in data_startup.current_status()['detail']


def _schema_version(path):
    with closing(sqlite3.connect(path)) as connection:
        row = connection.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
        return int(row[0])


async def test_migration_failure_rolls_back_and_stays_in_recovery(data_root, monkeypatch):
    path = make_database(data_root)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE schema_meta SET value='17'")
        connection.commit()
    real_init_db = db.init_db

    async def fail_after_migration():
        await real_init_db()
        raise RuntimeError('injected failure after schema commit')

    monkeypatch.setattr(db, 'init_db', fail_after_migration)
    assert await data_startup.initialize() == (False, True)
    assert data_startup.current_status()['status'] == 'corrupt'
    assert 'restored pre-upgrade backup' in data_startup.current_status()['detail']
    assert _schema_version(path) == 17
    assert value_at(path) == 'before'


async def test_restore_validation_failure_reported_without_lockout(data_root):
    path = make_database(data_root)
    selected = backups.create_backup()
    backups.schedule_restore(selected['id'])
    (data_root / 'backups' / selected['id'] / 'control.sqlite3').write_bytes(b'tampered')
    assert await data_startup.initialize() == (True, True)
    assert data_startup.status_report()['status'] == 'restore_failed'
    assert data_startup.status_report()['available'] is True
    assert 'checksum mismatch' in data_startup.current_status()['detail']
    assert value_at(path) == 'before'


@pytest.mark.parametrize("retry", ["schedule", "cancel"])
async def test_recovery_resolves_interrupted_restore_journal(data_root, monkeypatch, retry):
    path = make_database(data_root)
    selected = backups.create_backup()
    rollback = backups.create_backup("pre-restore")
    saved = data_root / "backups" / rollback["id"] / "originals" / path.name
    saved.parent.mkdir()
    path.replace(saved)
    journal = data_root / "restore-request.json"
    backups.atomic_json(journal, {
        "id": selected["id"], "phase": "applying", "rollback_id": rollback["id"],
        "originals": [path.name],
    })
    replace = backups.os.replace

    def fail_original_move(source, target):
        if source == saved:
            raise OSError("injected rollback interruption")
        return replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(backups.os, "replace", fail_original_move)
        assert await data_startup.initialize() == (False, True)
    assert data_startup.status_report()["available"] is False
    assert journal.exists() and not path.exists()

    if retry == "schedule":
        assert backups.schedule_restore(selected["id"]) == {"restart_required": True}
        assert backups.pending_restore_id() == selected["id"]
    else:
        assert backups.cancel_restore() == {"cancelled": True}
        assert not journal.exists()
    assert value_at(path) == "before"


def test_weekly_backup_does_not_block_startup(data_root, monkeypatch):
    import app.main as main

    make_database(data_root)
    started, release = threading.Event(), threading.Event()

    def delayed_backup(stop):
        started.set()
        assert release.wait(timeout=5)

    monkeypatch.setattr(backups, 'weekly_backup_if_due', delayed_backup)
    monkeypatch.setattr(main.sidecar_supervisor, 'ensure_available', AsyncMock(return_value=SimpleNamespace(url=None)))
    monkeypatch.setattr(main.sidecar_supervisor, 'close', AsyncMock())
    try:
        with TestClient(app, base_url='http://localhost') as client:
            assert started.wait(timeout=1)
            assert client.get('/health').status_code == 200
            release.set()
    finally:
        release.set()


def test_shutdown_stops_sqlite_backup_and_removes_staging(data_root, monkeypatch):
    import app.main as main

    make_database(data_root)
    started = threading.Event()
    connect = sqlite3.connect

    class SlowBackupConnection(sqlite3.Connection):
        def backup(self, target, *, progress, **kwargs):
            def slow_progress(*args):
                started.set()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    progress(*args)
                    time.sleep(0.01)
                progress(*args)

            return super().backup(target, progress=slow_progress, **kwargs)

    def slow_connect(*args, **kwargs):
        return connect(*args, factory=SlowBackupConnection, **kwargs)

    monkeypatch.setattr(sqlite3, 'connect', slow_connect)
    monkeypatch.setattr(main.sidecar_supervisor, 'ensure_available', AsyncMock(return_value=SimpleNamespace(url=None)))
    monkeypatch.setattr(main.sidecar_supervisor, 'close', AsyncMock())
    with TestClient(app, base_url='http://localhost') as client:
        assert started.wait(timeout=2)
        assert list((data_root / 'backups').glob('.tmp-*'))
        assert client.get('/health').status_code == 200
        shutdown_started = time.monotonic()
    assert time.monotonic() - shutdown_started < 2
    assert list((data_root / 'backups').iterdir()) == []


def test_upgrade_backup_failure_has_nonzero_process_exit(data_root):
    path = make_database(data_root)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE schema_meta SET value='17'")
        connection.commit()
    script = '''
import asyncio
from app.services import backups, data_startup
def fail(*args, **kwargs):
    raise backups.BackupError('insufficient_space', 'No space for pre-upgrade backup')
backups.create_backup = fail
asyncio.run(data_startup.initialize())
'''
    env = dict(os.environ, AMADEUS_DATA_DIR=str(data_root))
    env.pop('AMADEUS_DB_PATH', None)
    result = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode != 0
    assert 'No space for pre-upgrade backup' in result.stderr
    assert _schema_version(path) == 17


@pytest.mark.parametrize("status", ["ok", "restore_failed"])
async def test_ack_restore_result_survives_next_start(data_root, status):
    backups.atomic_json(data_root / "restore-result.json", {"status": status, "detail": "previous result"})
    assert await data_startup.initialize() == (True, False)
    assert data_startup.current_status()["detail"] == "previous result"
    assert data_startup.acknowledge_restore_result() == {"acknowledged": True}
    assert data_startup.current_status() == {"status": "ok", "detail": None}
    assert not (data_root / "restore-result.json").exists()
    db.reset_initialization_cache()
    assert await data_startup.initialize() == (True, True)
    assert data_startup.current_status() == {"status": "ok", "detail": None}


def test_ack_restore_result_endpoint_is_idempotent(app_client):
    for _ in range(2):
        assert app_client.post("/api/data/restore-result/ack").json() == {"acknowledged": True}
    assert app_client.get("/api/data/status").json()["detail"] is None


async def test_fresh_init_db_initializes_each_database_once_and_daily_fast_path_recovers_missing_table(
    data_root, monkeypatch
):
    calls: list[str] = []
    real_init_sync = db._initialize_sync

    def spy_init_sync(path, schema, kind, worldline="steins_gate"):
        calls.append(f"{worldline}:{kind}")
        return real_init_sync(path, schema, kind, worldline)

    monkeypatch.setattr(db, "_initialize_sync", spy_init_sync)
    await db.init_db()
    assert calls == [
        "steins_gate:control",
        "steins_gate:history",
        "steins_gate:memory",
        "beta:history",
        "beta:memory",
    ]
    assert (data_root / f".migration-v{db.SCHEMA_VERSION}.complete").is_file()

    # Dropping a required table forces the daily fast-path to fall back and recreate it.
    memory_path = data_root / "worldlines" / "sg" / "memory.sqlite3"
    with closing(sqlite3.connect(memory_path)) as conn:
        conn.execute("DROP TABLE memory_deleted_sources")
        conn.commit()
    db.reset_initialization_cache()
    await db.init_db()
    with closing(sqlite3.connect(memory_path)) as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_deleted_sources'"
        ).fetchone()
    assert exists is not None

    # Embedding model mismatch is still rejected even when schema_version is current.
    with closing(sqlite3.connect(memory_path)) as conn:
        conn.execute("UPDATE schema_meta SET value='wrong/model' WHERE key='embedding_model'")
        conn.commit()
    db.reset_initialization_cache()
    with pytest.raises(RuntimeError, match="embedding model mismatch"):
        await db.init_db()


async def test_startup_repairs_missing_index_trigger_and_fts_on_current_v17_db(data_root):
    """P2-1 regression: daily fast-path must rebuild missing triggers, indexes, and FTS tables."""
    assert await data_startup.initialize() == (True, False)

    history_path = data_root / "worldlines" / "sg" / "history.sqlite3"
    memory_path = data_root / "worldlines" / "sg" / "memory.sqlite3"
    control_path = data_root / "control.sqlite3"

    with closing(sqlite3.connect(history_path)) as conn:
        conn.execute("DROP TRIGGER messages_touch_conversation")
        conn.execute("DROP INDEX idx_conversations_one_default")
        conn.commit()
    with closing(sqlite3.connect(memory_path)) as conn:
        conn.execute("DROP TRIGGER episodic_ai")
        conn.execute("DROP TABLE episodic_fts")
        conn.commit()
    with closing(sqlite3.connect(control_path)) as conn:
        conn.execute("DROP INDEX idx_model_usage_time")
        conn.commit()

    db.reset_initialization_cache()
    assert await data_startup.initialize() == (True, True)

    with closing(sqlite3.connect(history_path)) as conn:
        history_objects = {
            (row[0], row[1])
            for row in conn.execute("SELECT type, name FROM sqlite_master")
        }
    with closing(sqlite3.connect(memory_path)) as conn:
        memory_objects = {
            (row[0], row[1])
            for row in conn.execute("SELECT type, name FROM sqlite_master")
        }
    with closing(sqlite3.connect(control_path)) as conn:
        control_objects = {
            (row[0], row[1])
            for row in conn.execute("SELECT type, name FROM sqlite_master")
        }

    assert ("trigger", "messages_touch_conversation") in history_objects
    assert ("index", "idx_conversations_one_default") in history_objects
    assert ("trigger", "episodic_ai") in memory_objects
    assert ("table", "episodic_fts") in memory_objects
    assert ("index", "idx_model_usage_time") in control_objects


async def test_startup_fast_path_rebuilds_when_schema_adds_index_or_trigger_without_version_bump(
    data_root, monkeypatch
):
    """P2-1 regression: fast-path object checks derive from schema text, not a hardcoded list."""
    assert await data_startup.initialize() == (True, False)

    extended_history_schema = (
        db.HISTORY_SCHEMA
        + "\nCREATE INDEX IF NOT EXISTS idx_messages_p21_probe ON messages(conversation_id);\n"
        + "CREATE TRIGGER IF NOT EXISTS messages_p21_probe AFTER INSERT ON messages BEGIN SELECT 1; END;\n"
    )
    monkeypatch.setattr(db, "HISTORY_SCHEMA", extended_history_schema)
    db.reset_initialization_cache()
    assert await data_startup.initialize() == (True, True)

    history_path = data_root / "worldlines" / "sg" / "history.sqlite3"
    with closing(sqlite3.connect(history_path)) as conn:
        history_objects = {
            (row[0], row[1])
            for row in conn.execute("SELECT type, name FROM sqlite_master")
        }
    assert ("index", "idx_messages_p21_probe") in history_objects
    assert ("trigger", "messages_p21_probe") in history_objects
