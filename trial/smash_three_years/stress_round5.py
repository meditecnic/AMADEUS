"""Round 5 escalated stress suite for AMADEUS on claude/long-run-base.

Usage:
    python trial/smash_three_years/stress_round5.py --seed 73605

Runs 5 isolated, offline subprocess stress scenarios under /tmp/:
  1. Background maintenance & weekly backup racing with deletion / truncation
  2. Partial DB corruption & missing auxiliary DB startup recovery
  3. 10-year library operational spot-check (~3,650 conversations)
  4. 100-cycle rapid create -> message -> attach -> truncate -> delete lifecycle soak
  5. Backup retention & multi-point restore chain
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from datetime import datetime, timedelta, timezone
import gc
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid

ROOT = Path(__file__).resolve().parents[2]
BLANK_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAD0lEQVR42mP4jwMwDC0JALoev0GJ6La7AAAAAElFTkSuQmCC"
)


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
                        f'SELECT 1 FROM "{table}" WHERE instr(CAST("{col}" AS TEXT), ?) > 0 LIMIT 1',
                        (token,),
                    ).fetchone()
                    if row is not None:
                        hits.append(f"{table}.{col}")
                except sqlite3.DatabaseError:
                    continue
    finally:
        conn.close()
    return hits


def _wal_sizes(root: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    for wal in sorted(root.rglob("*.sqlite3-wal")):
        rel = wal.relative_to(root)
        if rel.parts and rel.parts[0] == "backups":
            continue
        try:
            out[str(rel)] = wal.stat().st_size
        except OSError:
            pass
    return out


def _open_fd_count() -> int:
    return len(os.listdir("/proc/self/fd"))


async def _insert_msg(
    session_id: str,
    cid: str,
    role: str,
    content: str,
    at: datetime,
    *,
    worldline: str = "steins_gate",
    translation: str | None = None,
) -> int:
    from app.db import get_db

    ts = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    db = await get_db(worldline, "history")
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
# Case 1: Background maintenance & weekly backup racing with deletion / truncation
# ---------------------------------------------------------------------------

async def case1_bg_maintenance_racing_deletion_truncation(seed: int, data_dir: Path) -> dict[str, Any]:
    import httpx

    t_gen = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(ROOT / "trial" / "world.py"), str(data_dir), "--days", "120", "--seed", str(seed)],
        capture_output=True,
        text=True,
        check=True,
    )
    gen_s = time.perf_counter() - t_gen
    world_meta = json.loads(proc.stdout.strip().splitlines()[-1])

    next_reply_text = f"[EMO:neutral] 再生后的安全回复 r5c1-regen-new-{seed}"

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

    class MockClient(plain_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(mock_handler)
            super().__init__(*args, **kwargs)

    httpx.AsyncClient = MockClient

    from app import db as app_db, models
    from app.db import get_db, init_db
    from app.services import attachments, backups
    from app.services.chat_turn_queue import ChatTurn, Replacement
    from app.services.conversation_erasure import request_erasure
    from app.services.conversation_slots import SlotEntry, registry
    from app.services.conversations import conversation_service
    from app.services.memory_v11 import diaries
    from app.services.memory_v11.recall import MemoryScope, _load_scoped_facts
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
    owner = "trial"
    now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)

    # Seed dedicated deletion target conversations with unique sentinel tokens & attachments.
    del_targets: list[tuple[str, str]] = []
    for i in range(10):
        tok = f"r5c1-del-tok-{seed}-{i:02d}"
        rec = await conversation_service.create(
            owner, "steins_gate", identity_mode="self", title=f"del-{i}-{tok}",
            provider_id="deepseek", model_id="deepseek-flash",
        )
        cid = str(rec["id"])
        m_u = await _insert_msg(owner, cid, "user", f"删除测试消息 {tok}", now + timedelta(seconds=i * 2))
        await _insert_msg(owner, cid, "assistant", f"[EMO:neutral] 收到 {tok}", now + timedelta(seconds=i * 2 + 1))
        att = await attachments.store(
            "steins_gate", owner, cid, kind="file", name=f"del_{i}.txt", mime="text/plain",
            data=f"attachment {tok}".encode("utf-8"), chars=24,
        )
        hdb = await get_db("steins_gate", "history")
        try:
            await hdb.execute("UPDATE attachments SET message_id=?, delivered=1 WHERE id=?", (m_u, att["id"]))
            await hdb.commit()
        finally:
            await hdb.close()
        del_targets.append((cid, tok))

    # Seed dedicated truncate & regenerate target conversations.
    trunc_targets: list[dict[str, Any]] = []
    for i in range(4):
        tok_keep = f"r5c1-keep-tok-{seed}-{i:02d}"
        tok_trunc = f"r5c1-trunc-tok-{seed}-{i:02d}"
        tok_old_reply = f"r5c1-oldrep-tok-{seed}-{i:02d}"
        rec = await conversation_service.create(
            owner, "steins_gate", identity_mode="self", title=f"trunc-{i}",
            provider_id="deepseek", model_id="deepseek-flash",
        )
        cid = str(rec["id"])
        await _insert_msg(owner, cid, "user", f"保留轮 {tok_keep}", now + timedelta(minutes=1, seconds=i * 10))
        await _insert_msg(owner, cid, "assistant", f"[EMO:neutral] 保留回复 {tok_keep}", now + timedelta(minutes=1, seconds=i * 10 + 1))
        m2_u = await _insert_msg(owner, cid, "user", f"待截断轮 {tok_trunc}", now + timedelta(minutes=1, seconds=i * 10 + 2))
        m2_a = await _insert_msg(owner, cid, "assistant", f"[EMO:neutral] 旧回复 {tok_old_reply}", now + timedelta(minutes=1, seconds=i * 10 + 3))
        att = await attachments.store(
            "steins_gate", owner, cid, kind="image", name=f"trunc_{i}.png", mime="image/png",
            data=BLANK_PNG, thumbnail=BLANK_PNG,
        )
        hdb = await get_db("steins_gate", "history")
        try:
            await hdb.execute("UPDATE attachments SET message_id=? WHERE id=?", (m2_u, att["id"]))
            await hdb.commit()
        finally:
            await hdb.close()
        trunc_targets.append({
            "cid": cid,
            "m2_u": m2_u,
            "m2_a": m2_a,
            "att_id": att["id"],
            "tok_keep": tok_keep,
            "tok_trunc": tok_trunc,
            "tok_old_reply": tok_old_reply,
        })

    # Also leave a couple of stale unsent draft attachments so sweep_orphans has real work.
    for i in range(3):
        await attachments.store(
            "steins_gate", owner, trunc_targets[0]["cid"], kind="file", name=f"orphan_{i}.txt",
            mime="text/plain", data=b"stale draft", chars=11,
        )

    # Capture warning/error logs from backups logger during the race.
    backup_warnings: list[str] = []

    class _WarnCapture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.levelno >= logging.WARNING:
                backup_warnings.append(record.getMessage())

    warn_handler = _WarnCapture()
    backups_logger = logging.getLogger("app.services.backups")
    backups_logger.addHandler(warn_handler)

    unhandled_errors: list[str] = []
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")
    future_now = datetime.now(timezone.utc) + timedelta(days=3)

    weekly_calls = 0
    sweep_calls = 0
    mem_reads = 0
    diary_reads = 0
    deleted_count = 0
    truncated_count = 0
    regen_count = 0

    def weekly_backup_thread(idx: int) -> None:
        nonlocal weekly_calls
        for _ in range(3):
            try:
                backups.weekly_backup_if_due()
                weekly_calls += 1
            except Exception as exc:
                unhandled_errors.append(f"weekly_thread[{idx}]: {type(exc).__name__}: {exc}")

    async def sweep_worker() -> None:
        nonlocal sweep_calls
        for _ in range(8):
            try:
                await attachments.sweep_orphans("steins_gate", now=future_now)
                sweep_calls += 1
            except Exception as exc:
                unhandled_errors.append(f"sweep: {type(exc).__name__}: {exc}")

    async def memory_diary_reader(idx: int) -> None:
        nonlocal mem_reads, diary_reads
        for _ in range(8):
            try:
                await _load_scoped_facts(scope)
                mem_reads += 1
                await diaries.list_diaries(session_id=owner, identity_mode="self", worldline="steins_gate")
                diary_reads += 1
            except Exception as exc:
                unhandled_errors.append(f"reader[{idx}]: {type(exc).__name__}: {exc}")

    async def deleter_worker(chunk: list[tuple[str, str]]) -> None:
        nonlocal deleted_count
        for cid, _tok in chunk:
            try:
                await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
                deleted_count += 1
            except Exception as exc:
                unhandled_errors.append(f"delete[{cid}]: {type(exc).__name__}: {exc}")

    async def truncate_and_regen_worker() -> None:
        nonlocal truncated_count, regen_count
        for item in trunc_targets:
            cid = item["cid"]
            try:
                # Step A: regenerate reply on Turn 2 through processor_loop
                epoch = await models.get_conversation_content_epoch(owner, "steins_gate", cid)
                target = Replacement(
                    user_id=item["m2_u"],
                    reply_id=item["m2_a"],
                    content_epoch=epoch,
                    provider_id="deepseek",
                    model_id="deepseek-flash",
                    attachments=(item["att_id"],),
                    had_reply=True,
                )
                outbox: asyncio.Queue = asyncio.Queue()

                class _DummyQueue:
                    def finish(self, _turn):
                        pass

                chat_turn = ChatTurn(
                    str(uuid.uuid4()), f"owner-r5-{cid}", "steins_gate", "self", cid,
                    f"待截断轮 {item['tok_trunc']}", outbox, queued=False, revision=1,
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
                entry = SlotEntry(slot=slot, kind="chat", connection_id=f"owner-r5-{cid}", state=state)
                slot.turns.add(entry)
                state.slot_entry = entry
                try:
                    await processor_loop(state, chat_turn.content, chat_turn, state.current_epoch, attachment_ids=target.attachments)
                finally:
                    entry.release()
                regen_count += 1

                # Step B: truncate from Turn 2 onward
                hdb = await get_db("steins_gate", "history")
                try:
                    last_id = (
                        await (await hdb.execute("SELECT MAX(id) FROM messages WHERE conversation_id=?", (cid,))).fetchone()
                    )[0]
                finally:
                    await hdb.close()
                await request_erasure(
                    session_id=owner,
                    identity_mode="self",
                    worldline="steins_gate",
                    conversation_id=cid,
                    action="forget",
                    forget_long_term=True,
                    cutoff=(item["m2_u"], int(last_id)),
                )
                truncated_count += 1
            except Exception as exc:
                unhandled_errors.append(f"trunc_regen[{cid}]: {type(exc).__name__}: {exc}")

    t_race = time.perf_counter()
    bg_threads = [threading.Thread(target=weekly_backup_thread, args=(i,)) for i in range(3)]
    for th in bg_threads:
        th.start()

    try:
        await asyncio.gather(
            sweep_worker(),
            sweep_worker(),
            memory_diary_reader(0),
            memory_diary_reader(1),
            deleter_worker(del_targets[:5]),
            deleter_worker(del_targets[5:]),
            truncate_and_regen_worker(),
        )
    finally:
        for th in bg_threads:
            th.join()
        backups_logger.removeHandler(warn_handler)

    race_ms = (time.perf_counter() - t_race) * 1000.0

    # Final orphan sweep and create a post-race weekly backup to verify erased tokens are absent from new backups.
    await attachments.sweep_orphans("steins_gate", now=future_now)
    post_backup = backups.create_backup("weekly")
    post_backup_dir = data_dir / "backups" / str(post_backup["id"])

    erased_tokens = [tok for _, tok in del_targets] + [
        t for item in trunc_targets for t in (item["tok_trunc"], item["tok_old_reply"])
    ]
    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    mdb_path = Path(app_db._resolve_path("steins_gate", "memory"))

    sql_leaks: dict[str, list[str]] = {}
    raw_leaks: dict[str, list[str]] = {}
    backup_leaks: dict[str, list[str]] = {}
    for tok in erased_tokens:
        s_hits = _sql_tables_contain_token(hdb_path, tok) + _sql_tables_contain_token(mdb_path, tok)
        if s_hits:
            sql_leaks[tok] = s_hits
        r_hits = _db_files_contain_token(data_dir, tok, include_backups=False)
        if r_hits:
            raw_leaks[tok] = r_hits
        b_hits = _db_files_contain_token(post_backup_dir, tok, include_backups=True)
        if b_hits:
            backup_leaks[tok] = b_hits

    kept_ok = all(
        bool(_sql_tables_contain_token(hdb_path, item["tok_keep"]))
        for item in trunc_targets
    )

    # Check if any backup warnings indicate unexpected FileNotFoundError / OperationalError / DatabaseError.
    unexpected_backup_warnings = [
        w for w in backup_warnings
        if any(err in w for err in ("FileNotFoundError", "OperationalError", "DatabaseError"))
    ]

    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        not unhandled_errors
        and not unexpected_backup_warnings
        and deleted_count == len(del_targets)
        and regen_count == len(trunc_targets)
        and truncated_count == len(trunc_targets)
        and not sql_leaks
        and not raw_leaks
        and not backup_leaks
        and kept_ok
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 1,
        "name": "bg_maintenance_weekly_backup_racing_deletion_truncation",
        "passed": passed,
        "world_meta": world_meta,
        "gen_s": round(gen_s, 2),
        "race_ms": round(race_ms, 2),
        "counts": {
            "weekly_calls": weekly_calls,
            "sweep_calls": sweep_calls,
            "mem_reads": mem_reads,
            "diary_reads": diary_reads,
            "deleted": deleted_count,
            "regenerated": regen_count,
            "truncated": truncated_count,
        },
        "backup_warnings": backup_warnings,
        "unexpected_backup_warnings": unexpected_backup_warnings,
        "unhandled_errors": unhandled_errors,
        "sql_leaks": sql_leaks,
        "raw_leaks": raw_leaks,
        "backup_leaks": backup_leaks,
        "kept_ok": kept_ok,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 2: Partial DB corruption & missing auxiliary DB startup recovery
# ---------------------------------------------------------------------------

async def case2_partial_corruption_and_missing_aux_recovery(seed: int, data_dir: Path) -> dict[str, Any]:
    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import backups, data_startup
    from app.services.conversations import conversation_service

    await init_db()
    owner = f"r5-c2-{seed}"
    now = datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc)

    # Seed 5 conversations with distinct tokens.
    seeded: list[tuple[str, str]] = []
    for i in range(5):
        tok = f"r5c2-conv-{seed}-{i}"
        rec = await conversation_service.create(
            owner, "steins_gate", identity_mode="self", title=f"conv-{i}",
            provider_id="deepseek", model_id="deepseek-flash",
        )
        cid = str(rec["id"])
        await _insert_msg(owner, cid, "user", f"启动恢复测试 {tok}", now + timedelta(seconds=i * 2))
        await _insert_msg(owner, cid, "assistant", f"[EMO:neutral] 回复 {tok}", now + timedelta(seconds=i * 2 + 1))
        seeded.append((cid, tok))

    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    mdb_path = Path(app_db._resolve_path("steins_gate", "memory"))

    async def _all_seeded_present() -> bool:
        hdb = await get_db("steins_gate", "history")
        try:
            for cid, tok in seeded:
                row = await (await hdb.execute(
                    "SELECT content FROM messages WHERE conversation_id=? AND role='user' LIMIT 1",
                    (cid,),
                )).fetchone()
                if row is None or tok not in str(row["content"]):
                    return False
            return True
        finally:
            await hdb.close()

    # --- (a) Delete memory.sqlite3 (+ -wal/-shm) while history.sqlite3 has conversations ---
    t_a = time.perf_counter()
    for p in (mdb_path, Path(str(mdb_path) + "-wal"), Path(str(mdb_path) + "-shm")):
        p.unlink(missing_ok=True)
    app_db.reset_initialization_cache()
    avail_a, existing_a = await data_startup.initialize()
    status_a = data_startup.current_status()
    a_ms = (time.perf_counter() - t_a) * 1000.0
    a_history_intact = await _all_seeded_present() if avail_a else False
    a_memory_recreated = mdb_path.exists()
    a_integrity = _sqlite_integrity_check(data_dir)
    a_ok = (
        avail_a
        and status_a.get("status") == "ok"
        and a_history_intact
        and a_memory_recreated
        and all(v == "ok" for v in a_integrity.values())
    )

    # --- (b) Clean checkpoint, then leave 0-byte and truncated garbage -wal/-shm ---
    def _clean_checkpoint(db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        finally:
            conn.close()

    # (b1) 0-byte -wal and -shm alongside intact history.sqlite3
    _clean_checkpoint(hdb_path)
    _clean_checkpoint(mdb_path)
    t_b1 = time.perf_counter()
    Path(str(hdb_path) + "-wal").write_bytes(b"")
    Path(str(hdb_path) + "-shm").write_bytes(b"")
    app_db.reset_initialization_cache()
    avail_b1, _ = await data_startup.initialize()
    status_b1 = data_startup.current_status()
    b1_ms = (time.perf_counter() - t_b1) * 1000.0
    b1_history_intact = await _all_seeded_present() if avail_b1 else False
    b1_integrity = _sqlite_integrity_check(data_dir)
    b1_ok = (
        avail_b1
        and status_b1.get("status") == "ok"
        and b1_history_intact
        and all(v == "ok" for v in b1_integrity.values())
    )

    # (b2) Truncated garbage -wal and -shm alongside intact history.sqlite3
    _clean_checkpoint(hdb_path)
    _clean_checkpoint(mdb_path)
    t_b2 = time.perf_counter()
    Path(str(hdb_path) + "-wal").write_bytes(b"\x37\x7f\x06\x82" + b"\xde\xad\xbe\xef" * 5)
    Path(str(hdb_path) + "-shm").write_bytes(b"\x00\xff\xaa\x55" * 4)
    app_db.reset_initialization_cache()
    avail_b2, _ = await data_startup.initialize()
    status_b2 = data_startup.current_status()
    b2_ms = (time.perf_counter() - t_b2) * 1000.0
    b2_history_intact = await _all_seeded_present() if avail_b2 else False
    b2_integrity = _sqlite_integrity_check(data_dir)
    b2_ok = (
        avail_b2
        and status_b2.get("status") == "ok"
        and b2_history_intact
        and all(v == "ok" for v in b2_integrity.values())
    )

    # --- (c) Corrupt history.sqlite3 with invalid bytes when a valid backup exists, then restore ---
    valid_backup = backups.create_backup("manual")
    t_c = time.perf_counter()
    # Remove any wal/shm and overwrite history.sqlite3 with invalid bytes.
    Path(str(hdb_path) + "-wal").unlink(missing_ok=True)
    Path(str(hdb_path) + "-shm").unlink(missing_ok=True)
    hdb_path.write_bytes(b"CORRUPT_NOT_A_SQLITE_DATABASE_HEADER_" * 256)

    app_db.reset_initialization_cache()
    avail_corrupt, _ = await data_startup.initialize()
    status_corrupt = data_startup.current_status()

    # Now schedule restore from the valid backup and re-run cold initialize().
    backups.schedule_restore(valid_backup["id"])
    app_db.reset_initialization_cache()
    avail_restored, _ = await data_startup.initialize()
    status_restored = data_startup.current_status()
    c_ms = (time.perf_counter() - t_c) * 1000.0
    c_history_intact = await _all_seeded_present() if avail_restored else False
    # Exclude pre-restore rollback backup from integrity check because it intentionally salvaged/recorded the corrupt DB.
    c_integrity = _sqlite_integrity_check(data_dir, exclude_prefixes=("backups/",))
    c_ok = (
        (not avail_corrupt)
        and status_corrupt.get("status") == "corrupt"
        and avail_restored
        and status_restored.get("status") == "ok"
        and c_history_intact
        and all(v == "ok" for v in c_integrity.values())
    )

    passed = a_ok and b1_ok and b2_ok and c_ok
    return {
        "case": 2,
        "name": "partial_db_corruption_and_missing_aux_recovery",
        "passed": passed,
        "subcases": {
            "a_missing_memory_db": {
                "ok": a_ok,
                "ms": round(a_ms, 2),
                "available": avail_a,
                "existing": existing_a,
                "status": status_a,
                "history_intact": a_history_intact,
                "memory_recreated": a_memory_recreated,
                "integrity": a_integrity,
            },
            "b1_zero_byte_wal_shm": {
                "ok": b1_ok,
                "ms": round(b1_ms, 2),
                "available": avail_b1,
                "status": status_b1,
                "history_intact": b1_history_intact,
                "integrity": b1_integrity,
            },
            "b2_truncated_garbage_wal_shm": {
                "ok": b2_ok,
                "ms": round(b2_ms, 2),
                "available": avail_b2,
                "status": status_b2,
                "history_intact": b2_history_intact,
                "integrity": b2_integrity,
            },
            "c_corrupt_history_restore": {
                "ok": c_ok,
                "ms": round(c_ms, 2),
                "corrupt_detected": (not avail_corrupt) and status_corrupt.get("status") == "corrupt",
                "status_corrupt": status_corrupt,
                "avail_restored": avail_restored,
                "status_restored": status_restored,
                "history_intact": c_history_intact,
                "integrity": c_integrity,
            },
        },
    }


# ---------------------------------------------------------------------------
# Case 3: 10-year library operational spot-check (~3,650 conversations)
# ---------------------------------------------------------------------------

async def case3_ten_year_operational_spot_check(seed: int, data_dir: Path) -> dict[str, Any]:
    t_gen = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(ROOT / "trial" / "world.py"), str(data_dir), "--days", "3650", "--seed", str(seed)],
        capture_output=True,
        text=True,
        check=True,
    )
    gen_s = time.perf_counter() - t_gen
    world_meta = json.loads(proc.stdout.strip().splitlines()[-1])

    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import attachments, backups, data_startup, old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope

    await init_db()
    owner = "trial"
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")

    hdb = await get_db("steins_gate", "history")
    try:
        rows = await (await hdb.execute(
            "SELECT id FROM conversations WHERE session_id=? ORDER BY created_at ASC",
            (owner,),
        )).fetchall()
    finally:
        await hdb.close()

    all_cids = [str(r["id"]) for r in rows]
    total_convs = len(all_cids)
    # Pick 25 spread-out conversations to bulk-delete, and tag each with a unique sentinel token
    # before taking the backup so erasure and restore verification are exact.
    step = max(1, total_convs // 25)
    target_cids = [all_cids[i * step] for i in range(25)]
    target_tokens: list[tuple[str, str]] = []
    now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
    for idx, cid in enumerate(target_cids):
        tok = f"r5c3-10yr-del-{seed}-{idx:02d}"
        await _insert_msg(owner, cid, "user", f"十年库删除标记 {tok}", now + timedelta(seconds=idx))
        target_tokens.append((cid, tok))

    probe_cid = all_cids[-1]
    hit_query = target_tokens[12][1]
    miss_query = f"r5c3-nonexistent-miss-{seed}"

    # 1. list_for_session (hit & miss)
    t0 = time.perf_counter()
    list_hit = await conversation_service.list_for_session(owner, "steins_gate", query=hit_query)
    list_hit_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    list_miss = await conversation_service.list_for_session(owner, "steins_gate", query=miss_query)
    list_miss_ms = (time.perf_counter() - t0) * 1000.0

    # 2. old_chats.find (hit & miss)
    t0 = time.perf_counter()
    oc_hit = await old_chats.find(scope, old_chats.parse({"words": [hit_query]}), conversation_id=probe_cid, in_view_from=None)
    oc_hit_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    oc_miss = await old_chats.find(scope, old_chats.parse({"words": [miss_query]}), conversation_id=probe_cid, in_view_from=None)
    oc_miss_ms = (time.perf_counter() - t0) * 1000.0

    # 3. backups.create_backup("manual")
    hdb = await get_db("steins_gate", "history")
    try:
        total_at_backup = int((await (await hdb.execute(
            "SELECT COUNT(*) FROM conversations WHERE session_id=?", (owner,)
        )).fetchone())[0])
    finally:
        await hdb.close()

    t0 = time.perf_counter()
    backup_manifest = backups.create_backup("manual")
    backup_ms = (time.perf_counter() - t0) * 1000.0

    # 4. Bulk-delete 25 conversations (forget_long_term=True) + sweep_orphans
    t0 = time.perf_counter()
    for cid, _tok in target_tokens:
        await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
    await attachments.sweep_orphans("steins_gate")
    bulk_delete_ms = (time.perf_counter() - t0) * 1000.0

    # Full SQL + raw-byte + search + old_chats erasure verification on all 25 tokens
    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    mdb_path = Path(app_db._resolve_path("steins_gate", "memory"))

    sql_leaks: dict[str, list[str]] = {}
    raw_leaks: dict[str, list[str]] = {}
    search_leaks: list[str] = []
    old_chats_leaks: list[str] = []

    for cid, tok in target_tokens:
        s_hits = _sql_tables_contain_token(hdb_path, tok) + _sql_tables_contain_token(mdb_path, tok)
        if s_hits:
            sql_leaks[tok] = s_hits
        r_hits = _db_files_contain_token(data_dir, tok, include_backups=False)
        if r_hits:
            raw_leaks[tok] = r_hits
        # Verify search & old_chats on a representative sample (first, middle, last) + all 25 via SQL/raw
    for cid, tok in (target_tokens[0], target_tokens[12], target_tokens[-1]):
        if await conversation_service.list_for_session(owner, "steins_gate", query=tok):
            search_leaks.append(tok)
        if await old_chats.find(scope, old_chats.parse({"words": [tok]}), conversation_id=probe_cid, in_view_from=None):
            old_chats_leaks.append(tok)

    hdb = await get_db("steins_gate", "history")
    try:
        remaining_after_del = int((await (await hdb.execute(
            "SELECT COUNT(*) FROM conversations WHERE session_id=?", (owner,)
        )).fetchone())[0])
    finally:
        await hdb.close()

    # 5. Restore backup & verify all 25 conversations return + PRAGMA integrity_check == "ok"
    t0 = time.perf_counter()
    backups.schedule_restore(backup_manifest["id"])
    app_db.reset_initialization_cache()
    avail_restore, _ = await data_startup.initialize()
    restore_ms = (time.perf_counter() - t0) * 1000.0

    hdb = await get_db("steins_gate", "history")
    try:
        remaining_after_restore = int((await (await hdb.execute(
            "SELECT COUNT(*) FROM conversations WHERE session_id=?", (owner,)
        )).fetchone())[0])
    finally:
        await hdb.close()

    restored_sample_ok = all(
        bool(_sql_tables_contain_token(hdb_path, tok))
        for _cid, tok in (target_tokens[0], target_tokens[12], target_tokens[-1])
    )
    integrity = _sqlite_integrity_check(data_dir)

    passed = (
        total_convs >= 3650
        and len(list_hit) >= 1
        and len(list_miss) == 0
        and len(oc_hit) >= 1
        and len(oc_miss) == 0
        and remaining_after_del == total_at_backup - 25
        and not sql_leaks
        and not raw_leaks
        and not search_leaks
        and not old_chats_leaks
        and avail_restore
        and remaining_after_restore == total_at_backup
        and restored_sample_ok
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 3,
        "name": "ten_year_library_operational_spot_check",
        "passed": passed,
        "world_meta": world_meta,
        "total_convs": total_convs,
        "total_at_backup": total_at_backup,
        "timings": {
            "gen_s": round(gen_s, 2),
            "list_hit_ms": round(list_hit_ms, 2),
            "list_miss_ms": round(list_miss_ms, 2),
            "old_chats_hit_ms": round(oc_hit_ms, 2),
            "old_chats_miss_ms": round(oc_miss_ms, 2),
            "backup_ms": round(backup_ms, 2),
            "bulk_delete_25_ms": round(bulk_delete_ms, 2),
            "bulk_delete_per_conv_ms": round(bulk_delete_ms / 25.0, 2),
            "restore_ms": round(restore_ms, 2),
        },
        "remaining_after_del": remaining_after_del,
        "remaining_after_restore": remaining_after_restore,
        "sql_leaks": sql_leaks,
        "raw_leaks": raw_leaks,
        "search_leaks": search_leaks,
        "old_chats_leaks": old_chats_leaks,
        "avail_restore": avail_restore,
        "restored_sample_ok": restored_sample_ok,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 4: 100-cycle rapid create -> message -> attach -> truncate -> delete soak
# ---------------------------------------------------------------------------

async def case4_100_cycle_lifecycle_soak(seed: int, data_dir: Path) -> dict[str, Any]:
    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import attachments
    from app.services.conversation_erasure import request_erasure
    from app.services.conversations import conversation_service

    await init_db()
    owner = f"r5-c4-{seed}"
    base_now = datetime(2026, 8, 1, 9, 0, 0, tzinfo=timezone.utc)

    async def _run_one_cycle(idx: int, prefix: str) -> tuple[str, str]:
        tok_keep = f"{prefix}-k-{seed}-{idx:03d}"
        tok_drop = f"{prefix}-d-{seed}-{idx:03d}"
        rec = await conversation_service.create(
            owner, "steins_gate", identity_mode="self", title=f"cycle-{idx}",
            provider_id="deepseek", model_id="deepseek-flash",
        )
        cid = str(rec["id"])
        t = base_now + timedelta(seconds=idx * 10)
        await _insert_msg(owner, cid, "user", f"周期第一轮 {tok_keep}", t)
        await _insert_msg(owner, cid, "assistant", f"[EMO:neutral] 回复 {tok_keep}", t + timedelta(seconds=1))
        m2_u = await _insert_msg(owner, cid, "user", f"周期第二轮 {tok_drop}", t + timedelta(seconds=2))
        m2_a = await _insert_msg(owner, cid, "assistant", f"[EMO:neutral] 回复 {tok_drop}", t + timedelta(seconds=3))

        if idx % 2 == 0:
            att = await attachments.store(
                "steins_gate", owner, cid, kind="image", name=f"c_{idx}.png", mime="image/png",
                data=BLANK_PNG, thumbnail=BLANK_PNG,
            )
        else:
            att = await attachments.store(
                "steins_gate", owner, cid, kind="file", name=f"c_{idx}.txt", mime="text/plain",
                data=f"cycle file {tok_drop}".encode("utf-8"), chars=32,
            )

        hdb = await get_db("steins_gate", "history")
        try:
            await hdb.execute("UPDATE attachments SET message_id=?, delivered=1 WHERE id=?", (m2_u, att["id"]))
            await hdb.commit()
        finally:
            await hdb.close()

        # Truncate Turn 2 on even cycles; delete whole conversation on all cycles.
        if idx % 2 == 0:
            await request_erasure(
                session_id=owner,
                identity_mode="self",
                worldline="steins_gate",
                conversation_id=cid,
                action="forget",
                forget_long_term=True,
                cutoff=(m2_u, m2_a),
            )
        await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
        await attachments.sweep_orphans("steins_gate")
        return tok_keep, tok_drop

    # Warm-up 1 cycle so any one-time lazy resources are initialized before FD baseline.
    await _run_one_cycle(0, "r5c4-warm")
    gc.collect()
    fd_before = _open_fd_count()

    sentinels: list[str] = []
    t_soak = time.perf_counter()
    for i in range(1, 101):
        tk, td = await _run_one_cycle(i, "r5c4")
        sentinels.append(tk)
        sentinels.append(td)
    soak_ms = (time.perf_counter() - t_soak) * 1000.0

    gc.collect()
    fd_after = _open_fd_count()
    fd_drift = fd_after - fd_before

    # Check leftover files in attachments folder (including .part files).
    att_dir = data_dir / "worldlines" / "steins_gate" / "attachments"
    leftover_files = [
        str(p.relative_to(data_dir))
        for p in sorted(att_dir.rglob("*"))
        if p.is_file()
    ] if att_dir.exists() else []

    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    mdb_path = Path(app_db._resolve_path("steins_gate", "memory"))

    hdb = await get_db("steins_gate", "history")
    try:
        pending_rows = int((await (await hdb.execute("SELECT COUNT(*) FROM pending_file_deletions")).fetchone())[0])
        remaining_convs = int((await (await hdb.execute("SELECT COUNT(*) FROM conversations WHERE session_id=?", (owner,))).fetchone())[0])
        remaining_atts = int((await (await hdb.execute("SELECT COUNT(*) FROM attachments")).fetchone())[0])
    finally:
        await hdb.close()

    # Check zero leaked sentinel tokens in SQL and raw bytes.
    raw_blob_files: list[tuple[str, bytes]] = []
    for p in sorted(data_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(data_dir)
        if rel.parts and rel.parts[0] == "backups":
            continue
        if p.name.endswith((".sqlite3", ".sqlite3-wal", ".sqlite3-shm")):
            raw_blob_files.append((str(rel), p.read_bytes()))

    raw_leaks: list[str] = []
    for tok in sentinels:
        needle = tok.encode("utf-8")
        if any(needle in blob for _, blob in raw_blob_files):
            raw_leaks.append(tok)

    sql_leaks: dict[str, list[str]] = {}
    for tok in (sentinels[0], sentinels[1], sentinels[100], sentinels[101], sentinels[-2], sentinels[-1]):
        hits = _sql_tables_contain_token(hdb_path, tok) + _sql_tables_contain_token(mdb_path, tok)
        if hits:
            sql_leaks[tok] = hits

    wal_sizes = _wal_sizes(data_dir)
    wal_clean = all(sz == 0 for sz in wal_sizes.values())
    integrity = _sqlite_integrity_check(data_dir)

    passed = (
        fd_drift == 0
        and len(leftover_files) == 0
        and pending_rows == 0
        and remaining_convs == 0
        and remaining_atts == 0
        and len(raw_leaks) == 0
        and not sql_leaks
        and wal_clean
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 4,
        "name": "100_cycle_rapid_lifecycle_soak",
        "passed": passed,
        "cycles": 100,
        "soak_ms": round(soak_ms, 2),
        "ms_per_cycle": round(soak_ms / 100.0, 2),
        "fd_before": fd_before,
        "fd_after": fd_after,
        "fd_drift": fd_drift,
        "leftover_files": leftover_files,
        "pending_file_deletions": pending_rows,
        "remaining_convs": remaining_convs,
        "remaining_atts": remaining_atts,
        "raw_leaks_count": len(raw_leaks),
        "sql_leaks": sql_leaks,
        "wal_sizes": wal_sizes,
        "wal_clean": wal_clean,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 5: Backup retention & multi-point restore chain
# ---------------------------------------------------------------------------

async def case5_backup_retention_and_multipoint_restore(seed: int, data_dir: Path) -> dict[str, Any]:
    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import backups, data_startup
    from app.services.conversations import conversation_service

    await init_db()
    owner = f"r5-c5-{seed}"
    base_now = datetime(2026, 9, 1, 8, 0, 0, tzinfo=timezone.utc)
    step_idx = 0

    cids: dict[str, str] = {}
    tokens: dict[str, str] = {}

    async def _add_conv(label: str) -> str:
        nonlocal step_idx
        step_idx += 1
        tok = f"r5c5-{label}-{seed}"
        rec = await conversation_service.create(
            owner, "steins_gate", identity_mode="self", title=f"conv-{label}",
            provider_id="deepseek", model_id="deepseek-flash",
        )
        cid = str(rec["id"])
        t = base_now + timedelta(minutes=step_idx)
        await _insert_msg(owner, cid, "user", f"备份链消息 {tok}", t)
        await _insert_msg(owner, cid, "assistant", f"[EMO:neutral] 回复 {tok}", t + timedelta(seconds=5))
        cids[label] = cid
        tokens[label] = tok
        return cid

    async def _del_conv(label: str) -> None:
        await conversation_service.delete(cids[label], owner, "steins_gate", forget_long_term=True)

    async def _present_labels() -> set[str]:
        hdb = await get_db("steins_gate", "history")
        try:
            rows = await (await hdb.execute(
                "SELECT id FROM conversations WHERE session_id=?", (owner,)
            )).fetchall()
            present_ids = {str(r["id"]) for r in rows}
            return {label for label, cid in cids.items() if cid in present_ids}
        finally:
            await hdb.close()

    weekly_ids: list[str] = []
    manual_ids: list[str] = []
    expected_at_backup: dict[str, set[str]] = {}
    active: set[str] = set()

    t_chain = time.perf_counter()

    # Interleave 6 weekly and 6 manual backups with conversation additions and deletions.
    timeline: list[tuple[str, list[str], list[str]]] = [
        ("weekly", ["w1"], []),
        ("manual", ["m1"], []),
        ("weekly", ["w2"], []),
        ("manual", ["m2"], []),
        ("weekly", ["w3"], ["w1"]),
        ("manual", ["m3"], []),
        ("weekly", ["w4"], []),
        ("manual", ["m4"], ["m1"]),
        ("weekly", ["w5"], []),
        ("manual", ["m5"], []),
        ("weekly", ["w6"], []),
        ("manual", ["m6"], ["w2"]),
    ]

    for reason, adds, dels in timeline:
        for lbl in adds:
            await _add_conv(lbl)
            active.add(lbl)
        for lbl in dels:
            await _del_conv(lbl)
            active.remove(lbl)
        manifest = backups.create_backup(reason)
        bid = str(manifest["id"])
        expected_at_backup[bid] = set(active)
        if reason == "weekly":
            weekly_ids.append(bid)
        else:
            manual_ids.append(bid)

    listed = backups.list_backups()
    retained_weekly = [b for b in listed if b["reason"] == "weekly"]
    retained_manual = [b for b in listed if b["reason"] == "manual"]

    # Retention rule in backups._prune: weekly keeps newest 3; manual is never pruned (all 6 kept).
    retention_ok = (
        len(retained_weekly) == 3
        and len(retained_manual) == 6
        and {b["id"] for b in retained_weekly} == set(weekly_ids[-3:])
        and {b["id"] for b in retained_manual} == set(manual_ids)
        and all(b["can_restore"] for b in retained_weekly + retained_manual)
    )
    integrity_before_restores = _sqlite_integrity_check(data_dir)

    # Multi-point restore chain:
    # 1. Restore earlier manual backup (manual_ids[1], after m2: {w1, m1, w2, m2})
    # 2. Restore earliest retained weekly backup (weekly_ids[3], after w4: {m1, w2, m2, w3, m3, w4})
    # 3. Restore latest backup (manual_ids[5], final state: {m2, w3, m3, w4, m4, w5, m5, w6, m6})
    restore_steps: list[dict[str, Any]] = []
    for step_name, target_bid in [
        ("earlier_manual_2", manual_ids[1]),
        ("earliest_retained_weekly_4", weekly_ids[3]),
        ("latest_manual_6", manual_ids[5]),
    ]:
        t0 = time.perf_counter()
        backups.schedule_restore(target_bid)
        app_db.reset_initialization_cache()
        avail, _ = await data_startup.initialize()
        step_ms = (time.perf_counter() - t0) * 1000.0
        actual_labels = await _present_labels() if avail else set()
        expected_labels = expected_at_backup[target_bid]
        step_integrity = _sqlite_integrity_check(data_dir)
        step_ok = (
            avail
            and actual_labels == expected_labels
            and all(v == "ok" for v in step_integrity.values())
        )
        restore_steps.append({
            "step": step_name,
            "backup_id": target_bid,
            "ok": step_ok,
            "ms": round(step_ms, 2),
            "available": avail,
            "expected": sorted(expected_labels),
            "actual": sorted(actual_labels),
            "integrity_ok": all(v == "ok" for v in step_integrity.values()),
        })

    total_ms = (time.perf_counter() - t_chain) * 1000.0
    passed = (
        retention_ok
        and all(v == "ok" for v in integrity_before_restores.values())
        and all(s["ok"] for s in restore_steps)
    )
    return {
        "case": 5,
        "name": "backup_retention_and_multipoint_restore_chain",
        "passed": passed,
        "total_ms": round(total_ms, 2),
        "retention": {
            "ok": retention_ok,
            "weekly_created": len(weekly_ids),
            "weekly_retained": len(retained_weekly),
            "manual_created": len(manual_ids),
            "manual_retained": len(retained_manual),
        },
        "integrity_before_restores_ok": all(v == "ok" for v in integrity_before_restores.values()),
        "restore_steps": restore_steps,
    }


# ---------------------------------------------------------------------------
# Subprocess orchestrator & CLI
# ---------------------------------------------------------------------------

def _run_case(case_num: int, seed: int) -> dict[str, Any]:
    data_dir = Path(tempfile.mkdtemp(prefix=f"amadeus_r5_c{case_num}_{seed}_"))
    try:
        _setup_env(data_dir)
        if case_num == 1:
            return asyncio.run(case1_bg_maintenance_racing_deletion_truncation(seed, data_dir))
        if case_num == 2:
            return asyncio.run(case2_partial_corruption_and_missing_aux_recovery(seed, data_dir))
        if case_num == 3:
            return asyncio.run(case3_ten_year_operational_spot_check(seed, data_dir))
        if case_num == 4:
            return asyncio.run(case4_100_cycle_lifecycle_soak(seed, data_dir))
        if case_num == 5:
            return asyncio.run(case5_backup_retention_and_multipoint_restore(seed, data_dir))
        raise ValueError(f"Unknown case: {case_num}")
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=73605, help="Deterministic seed")
    parser.add_argument("--case", type=int, default=None, help="Run a single case (1-5)")
    args = parser.parse_args()

    if args.case is not None:
        res = _run_case(args.case, args.seed)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    results: list[dict[str, Any]] = []
    for c in range(1, 6):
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
