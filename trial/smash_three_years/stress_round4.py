"""Round 4 escalated stress suite for AMADEUS on claude/long-run-base.

Usage:
    python trial/smash_three_years/stress_round4.py --seed 73604

Runs 5 isolated, offline subprocess stress scenarios under /tmp/:
  1. Concurrent multi-operation contention on a 1-year library
  2. Uncheckpointed WAL + stale -shm cold startup recovery
  3. Multi-worldline (steins_gate vs beta) bulk delete & backup/restore isolation
  4. Extreme single conversation (5,000 messages + 200 attachments) full lifecycle
  5. Extreme Unicode / CJK / emoji / SQL-wildcard fuzzing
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
# Case 1: Concurrent multi-operation contention on a 1-year library
# ---------------------------------------------------------------------------

async def case1_concurrent_contention_1yr(seed: int, data_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(ROOT / "trial" / "world.py"), str(data_dir), "--days", "365", "--seed", str(seed)],
        capture_output=True,
        text=True,
        check=True,
    )
    gen_s = time.perf_counter() - t0
    world_meta = json.loads(proc.stdout.strip().splitlines()[-1])

    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import backups, old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope

    await init_db()
    owner = "trial"

    # Discover all conversations in the 1-year library.
    hdb = await get_db("steins_gate", "history")
    try:
        rows = await (await hdb.execute(
            "SELECT id, title FROM conversations WHERE session_id=? ORDER BY created_at ASC",
            (owner,),
        )).fetchall()
    finally:
        await hdb.close()

    all_cids = [str(r["id"]) for r in rows]
    delete_cids = all_cids[:15]
    write_target_cids = all_cids[20:30]
    search_queries = ["乌龟", "拉面", "咖啡", "实验", "周末", "nonexistent_r4_miss"]
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")

    errors: list[str] = []
    locked_errors: list[str] = []
    written_tokens: list[tuple[str, str]] = []
    deleted_done: list[str] = []
    backups_done: list[str] = []
    searches_done = 0
    old_chats_done = 0

    base_now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)

    async def writer_worker(worker_idx: int) -> None:
        cid = write_target_cids[worker_idx % len(write_target_cids)]
        for step in range(4):
            tok = f"r4c1-write-{seed}-w{worker_idx}-s{step}"
            try:
                await _insert_msg(
                    owner, cid, "user", f"并发写入消息 {tok}",
                    base_now + timedelta(seconds=worker_idx * 10 + step),
                )
                written_tokens.append((cid, tok))
            except sqlite3.OperationalError as exc:
                locked_errors.append(f"writer[{worker_idx},{step}]: {exc}")
            except Exception as exc:
                errors.append(f"writer[{worker_idx},{step}]: {type(exc).__name__}: {exc}")

    async def search_worker(worker_idx: int) -> None:
        nonlocal searches_done
        for step in range(6):
            q = search_queries[(worker_idx + step) % len(search_queries)]
            try:
                await conversation_service.list_for_session(owner, "steins_gate", query=q)
                searches_done += 1
            except sqlite3.OperationalError as exc:
                locked_errors.append(f"search[{worker_idx},{step}]: {exc}")
            except Exception as exc:
                errors.append(f"search[{worker_idx},{step}]: {type(exc).__name__}: {exc}")

    async def old_chats_worker(worker_idx: int) -> None:
        nonlocal old_chats_done
        for step in range(4):
            q = search_queries[(worker_idx + step) % len(search_queries)]
            try:
                lk = old_chats.parse({"words": [q]})
                await old_chats.find(scope, lk, conversation_id=write_target_cids[0], in_view_from=None)
                old_chats_done += 1
            except sqlite3.OperationalError as exc:
                locked_errors.append(f"old_chats[{worker_idx},{step}]: {exc}")
            except Exception as exc:
                errors.append(f"old_chats[{worker_idx},{step}]: {type(exc).__name__}: {exc}")

    async def backup_worker(worker_idx: int) -> None:
        for step in range(2):
            try:
                manifest = await asyncio.to_thread(backups.create_backup, "manual")
                backups_done.append(str(manifest["id"]))
            except sqlite3.OperationalError as exc:
                locked_errors.append(f"backup[{worker_idx},{step}]: {exc}")
            except Exception as exc:
                errors.append(f"backup[{worker_idx},{step}]: {type(exc).__name__}: {exc}")

    async def delete_worker(cids_chunk: list[str], worker_idx: int) -> None:
        for cid in cids_chunk:
            try:
                await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
                deleted_done.append(cid)
            except sqlite3.OperationalError as exc:
                locked_errors.append(f"delete[{worker_idx},{cid}]: {exc}")
            except Exception as exc:
                errors.append(f"delete[{worker_idx},{cid}]: {type(exc).__name__}: {exc}")

    # Launch all concurrent writers, readers, old_chats, threaded backups, and deleters together.
    t_conc = time.perf_counter()
    tasks = [
        *[writer_worker(i) for i in range(6)],
        *[search_worker(i) for i in range(4)],
        *[old_chats_worker(i) for i in range(3)],
        *[backup_worker(i) for i in range(2)],
        delete_worker(delete_cids[0:5], 0),
        delete_worker(delete_cids[5:10], 1),
        delete_worker(delete_cids[10:15], 2),
    ]
    await asyncio.gather(*tasks)
    conc_ms = (time.perf_counter() - t_conc) * 1000.0

    # Ensure final erasure checkpoint completes cleanly after contention settles.
    checkpoint_ok = await app_db.checkpoint_erased("steins_gate", "history", "memory")
    wal_sizes_after = _wal_sizes(data_dir)
    wal_truncated = all(sz == 0 for sz in wal_sizes_after.values())

    # Verify all deleted conversations are gone and all non-deleted writes survived.
    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    hdb = await get_db("steins_gate", "history")
    try:
        surviving_deleted = []
        for cid in delete_cids:
            row = await (await hdb.execute("SELECT 1 FROM conversations WHERE id=?", (cid,))).fetchone()
            msg_row = await (await hdb.execute("SELECT 1 FROM messages WHERE conversation_id=?", (cid,))).fetchone()
            if row is not None or msg_row is not None:
                surviving_deleted.append(cid)

        missing_writes = []
        for cid, tok in written_tokens:
            row = await (await hdb.execute(
                "SELECT 1 FROM messages WHERE conversation_id=? AND instr(content, ?) > 0 LIMIT 1",
                (cid, tok),
            )).fetchone()
            if row is None:
                missing_writes.append(tok)
    finally:
        await hdb.close()

    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        not locked_errors
        and not errors
        and len(deleted_done) == len(delete_cids)
        and len(written_tokens) == 24
        and len(backups_done) == 4
        and not surviving_deleted
        and not missing_writes
        and checkpoint_ok
        and wal_truncated
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 1,
        "name": "concurrent_multi_op_contention_1yr",
        "passed": passed,
        "gen_1yr_s": round(gen_s, 2),
        "world_meta": world_meta,
        "contention_ms": round(conc_ms, 2),
        "writes_completed": len(written_tokens),
        "deletes_completed": len(deleted_done),
        "searches_completed": searches_done,
        "old_chats_completed": old_chats_done,
        "backups_completed": len(backups_done),
        "locked_errors": locked_errors,
        "errors": errors,
        "surviving_deleted_count": len(surviving_deleted),
        "missing_writes_count": len(missing_writes),
        "checkpoint_ok": checkpoint_ok,
        "wal_sizes_after": wal_sizes_after,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 2: Uncheckpointed WAL + stale -shm cold startup recovery
# ---------------------------------------------------------------------------

def _helper_case2_uncheckpointed_writer(data_dir: Path, seed: int) -> None:
    """Child process: commit rows with wal_autocheckpoint=0, then os._exit(0) without closing."""
    _setup_env(data_dir)
    from app import db as app_db

    owner = f"r4-c2-{seed}"
    cid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"r4-c2-conv-{seed}"))
    hist_tok = f"wal-uncheckpointed-hist-{seed}"
    mem_tok = f"wal-uncheckpointed-mem-{seed}"
    ts = "2026-08-01T10:00:00.000Z"

    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    mdb_path = Path(app_db._resolve_path("steins_gate", "memory"))

    # Keep both connections open until os._exit(0) so SQLite never auto-checkpoints on close.
    hconn = sqlite3.connect(str(hdb_path))
    hconn.execute("PRAGMA journal_mode=WAL")
    hconn.execute("PRAGMA wal_autocheckpoint=0")
    hconn.execute("PRAGMA foreign_keys=ON")
    hconn.execute(
        """INSERT INTO conversations(
               id, session_id, title, title_source, identity_mode, identity_acknowledged,
               provider_id, model_id, is_pinned, created_at, updated_at, last_active_at
           ) VALUES(?, ?, ?, 'manual', 'self', 1, 'deepseek', 'deepseek-flash', 0, ?, ?, ?)""",
        (cid, owner, f"wal-conv-{seed}", ts, ts, ts),
    )
    cur = hconn.execute(
        """INSERT INTO messages(session_id, conversation_id, role, content, translation, created_at)
           VALUES(?, ?, 'user', ?, NULL, ?)""",
        (owner, cid, f"未检查点事务记录 {hist_tok}", ts),
    )
    mid = int(cur.lastrowid)
    hconn.execute(
        """INSERT INTO messages(session_id, conversation_id, role, content, translation, created_at)
           VALUES(?, ?, 'assistant', '[EMO:neutral] 了解。', NULL, ?)""",
        (owner, cid, "2026-08-01T10:00:05.000Z"),
    )
    hconn.commit()

    mconn = sqlite3.connect(str(mdb_path))
    mconn.execute("PRAGMA journal_mode=WAL")
    mconn.execute("PRAGMA wal_autocheckpoint=0")
    diary_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"r4-c2-diary-{seed}"))
    mconn.execute(
        """INSERT INTO memory_diaries(
               diary_id, session_id, identity_mode, conversation_id,
               first_message_id, last_message_id, source_count, source_fingerprint,
               content_epoch, due_at, state, body_ja, body_zh, verified_phrases_json,
               written_at, created_at
           ) VALUES(?, ?, 'self', ?, ?, ?, 2, ?, 0, ?, 'written', ?, ?, ?, ?, ?)""",
        (
            diary_id, owner, cid, mid, mid + 1, f"fp-{seed}", ts,
            f"未チェックポイント記録 {mem_tok}", f"未检查点手记 {mem_tok}",
            json.dumps([mem_tok], ensure_ascii=False), ts, ts,
        ),
    )
    mconn.commit()

    out = {
        "owner": owner,
        "cid": cid,
        "mid": mid,
        "diary_id": diary_id,
        "hist_tok": hist_tok,
        "mem_tok": mem_tok,
        "hwal_bytes": Path(f"{hdb_path}-wal").stat().st_size if Path(f"{hdb_path}-wal").exists() else 0,
        "mwal_bytes": Path(f"{mdb_path}-wal").stat().st_size if Path(f"{mdb_path}-wal").exists() else 0,
        "hshm_exists": Path(f"{hdb_path}-shm").exists(),
        "mshm_exists": Path(f"{mdb_path}-shm").exists(),
    }
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    os._exit(0)


async def case2_uncheckpointed_wal_cold_recovery(seed: int, data_dir: Path) -> dict[str, Any]:
    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import backups, data_startup, old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope

    # 1. Initialize schema cleanly first, then close all handles.
    await init_db()
    await app_db.checkpoint_erased("steins_gate", "history", "memory")

    # 2. Spawn abrupt-exit child process that commits rows with wal_autocheckpoint=0.
    proc = subprocess.run(
        [
            sys.executable, str(Path(__file__).resolve()),
            "--helper-case2-writer", str(data_dir), "--seed", str(seed),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    meta = json.loads(proc.stdout.strip().splitlines()[-1])
    owner = meta["owner"]
    cid = meta["cid"]
    hist_tok = meta["hist_tok"]
    mem_tok = meta["mem_tok"]

    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    mdb_path = Path(app_db._resolve_path("steins_gate", "memory"))
    hwal_path = Path(f"{hdb_path}-wal")
    mwal_path = Path(f"{mdb_path}-wal")
    hshm_path = Path(f"{hdb_path}-shm")
    mshm_path = Path(f"{mdb_path}-shm")

    # Confirm rows live ONLY in -wal before recovery (not yet in main .sqlite3 files).
    hist_only_in_wal_pre = (
        hwal_path.exists()
        and hist_tok.encode("utf-8") in hwal_path.read_bytes()
        and hist_tok.encode("utf-8") not in hdb_path.read_bytes()
    )
    mem_only_in_wal_pre = (
        mwal_path.exists()
        and mem_tok.encode("utf-8") in mwal_path.read_bytes()
        and mem_tok.encode("utf-8") not in mdb_path.read_bytes()
    )
    stale_shm_present_pre = hshm_path.exists() and mshm_path.exists()

    # 3. Cold startup via data_startup.initialize() on the uncheckpointed WAL + stale -shm.
    app_db.reset_initialization_cache()
    t0 = time.perf_counter()
    avail, existing = await data_startup.initialize()
    startup_ms = (time.perf_counter() - t0) * 1000.0
    startup_status = data_startup.current_status()

    # 4. Verify committed rows are readable, and search / old_chats / backup / delete work.
    errors: list[str] = []
    hist_readable = False
    mem_readable = False
    search_found = False
    old_chats_found = False
    backup_ok = False
    delete_ok = False

    if avail:
        try:
            hdb = await get_db("steins_gate", "history")
            try:
                row = await (await hdb.execute(
                    "SELECT content FROM messages WHERE conversation_id=? AND instr(content, ?) > 0",
                    (cid, hist_tok),
                )).fetchone()
                hist_readable = row is not None
            finally:
                await hdb.close()

            mdb = await get_db("steins_gate", "memory")
            try:
                row = await (await mdb.execute(
                    "SELECT body_zh FROM memory_diaries WHERE diary_id=? AND instr(body_zh, ?) > 0",
                    (meta["diary_id"], mem_tok),
                )).fetchone()
                mem_readable = row is not None
            finally:
                await mdb.close()

            s_hits = await conversation_service.list_for_session(owner, "steins_gate", query=hist_tok)
            search_found = any(str(c["id"]) == cid for c in s_hits)

            scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")
            lk = old_chats.parse({"words": [hist_tok]})
            passages = await old_chats.find(scope, lk, conversation_id="other-conv", in_view_from=None)
            old_chats_found = len(passages) >= 1

            manifest = backups.create_backup("manual")
            backup_ok = bool(manifest.get("id"))

            await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
            delete_ok = not _sql_tables_contain_token(hdb_path, hist_tok)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")

    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        hist_only_in_wal_pre
        and mem_only_in_wal_pre
        and stale_shm_present_pre
        and avail
        and existing
        and startup_status.get("status") == "ok"
        and hist_readable
        and mem_readable
        and search_found
        and old_chats_found
        and backup_ok
        and delete_ok
        and not errors
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 2,
        "name": "uncheckpointed_wal_stale_shm_cold_recovery",
        "passed": passed,
        "pre_recovery": {
            "hwal_bytes": meta["hwal_bytes"],
            "mwal_bytes": meta["mwal_bytes"],
            "hist_only_in_wal": hist_only_in_wal_pre,
            "mem_only_in_wal": mem_only_in_wal_pre,
            "stale_shm_present": stale_shm_present_pre,
        },
        "startup_ms": round(startup_ms, 2),
        "avail": avail,
        "existing": existing,
        "startup_status": startup_status,
        "hist_readable": hist_readable,
        "mem_readable": mem_readable,
        "search_found": search_found,
        "old_chats_found": old_chats_found,
        "backup_ok": backup_ok,
        "delete_ok": delete_ok,
        "errors": errors,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 3: Multi-worldline (steins_gate vs beta) bulk delete & backup/restore isolation
# ---------------------------------------------------------------------------

async def case3_multi_worldline_isolation(seed: int, data_dir: Path) -> dict[str, Any]:
    import httpx

    sent_payloads: list[dict[str, Any]] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        body = (
            'data: {"choices":[{"delta":{"content":"[EMO:neutral] 了解したわ。"}}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    class CapturingClient(httpx.AsyncClient):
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

    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import attachments, backups, data_startup, old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.diaries import commit_diary, list_diaries, register_diary_window
    from app.services.memory_v11.jobs import enqueue_memory_job, process_memory_job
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
    owner = f"r4-c3-{seed}"
    now = datetime(2026, 8, 10, 9, 0, 0, tzinfo=timezone.utc)

    async def _populate_worldline(wl: str, prefix: str) -> dict[str, Any]:
        cids: list[str] = []
        tokens: list[str] = []
        att_paths: list[str] = []
        for idx in range(3):
            tok = f"{prefix}-secret-{seed}-{idx}"
            tokens.append(tok)
            rec = await conversation_service.create(
                owner, wl, identity_mode="self", title=f"{prefix}-title-{tok}",
                provider_id="deepseek", model_id="deepseek-flash",
            )
            cid = str(rec["id"])
            cids.append(cid)
            u_mid = await _insert_msg(
                owner, cid, "user", f"世界线 {wl} 的记录 {tok}", now + timedelta(minutes=idx * 5), worldline=wl,
            )
            a_mid = await _insert_msg(
                owner, cid, "assistant", f"[EMO:neutral] {tok} を覚えておくわ。",
                now + timedelta(minutes=idx * 5, seconds=10), worldline=wl,
            )
            att = await attachments.store(
                wl, owner, cid, kind="image", name=f"{tok}.png", mime="image/png",
                data=BLANK_PNG, thumbnail=BLANK_PNG,
            )
            hdb = await get_db(wl, "history")
            try:
                await hdb.execute("UPDATE attachments SET delivered=1, message_id=? WHERE id=?", (u_mid, att["id"]))
                row = await (await hdb.execute(
                    "SELECT file_path, thumbnail_path FROM attachments WHERE id=?", (att["id"],)
                )).fetchone()
                att_paths.append(str(row["file_path"]))
                if row["thumbnail_path"]:
                    att_paths.append(str(row["thumbnail_path"]))
                await hdb.commit()
            finally:
                await hdb.close()

            job = await enqueue_memory_job(
                session_id=owner, worldline=wl, conversation_id=cid,
                identity_mode="self", source_message_id=u_mid,
                provider_id="deepseek", model_id="deepseek-flash",
            )

            async def _extract(token=tok, wl_name=wl, **_kw: Any) -> dict[str, Any]:
                return {
                    "observations": [
                        {
                            "observation_ref": "o1",
                            "display_text": f"重要线索 {token}",
                            "fact_text": f"重要线索 {token}",
                            "semantic": {
                                "subject": "user",
                                "predicate": f"clue_{wl_name}_{token}",
                                "object": {"value": token},
                                "polarity": "positive",
                                "qualifiers": {},
                            },
                            "evidence_kind": "direct_user",
                            "memory_class": "stable_candidate",
                            "confidence": 0.95,
                            "topic_label": f"{wl_name}-general-notes",
                            "expires_at": None,
                            "relation": "new",
                            "candidate_index": None,
                            "reanalysis_target_observation_index": None,
                        }
                    ],
                    "operations": [],
                }

            await process_memory_job(job_id=job["job_id"], memory_completion=_extract, worldline=wl)

            did = await register_diary_window(
                session_id=owner, identity_mode="self", worldline=wl,
                conversation_id=cid, first_message_id=u_mid, last_message_id=a_mid,
                due_at=now - timedelta(minutes=1),
            )
            assert did is not None
            committed = await commit_diary(
                session_id=owner, identity_mode="self", worldline=wl,
                diary_id=did, body_ja=f"{tok} の記録。", body_zh=f"关于 {tok} 的手记。",
                verified_phrases=[tok],
            )
            assert committed
        return {"cids": cids, "tokens": tokens, "att_paths": att_paths}

    sg_data = await _populate_worldline("steins_gate", "sg")
    beta_data = await _populate_worldline("beta", "beta")

    # 1. Take backup containing both worldlines.
    t_b = time.perf_counter()
    backup_both = backups.create_backup("manual")
    backup_ms = (time.perf_counter() - t_b) * 1000.0

    # 2. Bulk-delete all steins_gate conversations with forget_long_term=True.
    t_d = time.perf_counter()
    for cid in sg_data["cids"]:
        await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
    await attachments.sweep_orphans("steins_gate")
    delete_sg_ms = (time.perf_counter() - t_d) * 1000.0

    # 3. Verify beta is 100% intact.
    beta_hdb = Path(app_db._resolve_path("beta", "history"))
    beta_mdb = Path(app_db._resolve_path("beta", "memory"))
    beta_convs = await conversation_service.list_for_session(owner, "beta")
    beta_diaries = await list_diaries(session_id=owner, identity_mode="self", worldline="beta")
    beta_tokens_in_hdb = all(bool(_sql_tables_contain_token(beta_hdb, t)) for t in beta_data["tokens"])
    beta_tokens_in_mdb = all(bool(_sql_tables_contain_token(beta_mdb, t)) for t in beta_data["tokens"])
    beta_atts_exist = all((data_dir / p).exists() for p in beta_data["att_paths"])
    beta_conv_ids = {str(c["id"]) for c in beta_convs}
    beta_intact = (
        set(beta_data["cids"]).issubset(beta_conv_ids)
        and len(beta_diaries["diaries"]) == 3
        and beta_tokens_in_hdb
        and beta_tokens_in_mdb
        and beta_atts_exist
    )

    # 4. Verify steins_gate tokens are completely gone from DB, raw bytes, search, old_chats, disk, & next model request.
    sg_hdb = Path(app_db._resolve_path("steins_gate", "history"))
    sg_mdb = Path(app_db._resolve_path("steins_gate", "memory"))
    sg_leaks_sql: dict[str, list[str]] = {}
    sg_leaks_raw: dict[str, list[str]] = {}
    sg_leaks_search: list[str] = []
    sg_leaks_old_chats: list[str] = []

    sg_scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")
    for tok in sg_data["tokens"]:
        sql_hits = _sql_tables_contain_token(sg_hdb, tok) + _sql_tables_contain_token(sg_mdb, tok)
        if sql_hits:
            sg_leaks_sql[tok] = sql_hits
        raw_hits = _db_files_contain_token(data_dir, tok, include_backups=False)
        if raw_hits:
            sg_leaks_raw[tok] = raw_hits
        if await conversation_service.list_for_session(owner, "steins_gate", query=tok):
            sg_leaks_search.append(tok)
        lk = old_chats.parse({"words": [tok]})
        if await old_chats.find(sg_scope, lk, conversation_id="probe-cid", in_view_from=None):
            sg_leaks_old_chats.append(tok)

    sg_atts_remaining = [p for p in sg_data["att_paths"] if (data_dir / p).exists()]

    # Capture next outbound model request in a fresh steins_gate conversation.
    probe_rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="post-delete-probe",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    probe_cid = str(probe_rec["id"])
    state = SessionState(owner)
    state.worldline = "steins_gate"
    state.identity_mode = "self"
    state.enable_tts = False
    state.provider_id = "deepseek"
    state.model = "deepseek-flash"
    state.reasoning_effort = "high"
    state.api_key = "no-key"
    state.conversation_id = probe_cid
    await state.reload_history()
    state.append_message({"role": "user", "content": "刚才我们聊过什么重要线索吗？", "id": None})
    frames_probe: asyncio.Queue = asyncio.Queue()
    await processor_loop(state, "刚才我们聊过什么重要线索吗？", frames_probe, state.current_epoch)

    payload_dump = json.dumps(sent_payloads, ensure_ascii=False)
    sg_leaks_payload = [t for t in sg_data["tokens"] if t in payload_dump]
    beta_leaks_in_sg_payload = [t for t in beta_data["tokens"] if t in payload_dump]

    # 5. Restore backup and verify BOTH worldlines return faithfully.
    t_r = time.perf_counter()
    backups.schedule_restore(backup_both["id"])
    app_db.reset_initialization_cache()
    avail_after_restore, _ = await data_startup.initialize()
    restore_ms = (time.perf_counter() - t_r) * 1000.0
    restore_status = data_startup.current_status()

    sg_convs_restored = await conversation_service.list_for_session(owner, "steins_gate")
    beta_convs_restored = await conversation_service.list_for_session(owner, "beta")
    sg_diaries_restored = await list_diaries(session_id=owner, identity_mode="self", worldline="steins_gate")
    beta_diaries_restored = await list_diaries(session_id=owner, identity_mode="self", worldline="beta")

    sg_restored_ids = {str(c["id"]) for c in sg_convs_restored}
    beta_restored_ids = {str(c["id"]) for c in beta_convs_restored}
    sg_restored_ok = (
        set(sg_data["cids"]).issubset(sg_restored_ids)
        and probe_cid not in sg_restored_ids
        and len(sg_diaries_restored["diaries"]) == 3
        and all(bool(_sql_tables_contain_token(sg_hdb, t)) for t in sg_data["tokens"])
        and all(bool(_sql_tables_contain_token(sg_mdb, t)) for t in sg_data["tokens"])
        and all((data_dir / p).exists() for p in sg_data["att_paths"])
    )
    beta_restored_ok = (
        set(beta_data["cids"]).issubset(beta_restored_ids)
        and len(beta_diaries_restored["diaries"]) == 3
        and all(bool(_sql_tables_contain_token(beta_hdb, t)) for t in beta_data["tokens"])
        and all(bool(_sql_tables_contain_token(beta_mdb, t)) for t in beta_data["tokens"])
        and all((data_dir / p).exists() for p in beta_data["att_paths"])
    )
    integrity = _sqlite_integrity_check(data_dir)

    passed = (
        beta_intact
        and not sg_leaks_sql
        and not sg_leaks_raw
        and not sg_leaks_search
        and not sg_leaks_old_chats
        and not sg_atts_remaining
        and len(sent_payloads) >= 1
        and not sg_leaks_payload
        and not beta_leaks_in_sg_payload
        and avail_after_restore
        and restore_status.get("status") == "ok"
        and sg_restored_ok
        and beta_restored_ok
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 3,
        "name": "multi_worldline_bulk_delete_and_backup_restore_isolation",
        "passed": passed,
        "backup_ms": round(backup_ms, 2),
        "delete_sg_ms": round(delete_sg_ms, 2),
        "restore_ms": round(restore_ms, 2),
        "beta_intact_after_sg_delete": beta_intact,
        "beta_intact_detail": {
            "convs": len(beta_convs),
            "diaries": len(beta_diaries["diaries"]),
            "tokens_in_hdb": beta_tokens_in_hdb,
            "tokens_in_mdb": beta_tokens_in_mdb,
            "atts_exist": beta_atts_exist,
        },
        "sg_leaks_sql": sg_leaks_sql,
        "sg_leaks_raw": sg_leaks_raw,
        "sg_leaks_search": sg_leaks_search,
        "sg_leaks_old_chats": sg_leaks_old_chats,
        "sg_atts_remaining_count": len(sg_atts_remaining),
        "sent_payloads_count": len(sent_payloads),
        "sg_leaks_payload": sg_leaks_payload,
        "beta_leaks_in_sg_payload": beta_leaks_in_sg_payload,
        "avail_after_restore": avail_after_restore,
        "restore_status": restore_status,
        "sg_restored_ok": sg_restored_ok,
        "sg_restored_detail": {
            "convs": len(sg_convs_restored),
            "diaries": len(sg_diaries_restored["diaries"]),
            "tokens_in_hdb": all(bool(_sql_tables_contain_token(sg_hdb, t)) for t in sg_data["tokens"]),
            "tokens_in_mdb": all(bool(_sql_tables_contain_token(sg_mdb, t)) for t in sg_data["tokens"]),
            "atts_exist": all((data_dir / p).exists() for p in sg_data["att_paths"]),
        },
        "beta_restored_ok": beta_restored_ok,
        "beta_restored_detail": {
            "convs": len(beta_convs_restored),
            "diaries": len(beta_diaries_restored["diaries"]),
            "tokens_in_hdb": all(bool(_sql_tables_contain_token(beta_hdb, t)) for t in beta_data["tokens"]),
            "tokens_in_mdb": all(bool(_sql_tables_contain_token(beta_mdb, t)) for t in beta_data["tokens"]),
            "atts_exist": all((data_dir / p).exists() for p in beta_data["att_paths"]),
        },
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 4: Extreme single conversation (5,000 messages + 200 attachments)
# ---------------------------------------------------------------------------

async def case4_extreme_single_conv_5k_200att(seed: int, data_dir: Path) -> dict[str, Any]:
    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import attachments, backups
    from app.services.conversations import conversation_service
    from app.services.prompt_compiler import compile_for_session
    from app.services.provider_runtime import provider_registry
    from app.services.turn_pipeline.session_state import SessionState

    await init_db()
    owner = f"r4-c4-{seed}"
    now = datetime(2026, 9, 1, 8, 0, 0, tzinfo=timezone.utc)

    rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title=f"extreme-5k-{seed}",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid = str(rec["id"])

    tok_start = f"r4c4-start-{seed}-alpha"
    tok_mid = f"r4c4-mid-{seed}-beta"
    tok_end = f"r4c4-end-{seed}-gamma"
    sentinels = [tok_start, tok_mid, tok_end]

    # 1. Insert 5,000 messages in a single transaction.
    t_gen = time.perf_counter()
    rows_to_insert: list[tuple[str, str, str, str, None, str]] = []
    for i in range(5000):
        role = "user" if i % 2 == 0 else "assistant"
        ts = (now + timedelta(seconds=i * 3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        if i == 0:
            content = f"第一条消息 {tok_start}"
        elif i == 2500:
            content = f"中间锚点消息 {tok_mid} 关于量子计算与时间机器的笔记"
        elif i == 4998:
            content = f"末尾锚点消息 {tok_end}"
        elif role == "user":
            content = f"第 {i} 条长对话记录，讨论实验装置、数据日志与状态编号 #{i}。"
        else:
            content = f"[EMO:neutral] 第 {i} 条回复：データ確認済み、番号 {i}。"
        rows_to_insert.append((owner, cid, role, content, None, ts))

    hdb = await get_db("steins_gate", "history")
    try:
        await hdb.executemany(
            """INSERT INTO messages(session_id, conversation_id, role, content, translation, created_at)
               VALUES(?, ?, ?, ?, ?, ?)""",
            rows_to_insert,
        )
        last_ts = rows_to_insert[-1][5]
        await hdb.execute("UPDATE conversations SET updated_at=?, last_active_at=? WHERE id=?", (last_ts, last_ts, cid))
        msg_ids = [
            int(r[0])
            for r in await (await hdb.execute(
                "SELECT id FROM messages WHERE conversation_id=? AND role='user' ORDER BY id ASC", (cid,)
            )).fetchall()
        ]
        await hdb.commit()
    finally:
        await hdb.close()

    # 2. Store 200 attachments (100 images with thumbnails + 100 text files) and bind to messages.
    att_ids: list[str] = []
    for i in range(200):
        if i < 100:
            att = await attachments.store(
                "steins_gate", owner, cid, kind="image", name=f"img_{i:03d}.png",
                mime="image/png", data=BLANK_PNG, thumbnail=BLANK_PNG,
            )
        else:
            payload = f"attachment payload {i} {tok_mid}".encode("utf-8")
            att = await attachments.store(
                "steins_gate", owner, cid, kind="file", name=f"doc_{i:03d}.txt",
                mime="text/plain", data=payload, chars=len(payload),
            )
        att_ids.append(str(att["id"]))

    hdb = await get_db("steins_gate", "history")
    try:
        bind_rows = [(msg_ids[i % len(msg_ids)], aid) for i, aid in enumerate(att_ids)]
        await hdb.executemany("UPDATE attachments SET message_id=?, delivered=1 WHERE id=?", bind_rows)
        att_disk_rows = await (await hdb.execute(
            "SELECT file_path, thumbnail_path FROM attachments WHERE conversation_id=?", (cid,)
        )).fetchall()
        await hdb.commit()
    finally:
        await hdb.close()
    gen_ms = (time.perf_counter() - t_gen) * 1000.0

    disk_paths: list[Path] = []
    for r in att_disk_rows:
        disk_paths.append(data_dir / str(r["file_path"]))
        if r["thumbnail_path"]:
            disk_paths.append(data_dir / str(r["thumbnail_path"]))
    pre_files_exist = sum(1 for p in disk_paths if p.exists())

    # 3. Measure reload_history.
    state = SessionState(owner)
    state.worldline = "steins_gate"
    state.identity_mode = "self"
    state.provider_id = "deepseek"
    state.model = "deepseek-flash"
    state.conversation_id = cid

    t0 = time.perf_counter()
    await state.reload_history()
    reload_ms = (time.perf_counter() - t0) * 1000.0
    reloaded_count = len(state.history)

    # 4. Measure search.
    t0 = time.perf_counter()
    search_hits = await conversation_service.list_for_session(owner, "steins_gate", query=tok_mid)
    search_ms = (time.perf_counter() - t0) * 1000.0
    search_ok = any(str(c["id"]) == cid for c in search_hits)

    # 5. Measure compile_for_session.
    snap = provider_registry.snapshot("deepseek", "deepseek-flash")
    t0 = time.perf_counter()
    compiled = await compile_for_session(state, "回顾一下刚才的笔记", provider=snap)
    compile_ms = (time.perf_counter() - t0) * 1000.0
    sys_chars = len(compiled.system_prompt) if hasattr(compiled, "system_prompt") else len(str(compiled))
    compile_ok = sys_chars >= 100

    # 6. Measure create_backup.
    t0 = time.perf_counter()
    manifest = backups.create_backup("manual")
    backup_ms = (time.perf_counter() - t0) * 1000.0
    backup_ok = bool(manifest.get("id"))

    # 7. Measure full delete + sweep_orphans.
    t0 = time.perf_counter()
    await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
    await attachments.sweep_orphans("steins_gate")
    delete_ms = (time.perf_counter() - t0) * 1000.0

    # 8. Verify all 200 attachment files + 100 thumbnails + tombstones + tokens are gone.
    remaining_files = [str(p.relative_to(data_dir)) for p in disk_paths if p.exists()]
    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    hdb = await get_db("steins_gate", "history")
    try:
        remaining_tombstones = int(
            (await (await hdb.execute("SELECT COUNT(*) FROM pending_file_deletions")).fetchone())[0]
        )
        remaining_att_rows = int(
            (await (await hdb.execute("SELECT COUNT(*) FROM attachments WHERE conversation_id=?", (cid,))).fetchone())[0]
        )
        remaining_msg_rows = int(
            (await (await hdb.execute("SELECT COUNT(*) FROM messages WHERE conversation_id=?", (cid,))).fetchone())[0]
        )
    finally:
        await hdb.close()

    sql_leaks = {t: _sql_tables_contain_token(hdb_path, t) for t in sentinels if _sql_tables_contain_token(hdb_path, t)}
    raw_leaks = {
        t: _db_files_contain_token(data_dir, t, include_backups=False)
        for t in sentinels
        if _db_files_contain_token(data_dir, t, include_backups=False)
    }
    integrity = _sqlite_integrity_check(data_dir)

    passed = (
        pre_files_exist == 300
        and reloaded_count > 0
        and search_ok
        and compile_ok
        and backup_ok
        and len(remaining_files) == 0
        and remaining_tombstones == 0
        and remaining_att_rows == 0
        and remaining_msg_rows == 0
        and not sql_leaks
        and not raw_leaks
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 4,
        "name": "extreme_single_conv_5k_msgs_200_attachments",
        "passed": passed,
        "pre_files_exist": pre_files_exist,
        "reloaded_history_len": reloaded_count,
        "timings_ms": {
            "setup_5k_200att": round(gen_ms, 2),
            "reload_history": round(reload_ms, 2),
            "search": round(search_ms, 2),
            "compile_for_session": round(compile_ms, 2),
            "create_backup": round(backup_ms, 2),
            "delete_and_sweep": round(delete_ms, 2),
        },
        "search_ok": search_ok,
        "compile_ok": compile_ok,
        "backup_ok": backup_ok,
        "remaining_files_count": len(remaining_files),
        "remaining_tombstones": remaining_tombstones,
        "remaining_att_rows": remaining_att_rows,
        "remaining_msg_rows": remaining_msg_rows,
        "sql_leaks": sql_leaks,
        "raw_leaks": raw_leaks,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 5: Extreme Unicode / CJK / emoji / SQL-wildcard fuzzing
# ---------------------------------------------------------------------------

async def case5_unicode_wildcard_fuzz(seed: int, data_dir: Path) -> dict[str, Any]:
    from app import db as app_db
    from app.db import get_db, init_db
    from app.services import backups, data_startup, old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope

    await init_db()
    owner = f"r4-c5-{seed}"
    now = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)

    # Adversarial payloads + clean control payload (contains NO %, _, quotes, backslashes, or emoji).
    # Use hyphenated keys so ONLY "wildcard" contains '_' in its title/messages.
    payloads = {
        "wildcard": f"100%_discount_deal_%__% marker-wc-{seed}",
        "quotes-bs": f"""'single' "double" \\backslash\\\\ '' "" ;-- DROP TABLE messages; marker-qb-{seed}""",
        "cjk-emoji-zwj": ("👨‍👩‍👧‍👦👩‍🔬🏳️‍🌈🇯🇵龍🐉紅莉栖🧪世界線変動率 " * 25) + f"marker-zwj-{seed}",
        "nfkc-fullwidth": f"ＡＢＣ１２３　ｶﾀｶﾅ 全角半角混合 marker-fw-{seed}",
        "nfkc-halfwidth": f"ABC123 カタカナ 全角半角混合 marker-hw-{seed}",
        "control": f"plain control entry without special chars {seed}",
    }

    cids: dict[str, str] = {}
    for idx, (key, text) in enumerate(payloads.items()):
        rec = await conversation_service.create(
            owner, "steins_gate", identity_mode="self", title=f"fuzz-{key}",
            provider_id="deepseek", model_id="deepseek-flash",
        )
        cid = str(rec["id"])
        cids[key] = cid
        await _insert_msg(owner, cid, "user", text, now + timedelta(minutes=idx))
        await _insert_msg(
            owner, cid, "assistant", f"[EMO:neutral] 了解 ({key})。", now + timedelta(minutes=idx, seconds=5)
        )

    errors: list[str] = []

    # 1. Verify search does NOT over-match SQL LIKE wildcards (%) or (_) and does not crash.
    search_checks: dict[str, Any] = {}
    try:
        pct_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query="%")}
        und_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query="_")}
        sq_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query="'single'")}
        dq_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query='"double"')}
        bs_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query="\\backslash\\\\")}
        zwj_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query="👨‍👩‍👧‍👦")}
        cjk_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query="龍🐉紅莉栖🧪")}
        fw_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query="ＡＢＣ１２３")}
        hw_hits = {str(c["id"]) for c in await conversation_service.list_for_session(owner, "steins_gate", query="ABC123")}

        search_checks = {
            "pct_exact": pct_hits == {cids["wildcard"]},
            "und_exact": und_hits == {cids["wildcard"]},
            "control_not_matched_by_pct": cids["control"] not in pct_hits,
            "control_not_matched_by_und": cids["control"] not in und_hits,
            "single_quote_hit": cids["quotes-bs"] in sq_hits,
            "double_quote_hit": cids["quotes-bs"] in dq_hits,
            "backslash_hit": cids["quotes-bs"] in bs_hits,
            "zwj_hit": cids["cjk-emoji-zwj"] in zwj_hits,
            "cjk_emoji_hit": cids["cjk-emoji-zwj"] in cjk_hits,
            "fullwidth_hit": cids["nfkc-fullwidth"] in fw_hits,
            "halfwidth_hit": cids["nfkc-halfwidth"] in hw_hits,
        }
    except Exception as exc:
        errors.append(f"search: {type(exc).__name__}: {exc}")

    # 2. Verify old_chats.find handles all adversarial queries without crashing or over-matching control.
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")
    old_chats_checks: dict[str, Any] = {}
    try:
        for q_name, q_word, expect_cid in [
            ("pct", "%", cids["wildcard"]),
            ("und", "_", cids["wildcard"]),
            ("quote", "'single'", cids["quotes-bs"]),
            ("zwj", "👨‍👩‍👧‍👦", cids["cjk-emoji-zwj"]),
            ("cjk", "紅莉栖", cids["cjk-emoji-zwj"]),
            ("nfkc_fw_to_hw", "ＡＢＣ１２３", cids["nfkc-fullwidth"]),
        ]:
            lk = old_chats.parse({"words": [q_word]})
            passages = await old_chats.find(scope, lk, conversation_id="probe-cid", in_view_from=None)
            hit_cids = {p.conversation_id for p in passages}
            old_chats_checks[q_name] = {
                "matched_cids": sorted(hit_cids),
                "control_excluded": cids["control"] not in hit_cids,
                "expected_present": expect_cid in hit_cids if lk.words else True,
            }
    except Exception as exc:
        errors.append(f"old_chats: {type(exc).__name__}: {exc}")

    # 3. Backup, delete an adversarial conversation, restore, and verify exact string preservation.
    backup_snap = backups.create_backup("manual")
    await conversation_service.delete(cids["cjk-emoji-zwj"], owner, "steins_gate", forget_long_term=True)

    backups.schedule_restore(backup_snap["id"])
    app_db.reset_initialization_cache()
    avail_restore, _ = await data_startup.initialize()

    exact_preserved: dict[str, bool] = {}
    hdb = await get_db("steins_gate", "history")
    try:
        for key, expected_text in payloads.items():
            row = await (await hdb.execute(
                "SELECT content FROM messages WHERE conversation_id=? AND role='user' LIMIT 1",
                (cids[key],),
            )).fetchone()
            exact_preserved[key] = row is not None and str(row["content"]) == expected_text
    finally:
        await hdb.close()

    # 4. Delete all adversarial conversations and verify complete erasure while control survives.
    adversarial_keys = ["wildcard", "quotes-bs", "cjk-emoji-zwj", "nfkc-fullwidth", "nfkc-halfwidth"]
    markers = [f"marker-wc-{seed}", f"marker-qb-{seed}", f"marker-zwj-{seed}", f"marker-fw-{seed}", f"marker-hw-{seed}"]
    for key in adversarial_keys:
        await conversation_service.delete(cids[key], owner, "steins_gate", forget_long_term=True)

    hdb_path = Path(app_db._resolve_path("steins_gate", "history"))
    sql_leaks = {m: _sql_tables_contain_token(hdb_path, m) for m in markers if _sql_tables_contain_token(hdb_path, m)}
    raw_leaks = {
        m: _db_files_contain_token(data_dir, m, include_backups=False)
        for m in markers
        if _db_files_contain_token(data_dir, m, include_backups=False)
    }
    control_survives = bool(_sql_tables_contain_token(hdb_path, payloads["control"]))
    integrity = _sqlite_integrity_check(data_dir)

    passed = (
        not errors
        and bool(search_checks)
        and all(search_checks.values())
        and all(v["control_excluded"] and v["expected_present"] for v in old_chats_checks.values())
        and avail_restore
        and all(exact_preserved.values())
        and not sql_leaks
        and not raw_leaks
        and control_survives
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 5,
        "name": "unicode_cjk_emoji_sql_wildcard_fuzzing",
        "passed": passed,
        "search_checks": search_checks,
        "old_chats_checks": old_chats_checks,
        "avail_restore": avail_restore,
        "exact_preserved": exact_preserved,
        "sql_leaks": sql_leaks,
        "raw_leaks": raw_leaks,
        "control_survives": control_survives,
        "errors": errors,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Subprocess orchestrator & CLI
# ---------------------------------------------------------------------------

def _run_case(case_num: int, seed: int) -> dict[str, Any]:
    data_dir = Path(tempfile.mkdtemp(prefix=f"amadeus_r4_c{case_num}_{seed}_"))
    try:
        _setup_env(data_dir)
        if case_num == 1:
            return asyncio.run(case1_concurrent_contention_1yr(seed, data_dir))
        if case_num == 2:
            return asyncio.run(case2_uncheckpointed_wal_cold_recovery(seed, data_dir))
        if case_num == 3:
            return asyncio.run(case3_multi_worldline_isolation(seed, data_dir))
        if case_num == 4:
            return asyncio.run(case4_extreme_single_conv_5k_200att(seed, data_dir))
        if case_num == 5:
            return asyncio.run(case5_unicode_wildcard_fuzz(seed, data_dir))
        raise ValueError(f"Unknown case: {case_num}")
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=73604, help="Deterministic seed")
    parser.add_argument("--case", type=int, default=None, help="Run a single case (1-5)")
    parser.add_argument("--helper-case2-writer", type=str, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.helper_case2_writer:
        _helper_case2_uncheckpointed_writer(Path(args.helper_case2_writer), args.seed)
        return 0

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
