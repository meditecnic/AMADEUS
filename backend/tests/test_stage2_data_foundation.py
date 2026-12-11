"""Stage 2 data foundation: attachment files follow their rows out, upgrades keep old data, allowances count per service."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from test_memory_v11_api import _create_conversation
from test_secure_erasure import _erase, _files_holding, _marker, _running_app, _save

from app import db
from app.services import attachments, backups
from app.services.search import SEARCH_POOL_INFO, SearchService

STORES = ("control.sqlite3", "worldlines/sg/history.sqlite3", "worldlines/sg/memory.sqlite3",
          "worldlines/beta/history.sqlite3", "worldlines/beta/memory.sqlite3")


def _attach(owner: str, conversation: str, text: str, message: int | None) -> dict:
    stored = asyncio.run(attachments.store(
        "steins_gate", owner, conversation, kind="image", name="../../截图 私密.png", mime="image/png",
        data=text.encode(), thumbnail=f"thumb {text}".encode(),
    ))
    if message is not None:
        assert asyncio.run(attachments.bind("steins_gate", owner, conversation, [stored["id"]], message)) == 1
    return stored


def _tombstones(root: Path) -> list[str]:
    with closing(sqlite3.connect(root / "worldlines/sg/history.sqlite3")) as conn:
        return [row[0] for row in conn.execute("SELECT path FROM pending_file_deletions")]


@pytest.mark.parametrize("action", ["delete", "forget", "truncate"])
def test_erasing_a_message_removes_its_attachment_files(tmp_path, monkeypatch, action):
    owner, marker = f"attach-{action}", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _save(owner, conversation, "kept opener")
        message = _save(owner, conversation, "see the picture")
        stored = _attach(owner, conversation, marker, message)
        assert stored["available"] and stored["thumbnail"]
        held = _files_holding(tmp_path, marker)
        assert len(held) == 2 and all(path.startswith("attachments/sg/") for path in held)
        assert not any("截图" in path or ".." in path for path in held)

        response = _erase(client, action, owner, conversation, message)
        assert response.status_code in (200, 204), response.text
        assert _files_holding(tmp_path, marker) == []
        assert _tombstones(tmp_path) == []


def test_a_file_that_could_not_go_is_removed_at_the_next_start(tmp_path, monkeypatch):
    owner, marker = "attach-crash", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message = _save(owner, conversation, "see the picture")
        _attach(owner, conversation, marker, message)
        with monkeypatch.context() as held:
            held.setattr(attachments, "_unlink", lambda relative: False)
            response = _erase(client, "delete", owner, conversation, message)
        assert response.status_code in (200, 204), response.text
        assert len(_files_holding(tmp_path, marker)) == 2
        assert len(_tombstones(tmp_path)) == 2

    with _running_app(tmp_path, monkeypatch):
        assert _files_holding(tmp_path, marker) == []
        assert _tombstones(tmp_path) == []


def test_unsent_drafts_and_unknown_files_go_after_a_day(tmp_path, monkeypatch):
    owner = "attach-drafts"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message = _save(owner, conversation, "sent with a picture")
        sent = _attach(owner, conversation, _marker(), message)
        draft = _attach(owner, conversation, _marker(), None)
        stray = tmp_path / "attachments/sg/left-by-a-crash.png"
        stray.write_bytes(b"stray")

        asyncio.run(attachments.sweep_orphans("steins_gate"))
        assert stray.exists()
        assert asyncio.run(attachments.for_messages("steins_gate", conversation)) == {message: [sent]}

        old = time.time() - 2 * 86400
        os.utime(stray, (old, old))
        later = datetime.now(timezone.utc) + timedelta(days=2)
        asyncio.run(attachments.sweep_orphans("steins_gate", now=later))
        assert not stray.exists()
        assert not any(draft["id"] in path.name for path in (tmp_path / "attachments/sg").iterdir())
        assert asyncio.run(attachments.for_messages("steins_gate", conversation)) == {message: [sent]}


def test_a_withdrawn_chip_takes_its_file_and_a_sent_one_stays(tmp_path, monkeypatch):
    owner, marker = "attach-withdraw", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message = _save(owner, conversation, "sent")
        sent = _attach(owner, conversation, "kept", message)
        draft = _attach(owner, conversation, marker, None)
        assert asyncio.run(attachments.discard("steins_gate", owner, conversation, draft["id"])) is True
        assert _files_holding(tmp_path, marker) == []
        assert asyncio.run(attachments.discard("steins_gate", owner, conversation, sent["id"])) is False


def test_a_file_missing_after_a_restore_reads_as_unavailable(tmp_path, monkeypatch):
    owner = "attach-restore"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message = _save(owner, conversation, "sent")
        sent = _attach(owner, conversation, _marker(), message)
        for path in (tmp_path / "attachments/sg").iterdir():
            path.unlink()
        shown, = asyncio.run(attachments.for_messages("steins_gate", conversation))[message]
        assert shown == {**sent, "available": False, "thumbnail": False}
        assert asyncio.run(attachments.thumbnail_file("steins_gate", owner, conversation, sent["id"])) is None


def _as_v17(root: Path) -> None:
    """Turn freshly made stores back into what a v0.1 install left on disk."""
    for relative in STORES:
        with closing(sqlite3.connect(root / relative)) as conn:
            conn.execute("UPDATE schema_meta SET value='17' WHERE key='schema_version'")
            if relative.endswith("history.sqlite3"):
                conn.execute("DROP TRIGGER attachments_tombstone")
                conn.execute("DROP TABLE attachments")
                conn.execute("DROP TABLE pending_file_deletions")
            if relative == "control.sqlite3":
                conn.execute("DROP TABLE search_ledger")
                conn.execute("DROP TABLE model_usage")
                conn.execute("""CREATE TABLE model_usage (
                    id INTEGER PRIMARY KEY, time_utc TEXT NOT NULL,
                    worldline TEXT CHECK(worldline IN ('steins_gate','beta')), conversation_id TEXT,
                    category TEXT NOT NULL CHECK(category IN ('chat','background')), source TEXT NOT NULL,
                    provider_id TEXT NOT NULL, model_id TEXT NOT NULL, input_tokens INTEGER,
                    output_tokens INTEGER, cached_tokens INTEGER,
                    reported INTEGER NOT NULL CHECK(reported IN (0,1)))""")
                conn.executemany(
                    "INSERT INTO model_usage(time_utc,category,source,provider_id,model_id,input_tokens,"
                    "output_tokens,cached_tokens,reported) VALUES(?,?,?,'deepseek','deepseek-chat',10,5,0,1)",
                    [("2026-11-01T00:00:00+00:00", "chat", "chat"),
                     ("2026-11-01T00:01:00+00:00", "background", "memory")],
                )
                conn.execute("INSERT INTO search_usage(day_utc,tavily_credits) VALUES('2026-11-01',7)")
            conn.commit()


def _versions(root: Path) -> set[str]:
    versions = set()
    for relative in STORES:
        with closing(sqlite3.connect(root / relative)) as conn:
            versions.add(conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0])
    return versions


def test_a_v17_install_upgrades_every_store_once_and_keeps_its_data(tmp_path, monkeypatch):
    owner = "upgrade"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _save(owner, conversation, "said before the upgrade")
    _as_v17(tmp_path)
    assert _versions(tmp_path) == {"17"}

    for _ in range(2):
        with _running_app(tmp_path, monkeypatch) as client:
            assert _versions(tmp_path) == {str(db.SCHEMA_VERSION)}
            messages = client.get(f"/api/conversations/{conversation}/messages",
                                  params={"session_id": owner, "worldline": "steins_gate"})
            assert [row["content"] for row in messages.json()] == ["said before the upgrade"]
            usage = client.get("/api/data/usage", params={"range": "all", "tz": 0}).json()
            assert {(g["purpose"], g["billing_tier"], g["calls"]) for g in usage["groups"]} == {
                ("chat", "unknown", 1), ("background", "unknown", 1)}

    assert [b["reason"] for b in backups.list_backups()] == ["pre-upgrade"]
    with closing(sqlite3.connect(tmp_path / "control.sqlite3")) as conn:
        assert conn.execute("SELECT tavily_credits FROM search_usage").fetchone() == (7,)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch):
        service = SearchService()
        service.minute_limit = 100
        yield service


def test_each_service_counts_its_own_allowance_and_stops_at_it(ledger, monkeypatch):
    monkeypatch.setitem(SEARCH_POOL_INFO["firecrawl"]["search"], "quota", 4)
    results = [asyncio.run(ledger._consume_search_credit("firecrawl")) for _ in range(3)]
    assert results == [(True, None), (True, None), (False, "firecrawl_allowance_used")]
    assert asyncio.run(ledger._consume_search_credit("tavily")) == (True, None)

    snapshot = asyncio.run(ledger.snapshot())
    assert snapshot["providers"]["firecrawl"]["search"]["used_local"] == 4
    assert snapshot["providers"]["tavily"]["search"]["used_local"] == 1
    assert snapshot["providers"]["firecrawl"]["fetch"]["used_local"] == 0
    assert snapshot["providers"]["tavily"]["search"]["resets_at"] > datetime.now(timezone.utc).isoformat()


def test_a_service_that_says_it_is_spent_is_passed_over_until_it_renews(ledger):
    asyncio.run(ledger._mark_exhausted("tavily"))
    assert asyncio.run(ledger._consume_search_credit("tavily")) == (False, "tavily_exhausted")
    tavily = asyncio.run(ledger.snapshot())["providers"]["tavily"]["search"]
    assert tavily["exhausted_until"] == tavily["resets_at"]
