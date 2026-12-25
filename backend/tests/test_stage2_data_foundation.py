"""Stage 2 data foundation: attachment files follow their rows out, upgrades keep old data, allowances count per service."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from test_memory_v11_api import _create_conversation
from test_secure_erasure import _erase, _files_holding, _marker, _running_app, _save

from app import db, models
from tests.contract_validator import validate_http_response
from app.services import attachments, backups
from app.services.search import SEARCH_POOL_INFO, SearchService, search_service

STORES = ("control.sqlite3", "worldlines/sg/history.sqlite3", "worldlines/sg/memory.sqlite3",
          "worldlines/beta/history.sqlite3", "worldlines/beta/memory.sqlite3")


def _draft(owner: str, conversation: str, text: str) -> dict:
    return asyncio.run(attachments.store(
        "steins_gate", owner, conversation, kind="image", name="../../截图 私密.png", mime="image/png",
        data=text.encode(), thumbnail=f"thumb {text}".encode(),
    ))


def _send_picture(owner: str, conversation: str, text: str, content: str) -> tuple[int, dict]:
    stored = _draft(owner, conversation, text)
    message = asyncio.run(models.save_message(
        owner, "user", content, conversation_id=conversation, attachment_ids=[stored["id"]],
    ))
    return message, {**stored, "delivered": False}


def _tombstones(root: Path) -> list[str]:
    with closing(sqlite3.connect(root / "worldlines/sg/history.sqlite3")) as conn:
        return [row[0] for row in conn.execute("SELECT path FROM pending_file_deletions")]


@pytest.mark.parametrize("action", ["delete", "forget", "truncate"])
def test_erasing_a_message_removes_its_attachment_files(tmp_path, monkeypatch, action):
    owner, marker = f"attach-{action}", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _save(owner, conversation, "kept opener")
        message, stored = _send_picture(owner, conversation, marker, "see the picture")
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
        message, _ = _send_picture(owner, conversation, marker, "see the picture")
        with monkeypatch.context() as held:
            held.setattr(attachments, "_unlink", lambda relative: False)
            response = _erase(client, "delete", owner, conversation, message)
        assert response.status_code in (200, 204), response.text
        assert len(_files_holding(tmp_path, marker)) == 2
        assert len(_tombstones(tmp_path)) == 2

    with _running_app(tmp_path, monkeypatch):
        assert _files_holding(tmp_path, marker) == []
        assert _tombstones(tmp_path) == []


def test_unsent_drafts_and_cut_short_writes_go_after_a_day_and_named_files_stay(tmp_path, monkeypatch):
    owner = "attach-drafts"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, sent = _send_picture(owner, conversation, _marker(), "sent with a picture")
        draft = _draft(owner, conversation, _marker())
        cut_short = tmp_path / "attachments/sg/left-by-a-crash.png.part"
        cut_short.write_bytes(b"half written")
        unknown = tmp_path / "attachments/sg/named-by-a-later-store.png"
        unknown.write_bytes(b"a later message's picture")

        asyncio.run(attachments.sweep_orphans("steins_gate"))
        assert cut_short.exists()
        assert asyncio.run(attachments.for_messages("steins_gate", conversation)) == {message: [sent]}

        old = time.time() - 2 * 86400
        for path in (cut_short, unknown):
            os.utime(path, (old, old))
        later = datetime.now(timezone.utc) + timedelta(days=2)
        asyncio.run(attachments.sweep_orphans("steins_gate", now=later))
        assert not cut_short.exists()
        assert unknown.exists()
        assert not any(draft["id"] in path.name for path in (tmp_path / "attachments/sg").iterdir())
        assert asyncio.run(attachments.for_messages("steins_gate", conversation)) == {message: [sent]}


def test_sweep_orphans_tolerates_concurrent_part_disappearance(tmp_path, monkeypatch):
    owner, marker = "attach-race", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, _ = _send_picture(owner, conversation, marker, "see the picture")
        with monkeypatch.context() as held:
            held.setattr(attachments, "_unlink", lambda relative: False)
            response = _erase(client, "delete", owner, conversation, message)
        assert response.status_code in (200, 204), response.text
        assert len(_files_holding(tmp_path, marker)) == 2
        assert len(_tombstones(tmp_path)) == 2

        old = time.time() - 2 * 86400
        vanishing = tmp_path / "attachments/sg/00-vanishing.png.part"
        stale = tmp_path / "attachments/sg/zz-stale.png.part"
        for path in (vanishing, stale):
            path.write_bytes(b"half written")
            os.utime(path, (old, old))

        real_stat = Path.stat
        vanished = False

        def vanish_before_stat(path: Path, *args, **kwargs):
            nonlocal vanished
            if path.name == vanishing.name and not vanished:
                vanished = True
                path.unlink(missing_ok=True)
            return real_stat(path, *args, **kwargs)

        later = datetime.now(timezone.utc) + timedelta(days=2)
        with monkeypatch.context() as race:
            race.setattr(Path, "stat", vanish_before_stat)
            removed = asyncio.run(attachments.sweep_orphans("steins_gate", now=later))

        assert vanished
        assert removed == 3
        assert not vanishing.exists()
        assert not stale.exists()
        assert _files_holding(tmp_path, marker) == []
        assert _tombstones(tmp_path) == []


def test_a_rename_cut_short_after_the_row_was_saved_is_finished_at_the_next_start(tmp_path, monkeypatch):
    owner = "attach-rename"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        with monkeypatch.context() as crash:
            crash.setattr(attachments.os, "replace", lambda *_: None)
            message, sent = _send_picture(owner, conversation, _marker(), "sent")
        assert not asyncio.run(attachments.for_messages("steins_gate", conversation))[message][0]["available"]

    with _running_app(tmp_path, monkeypatch):
        settled = {**sent, "available": True, "thumbnail": True}
        assert asyncio.run(attachments.for_messages("steins_gate", conversation)) == {message: [settled]}
        assert not list((tmp_path / "attachments/sg").glob("*.part"))


def test_erasing_a_message_whose_rename_was_cut_short_removes_the_unrenamed_file(tmp_path, monkeypatch):
    owner, marker = "attach-erase-part", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        with monkeypatch.context() as crash:
            crash.setattr(attachments.os, "replace", lambda *_: None)
            message, _ = _send_picture(owner, conversation, marker, "sent")
        assert len(_files_holding(tmp_path, marker)) == 2

        unlink = Path.unlink

        def held_part(path, *args, **kwargs):
            if path.name.endswith(".part"):
                raise PermissionError("held open by another program")
            return unlink(path, *args, **kwargs)

        with monkeypatch.context() as held:
            held.setattr(Path, "unlink", held_part)
            response = _erase(client, "delete", owner, conversation, message)
        assert response.status_code in (200, 204), response.text
        assert len(_tombstones(tmp_path)) == 2

    with _running_app(tmp_path, monkeypatch):
        assert _files_holding(tmp_path, marker) == []
        assert _tombstones(tmp_path) == []


def test_rolling_a_restore_back_finds_the_attachments_sent_after_that_backup(tmp_path, monkeypatch):
    owner, marker = "attach-rollback", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _save(owner, conversation, "said before the weekly backup")
        weekly = backups.create_backup("weekly")["id"]
        message, sent = _send_picture(owner, conversation, marker, "sent the next day")
        old = time.time() - 3 * 86400
        for path in (tmp_path / "attachments/sg").iterdir():
            os.utime(path, (old, old))
        assert client.post(f"/api/data/backups/{weekly}/restore").status_code == 200

    with _running_app(tmp_path, monkeypatch) as client:
        assert len(_files_holding(tmp_path / "attachments", marker)) == 2
        rollback = next(b["id"] for b in client.get("/api/data/backups").json() if b["reason"] == "pre-restore")
        assert client.post(f"/api/data/backups/{rollback}/restore").status_code == 200

    with _running_app(tmp_path, monkeypatch):
        assert asyncio.run(attachments.for_messages("steins_gate", conversation)) == {message: [sent]}


def test_a_withdrawn_chip_takes_its_file_and_a_sent_one_stays(tmp_path, monkeypatch):
    owner, marker = "attach-withdraw", _marker()
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, sent = _send_picture(owner, conversation, "kept", "sent")
        draft = _draft(owner, conversation, marker)
        assert asyncio.run(attachments.discard("steins_gate", owner, conversation, draft["id"])) is True
        assert _files_holding(tmp_path, marker) == []
        assert asyncio.run(attachments.discard("steins_gate", owner, conversation, sent["id"])) is False


def test_pre_delivery_history_has_no_assumed_image_receipt(tmp_path, monkeypatch):
    owner = "legacy-attachment"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, sent = _send_picture(owner, conversation, _marker(), "picture")

    with closing(sqlite3.connect(tmp_path / "worldlines/sg/history.sqlite3")) as conn:
        conn.execute("ALTER TABLE attachments DROP COLUMN delivered")

    with _running_app(tmp_path, monkeypatch):
        shown, = asyncio.run(attachments.for_messages("steins_gate", conversation))[message]
        assert shown == {**sent, "delivered": None}


def test_a_file_missing_after_a_restore_reads_as_unavailable(tmp_path, monkeypatch):
    owner = "attach-restore"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        message, sent = _send_picture(owner, conversation, _marker(), "sent")
        for path in (tmp_path / "attachments/sg").iterdir():
            path.unlink()
        shown, = asyncio.run(attachments.for_messages("steins_gate", conversation))[message]
        assert shown == {**sent, "available": False, "thumbnail": False}
        assert asyncio.run(attachments.thumbnail_file("steins_gate", owner, conversation, sent["id"])) is None


def _as_v17(root: Path) -> None:
    """Turn freshly made stores back into what a v0.1 install left on disk."""
    (root / f".migration-v{db.SCHEMA_VERSION}.complete").unlink(missing_ok=True)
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
                conn.executemany("INSERT INTO search_usage(day_utc,tavily_credits) VALUES(?,?)",
                                 [("2026-11-01", 7), (f"{_this_month()}-01", 3), (f"{_this_month()}-02", 2)])
            conn.commit()


def _this_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _versions(root: Path) -> set[str]:
    versions = set()
    for relative in STORES:
        with closing(sqlite3.connect(root / relative)) as conn:
            versions.add(conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0])
    return versions


@pytest.mark.parametrize("kind", ["history", "memory"])
def test_v18_schema_change_rolls_back_with_version_write(tmp_path, monkeypatch, kind):
    with _running_app(tmp_path, monkeypatch):
        pass
    (tmp_path / f".migration-v{db.SCHEMA_VERSION}.complete").unlink()
    path = tmp_path / "worldlines" / "sg" / f"{kind}.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE schema_meta SET value='18' WHERE key='schema_version'")
        if kind == "history":
            conn.execute("DROP TABLE staged_replies")
        else:
            conn.execute("CREATE INDEX upgrade_probe ON conversation_erasure_requests(action)")
        conn.execute("""CREATE TRIGGER stop_upgrade BEFORE UPDATE ON schema_meta
                     WHEN NEW.key='schema_version' AND NEW.value='19'
                     BEGIN SELECT RAISE(ABORT,'version write failed'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="version write failed"):
        asyncio.run(db.init_db())
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone() == ("18",)
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert ("upgrade_probe" in names if kind == "memory" else "staged_replies" not in names)
        conn.execute("DROP TRIGGER stop_upgrade")
    with _running_app(tmp_path, monkeypatch):
        assert _versions(tmp_path) == {str(db.SCHEMA_VERSION)}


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
            pool = client.get("/api/search/settings").json()["providers"]
            assert pool["tavily"]["search"]["used_local"] == pool["tavily"]["fetch"]["used_local"] == 5
            assert pool["firecrawl"]["search"]["used_local"] == 10
            assert all("迁移预留" in pool[provider]["hint"] for provider in ("tavily", "firecrawl"))

    assert [b["reason"] for b in backups.list_backups()] == ["pre-upgrade"]
    with closing(sqlite3.connect(tmp_path / "control.sqlite3")) as conn:
        assert conn.execute("SELECT SUM(tavily_credits) FROM search_usage").fetchone() == (12,)


