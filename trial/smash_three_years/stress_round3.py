"""Round 3 escalated stress suite for AMADEUS on claude/long-run-base.

Usage:
    python trial/smash_three_years/stress_round3.py --seed 73603

Runs 6 isolated, offline subprocess stress scenarios under /tmp/:
  1. Interrupted restore & restore-journal recovery
  2. Corrupt / partial / truncated backup manifest & missing/tampered backup files
  3. Conversation truncation & reply regeneration raw-byte erasure (with attachments & next-turn payload)
  4. Corrupt / missing attachment file on disk while DB row exists
  5. 3-year library full backup, restore, bulk-delete (50 convs), and offline trial/talk.py roundtrip
  6. data_location relocation failure / read-only or non-empty target recovery
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any
import uuid

ROOT = Path(__file__).resolve().parents[2]
BLANK_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAD0lEQVR42mP4jwMwDC0JALoev0GJ6La7AAAAAElFTkSuQmCC"
)


class _SimulatedCrash(BaseException):
    """Bypass `except Exception:` in apply_pending_restore to simulate hard process kill mid-swap."""


def _setup_env(data_dir: Path) -> None:
    os.environ["AMADEUS_DATA_DIR"] = str(data_dir.resolve())
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ["AMADEUS_CREDENTIAL_BACKEND"] = "memory"
    backend = str((ROOT / "backend").resolve())
    if backend not in sys.path:
        sys.path.insert(0, backend)


def _sqlite_integrity_check(root: Path, *, exclude_prefixes: tuple[str, ...] = ()) -> dict[str, str]:
    out: dict[str, str] = {}
    for db_file in sorted(root.rglob("*.sqlite3")):
        rel = str(db_file.relative_to(root))
        if any(rel.startswith(prefix) for prefix in exclude_prefixes):
            continue
        conn = sqlite3.connect(str(db_file))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            out[rel] = row[0] if row else "unknown"
        except sqlite3.DatabaseError as exc:
            out[rel] = f"error: {exc}"
        finally:
            conn.close()
    return out


def _db_files_contain_token(root: Path, token: str, *, include_backups: bool = False) -> list[str]:
    needle = token.encode("utf-8")
    hits: list[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if not include_backups and rel.parts and rel.parts[0] == "backups":
            continue
        if p.name.endswith((".sqlite3", ".sqlite3-wal", ".sqlite3-shm")):
            try:
                if needle in p.read_bytes():
                    hits.append(str(rel))
            except OSError:
                continue
    return hits


def _sql_tables_contain_token(db_path: Path, token: str) -> list[str]:
    if not db_path.exists():
        return []
    hits: list[str] = []
    conn = sqlite3.connect(str(db_path))
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for table in tables:
            try:
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
            except sqlite3.DatabaseError:
                continue
            for col in cols:
                try:
                    row = conn.execute(
                        f'SELECT 1 FROM "{table}" WHERE CAST("{col}" AS TEXT) LIKE ? LIMIT 1',
                        (f"%{token}%",),
                    ).fetchone()
                    if row is not None:
                        hits.append(f"{table}.{col}")
                except sqlite3.DatabaseError:
                    continue
    finally:
        conn.close()
    return hits


async def _insert_msg(
    session_id: str,
    cid: str,
    role: str,
    content: str,
    at: datetime,
    translation: str | None = None,
) -> int:
    from app.db import get_db

    ts = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    db = await get_db("steins_gate", "history")
    try:
        cur = await db.execute(
            """INSERT INTO messages(session_id, conversation_id, role, content, translation, created_at)
               VALUES(?, ?, ?, ?, ?, ?)""",
            (session_id, cid, role, content, translation, ts),
        )
        mid = int(cur.lastrowid)
        await db.execute("UPDATE conversations SET updated_at=?, last_active_at=? WHERE id=?", (ts, ts, cid))
        await db.commit()
        return mid
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# Case 1: Interrupted restore & restore-journal recovery
# ---------------------------------------------------------------------------

async def case1_interrupted_restore_journal(seed: int, data_dir: Path) -> dict[str, Any]:
    from app import db as app_db
    from app.services import backups, data_startup
    from app.services.conversations import conversation_service

    await app_db.init_db()
    owner = f"r3-c1-{seed}"
    now = datetime(2026, 6, 15, 10, 0, 0, tzinfo=timezone.utc)
    tok_a = f"journal-alpha-{seed}"
    tok_b = f"journal-beta-{seed}"

    rec_a = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="data-A",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    await _insert_msg(owner, str(rec_a["id"]), "user", f"记录A {tok_a}", now)
    await _insert_msg(owner, str(rec_a["id"]), "assistant", "[EMO:neutral] 了解よ。", now + timedelta(seconds=5))

    backup_a = backups.create_backup("manual")

    rec_b = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="data-B",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    await _insert_msg(owner, str(rec_b["id"]), "user", f"记录B {tok_b}", now + timedelta(minutes=5))
    await _insert_msg(owner, str(rec_b["id"]), "assistant", "[EMO:neutral] 新しい話ね。", now + timedelta(minutes=5, seconds=5))

    # Schedule restore to backup A, then simulate hard crash mid-_restore_files
    # after originals are moved and partial/corrupted target bytes are written.
    backups.schedule_restore(backup_a["id"])
    orig_restore_files = backups._restore_files

    def crashing_restore_files(manifest: dict, source: Path) -> None:
        first = manifest["files"][0]
        target = backups._local(backups._root(), first["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        # Write truncated/partial bytes to simulate mid-write crash.
        target.write_bytes(b"SQLite format 3\x00PARTIAL_CRASH_BYTES")
        raise _SimulatedCrash("simulated power loss mid-restore")

    crashed = False
    backups._restore_files = crashing_restore_files
    try:
        try:
            backups.apply_pending_restore()
        except _SimulatedCrash:
            crashed = True
    finally:
        backups._restore_files = orig_restore_files

    req_path = data_dir / "restore-request.json"
    journal_left_applying = (
        req_path.exists()
        and json.loads(req_path.read_text(encoding="utf-8")).get("phase") == "applying"
    )

    # Simulate process restart: data_startup.initialize() should roll back cleanly to data B.
    app_db.reset_initialization_cache()
    avail_after_crash, _ = await data_startup.initialize()
    status_after_crash = data_startup.current_status()
    journal_cleared_after_recovery = not req_path.exists()

    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    tok_a_after_rollback = bool(_sql_tables_contain_token(hdb_path, tok_a))
    tok_b_after_rollback = bool(_sql_tables_contain_token(hdb_path, tok_b))
    integrity_after_rollback = _sqlite_integrity_check(data_dir)

    # Now re-schedule and cleanly complete restore to backup A.
    backups.schedule_restore(backup_a["id"])
    app_db.reset_initialization_cache()
    avail_after_restore, _ = await data_startup.initialize()
    status_after_restore = data_startup.current_status()

    tok_a_after_restore = bool(_sql_tables_contain_token(hdb_path, tok_a))
    tok_b_after_restore = bool(_sql_tables_contain_token(hdb_path, tok_b))
    integrity_after_restore = _sqlite_integrity_check(data_dir)

    passed = (
        crashed
        and journal_left_applying
        and avail_after_crash
        and status_after_crash.get("status") == "restore_failed"
        and journal_cleared_after_recovery
        and tok_a_after_rollback
        and tok_b_after_rollback
        and all(v == "ok" for v in integrity_after_rollback.values())
        and avail_after_restore
        and status_after_restore.get("status") == "ok"
        and tok_a_after_restore
        and not tok_b_after_restore
        and all(v == "ok" for v in integrity_after_restore.values())
    )
    return {
        "case": 1,
        "name": "interrupted_restore_and_journal_recovery",
        "passed": passed,
        "crashed": crashed,
        "journal_left_applying": journal_left_applying,
        "avail_after_crash": avail_after_crash,
        "status_after_crash": status_after_crash,
        "journal_cleared_after_recovery": journal_cleared_after_recovery,
        "tok_a_after_rollback": tok_a_after_rollback,
        "tok_b_after_rollback": tok_b_after_rollback,
        "avail_after_restore": avail_after_restore,
        "status_after_restore": status_after_restore,
        "tok_a_after_restore": tok_a_after_restore,
        "tok_b_after_restore": tok_b_after_restore,
        "integrity_after_rollback": integrity_after_rollback,
        "integrity_after_restore": integrity_after_restore,
    }


# ---------------------------------------------------------------------------
# Case 2: Corrupt / partial / truncated backup manifest & missing backup files
# ---------------------------------------------------------------------------

async def case2_corrupt_backups(seed: int, data_dir: Path) -> dict[str, Any]:
    from app import db as app_db
    from app.services import backups
    from app.services.conversations import conversation_service

    await app_db.init_db()
    owner = f"r3-c2-{seed}"
    now = datetime(2026, 6, 15, 11, 0, 0, tzinfo=timezone.utc)
    tok_v1 = f"backup-valid-v1-{seed}"
    tok_v2 = f"backup-valid-v2-{seed}"

    rec1 = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="valid-v1",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    await _insert_msg(owner, str(rec1["id"]), "user", f"备份一 {tok_v1}", now)
    b1 = backups.create_backup("manual")

    rec2 = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="valid-v2",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    await _insert_msg(owner, str(rec2["id"]), "user", f"备份二 {tok_v2}", now + timedelta(minutes=2))
    b2 = backups.create_backup("manual")

    backups_dir = data_dir / "backups"

    # 1. Partial .tmp-* staging directory
    tmp_staging = backups_dir / f".tmp-crash-{seed}"
    tmp_staging.mkdir(parents=True, exist_ok=True)
    (tmp_staging / "manifest.json").write_text('{"format": 1, "partial":', encoding="utf-8")

    # 2. Truncated/corrupt manifest.json in a valid-ID directory
    id_truncated = "20260101T000001000000Z-manual"
    dir_truncated = backups_dir / id_truncated
    dir_truncated.mkdir(parents=True, exist_ok=True)
    (dir_truncated / "manifest.json").write_text('{"format": 1, "id": "20260101T000001', encoding="utf-8")

    # 3. Tampered SQLite file (checksum mismatch)
    id_tampered = "20260101T000002000000Z-manual"
    dir_tampered = backups_dir / id_tampered
    shutil.copytree(backups_dir / b1["id"], dir_tampered)
    m_tamp = json.loads((dir_tampered / "manifest.json").read_text(encoding="utf-8"))
    m_tamp["id"] = id_tampered
    (dir_tampered / "manifest.json").write_text(json.dumps(m_tamp), encoding="utf-8")
    tamp_hist = dir_tampered / "worldlines" / "sg" / "history.sqlite3"
    raw = bytearray(tamp_hist.read_bytes())
    raw[-1] ^= 0xFF
    tamp_hist.write_bytes(bytes(raw))

    # 4. Missing SQLite file
    id_missing = "20260101T000003000000Z-manual"
    dir_missing = backups_dir / id_missing
    shutil.copytree(backups_dir / b1["id"], dir_missing)
    m_miss = json.loads((dir_missing / "manifest.json").read_text(encoding="utf-8"))
    m_miss["id"] = id_missing
    (dir_missing / "manifest.json").write_text(json.dumps(m_miss), encoding="utf-8")
    (dir_missing / "worldlines" / "sg" / "history.sqlite3").unlink()

    listed = backups.list_backups()
    by_id = {item["id"]: item for item in listed}

    valid_ok = (
        by_id.get(b1["id"], {}).get("can_restore") is True
        and by_id.get(b2["id"], {}).get("can_restore") is True
    )
    corrupt_marked_false = (
        by_id.get(id_truncated, {}).get("can_restore") is False
        and by_id.get(id_tampered, {}).get("can_restore") is False
        and by_id.get(id_missing, {}).get("can_restore") is False
    )
    tmp_skipped = f".tmp-crash-{seed}" not in by_id

    # cleanup_staging should remove .tmp-* without harming valid backups
    backups.cleanup_staging()
    tmp_cleaned = not tmp_staging.exists()

    # create_backup should still succeed with corrupt siblings present
    b3 = backups.create_backup("manual")
    b3_ok = bool(b3.get("id"))

    # Mutate DB, then restore valid b1 cleanly
    tok_v3 = f"backup-post-corrupt-{seed}"
    rec3 = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="post-corrupt",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    await _insert_msg(owner, str(rec3["id"]), "user", f"突变 {tok_v3}", now + timedelta(minutes=10))

    backups.schedule_restore(b1["id"])
    restore_err = backups.apply_pending_restore()
    app_db.reset_initialization_cache()
    await app_db.init_db()

    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    v1_present = bool(_sql_tables_contain_token(hdb_path, tok_v1))
    v3_gone = not bool(_sql_tables_contain_token(hdb_path, tok_v3))
    integrity = _sqlite_integrity_check(
        data_dir,
        exclude_prefixes=(f"backups/{id_tampered}/",),
    )

    passed = (
        valid_ok
        and corrupt_marked_false
        and tmp_skipped
        and tmp_cleaned
        and b3_ok
        and restore_err is None
        and v1_present
        and v3_gone
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 2,
        "name": "corrupt_partial_truncated_backups_handling",
        "passed": passed,
        "listed_count": len(listed),
        "valid_ok": valid_ok,
        "corrupt_marked_false": corrupt_marked_false,
        "tmp_skipped": tmp_skipped,
        "tmp_cleaned": tmp_cleaned,
        "b3_ok": b3_ok,
        "restore_err": restore_err,
        "v1_present": v1_present,
        "v3_gone": v3_gone,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 3: Truncation & Regeneration raw-byte erasure + next-turn payload
# ---------------------------------------------------------------------------

async def case3_truncate_and_regenerate_erasure(seed: int, data_dir: Path) -> dict[str, Any]:
    import httpx

    sent_payloads: list[dict[str, Any]] = []
    next_reply_text = "[EMO:neutral] 了解したわ。"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        parts = [
            {"choices": [{"delta": {"content": next_reply_text}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}},
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join(f"data: {json.dumps(p, ensure_ascii=False)}\n\n" for p in parts) + "data: [DONE]\n\n",
        )

    plain_client = httpx.AsyncClient

    class CapturingClient(plain_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(mock_handler)
            super().__init__(*args, **kwargs)

        @asynccontextmanager
        async def stream(self, method, url, **kwargs):
            if kwargs.get("json") is not None:
                sent_payloads.append(kwargs["json"])
            async with super().stream(method, url, **kwargs) as resp:
                yield resp

    httpx.AsyncClient = CapturingClient

    from app import db as app_db, models
    from app.db import get_db, init_db
    from app.services import attachments, old_chats
    from app.services.chat_turn_queue import ChatTurn, Replacement
    from app.services.conversation_erasure import request_erasure
    from app.services.conversation_slots import SlotEntry, registry
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope
    from app.services.provider_runtime import deepseek_service
    from app.services.turn_pipeline.processor import processor_loop
    from app.services.turn_pipeline.session_state import SessionState

    async def untranslated(*_args, **_kwargs):
        return "（略）"

    type(deepseek_service).translate_to_zh = staticmethod(untranslated)
    type(conversation_service).schedule_auto_title = staticmethod(
        lambda *_a, **_k: asyncio.get_running_loop().create_task(asyncio.sleep(0))
    )

    await init_db()
    owner = f"r3-c3-{seed}"
    now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)

    tok_kept = "velvet-turbine-901"
    tok_trunc = "cobalt-prism-902"
    tok_regen = "amber-kiln-903"
    tok_regen_new = "quartz-anvil-904"

    rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="truncate-regen-test",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid = str(rec["id"])

    # Turn 1 (kept) + attachment
    m1_user = await _insert_msg(owner, cid, "user", f"第一轮保留消息 {tok_kept}", now)
    att_kept = await attachments.store(
        "steins_gate", owner, cid, kind="image", name="kept.png", mime="image/png",
        data=BLANK_PNG, thumbnail=BLANK_PNG,
    )
    m1_asst = await _insert_msg(owner, cid, "assistant", "[EMO:neutral] 第一轮回复收到。", now + timedelta(seconds=5))

    # Turn 2 (assistant regenerated first, then whole turn truncated) + attachment
    m2_user = await _insert_msg(owner, cid, "user", f"第二轮待截断消息 {tok_trunc}", now + timedelta(minutes=1))
    att_trunc = await attachments.store(
        "steins_gate", owner, cid, kind="file", name="secret.txt", mime="text/plain",
        data=f"附件内容包含 {tok_trunc}".encode("utf-8"), chars=24,
    )
    m2_asst = await _insert_msg(
        owner, cid, "assistant", f"[EMO:neutral] 第二轮旧回复 {tok_regen}", now + timedelta(minutes=1, seconds=5)
    )

    # Bind attachments to their messages & set a working summary mentioning both tok_regen & tok_trunc
    hdb = await get_db("steins_gate", "history")
    try:
        await hdb.execute("UPDATE attachments SET message_id=?, delivered=1 WHERE id=?", (m1_user, att_kept["id"]))
        await hdb.execute("UPDATE attachments SET message_id=? WHERE id=?", (m2_user, att_trunc["id"]))
        await hdb.commit()
    finally:
        await hdb.close()
    await models.save_memory_summary(
        owner,
        f"讨论了 {tok_kept}、{tok_trunc} 和 {tok_regen}",
        "steins_gate",
        cid,
        through_message_id=m2_asst,
    )

    # --- (b) Regenerate Turn 2 assistant reply through real processor_loop + commit_replacement ---
    next_reply_text = f"[EMO:neutral] 重新生成的回复 {tok_regen_new}"
    epoch = await models.get_conversation_content_epoch(owner, "steins_gate", cid)
    target = Replacement(
        user_id=m2_user,
        reply_id=m2_asst,
        content_epoch=epoch,
        provider_id="deepseek",
        model_id="deepseek-flash",
        attachments=(att_trunc["id"],),
        had_reply=True,
    )

    outbox: asyncio.Queue = asyncio.Queue()

    class _DummyQueue:
        def finish(self, _turn):
            pass

    chat_turn = ChatTurn(
        str(uuid.uuid4()), "owner-c3", "steins_gate", "self", cid,
        f"第二轮待截断消息 {tok_trunc}", outbox, queued=False, revision=1,
        reasoning_effort="high", replacement=target, queue=_DummyQueue(),
    )
    state = SessionState(owner)
    state.worldline, state.identity_mode, state.enable_tts = "steins_gate", "self", False
    state.provider_id, state.model, state.reasoning_effort = "deepseek", "deepseek-flash", "high"
    state.api_key = "no-key"
    state.conversation_id = cid
    state.content_epoch = epoch
    state.current_epoch = state.revision = 1
    rows = await models.get_messages_after(owner, "steins_gate", cid, 0)
    state.history = rows[:-1]
    state.turn = chat_turn
    slot = registry.slot("steins_gate", owner, cid)
    entry = SlotEntry(slot=slot, kind="chat", connection_id="owner-c3", state=state)
    slot.turns.add(entry)
    state.slot_entry = entry
    try:
        await processor_loop(state, chat_turn.content, chat_turn, state.current_epoch, attachment_ids=target.attachments)
    finally:
        entry.release()

    # Probe next turn payload after regeneration
    sent_payloads.clear()
    next_reply_text = "[EMO:neutral] 好的，继续。"
    state_after_regen = SessionState(owner)
    state_after_regen.worldline, state_after_regen.identity_mode, state_after_regen.enable_tts = "steins_gate", "self", False
    state_after_regen.provider_id, state_after_regen.model, state_after_regen.reasoning_effort = "deepseek", "deepseek-flash", "high"
    state_after_regen.api_key = "no-key"
    state_after_regen.conversation_id = cid
    await state_after_regen.reload_history()
    state_after_regen.append_message({"role": "user", "content": "再生后探针消息", "id": None})
    frames_regen: asyncio.Queue = asyncio.Queue()
    await processor_loop(state_after_regen, "再生后探针消息", frames_regen, state_after_regen.current_epoch)
    regen_next_payload_str = json.dumps(sent_payloads, ensure_ascii=False)

    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    mdb_path = Path(app_db._resolve_path("steins_gate", "memory"))
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")

    regen_sql_hits = _sql_tables_contain_token(hdb_path, tok_regen) + _sql_tables_contain_token(mdb_path, tok_regen)
    regen_raw_hits = _db_files_contain_token(data_dir, tok_regen)
    regen_search_hits = await conversation_service.list_for_session(owner, "steins_gate", query=tok_regen)
    regen_old_chats = await old_chats.find(scope, old_chats.parse({"words": [tok_regen]}), conversation_id=cid, in_view_from=None)
    regen_in_payload = tok_regen in regen_next_payload_str

    # Check working_summary after regeneration
    ws_after_regen = await models.get_latest_summary(owner, "steins_gate", cid)
    hdb = await get_db("steins_gate", "history")
    try:
        last_id_before_trunc = (
            await (await hdb.execute("SELECT MAX(id) FROM messages WHERE conversation_id=?", (cid,))).fetchone()
        )[0]
    finally:
        await hdb.close()
    regen_in_ws = tok_regen in ws_after_regen

    # --- (a) Truncate conversation from Turn 2 user message onward ---
    await request_erasure(
        session_id=owner,
        identity_mode="self",
        worldline="steins_gate",
        conversation_id=cid,
        action="forget",
        forget_long_term=True,
        cutoff=(m2_user, int(last_id_before_trunc)),
    )
    await attachments.sweep_pending_deletions("steins_gate")

    # Probe next turn payload after truncation
    sent_payloads.clear()
    next_reply_text = "[EMO:neutral] 截断后正常。"
    state_after_trunc = SessionState(owner)
    state_after_trunc.worldline, state_after_trunc.identity_mode, state_after_trunc.enable_tts = "steins_gate", "self", False
    state_after_trunc.provider_id, state_after_trunc.model, state_after_trunc.reasoning_effort = "deepseek", "deepseek-flash", "high"
    state_after_trunc.api_key = "no-key"
    state_after_trunc.conversation_id = cid
    await state_after_trunc.reload_history()
    state_after_trunc.append_message({"role": "user", "content": "截断后探针消息", "id": None})
    frames_trunc: asyncio.Queue = asyncio.Queue()
    await processor_loop(state_after_trunc, "截断后探针消息", frames_trunc, state_after_trunc.current_epoch)
    trunc_next_payload_str = json.dumps(sent_payloads, ensure_ascii=False)

    trunc_sql_hits = _sql_tables_contain_token(hdb_path, tok_trunc) + _sql_tables_contain_token(mdb_path, tok_trunc)
    trunc_raw_hits = _db_files_contain_token(data_dir, tok_trunc)
    trunc_search_hits = await conversation_service.list_for_session(owner, "steins_gate", query=tok_trunc)
    trunc_old_chats = await old_chats.find(scope, old_chats.parse({"words": [tok_trunc]}), conversation_id=cid, in_view_from=None)
    trunc_in_payload = tok_trunc in trunc_next_payload_str

    # Also verify regenerated token from Turn 2 was erased by truncation
    regen_new_raw_hits = _db_files_contain_token(data_dir, tok_regen_new)

    # Check kept message and working_summary after truncation
    ws_after_trunc = await models.get_latest_summary(owner, "steins_gate", cid)
    hdb = await get_db("steins_gate", "history")
    try:
        kept_rows = await (await hdb.execute("SELECT content FROM messages WHERE conversation_id=?", (cid,))).fetchall()
    finally:
        await hdb.close()
    trunc_in_ws = tok_trunc in ws_after_trunc
    kept_intact = any(tok_kept in str(r[0]) for r in kept_rows) and (tok_kept in trunc_next_payload_str)

    integrity = _sqlite_integrity_check(data_dir)
    regen_clean = (
        not regen_sql_hits
        and not regen_raw_hits
        and not regen_search_hits
        and not regen_old_chats
        and not regen_in_ws
        and not regen_in_payload
    )
    trunc_clean = (
        not trunc_sql_hits
        and not trunc_raw_hits
        and not regen_new_raw_hits
        and not trunc_search_hits
        and not trunc_old_chats
        and not trunc_in_ws
        and not trunc_in_payload
    )
    passed = regen_clean and trunc_clean and kept_intact and all(v == "ok" for v in integrity.values())
    return {
        "case": 3,
        "name": "truncate_and_regenerate_raw_byte_erasure",
        "passed": passed,
        "single_message_delete_supported": False,
        "regenerate": {
            "clean": regen_clean,
            "sql_hits": regen_sql_hits,
            "raw_db_hits": regen_raw_hits,
            "search_hits": len(regen_search_hits),
            "old_chats_hits": len(regen_old_chats),
            "in_working_summary": regen_in_ws,
            "in_next_payload": regen_in_payload,
        },
        "truncate": {
            "clean": trunc_clean,
            "sql_hits": trunc_sql_hits,
            "raw_db_hits": trunc_raw_hits,
            "regen_new_raw_hits": regen_new_raw_hits,
            "search_hits": len(trunc_search_hits),
            "old_chats_hits": len(trunc_old_chats),
            "in_working_summary": trunc_in_ws,
            "in_next_payload": trunc_in_payload,
        },
        "kept_intact": kept_intact,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 4: Corrupt / missing attachment file on disk while DB row exists
# ---------------------------------------------------------------------------

async def case4_corrupt_missing_attachments(seed: int, data_dir: Path) -> dict[str, Any]:
    from app.db import get_db, init_db
    from app.services import attachments, backups
    from app.services.conversations import conversation_service
    from app.services.turn_pipeline.session_state import SessionState

    await init_db()
    owner = f"r3-c4-{seed}"
    now = datetime(2026, 6, 15, 13, 0, 0, tzinfo=timezone.utc)

    rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="corrupt-attachments",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid = str(rec["id"])
    m1 = await _insert_msg(owner, cid, "user", "带图和文件的消息", now)
    await _insert_msg(owner, cid, "assistant", "[EMO:neutral] 見たわ。", now + timedelta(seconds=5))

    att_missing = await attachments.store(
        "steins_gate", owner, cid, kind="image", name="missing.png", mime="image/png",
        data=BLANK_PNG, thumbnail=BLANK_PNG,
    )
    att_zero = await attachments.store(
        "steins_gate", owner, cid, kind="file", name="zeroed.txt", mime="text/plain",
        data=b"hello attachment content", chars=24,
    )

    hdb = await get_db("steins_gate", "history")
    try:
        await hdb.execute("UPDATE attachments SET message_id=?, delivered=1 WHERE id=?", (m1, att_missing["id"]))
        await hdb.execute("UPDATE attachments SET message_id=? WHERE id=?", (m1, att_zero["id"]))
        await hdb.commit()
        rows = await (
            await hdb.execute("SELECT id, file_path, thumbnail_path FROM attachments WHERE conversation_id=?", (cid,))
        ).fetchall()
    finally:
        await hdb.close()

    by_id = {str(r[0]): (str(r[1]), r[2]) for r in rows}
    # 1. Delete missing.png and its thumbnail on disk
    (data_dir / by_id[att_missing["id"]][0]).unlink()
    if by_id[att_missing["id"]][1]:
        (data_dir / str(by_id[att_missing["id"]][1])).unlink()
    # 2. Truncate zeroed.txt to 0 bytes
    (data_dir / by_id[att_zero["id"]][0]).write_bytes(b"")

    errors: list[str] = []

    # Step 1: Load conversation & attachment metadata
    loaded_ok = False
    missing_marked_unavailable = False
    try:
        state = SessionState(owner)
        state.worldline, state.identity_mode, state.conversation_id = "steins_gate", "self", cid
        await state.reload_history()
        grouped = await attachments.for_messages("steins_gate", cid)
        descs = {d["id"]: d for d in grouped.get(m1, [])}
        missing_marked_unavailable = descs.get(att_missing["id"], {}).get("available") is False
        raw_map = await attachments.raw_for_messages("steins_gate", cid, [m1])
        for row in raw_map.get(m1, []):
            _ = attachments.read_bytes(row["file_path"])
            if row["mime"] == "text/plain":
                _ = attachments.read_text(row)
        loaded_ok = True
    except Exception as exc:
        errors.append(f"load: {type(exc).__name__}: {exc}")

    # Step 2: sweep_orphans
    sweep_ok = False
    try:
        await attachments.sweep_orphans("steins_gate")
        sweep_ok = True
    except Exception as exc:
        errors.append(f"sweep_orphans: {type(exc).__name__}: {exc}")

    # Step 3: create_backup
    backup_ok = False
    backup_detail: Any = None
    try:
        manifest = backups.create_backup("manual")
        backup_ok = bool(manifest.get("id"))
        backup_detail = {"id": manifest.get("id"), "attachments": manifest.get("attachments")}
    except Exception as exc:
        errors.append(f"create_backup: {type(exc).__name__}: {exc}")

    # Step 4: delete conversation + sweep pending deletions
    delete_ok = False
    try:
        await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
        await attachments.sweep_pending_deletions("steins_gate")
        delete_ok = True
    except Exception as exc:
        errors.append(f"delete: {type(exc).__name__}: {exc}")

    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        loaded_ok
        and missing_marked_unavailable
        and sweep_ok
        and backup_ok
        and delete_ok
        and not errors
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 4,
        "name": "corrupt_missing_attachment_file_resilience",
        "passed": passed,
        "loaded_ok": loaded_ok,
        "missing_marked_unavailable": missing_marked_unavailable,
        "sweep_ok": sweep_ok,
        "backup_ok": backup_ok,
        "backup_detail": backup_detail,
        "delete_ok": delete_ok,
        "errors": errors,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 5: 3-year library full backup, restore, bulk-delete (50 convs), talk.py
# ---------------------------------------------------------------------------

async def case5_3yr_backup_restore_bulk_delete_talk(seed: int, data_dir: Path) -> dict[str, Any]:
    # 1. Generate 3-year library via trial/world.py --days 1095 --seed <seed>
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(ROOT / "trial" / "world.py"), str(data_dir), "--days", "1095", "--seed", str(seed)],
        capture_output=True,
        text=True,
        check=True,
    )
    gen_s = time.perf_counter() - t0
    world_meta = json.loads(proc.stdout.strip().splitlines()[-1])

    from app import db as app_db
    from app.services import backups, old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope

    await app_db.init_db()
    owner = "trial"

    # Inject unique distinctive tokens into 50 to-be-deleted conversations and 10 kept sample conversations
    hdb = await app_db.get_db("steins_gate", "history")
    try:
        rows = await (
            await hdb.execute(
                "SELECT id FROM conversations WHERE session_id=? ORDER BY created_at ASC LIMIT 60",
                (owner,),
            )
        ).fetchall()
        all_60 = [str(r[0]) for r in rows]
        del_cids = all_60[:50]
        kept_cids = all_60[50:60]

        del_tokens: dict[str, str] = {}
        kept_tokens: dict[str, str] = {}
        for idx, cid in enumerate(del_cids):
            tok = f"r3-3yr-del-{seed}-{idx:02d}"
            del_tokens[cid] = tok
            await hdb.execute(
                """UPDATE messages SET content = content || ' ' || ?
                   WHERE id = (SELECT id FROM messages WHERE conversation_id=? AND role='user' ORDER BY id ASC LIMIT 1)""",
                (tok, cid),
            )
        for idx, cid in enumerate(kept_cids):
            tok = f"r3-3yr-kept-{seed}-{idx:02d}"
            kept_tokens[cid] = tok
            await hdb.execute(
                """UPDATE messages SET content = content || ' ' || ?
                   WHERE id = (SELECT id FROM messages WHERE conversation_id=? AND role='user' ORDER BY id ASC LIMIT 1)""",
                (tok, cid),
            )
        await hdb.commit()
    finally:
        await hdb.close()

    # 2. Measure full 3-year create_backup timing
    t0 = time.perf_counter()
    b_full = backups.create_backup("manual")
    backup_3yr_ms = (time.perf_counter() - t0) * 1000.0
    backup_3yr_bytes = sum(int(f["size"]) for f in b_full["files"])

    # 3. Run offline trial/talk.py BEFORE bulk-delete (NEVER --real)
    talk_before = subprocess.run(
        [sys.executable, str(ROOT / "trial" / "talk.py"), str(data_dir), "在干嘛"],
        capture_output=True,
        text=True,
        check=False,
    )
    talk_before_ok = talk_before.returncode == 0 and "她：" in talk_before.stdout

    # 4. Delete 50 conversations
    t0 = time.perf_counter()
    for cid in del_cids:
        await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
    bulk_delete_50_ms = (time.perf_counter() - t0) * 1000.0

    # Verify kept sample conversations & tokens present, deleted tokens absent from DB + search + old_chats
    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    mdb_path = Path(app_db._resolve_path("steins_gate", "memory"))
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")

    kept_missing: list[str] = []
    for cid, tok in kept_tokens.items():
        if not _sql_tables_contain_token(hdb_path, tok):
            kept_missing.append(tok)

    del_leaks_db: list[str] = []
    del_leaks_search: list[str] = []
    del_leaks_old_chats: list[str] = []
    for idx, (cid, tok) in enumerate(del_tokens.items()):
        if _sql_tables_contain_token(hdb_path, tok) or _sql_tables_contain_token(mdb_path, tok):
            del_leaks_db.append(tok)
        if idx < 10:
            if await conversation_service.list_for_session(owner, "steins_gate", query=tok):
                del_leaks_search.append(tok)
            if await old_chats.find(scope, old_chats.parse({"words": [tok]}), conversation_id=kept_cids[0], in_view_from=None):
                del_leaks_old_chats.append(tok)

    integrity_post_delete = _sqlite_integrity_check(data_dir)

    # 5. Take post-delete backup, restore it (measuring 3yr restore_backup timing), verify deleted tokens stay absent
    t0 = time.perf_counter()
    b_post_del = backups.create_backup("manual")
    backup_post_del_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    backups.schedule_restore(b_post_del["id"])
    restore_err = backups.apply_pending_restore()
    restore_3yr_ms = (time.perf_counter() - t0) * 1000.0
    app_db.reset_initialization_cache()
    await app_db.init_db()

    restored_del_leaks: list[str] = []
    for tok in del_tokens.values():
        if _sql_tables_contain_token(hdb_path, tok) or _sql_tables_contain_token(mdb_path, tok):
            restored_del_leaks.append(tok)
    restored_kept_missing = [tok for tok in kept_tokens.values() if not _sql_tables_contain_token(hdb_path, tok)]
    integrity_post_restore = _sqlite_integrity_check(data_dir)

    # 6. Run offline trial/talk.py AFTER bulk-delete & restore (NEVER --real)
    talk_after = subprocess.run(
        [sys.executable, str(ROOT / "trial" / "talk.py"), str(data_dir), "在干嘛"],
        capture_output=True,
        text=True,
        check=False,
    )
    talk_after_ok = talk_after.returncode == 0 and "她：" in talk_after.stdout

    passed = (
        talk_before_ok
        and talk_after_ok
        and not kept_missing
        and not del_leaks_db
        and not del_leaks_search
        and not del_leaks_old_chats
        and restore_err is None
        and not restored_del_leaks
        and not restored_kept_missing
        and all(v == "ok" for v in integrity_post_delete.values())
        and all(v == "ok" for v in integrity_post_restore.values())
    )
    return {
        "case": 5,
        "name": "3yr_backup_restore_bulk_delete_and_talk",
        "passed": passed,
        "world_meta": world_meta,
        "world_gen_s": round(gen_s, 2),
        "backup_3yr_ms": round(backup_3yr_ms, 2),
        "backup_3yr_bytes": backup_3yr_bytes,
        "backup_post_del_ms": round(backup_post_del_ms, 2),
        "restore_3yr_ms": round(restore_3yr_ms, 2),
        "bulk_delete_50_ms": round(bulk_delete_50_ms, 2),
        "bulk_delete_per_conv_ms": round(bulk_delete_50_ms / 50.0, 2),
        "talk_before_ok": talk_before_ok,
        "talk_after_ok": talk_after_ok,
        "kept_missing_count": len(kept_missing),
        "del_leaks_db_count": len(del_leaks_db),
        "del_leaks_search_count": len(del_leaks_search),
        "del_leaks_old_chats_count": len(del_leaks_old_chats),
        "restore_err": restore_err,
        "restored_del_leaks_count": len(restored_del_leaks),
        "restored_kept_missing_count": len(restored_kept_missing),
        "integrity_post_delete": integrity_post_delete,
        "integrity_post_restore": integrity_post_restore,
    }


# ---------------------------------------------------------------------------
# Case 6: data_location relocation failure / read-only or non-empty target
# ---------------------------------------------------------------------------

async def case6_relocation_failure_recovery(seed: int, data_dir: Path) -> dict[str, Any]:
    from app.db import init_db
    from app.services import data_location
    from app.services.backups import BackupError
    from app.services.conversations import conversation_service

    await init_db()
    owner = f"r3-c6-{seed}"
    now = datetime(2026, 6, 15, 14, 0, 0, tzinfo=timezone.utc)
    tok_orig = f"reloc-orig-{seed}"
    tok_after = f"reloc-after-{seed}"

    rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="reloc-fail-test",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid = str(rec["id"])
    await _insert_msg(owner, cid, "user", f"原始数据 {tok_orig}", now)

    loc_dir = Path(tempfile.mkdtemp(prefix=f"amadeus_r3_loc_{seed}_"))
    non_empty_dir = Path(tempfile.mkdtemp(prefix=f"amadeus_r3_nonempty_{seed}_"))
    ro_parent = Path(tempfile.mkdtemp(prefix=f"amadeus_r3_ro_{seed}_"))
    ro_target = ro_parent / "target"

    try:
        loc_file = loc_dir / "location.json"
        os.environ["AMADEUS_LOCATION_FILE"] = str(loc_file)

        # 1. Non-empty target
        sentinel = non_empty_dir / "existing.txt"
        sentinel.write_text("do-not-touch", encoding="utf-8")
        check_non_empty = data_location.check_target(str(non_empty_dir))
        non_empty_codes = [e["code"] for e in check_non_empty["errors"]]
        non_empty_copy_err: str | None = None
        try:
            data_location.copy_and_switch(str(non_empty_dir))
        except BackupError as exc:
            non_empty_copy_err = exc.code
        sentinel_untouched = sentinel.exists() and sentinel.read_text(encoding="utf-8") == "do-not-touch"

        # 2. Read-only parent/target
        os.chmod(ro_parent, stat.S_IRUSR | stat.S_IXUSR)
        check_ro = data_location.check_target(str(ro_target))
        ro_codes = [e["code"] for e in check_ro["errors"]]
        ro_copy_err: str | None = None
        try:
            data_location.copy_and_switch(str(ro_target))
        except BackupError as exc:
            ro_copy_err = exc.code

        # 3. Relative and overlapping paths
        check_rel = data_location.check_target("relative/not/absolute")
        rel_codes = [e["code"] for e in check_rel["errors"]]
        check_overlap = data_location.check_target(str(data_dir / "nested-target"))
        overlap_codes = [e["code"] for e in check_overlap["errors"]]

        # Location file must not have been written on failed moves
        loc_file_untouched = not loc_file.exists()

        # Original directory must remain healthy for subsequent reads & writes
        await _insert_msg(owner, cid, "user", f"后续写入 {tok_after}", now + timedelta(minutes=1))
        from app import db as app_db

        hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
        orig_readable = bool(_sql_tables_contain_token(hdb_path, tok_orig))
        after_written = bool(_sql_tables_contain_token(hdb_path, tok_after))
        integrity = _sqlite_integrity_check(data_dir)

        passed = (
            check_non_empty["ok"] is False
            and "target_not_empty" in non_empty_codes
            and non_empty_copy_err is not None
            and sentinel_untouched
            and check_ro["ok"] is False
            and "path_unwritable" in ro_codes
            and ro_copy_err is not None
            and check_rel["ok"] is False
            and "path_not_absolute" in rel_codes
            and check_overlap["ok"] is False
            and "path_overlap" in overlap_codes
            and loc_file_untouched
            and orig_readable
            and after_written
            and all(v == "ok" for v in integrity.values())
        )
        return {
            "case": 6,
            "name": "data_location_relocation_failure_recovery",
            "passed": passed,
            "non_empty_codes": non_empty_codes,
            "non_empty_copy_err": non_empty_copy_err,
            "sentinel_untouched": sentinel_untouched,
            "ro_codes": ro_codes,
            "ro_copy_err": ro_copy_err,
            "rel_codes": rel_codes,
            "overlap_codes": overlap_codes,
            "loc_file_untouched": loc_file_untouched,
            "orig_readable": orig_readable,
            "after_written": after_written,
            "integrity": integrity,
        }
    finally:
        os.environ.pop("AMADEUS_LOCATION_FILE", None)
        try:
            os.chmod(ro_parent, stat.S_IRWXU)
        except OSError:
            pass
        shutil.rmtree(loc_dir, ignore_errors=True)
        shutil.rmtree(non_empty_dir, ignore_errors=True)
        shutil.rmtree(ro_parent, ignore_errors=True)


# ---------------------------------------------------------------------------
# Subprocess orchestrator & CLI
# ---------------------------------------------------------------------------

def _run_case(case_num: int, seed: int) -> dict[str, Any]:
    data_dir = Path(tempfile.mkdtemp(prefix=f"amadeus_r3_c{case_num}_{seed}_"))
    try:
        _setup_env(data_dir)
        if case_num == 1:
            return asyncio.run(case1_interrupted_restore_journal(seed, data_dir))
        if case_num == 2:
            return asyncio.run(case2_corrupt_backups(seed, data_dir))
        if case_num == 3:
            return asyncio.run(case3_truncate_and_regenerate_erasure(seed, data_dir))
        if case_num == 4:
            return asyncio.run(case4_corrupt_missing_attachments(seed, data_dir))
        if case_num == 5:
            return asyncio.run(case5_3yr_backup_restore_bulk_delete_talk(seed, data_dir))
        if case_num == 6:
            return asyncio.run(case6_relocation_failure_recovery(seed, data_dir))
        raise ValueError(f"Unknown case: {case_num}")
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=73603, help="Deterministic seed")
    parser.add_argument("--case", type=int, default=None, help="Run a single case (1-6)")
    args = parser.parse_args()

    if args.case is not None:
        res = _run_case(args.case, args.seed)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    results: list[dict[str, Any]] = []
    for c in range(1, 7):
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--seed", str(args.seed), "--case", str(c)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            results.append(
                {
                    "case": c,
                    "passed": False,
                    "error": f"exit={proc.returncode}",
                    "stderr": proc.stderr[-2000:],
                }
            )
        else:
            results.append(json.loads(proc.stdout.strip().splitlines()[-1]))

    summary = {
        "seed": args.seed,
        "cases": len(results),
        "passed": sum(1 for r in results if r.get("passed")),
        "failed": sum(1 for r in results if not r.get("passed")),
        "results": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
