"""Erased text must not survive on disk: not in a database file, its WAL, or a later backup.

A running app usually has some other connection open, and a killed app never
closes one, so SQLite's own clean-up on the last close cannot be relied on.
These tests hold an idle connection the same way, then look for the erased
text byte for byte under the data root.
"""
from __future__ import annotations

import asyncio
import re
import sqlite3
import time
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_archive_gate2_seams import _seed_experience
from test_backups import data_root as data_root
from test_backups import make_database
from legacy_memory_rows import insert_legacy_episode
from test_memory_v11_api import _ApiDeterministicEmbedder, _create_conversation, _facts_scope, _seed_fact_via_reconciler

from app import db, models
from app.services import backups

STORES = ("worldlines/sg/history.sqlite3", "worldlines/sg/memory.sqlite3")


def _marker() -> str:
    # One word to a full-text tokenizer, so an index entry holds it whole.
    return f"erasemarker{uuid4().hex}"


_SQLITE_SIDECAR = re.compile(r"\.(sqlite3|db)-(wal|journal)$")
_SQLITE_WAL_INDEX = re.compile(r"\.(sqlite3|db)-shm$")


class _SidecarGone(Exception):
    """A SQLite sidecar vanished mid-scan; its rows may now sit in a file already read."""


def _bytes_of(path: Path, deadline: float) -> bytes:
    while True:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            if _SQLITE_SIDECAR.search(path.name):
                raise _SidecarGone(path.name) from None
            raise
        except PermissionError:
            # Windows refuses to open a file that SQLite is deleting or recreating; only a read that works counts.
            if time.monotonic() > deadline:
                raise
            time.sleep(0.02)


def _files_holding(root: Path, text: str) -> list[str]:
    """Every file under root holding text, from one scan in which no SQLite sidecar vanished."""
    needle = text.encode("utf-8")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            return sorted(
                path.relative_to(root).as_posix()
                for path in root.rglob("*")
                # The WAL index never holds row text, and Windows locks it while a connection is open.
                if not path.is_dir() and not _SQLITE_WAL_INDEX.search(path.name)
                and needle in _bytes_of(path, deadline)
            )
        except _SidecarGone:
            continue
    raise AssertionError("the data root kept changing under the scan")


@contextmanager
def _idle_connections(root: Path):
    """Keep every store open without a transaction, as a running app does."""
    connections = [sqlite3.connect(root / relative) for relative in STORES]
    try:
        for connection in connections:
            connection.execute("SELECT count(*) FROM sqlite_master").fetchall()
        yield
    finally:
        for connection in connections:
            connection.close()


@contextmanager
def _running_app(root: Path, monkeypatch):
    from app.main import app
    from app.services.memory import memory_service

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(root))
    db.reset_initialization_cache()
    monkeypatch.setattr(memory_service, "embedder", _ApiDeterministicEmbedder())
    with patch(
        "app.main.sidecar_supervisor.ensure_available",
        new=AsyncMock(return_value=SimpleNamespace(url=None)),
    ), patch("app.main.sidecar_supervisor.close", new=AsyncMock()):
        with TestClient(app, base_url="http://localhost",
                        headers={"host": "localhost", "origin": "http://localhost:1420"}) as client:
            yield client
    db.reset_initialization_cache()


@pytest.fixture
def client(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch) as running:
        yield running


def _save(owner: str, conversation: str, text: str) -> int:
    return asyncio.run(models.save_message(owner, "user", text, conversation_id=conversation))


def _seed_conversation(client, owner: str, marker: str) -> tuple[str, int]:
    """A conversation whose second message, and a fact drawn from it, hold the marker."""
    conversation = _create_conversation(client, owner, "neutral title")
    _save(owner, conversation, "kept opener")
    message = _save(owner, conversation, f"I keep my spare key under {marker}")
    _seed_fact_via_reconciler(
        session_id=owner, display_text=f"Keeps a spare key under {marker}",
        source_message_id=message, conversation_id=conversation, excerpt=marker,
    )
    return conversation, message


def _erase(client, action: str, owner: str, conversation: str, message: int):
    path = f"/api/conversations/{conversation}"
    params = {"session_id": owner, "worldline": "steins_gate"}
    if action == "delete":
        return client.delete(path, params={**params, "forget_long_term": True})
    if action == "forget":
        return client.post(f"{path}/forget", params=params, json={"forget_long_term": True})
    return client.post(f"{path}/truncate", params=params,
                       json={"from_message_id": message, "expected_last_message_id": message})


@pytest.mark.parametrize("action", ["delete", "forget", "truncate"])
def test_erased_conversation_leaves_no_copy_on_disk_or_in_a_later_backup(client, tmp_path, action):
    owner, marker = f"secure-{action}", _marker()
    with _idle_connections(tmp_path):
        conversation, message = _seed_conversation(client, owner, marker)
        assert _files_holding(tmp_path, marker), "precondition: the text reached the disk"

        response = _erase(client, action, owner, conversation, message)
        assert response.status_code in (200, 204), response.text
        assert _files_holding(tmp_path, marker) == []

        backup = client.post("/api/data/backups")
        assert backup.status_code == 200, backup.text
        assert _files_holding(tmp_path, marker) == []