def _interrupt_upgrade_after_steins_gate(monkeypatch) -> None:
    """Stop the upgrade the way a killed process does: SG stores done, β not started."""
    migrate = db._initialize_sync

    def killed_at_beta(path, schema, kind, worldline="steins_gate"):
        if worldline == "beta":
            raise SystemExit("killed")
        return migrate(path, schema, kind, worldline)

    with monkeypatch.context() as killed:
        killed.setattr(db, "_initialize_sync", killed_at_beta)
        with pytest.raises(SystemExit):
            db._run_migration_locked()
    db.reset_initialization_cache()


def test_an_interrupted_upgrade_keeps_and_reuses_its_first_backup(tmp_path, monkeypatch):
    owner = "upgrade-interrupted"
    with _running_app(tmp_path, monkeypatch) as client:
        conversation = _create_conversation(client, owner, "title")
        _save(owner, conversation, "said before the upgrade")
    _as_v17(tmp_path)

    for _ in range(4):
        _interrupt_upgrade_after_steins_gate(monkeypatch)
        assert _versions(tmp_path) == {"17", str(db.SCHEMA_VERSION)}
    first, = [b for b in backups.list_backups() if b["reason"] == "pre-upgrade"]
    manifest = backups.load_manifest(first["id"])
    assert {item["schema_version"] for item in manifest["files"] if item["path"] in STORES} == {17}

    with _running_app(tmp_path, monkeypatch) as client:
        assert _versions(tmp_path) == {str(db.SCHEMA_VERSION)}
        assert [b["id"] for b in backups.list_backups() if b["reason"] == "pre-upgrade"] == [first["id"]]
        cleared = client.post("/api/data/backups/clear-automatic").json()
        assert first["id"] not in [kept["id"] for kept in cleared["kept"]]


