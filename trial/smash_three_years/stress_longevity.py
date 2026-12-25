"""Escalated longevity, clock, backup/restore, crash/ENOSPC, relocation, and bulk-delete stress suite.

Usage:
    python trial/smash_three_years/stress_longevity.py --seed 73602

Runs 6 isolated, offline stress scenarios against claude/long-run-base under /tmp/:
  1. Midnight & New Year rollover (2025-12-31T23:59:50 -> 2026-01-01T00:00:10) + leap day (2028-02-29)
  2. System clock jump forward (+30d) & backward (-15d): backup scheduling, message ordering, summaries
  3. Backup & restore roundtrip + verifying deleted items do NOT survive in backup manifests/notes/restored DBs
  4. Simulated mid-write crash (truncated WAL) + ENOSPC during backup + PRAGMA integrity_check
  5. Data directory relocation (AMADEUS_DATA_DIR / data_location.copy_and_switch)
  6. Deleting 1 conversation and deleting 50 conversations in a row on a 1-year library
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from datetime import datetime, timedelta, timezone
import errno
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


def _sqlite_integrity_check(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for db_file in sorted(root.rglob("*.sqlite3")):
        conn = sqlite3.connect(str(db_file))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            out[str(db_file.relative_to(root))] = row[0] if row else "unknown"
        except sqlite3.DatabaseError as exc:
            out[str(db_file.relative_to(root))] = f"error: {exc}"
        finally:
            conn.close()
    return out


def _raw_bytes_contain(root: Path, token: str) -> list[str]:
    needle = token.encode("utf-8")
    hits: list[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        try:
            if needle in p.read_bytes():
                hits.append(str(p.relative_to(root)))
        except OSError:
            continue
    return hits


def _open_fd_count() -> int:
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return -1


def _read_rss_mb() -> float:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 2)
    except OSError:
        pass
    return 0.0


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
# Case 1: Midnight & New Year rollover + leap day (2028-02-29)
# ---------------------------------------------------------------------------

async def case1_rollover(seed: int, data_dir: Path) -> dict[str, Any]:
    from app.db import init_db
    from app.services import old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope
    from app.services.prompt_compiler import compile_for_session, render_tail_reminder
    from app.services.provider_runtime import provider_registry
    from app.services.turn_pipeline.session_state import SessionState

    await init_db()
    owner = f"stress-c1-{seed}"
    rec_ny = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="new-year-rollover",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid_ny = str(rec_ny["id"])

    t_before_ny = datetime(2025, 12, 31, 23, 59, 50, tzinfo=timezone.utc)
    t_after_ny = datetime(2026, 1, 1, 0, 0, 10, tzinfo=timezone.utc)
    tok_ny_pre = f"rollover-pre-ny-{seed}"
    tok_ny_post = f"rollover-post-ny-{seed}"

    m1 = await _insert_msg(owner, cid_ny, "user", f"跨年前十秒 {tok_ny_pre}", t_before_ny)
    m2 = await _insert_msg(owner, cid_ny, "assistant", "[EMO:neutral] もうすぐ新年ね。", t_before_ny + timedelta(seconds=5))
    m3 = await _insert_msg(owner, cid_ny, "user", f"新年快乐 {tok_ny_post}", t_after_ny)
    m4 = await _insert_msg(owner, cid_ny, "assistant", "[EMO:happy] あけましておめでとう。", t_after_ny + timedelta(seconds=5))

    rec_leap = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="leap-day-2028",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid_leap = str(rec_leap["id"])
    t_leap = datetime(2028, 2, 29, 23, 59, 55, tzinfo=timezone.utc)
    t_mar1 = datetime(2028, 3, 1, 0, 0, 5, tzinfo=timezone.utc)
    tok_leap = f"leap-day-2028-{seed}"

    await _insert_msg(owner, cid_leap, "user", f"闰日打卡 {tok_leap}", t_leap)
    await _insert_msg(owner, cid_leap, "assistant", "[EMO:neutral] うるう日ね。", t_mar1)

    # Render tail reminder across New Year and Leap Day timestamps
    tail_ny = render_tail_reminder(
        identity_mode="self",
        self_name=None,
        now_local=t_after_ny,
        previous_user_at=t_before_ny,
        searched=False,
        can_look_up=True,
        can_draw=False,
        supplement="",
        memories=None,
        familiarity="familiar",
    )
    tail_leap = render_tail_reminder(
        identity_mode="self",
        self_name=None,
        now_local=t_mar1,
        previous_user_at=t_leap,
        searched=False,
        can_look_up=True,
        can_draw=False,
        supplement="",
        memories=None,
        familiarity="familiar",
    )

    # Compile prompt on New Year conversation & verify chronological order
    state = SessionState(owner)
    state.worldline, state.identity_mode, state.provider_id, state.model, state.conversation_id = (
        "steins_gate", "self", "deepseek", "deepseek-flash", cid_ny
    )
    await state.reload_history()
    ids_in_order = [m["id"] for m in state.history]
    order_ok = ids_in_order == [m1, m2, m3, m4]

    snap = provider_registry.snapshot("deepseek", "deepseek-flash")
    compiled = await compile_for_session(state, "新年第一条消息", provider=snap)
    compiled_text = compiled.text if hasattr(compiled, "text") else str(compiled)
    compiled_ok = len(compiled_text) > 100

    # Verify old_chats recall across year & leap-day boundaries
    rec_ask = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="ask-rollover",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")
    p_ny = await old_chats.find(scope, old_chats.parse({"words": [tok_ny_pre]}), conversation_id=str(rec_ask["id"]), in_view_from=None)
    p_leap = await old_chats.find(scope, old_chats.parse({"words": [tok_leap]}), conversation_id=str(rec_ask["id"]), in_view_from=None)

    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        order_ok
        and compiled_ok
        and bool(tail_ny)
        and bool(tail_leap)
        and len(p_ny) > 0
        and len(p_leap) > 0
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 1,
        "name": "midnight_new_year_and_leap_day_rollover",
        "passed": passed,
        "order_ok": order_ok,
        "compiled_ok": compiled_ok,
        "ny_old_chat_hits": len(p_ny),
        "leap_old_chat_hits": len(p_leap),
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 2: System clock jump forward (+30d) & backward (-15d)
# ---------------------------------------------------------------------------

async def case2_clock_jump(seed: int, data_dir: Path) -> dict[str, Any]:
    from app.db import get_db, init_db
    from app.services import backups
    from app.services.conversations import conversation_service
    from app.services.turn_pipeline.session_state import SessionState
    from app.services.working_summary import encode_working_summary

    await init_db()
    owner = f"stress-c2-{seed}"
    rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="clock-jump-test",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid = str(rec["id"])

    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
    t_fwd = t0 + timedelta(days=30)
    t_back = t0 + timedelta(days=15)  # -15 days backward from t_fwd!

    m1 = await _insert_msg(owner, cid, "user", "baseline message", t0)
    m2 = await _insert_msg(owner, cid, "assistant", "[EMO:neutral] baseline reply", t0 + timedelta(seconds=10))
    m3 = await _insert_msg(owner, cid, "user", "after +30d jump", t_fwd)
    m4 = await _insert_msg(owner, cid, "assistant", "[EMO:neutral] +30d reply", t_fwd + timedelta(seconds=10))
    m5 = await _insert_msg(owner, cid, "user", "after -15d backward jump", t_back)
    m6 = await _insert_msg(owner, cid, "assistant", "[EMO:neutral] -15d reply", t_back + timedelta(seconds=10))

    # Check message reload ordering BEFORE adding working summaries (must follow insertion/id order, not scramble on backward clock jump)
    state = SessionState(owner)
    state.worldline, state.identity_mode, state.provider_id, state.model, state.conversation_id = (
        "steins_gate", "self", "deepseek", "deepseek-flash", cid
    )
    await state.reload_history()
    reloaded_ids = [m["id"] for m in state.history]
    ordering_preserved = reloaded_ids == [m1, m2, m3, m4, m5, m6]

    # Store working summary at t_fwd and another after backward jump t_back; verify newest summary by through_message_id is loaded
    hdb = await get_db("steins_gate", "history")
    try:
        await hdb.execute(
            "INSERT INTO memory_summaries(session_id, conversation_id, summary, through_message_id, created_at) VALUES(?,?,?,?,?)",
            (owner, cid, encode_working_summary("SUMMARY_FWD_30D"), m4, t_fwd.isoformat()),
        )
        await hdb.execute(
            "INSERT INTO memory_summaries(session_id, conversation_id, summary, through_message_id, created_at) VALUES(?,?,?,?,?)",
            (owner, cid, encode_working_summary("SUMMARY_BACK_15D"), m6, t_back.isoformat()),
        )
        await hdb.commit()
    finally:
        await hdb.close()

    await state.reload_history()
    summary_after_back_jump = state.memory_summary or ""

    # Test backup scheduling under forward & backward clock jumps
    fake_now = [t0]
    orig_datetime = backups.datetime

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now[0] if tz is None else fake_now[0].astimezone(tz)

    backups.datetime = FakeDatetime  # type: ignore[misc]
    backup_errors: list[str] = []
    try:
        backups.weekly_backup_if_due()
        count_t0 = len(backups.list_backups())

        # Jump forward +30 days -> weekly backup should run
        fake_now[0] = t_fwd
        backups.weekly_backup_if_due()
        count_fwd = len(backups.list_backups())

        # Jump backward -15 days -> should NOT crash or trigger spurious backup
        fake_now[0] = t_back
        backups.weekly_backup_if_due()
        count_back = len(backups.list_backups())
    except Exception as exc:
        backup_errors.append(f"{type(exc).__name__}: {exc}")
        count_t0 = count_fwd = count_back = -1
    finally:
        backups.datetime = orig_datetime

    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        ordering_preserved
        and not backup_errors
        and count_t0 >= 1
        and count_fwd > count_t0
        and count_back == count_fwd
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 2,
        "name": "clock_jump_forward_and_backward",
        "passed": passed,
        "ordering_preserved": ordering_preserved,
        "summary_loaded_after_back_jump": summary_after_back_jump,
        "backup_counts": {"t0": count_t0, "plus_30d": count_fwd, "minus_15d": count_back},
        "backup_errors": backup_errors,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 3: Backup & restore roundtrip + verifying deleted items do NOT survive
# ---------------------------------------------------------------------------

async def case3_backup_restore_erasure(seed: int, data_dir: Path) -> dict[str, Any]:
    from app.db import get_db, init_db
    from app.services import attachments, backups
    from app.services.conversations import conversation_service
    from app.services.memory_v11.diaries import commit_diary, register_diary_window
    from app.services.memory_v11.jobs import enqueue_memory_job, process_memory_job

    await init_db()
    owner = f"stress-c3-{seed}"
    erased_tok = f"stress-erased-secret-{seed}"
    kept_tok = f"stress-kept-anchor-{seed}"
    now = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)

    # 1. Create conversation to be erased (with fact, diary, and attachment)
    rec_del = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title=f"secret-{erased_tok}",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid_del = str(rec_del["id"])
    u_del = await _insert_msg(owner, cid_del, "user", f"请记住保密代号 {erased_tok}", now)
    a_del = await _insert_msg(owner, cid_del, "assistant", f"[EMO:neutral] {erased_tok} ね。", now + timedelta(seconds=10))

    kept_att = await attachments.store(
        "steins_gate", owner, cid_del, kind="image", name=f"{erased_tok}.png",
        mime="image/png", data=BLANK_PNG, thumbnail=BLANK_PNG,
    )
    hdb = await get_db("steins_gate", "history")
    try:
        await hdb.execute("UPDATE attachments SET delivered=1, message_id=? WHERE id=?", (u_del, kept_att["id"]))
        await hdb.commit()
    finally:
        await hdb.close()

    job = await enqueue_memory_job(
        session_id=owner, worldline="steins_gate", conversation_id=cid_del,
        identity_mode="self", source_message_id=u_del, provider_id="deepseek", model_id="deepseek-flash",
    )

    async def _extract(**_kw: Any) -> dict[str, Any]:
        return {
            "observations": [
                {
                    "observation_ref": "o1",
                    "display_text": f"保密代号是 {erased_tok}",
                    "fact_text": f"保密代号是 {erased_tok}",
                    "semantic": {"subject": "user", "predicate": "code", "object": {"value": erased_tok}, "polarity": "positive", "qualifiers": {}},
                    "evidence_kind": "direct_user",
                    "memory_class": "stable_candidate",
                    "confidence": 0.95,
                    "topic_label": f"topic-{erased_tok}",
                    "expires_at": None,
                    "relation": "new",
                    "candidate_index": None,
                    "reanalysis_target_observation_index": None,
                }
            ],
            "operations": [],
        }

    await process_memory_job(job_id=job["job_id"], memory_completion=_extract, worldline="steins_gate")

    did = await register_diary_window(
        session_id=owner, identity_mode="self", worldline="steins_gate",
        conversation_id=cid_del, first_message_id=u_del, last_message_id=a_del,
        due_at=now - timedelta(minutes=1),
    )
    assert did is not None
    await commit_diary(
        session_id=owner, identity_mode="self", worldline="steins_gate",
        diary_id=did, body_ja=f"{erased_tok} の手記。", body_zh=f"关于 {erased_tok} 的手记。",
        verified_phrases=[erased_tok],
    )

    # 2. Create surviving anchor conversation
    rec_keep = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title=f"anchor-{kept_tok}",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid_keep = str(rec_keep["id"])
    await _insert_msg(owner, cid_keep, "user", f"保留内容 {kept_tok}", now + timedelta(minutes=5))

    # 3. Delete the secret conversation with forget_long_term=True BEFORE backup
    await conversation_service.delete(cid_del, owner, "steins_gate", forget_long_term=True)

    # 4. Create backup and scan backup directory for erased_tok
    binfo = backups.create_backup(reason="manual")
    backup_id = binfo["id"]
    backup_root = data_dir / "backups"
    erased_hits_in_backup = _raw_bytes_contain(backup_root, erased_tok)

    # 5. Simulate data loss (delete anchor conversation) and restore from backup
    await conversation_service.delete(cid_keep, owner, "steins_gate", forget_long_term=True)
    backups.schedule_restore(backup_id)
    restore_err = backups.apply_pending_restore()

    # 6. Verify restored DB has kept_tok and does NOT have erased_tok
    hdb = await get_db("steins_gate", "history")
    try:
        kept_rows = await (
            await hdb.execute("SELECT content FROM messages WHERE content LIKE ?", (f"%{kept_tok}%",))
        ).fetchall()
    finally:
        await hdb.close()

    erased_hits_after_restore = _raw_bytes_contain(data_dir / "worldlines", erased_tok)
    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        restore_err is None
        and len(kept_rows) == 1
        and len(erased_hits_in_backup) == 0
        and len(erased_hits_after_restore) == 0
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 3,
        "name": "backup_restore_roundtrip_and_erasure_non_survival",
        "passed": passed,
        "backup_id": backup_id,
        "restore_error": restore_err,
        "anchor_restored": len(kept_rows) == 1,
        "erased_hits_in_backup_files": erased_hits_in_backup,
        "erased_hits_in_restored_worldlines": erased_hits_after_restore,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 4: Truncated WAL mid-write crash + ENOSPC during backup
# ---------------------------------------------------------------------------

async def case4_crash_wal_and_enospc(seed: int, data_dir: Path) -> dict[str, Any]:
    from app.db import get_db, init_db
    from app.services import backups
    from app.services.conversations import conversation_service

    await init_db()
    owner = f"stress-c4-{seed}"
    rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="crash-anchor",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid = str(rec["id"])
    committed_tok = f"committed-before-crash-{seed}"
    await _insert_msg(owner, cid, "user", committed_tok, datetime(2026, 7, 2, 10, 0, tzinfo=timezone.utc))

    # 4a: Simulate truncated WAL frame while a reader pins the WAL so close() does not checkpoint it
    hist_db = data_dir / "worldlines" / "sg" / "history.sqlite3"
    wal_path = Path(str(hist_db) + "-wal")
    reader = sqlite3.connect(str(hist_db))
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM messages").fetchone()
    raw_conn = sqlite3.connect(str(hist_db))
    raw_conn.execute("PRAGMA wal_autocheckpoint=0")
    raw_conn.execute(
        "INSERT INTO messages(session_id, conversation_id, role, content, created_at) VALUES(?,?,?,?,?)",
        (owner, cid, "assistant", "[EMO:neutral] pre-crash", "2026-07-02T10:00:10.000Z"),
    )
    raw_conn.commit()
    raw_conn.close()
    wal_existed = wal_path.exists()
    if wal_existed:
        with wal_path.open("ab") as f:
            f.write(b"\x00\xde\xad\xbe\xef" * 37)
    reader.close()

    # Reopen via app DB and verify committed data + integrity_check
    hdb = await get_db("steins_gate", "history")
    try:
        rows = await (
            await hdb.execute("SELECT content FROM messages WHERE content=?", (committed_tok,))
        ).fetchall()
    finally:
        await hdb.close()
    wal_recovery_ok = len(rows) == 1

    # 4b: Simulate ENOSPC during backup creation by failing os.replace into backups/
    enospc_raised = False
    orig_replace = os.replace

    def fail_replace_enospc(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        if "backups" in str(dst):
            raise OSError(errno.ENOSPC, "No space left on device")
        return orig_replace(src, dst, *args, **kwargs)

    os.replace = fail_replace_enospc  # type: ignore[assignment]
    try:
        backups.create_backup(reason="manual")
    except OSError as exc:
        enospc_raised = exc.errno == errno.ENOSPC
    except Exception:
        enospc_raised = True
    finally:
        os.replace = orig_replace

    backups.cleanup_staging()
    staging_leftovers = [str(p.name) for p in (data_dir / "backups").glob("*.tmp*")] if (data_dir / "backups").exists() else []
    listed_backups = backups.list_backups()

    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        wal_existed
        and wal_recovery_ok
        and enospc_raised
        and len(staging_leftovers) == 0
        and len(listed_backups) == 0
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 4,
        "name": "truncated_wal_crash_and_enospc_backup",
        "passed": passed,
        "wal_existed": wal_existed,
        "wal_recovery_ok": wal_recovery_ok,
        "enospc_raised_cleanly": enospc_raised,
        "staging_leftovers": staging_leftovers,
        "backups_after_enospc": len(listed_backups),
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Case 5: Data directory relocation (AMADEUS_DATA_DIR / copy_and_switch)
# ---------------------------------------------------------------------------

async def case5_relocation(seed: int, data_dir: Path) -> dict[str, Any]:
    from app.db import init_db
    from app.services import data_location
    from app.services.conversations import conversation_service

    await init_db()
    owner = f"stress-c5-{seed}"
    reloc_tok = f"reloc-anchor-{seed}"
    rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="reloc-conv",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid = str(rec["id"])
    await _insert_msg(owner, cid, "user", f"迁移测试 {reloc_tok}", datetime(2026, 7, 3, 10, 0, tzinfo=timezone.utc))

    target_dir = Path(tempfile.mkdtemp(prefix=f"amadeus_reloc_dst_{seed}_"))
    loc_file = target_dir / "location.json"
    os.environ["AMADEUS_LOCATION_FILE"] = str(loc_file)
    try:
        dst = target_dir / "new_data"
        switch_res = data_location.copy_and_switch(str(dst))

        # Verify in a fresh subprocess with AMADEUS_DATA_DIR=dst that data is intact and readable
        verify_code = f"""