@pytest.mark.parametrize("action", ["delete", "forget", "truncate"])
def test_erased_upgraded_memory_leaves_no_copy_in_its_search_index(client, tmp_path, action):
    """A memory written before v11 is indexed for full-text search; erasing it must reach the index too."""
    owner, marker = f"secure-legacy-{action}", _marker()
    with _idle_connections(tmp_path):
        conversation = _create_conversation(client, owner, "neutral title")
        _save(owner, conversation, "kept opener")
        message = _save(owner, conversation, "my locker code is private")
        asyncio.run(insert_legacy_episode(owner, "steins_gate", f"Locker code {marker}",
                                          identity_mode="self", source_message_ids=[message]))
        assert _files_holding(tmp_path, marker), "precondition: the memory reached the disk"

        response = _erase(client, action, owner, conversation, message)
        assert response.status_code in (200, 204), response.text
        assert _files_holding(tmp_path, marker) == []

        backup = client.post("/api/data/backups")
        assert backup.status_code == 200, backup.text
        assert _files_holding(tmp_path, marker) == []


@pytest.mark.parametrize("kind", ["fact", "experience"])
def test_deleted_memory_leaves_no_copy_on_disk(client, tmp_path, kind):
    owner, marker = f"secure-memory-{kind}", _marker()
    scope = _facts_scope(owner)
    with _idle_connections(tmp_path):
        if kind == "fact":
            conversation = _create_conversation(client, owner, "neutral title")
            message = _save(owner, conversation, "plain message")
            item, _ = _seed_fact_via_reconciler(session_id=owner, display_text=f"Remembers {marker}",
                                                source_message_id=message, conversation_id=conversation)
            response = client.delete(f"/api/memory/facts/{item}", params={**scope, "expected_version": 1})
        else:
            item = _seed_experience(session_id=owner, display_text=f"Went to {marker}")
            response = client.delete(f"/api/memory/experiences/{item}", params=scope)
        assert response.status_code == 200, response.text
        assert _files_holding(tmp_path, marker) == []


def test_a_scan_finds_the_row_a_closing_connection_moves_out_of_the_wal(tmp_path, monkeypatch):
    marker = _marker()
    store = tmp_path / "worldlines" / "live.sqlite3"
    store.parent.mkdir()
    connection = sqlite3.connect(store)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE notes(text TEXT)")
    connection.commit()
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.execute("INSERT INTO notes VALUES(?)", (marker,))
    connection.commit()
    assert _files_holding(tmp_path, marker) == ["worldlines/live.sqlite3-wal"]

    rglob, read_bytes = Path.rglob, Path.read_bytes
    already_read, closed = [], []

    def in_path_order(path, *args, **kwargs):
        return iter(sorted(rglob(path, *args, **kwargs)))

    def closing_the_last_connection(path):
        if path.name.endswith("-wal") and not closed:
            assert store in already_read
            closed.append(connection.close())
        already_read.append(path)
        return read_bytes(path)

    monkeypatch.setattr(Path, "rglob", in_path_order)
    monkeypatch.setattr(Path, "read_bytes", closing_the_last_connection)
    assert _files_holding(tmp_path, marker) == ["worldlines/live.sqlite3"]
    assert closed


def test_pinned_wal_does_not_hold_the_erasure_and_next_start_clears_it(tmp_path, monkeypatch):
    marker = _marker()
    with ExitStack() as open_files:
        with _running_app(tmp_path, monkeypatch) as client:
            open_files.enter_context(_idle_connections(tmp_path))
            owner = "secure-pinned"
            conversation, _ = _seed_conversation(client, owner, marker)
            with closing(sqlite3.connect(tmp_path / STORES[0])) as reader:
                reader.execute("BEGIN")
                reader.execute("SELECT count(*) FROM messages").fetchall()
                started = time.monotonic()
                response = client.delete(f"/api/conversations/{conversation}",
                                         params={"session_id": owner, "forget_long_term": True})
                assert response.status_code == 204, response.text
                assert time.monotonic() - started < 15
                reader.rollback()
            # The reader kept old pages pinned in the WAL past the short wait.
            assert _files_holding(tmp_path, marker), "precondition: the checkpoint was deferred"

        # Restart with the files still open, as after the desktop app is killed.
        with _running_app(tmp_path, monkeypatch):
            assert _files_holding(tmp_path, marker) == []


@pytest.mark.parametrize("reason", ["weekly", "pre-upgrade"])
async def test_automatic_backups_skip_voice_cache_in_content_and_space_check(data_root, monkeypatch, reason):
    database = make_database(data_root, "worldlines/sg/history.sqlite3")
    if reason == "pre-upgrade":
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("UPDATE schema_meta SET value='17' WHERE key='schema_version'")
            connection.commit()
    cache = data_root / "voice_cache" / "conversation" / "1" / "000.wav"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"RIFF" + bytes(4 * 1024 * 1024))
    # Room for the databases only: counting the voice cache would refuse the backup.
    monkeypatch.setattr(backups.shutil, "disk_usage", lambda _: SimpleNamespace(free=cache.stat().st_size))

    if reason == "weekly":
        backups.weekly_backup_if_due()
    else:
        await db.init_db()

    [item] = backups.list_backups()
    assert item["reason"] == reason and item["can_restore"]
    snapshot = data_root / "backups" / item["id"]
    assert not [path for path in snapshot.rglob("*") if "voice_cache" in path.as_posix()]
    assert cache.is_file()