def test_the_backup_an_unfinished_upgrade_needs_cannot_be_deleted_one_by_one(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch):
        pass
    _as_v17(tmp_path)
    migrate = db._initialize_sync

    def beta_fails(path, schema, kind, worldline="steins_gate"):
        if worldline == "beta":
            raise RuntimeError("beta store would not upgrade")
        return migrate(path, schema, kind, worldline)

    monkeypatch.setattr(db, "_initialize_sync", beta_fails)
    with _running_app(tmp_path, monkeypatch) as client:
        first, = [b for b in client.get("/api/data/backups").json() if b["reason"] == "pre-upgrade"]
        kept = client.post("/api/data/backups/clear-automatic").json()["kept"]
        assert {"id": first["id"], "reason": "pending_upgrade"} in kept
        response = client.delete(f"/api/data/backups/{first['id']}")
        assert response.status_code == 409
        validate_http_response("DELETE", "/api/data/backups/{backup_id}", 409, response.json(),
                               content_type=response.headers["content-type"])
        assert first["id"] in [b["id"] for b in client.get("/api/data/backups").json()]


def test_clearing_automatic_backups_reports_what_it_could_not_remove(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch) as client:
        weekly = [backups.create_backup("weekly")["id"] for _ in range(3)]
        manual = backups.create_backup("manual")["id"]
        remove = backups.shutil.rmtree

        def held(path, *args, **kwargs):
            if Path(path).name == weekly[1]:
                raise PermissionError("held open by another program")
            return remove(path, *args, **kwargs)

        monkeypatch.setattr(backups.shutil, "rmtree", held)
        response = client.post("/api/data/backups/clear-automatic")
        assert response.status_code == 200
        validate_http_response("POST", "/api/data/backups/clear-automatic", 200, response.json(),
                               content_type=response.headers["content-type"])
        assert response.json() == {"cleared": 2, "kept": [{"id": manual, "reason": "manual"}],
                                   "failed": [{"id": weekly[1], "reason": "in_use"}]}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch):
        service = SearchService()
        service.minute_limit = 100
        yield service