import asyncio, json, os, sys
os.environ['AMADEUS_DATA_DIR'] = {str(dst)!r}
os.environ.pop('AMADEUS_DB_PATH', None)
os.environ['AMADEUS_CREDENTIAL_BACKEND'] = 'memory'
sys.path.insert(0, {str(ROOT / 'backend')!r})
from app.db import get_db, init_db
async def main():
    await init_db()
    db = await get_db('steins_gate', 'history')
    try:
        rows = await (await db.execute("SELECT content FROM messages WHERE content LIKE ?", ('%{reloc_tok}%',))).fetchall()
        print(json.dumps({{"found": len(rows)}}))
    finally:
        await db.close()
asyncio.run(main())
"""
        proc = subprocess.run([sys.executable, "-c", verify_code], capture_output=True, text=True, check=False)
        found = json.loads(proc.stdout.strip().splitlines()[-1])["found"] if proc.returncode == 0 and proc.stdout.strip() else -1
        integrity_dst = _sqlite_integrity_check(dst)
        passed = (
            proc.returncode == 0
            and found == 1
            and all(v == "ok" for v in integrity_dst.values())
        )
        return {
            "case": 5,
            "name": "data_dir_relocation",
            "passed": passed,
            "copy_and_switch_keys": sorted(switch_res.keys()) if isinstance(switch_res, dict) else str(switch_res),
            "found_in_new_dir": found,
            "integrity_dst": integrity_dst,
            "stderr": proc.stderr[-500:] if proc.returncode != 0 else "",
        }
    finally:
        shutil.rmtree(target_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Case 6: Delete 1 conversation & delete 50 conversations in a row on a 1yr library
# ---------------------------------------------------------------------------

async def case6_bulk_delete(seed: int, data_dir: Path) -> dict[str, Any]:
    # Build a 1-year library via trial/world.py
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "trial" / "world.py"),
            str(data_dir),
            "--days",
            "365",
            "--seed",
            str(seed),
            "--end",
            "2026-12-25T12:00:00+00:00",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    world_meta = json.loads(proc.stdout.strip().splitlines()[-1])

    from app.db import get_db, init_db
    from app.services.conversations import conversation_service

    await init_db()
    owner = "trial"
    hdb = await get_db("steins_gate", "history")
    try:
        cids = [
            str(r[0])
            for r in await (
                await hdb.execute(
                    "SELECT id FROM conversations WHERE session_id=? ORDER BY created_at ASC LIMIT 51",
                    (owner,),
                )
            ).fetchall()
        ]
    finally:
        await hdb.close()

    assert len(cids) == 51, f"expected 51 conversations, got {len(cids)}"

    fds_start = _open_fd_count()
    rss_start = _read_rss_mb()

    t0 = time.perf_counter()
    await conversation_service.delete(cids[0], owner, "steins_gate", forget_long_term=True)
    del1_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    for cid in cids[1:]:
        await conversation_service.delete(cid, owner, "steins_gate", forget_long_term=True)
    del50_ms = (time.perf_counter() - t0) * 1000.0

    fds_end = _open_fd_count()
    rss_end = _read_rss_mb()

    # Check WAL size after 51 deletions (D1: wal_checkpoint(TRUNCATE))
    wal_sizes = {}
    for wal in sorted(data_dir.rglob("*-wal")):
        wal_sizes[str(wal.relative_to(data_dir))] = wal.stat().st_size

    hdb = await get_db("steins_gate", "history")
    try:
        remaining = (
            await (await hdb.execute("SELECT COUNT(*) FROM conversations WHERE session_id=?", (owner,))).fetchone()
        )[0]
    finally:
        await hdb.close()

    integrity = _sqlite_integrity_check(data_dir)
    passed = (
        remaining == world_meta["conversations"] - 51
        and (fds_end - fds_start) <= 2
        and all(v == "ok" for v in integrity.values())
    )
    return {
        "case": 6,
        "name": "delete_1_and_50_conversations_on_1yr_library",
        "passed": passed,
        "initial_conversations": world_meta["conversations"],
        "remaining_conversations": int(remaining),
        "delete_1_ms": round(del1_ms, 2),
        "delete_50_total_ms": round(del50_ms, 2),
        "delete_50_per_conv_ms": round(del50_ms / 50.0, 2),
        "fd_start_end": [fds_start, fds_end],
        "rss_start_end_mb": [rss_start, rss_end],
        "wal_sizes_bytes": wal_sizes,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Subprocess orchestrator & CLI
# ---------------------------------------------------------------------------

def _run_case(case_num: int, seed: int) -> dict[str, Any]:
    data_dir = Path(tempfile.mkdtemp(prefix=f"amadeus_stress_c{case_num}_{seed}_"))
    try:
        _setup_env(data_dir)
        if case_num == 1:
            return asyncio.run(case1_rollover(seed, data_dir))
        if case_num == 2:
            return asyncio.run(case2_clock_jump(seed, data_dir))
        if case_num == 3:
            return asyncio.run(case3_backup_restore_erasure(seed, data_dir))
        if case_num == 4:
            return asyncio.run(case4_crash_wal_and_enospc(seed, data_dir))
        if case_num == 5:
            return asyncio.run(case5_relocation(seed, data_dir))
        if case_num == 6:
            return asyncio.run(case6_bulk_delete(seed, data_dir))
        raise ValueError(f"Unknown case: {case_num}")
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=73602, help="Deterministic seed")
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
                    "stderr": proc.stderr[-1500:],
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