def test_tavily_and_firecrawl_spend_one_allowance_on_search_and_fetch(ledger, monkeypatch):
    monkeypatch.setitem(SEARCH_POOL_INFO["firecrawl"]["search"], "quota", 5)
    monkeypatch.setitem(SEARCH_POOL_INFO["firecrawl"]["fetch"], "quota", 5)
    assert asyncio.run(ledger._consume_search_credit("firecrawl")) == (True, None)
    assert asyncio.run(ledger._consume_search_credit("firecrawl", "fetch")) == (True, None)
    assert asyncio.run(ledger._consume_search_credit("firecrawl", "fetch")) == (True, None)
    assert asyncio.run(ledger._consume_search_credit("firecrawl")) == (False, "firecrawl_allowance_used")
    assert asyncio.run(ledger._consume_search_credit("firecrawl", "fetch")) == (True, None)
    assert asyncio.run(ledger._consume_search_credit("firecrawl", "fetch")) == (False, "firecrawl_allowance_used")

    firecrawl = asyncio.run(ledger.snapshot())["providers"]["firecrawl"]
    assert firecrawl["shared_allowance"] is True
    assert firecrawl["search"]["used_local"] == firecrawl["fetch"]["used_local"] == 5
    assert asyncio.run(ledger.snapshot())["providers"]["tavily"]["search"]["resets_at"] > datetime.now(
        timezone.utc).isoformat()


def test_a_spent_answer_stops_both_uses_of_a_shared_allowance_only(ledger):
    for provider in ("tavily", "firecrawl"):
        asyncio.run(ledger._mark_exhausted(provider, ledger.configured_key(provider), datetime.now(timezone.utc)))
        assert asyncio.run(ledger._consume_search_credit(provider)) == (False, f"{provider}_exhausted")
        assert asyncio.run(ledger._consume_search_credit(provider, "fetch")) == (False, f"{provider}_exhausted")
        state = asyncio.run(ledger.snapshot())["providers"][provider]
        assert state["search"]["exhausted_until"] == state["fetch"]["exhausted_until"] == state["search"]["resets_at"]

    asyncio.run(ledger._mark_exhausted("tinyfish", "", datetime.now(timezone.utc)))
    assert asyncio.run(ledger._consume_search_credit("tinyfish")) == (False, "tinyfish_exhausted")
    assert asyncio.run(ledger._consume_search_credit("tinyfish", "fetch")) == (True, None)


def _search_via(monkeypatch, statuses: dict[str, list[int]], handler=None) -> list[tuple[str, str]]:
    """Answer each service with the next status in its list; record which key reached it."""
    reached: list[tuple[str, str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        reached.append((host, request.headers["Authorization"].removeprefix("Bearer ")))
        status = statuses[host].pop(0) if statuses[host] else 200
        if host == "api.tavily.com":
            return httpx.Response(status, json={"answer": "found it"})
        return httpx.Response(status, json={"data": {"web": [{"title": "t", "url": "https://example.org", "description": "d"}]}})

    original = httpx.AsyncClient
    transport = httpx.MockTransport(handler or answer)
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: original(*a, **{**k, "transport": transport}))
    monkeypatch.setattr(search_service, "minute_limit", 100)
    for name in ("TAVILY_API_KEY", "FIRECRAWL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return reached


def _run_search(query: str):
    async def run():
        search_service.credentials_changed()
        try:
            return await search_service.search(query)
        finally:
            await search_service.close()
    return asyncio.run(run())


@pytest.mark.parametrize("status", [402, 432, 433])
def test_a_key_from_another_account_is_tried_after_the_old_one_was_spent(tmp_path, monkeypatch, status):
    reached = _search_via(monkeypatch, {"api.tavily.com": [status]})
    with _running_app(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-old-account"})
        assert _run_search("first question").source == "none"
        spent = client.get("/api/search/settings").json()["providers"]["tavily"]
        assert spent["search"]["exhausted_until"] and spent["fetch"]["exhausted_until"]
        assert _run_search("second question").source == "none"
        assert reached == [("api.tavily.com", "tvly-old-account")]

        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-new-account"})
        assert client.get("/api/search/settings").json()["providers"]["tavily"]["search"]["exhausted_until"] is None
        assert _run_search("third question").source == "tavily"
        assert reached[-1] == ("api.tavily.com", "tvly-new-account")
        used = client.get("/api/search/settings").json()["providers"]["tavily"]["search"]["used_local"]
        assert used == 1

        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-old-account"})
        assert _run_search("fourth question").source == "none"
        assert len(reached) == 2


def test_restoring_a_backup_does_not_give_back_spent_searches(tmp_path, monkeypatch):
    _search_via(monkeypatch, {"api.tavily.com": [200, 402]})
    with _running_app(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-key"})
        before = backups.create_backup("weekly")["id"]
        assert _run_search("spent after the backup").source == "tavily"
        assert _run_search("and then refused").source == "none"
        spent = client.get("/api/search/settings").json()["providers"]["tavily"]["search"]
        assert client.post(f"/api/data/backups/{before}/restore").status_code == 200

    with _running_app(tmp_path, monkeypatch) as client:
        restored = client.get("/api/search/settings").json()["providers"]["tavily"]["search"]
        assert restored["used_local"] == spent["used_local"] == 1
        assert restored["exhausted_until"] == spent["exhausted_until"] is not None


def test_free_pool_usage_is_counted_but_never_priced(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch) as client:
        with closing(sqlite3.connect(tmp_path / "control.sqlite3")) as conn:
            conn.executemany(
                "INSERT INTO model_usage(time_utc,category,source,provider_id,model_id,input_tokens,output_tokens,"
                "cached_tokens,reported,purpose,billing_tier) VALUES(?,'chat','search','deepseek','deepseek-flash',"
                "1000,500,0,1,'search',?)",
                [(datetime.now(timezone.utc).isoformat(), tier) for tier in ("free_pool", "free_pool", "paid")],
            )
            conn.commit()
        usage = client.get("/api/data/usage", params={"range": "all", "tz": 0}).json()
        free, paid = sorted(usage["groups"], key=lambda group: group["billing_tier"])
        assert (free["billing_tier"], free["calls"], free["estimated_cost"], free["unestimated_calls"]) == (
            "free_pool", 2, None, 0)
        assert paid["billing_tier"] == "paid" and paid["estimated_cost"] > 0
        assert usage["totals_by_currency"] == {paid["pricing"]["currency"]: paid["estimated_cost"]}


def test_restoring_a_backup_without_the_control_store_keeps_this_period_spent(tmp_path, monkeypatch):
    _search_via(monkeypatch, {"api.tavily.com": []})
    control = tmp_path / "control.sqlite3"
    with _running_app(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-key"})
        assert _run_search("before the snapshot").source == "tavily"
    aside = tmp_path / "control.aside"
    control.rename(aside)
    partial = backups.create_backup("manual")
    assert "control.sqlite3" not in {item["path"] for item in partial["files"]}
    aside.rename(control)

    with _running_app(tmp_path, monkeypatch) as client:
        assert _run_search("after the snapshot").source == "tavily"
        assert client.post(f"/api/data/backups/{partial['id']}/restore").status_code == 200

    with _running_app(tmp_path, monkeypatch) as client:
        assert client.get("/api/search/settings").json()["providers"]["tavily"]["search"]["used_local"] == 2


def test_a_late_refusal_stops_only_the_key_that_sent_it(tmp_path, monkeypatch):
    reached: list[str] = []
    with _running_app(tmp_path, monkeypatch) as client:
        def handler(request: httpx.Request) -> httpx.Response:
            key = request.headers["Authorization"].removeprefix("Bearer ")
            reached.append(key)
            if key == "tvly-old-account":
                client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-new-account"})
                return httpx.Response(432, json={})
            return httpx.Response(200, json={"answer": "found it"})

        _search_via(monkeypatch, {}, handler)
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-old-account"})
        assert _run_search("sent with the old key").source == "none"
        assert client.get("/api/search/settings").json()["providers"]["tavily"]["search"]["exhausted_until"] is None
        assert _run_search("asked with the new key").source == "tavily"
        assert reached == ["tvly-old-account", "tvly-new-account"]


def test_two_spent_keys_both_stay_passed_over(tmp_path, monkeypatch):
    reached = _search_via(monkeypatch, {"api.tavily.com": [402, 402]})
    with _running_app(tmp_path, monkeypatch) as client:
        for key in ("tvly-first", "tvly-second"):
            client.put("/api/search/credential", json={"provider": "tavily", "api_key": key})
            assert _run_search(f"spent {key}").source == "none"
        for key in ("tvly-first", "tvly-second"):
            client.put("/api/search/credential", json={"provider": "tavily", "api_key": key})
            assert _run_search(f"again with {key}").source == "none"
        assert [key for _, key in reached] == ["tvly-first", "tvly-second"]


def test_restoring_a_backup_keeps_every_key_spent_since(tmp_path, monkeypatch):
    reached = _search_via(monkeypatch, {"api.tavily.com": [402, 402]})
    with _running_app(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-first"})
        assert _run_search("spent the first key").source == "none"
        before = backups.create_backup("weekly")["id"]
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-second"})
        assert _run_search("spent the second key").source == "none"
        assert client.post(f"/api/data/backups/{before}/restore").status_code == 200

    with _running_app(tmp_path, monkeypatch):
        assert _run_search("after the restore").source == "none"
        assert [key for _, key in reached] == ["tvly-first", "tvly-second"]


@pytest.mark.parametrize("store, damage", [
    ("control.sqlite3", lambda data: data[:100]),
    ("worldlines/sg/history.sqlite3", lambda data: b"damaged beyond reading"),
])
def test_clearing_automatic_backups_keeps_a_damaged_store_kept_for_rescue(tmp_path, monkeypatch, store, damage):
    with _running_app(tmp_path, monkeypatch):
        good = backups.create_backup("weekly")["id"]
    damaged = tmp_path / store
    damaged.write_bytes(damage(damaged.read_bytes()))
    for suffix in ("-wal", "-shm"):
        Path(str(damaged) + suffix).unlink(missing_ok=True)
    original = damaged.read_bytes()
    with _running_app(tmp_path, monkeypatch) as client:
        assert client.get("/api/data/status").json()["status"] == "corrupt"
        assert client.post(f"/api/data/backups/{good}/restore").status_code == 200

    with _running_app(tmp_path, monkeypatch) as client:
        result = tmp_path / "restore-result.json"
        assert client.get("/api/data/status").json()["status"] == "ok", result.read_text(encoding="utf-8")
        rescue, = tmp_path.glob(f"backups/*-pre-restore/originals/{store}")
        assert rescue.read_bytes() == original
        response = client.post("/api/data/backups/clear-automatic")
        validate_http_response("POST", "/api/data/backups/clear-automatic", 200, response.json(),
                               content_type=response.headers["content-type"])
        assert rescue.read_bytes() == original
        backup_id = rescue.relative_to(tmp_path / "backups").parts[0]
        assert {"id": backup_id, "reason": "rescue"} in response.json()["kept"]


def test_a_refusal_that_arrives_after_the_month_turned_stops_only_the_month_it_was_sent_in(tmp_path, monkeypatch):
    from app.services import search

    class Clock(datetime):
        moment = datetime(2027, 1, 31, 23, 59, 59, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.moment

    def handler(request: httpx.Request) -> httpx.Response:
        Clock.moment = datetime(2027, 2, 1, 0, 0, 1, tzinfo=timezone.utc)
        return httpx.Response(432, json={})

    _search_via(monkeypatch, {}, handler)
    monkeypatch.setattr(search, "datetime", Clock)
    with _running_app(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-key"})
        assert _run_search("asked on the last second of January").source == "none"
        february = client.get("/api/search/settings").json()["providers"]["tavily"]["search"]
        assert february["exhausted_until"] is None


def test_a_search_that_never_reached_the_service_spends_nothing(tmp_path, monkeypatch):
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network is unreachable", request=request)

    _search_via(monkeypatch, {}, offline)
    with _running_app(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "firecrawl", "api_key": "fc-key"})
        assert _run_search("asked while offline").source == "none"
        assert client.get("/api/search/settings").json()["providers"]["firecrawl"]["search"]["used_local"] == 0


def test_a_damaged_restore_request_does_not_stop_backups(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch) as client:
        (tmp_path / "restore-request.json").write_text("{not json", encoding="utf-8")
        assert client.post("/api/data/backups/clear-automatic").status_code == 200
        assert backups.create_backup("weekly")["id"]


def _unreadable_restore_request(monkeypatch, *, after: int = 0) -> None:
    """The restore request is there but cannot be read (held by another program) from read number `after` + 1 on."""
    read = Path.read_text
    seen = {"reads": 0}

    def held(path, *args, **kwargs):
        if Path(path).name == "restore-request.json":
            seen["reads"] += 1
            if seen["reads"] > after:
                raise PermissionError("held open by another program")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", held)


def test_a_backup_scheduled_for_restore_stays_while_the_request_cannot_be_read(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch) as client:
        weekly = backups.create_backup("weekly")["id"]
        assert client.post(f"/api/data/backups/{weekly}/restore").status_code == 200
        with monkeypatch.context() as held:
            _unreadable_restore_request(held)
            single = client.delete(f"/api/data/backups/{weekly}")
            cleared = client.post("/api/data/backups/clear-automatic")
        assert single.status_code == cleared.status_code == 500
        validate_http_response("DELETE", "/api/data/backups/{backup_id}", 500, single.json(),
                               content_type=single.headers["content-type"])
        validate_http_response("POST", "/api/data/backups/clear-automatic", 500, cleared.json(),
                               content_type=cleared.headers["content-type"])
        assert weekly in [b["id"] for b in client.get("/api/data/backups").json()]


def test_a_restore_keeps_its_target_when_the_request_cannot_be_read_while_it_runs(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch) as client:
        oldest = backups.create_backup("pre-restore")["id"]
        backups.create_backup("pre-restore")
        backups.create_backup("pre-restore")
        assert client.post(f"/api/data/backups/{oldest}/restore").status_code == 200

    with monkeypatch.context() as held:
        _unreadable_restore_request(held, after=1)
        with _running_app(tmp_path, monkeypatch) as client:
            status = client.get("/api/data/status").json()
    assert status["status"] == "ok"
    assert (tmp_path / "backups" / oldest).is_dir()


def test_a_key_swapped_while_a_search_waits_for_its_allowance_does_not_send_the_spent_one(tmp_path, monkeypatch):
    from app.services import search

    reached = _search_via(monkeypatch, {"api.tavily.com": [402]})
    with _running_app(tmp_path, monkeypatch) as client:
        client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-spent"})
        assert _run_search("spends the first key").source == "none"
        opening = search.get_db
        swap = ["tvly-fresh"]

        async def swapped_while_opening(*args, **kwargs):
            if swap:
                client.put("/api/search/credential", json={"provider": "tavily", "api_key": swap.pop()})
            return await opening(*args, **kwargs)

        monkeypatch.setattr(search, "get_db", swapped_while_opening)
        assert _run_search("taken with the spent key").source == "none"
        assert [key for _, key in reached] == ["tvly-spent"]
        assert _run_search("asked with the fresh key").source == "tavily"
        assert [key for _, key in reached] == ["tvly-spent", "tvly-fresh"]


def test_a_stopped_app_leaves_no_store_open_for_a_restore_to_move(tmp_path, monkeypatch):
    import gc

    gc.disable()
    try:
        with _running_app(tmp_path, monkeypatch) as client:
            assert client.get("/api/data/status").json()["status"] == "ok"
        if os.path.isdir("/proc/self/fd"):
            held = sorted({os.readlink(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd")
                           if os.path.lexists(f"/proc/self/fd/{fd}")
                           and str(tmp_path) in os.readlink(f"/proc/self/fd/{fd}")})
            assert held == []
        for store in ("control.sqlite3", "diagnostics.sqlite3", *STORES):
            path = tmp_path / store
            if path.exists():
                path.rename(path.with_name(path.name + ".moved"))
    finally:
        gc.enable()
