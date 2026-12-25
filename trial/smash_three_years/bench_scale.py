"""Side-by-side 1yr vs 3yr (and 10yr + huge-conversation) scaling benchmark on claude/long-run-base.

Usage:
    python trial/smash_three_years/bench_scale.py --reps 5 --warmup 1

Follows .agents/skills/benchmark-checklist/SKILL.md:
- Records CPU, core count, load average, RAM, OS, Python, and SQLite versions.
- Generates offline synthetic libraries via trial/world.py (never --real).
- Runs warmup + >=5 alternating repetitions (1yr, 3yr, 1yr, 3yr, ...) on the same machine.
- Reports median, p95, min..max range, 3yr/1yr ratio, error counts, and work verification counts.
- Measures 10yr generation & key ops, a 3,000-message huge conversation + 50 attachments,
  and a 30-iteration soak test tracking RSS and open FD drift.
"""
from __future__ import annotations

import argparse
import asyncio
import cProfile
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import platform
import pstats
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any
import uuid

ROOT = Path(__file__).resolve().parents[2]


def _machine_info() -> dict[str, Any]:
    cpu = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        cpu = platform.processor() or "unknown"

    mem_total_mb = None
    mem_avail_mb = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_total_mb = round(int(line.split()[1]) / 1024, 1)
            elif line.startswith("MemAvailable:"):
                mem_avail_mb = round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass

    load_avg = os.getloadavg() if hasattr(os, "getloadavg") else (0.0, 0.0, 0.0)
    return {
        "cpu": cpu,
        "cores": os.cpu_count(),
        "load_avg_1m_5m_15m": [round(x, 2) for x in load_avg],
        "ram_total_mb": mem_total_mb,
        "ram_avail_mb": mem_avail_mb,
        "os": f"{platform.system()} {platform.release()} {platform.machine()}",
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
    }


def _read_rss_kb() -> tuple[int, int]:
    """Return (VmRSS_kb, VmHWM_kb) from /proc/self/status."""
    rss = 0
    hwm = 0
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1])
            elif line.startswith("VmHWM:"):
                hwm = int(line.split()[1])
    except OSError:
        pass
    return rss, hwm


def _open_fd_count() -> int:
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return -1


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            total += p.stat().st_size
    return total


def _stats(samples_ms: list[float]) -> dict[str, float]:
    s = sorted(samples_ms)
    n = len(s)
    med = statistics.median(s)
    p95_idx = min(n - 1, max(0, int(round(0.95 * (n - 1)))))
    return {
        "median_ms": round(med, 2),
        "p95_ms": round(s[p95_idx], 2),
        "min_ms": round(s[0], 2),
        "max_ms": round(s[-1], 2),
    }


def _generate_world(out_dir: Path, days: int, seed: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "trial" / "world.py"),
            str(out_dir),
            "--days",
            str(days),
            "--seed",
            str(seed),
            "--end",
            "2026-12-25T12:00:00+00:00",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    elapsed_s = time.perf_counter() - t0
    meta = json.loads(proc.stdout.strip().splitlines()[-1])
    meta["gen_seconds"] = round(elapsed_s, 2)
    meta["size_mb"] = round(_dir_size_bytes(out_dir) / (1024 * 1024), 2)
    return meta


def _run_worker(mode: str, data_dir: Path, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        mode,
        "--data-dir",
        str(data_dir),
    ]
    if extra:
        cmd += ["--extra", json.dumps(extra)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"ok": False, "error": f"exit={proc.returncode}", "stderr": proc.stderr[-1000:]}
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# Worker subprocess routines (isolated AMADEUS_DATA_DIR per process)
# ---------------------------------------------------------------------------

def _init_worker_env(data_dir: Path) -> None:
    os.environ["AMADEUS_DATA_DIR"] = str(data_dir.resolve())
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ["AMADEUS_CREDENTIAL_BACKEND"] = "memory"
    backend = str((ROOT / "backend").resolve())
    if backend not in sys.path:
        sys.path.insert(0, backend)


async def _worker_cold_start(data_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    from app.db import get_db, init_db

    await init_db()
    hdb = await get_db("steins_gate", "history")
    try:
        convs = (await (await hdb.execute("SELECT COUNT(*) FROM conversations")).fetchone())[0]
        msgs = (await (await hdb.execute("SELECT COUNT(*) FROM messages")).fetchone())[0]
    finally:
        await hdb.close()
    mdb = await get_db("steins_gate", "memory")
    try:
        exps = (await (await mdb.execute("SELECT COUNT(*) FROM experiences")).fetchone())[0]
    finally:
        await mdb.close()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    rss_kb, hwm_kb = _read_rss_kb()
    return {
        "ok": True,
        "cold_start_ms": round(elapsed_ms, 2),
        "work": {"conversations": int(convs), "messages": int(msgs), "experiences": int(exps)},
        "rss_mb": round(rss_kb / 1024, 2),
        "peak_rss_mb": round(hwm_kb / 1024, 2),
    }


async def _worker_ops(data_dir: Path, extra: dict[str, Any]) -> dict[str, Any]:
    from app.db import init_db
    from app.services import old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope
    from app.services.prompt_compiler import compile_for_session
    from app.services.provider_runtime import provider_registry
    from app.services.turn_pipeline.session_state import SessionState

    await init_db()
    owner = extra.get("owner", "trial")
    hit_query = extra.get("hit_query", "乌龟")
    miss_query = extra.get("miss_query", "nonexistent_xyzzy_9999")
    target_cid = extra.get("conversation_id")

    errors = 0

    # 1. Conversation list + switch/load
    t0 = time.perf_counter()
    convs = await conversation_service.list_for_session(owner, "steins_gate")
    if not convs:
        errors += 1
        pick_cid = ""
    else:
        pick_cid = str(target_cid or convs[len(convs) // 2]["id"])
    state = SessionState(owner)
    state.worldline = "steins_gate"
    state.identity_mode = "self"
    state.provider_id = "deepseek"
    state.model = "deepseek-flash"
    state.conversation_id = pick_cid
    await state.reload_history()
    switch_ms = (time.perf_counter() - t0) * 1000.0
    loaded_msgs = len(state.history)
    if loaded_msgs == 0:
        errors += 1

    # 2. History search (hit & miss)
    t0 = time.perf_counter()
    hit_convs = await conversation_service.list_for_session(owner, "steins_gate", query=hit_query)
    search_hit_ms = (time.perf_counter() - t0) * 1000.0
    if len(hit_convs) == 0:
        errors += 1

    t0 = time.perf_counter()
    miss_convs = await conversation_service.list_for_session(owner, "steins_gate", query=miss_query)
    search_miss_ms = (time.perf_counter() - t0) * 1000.0
    if len(miss_convs) != 0:
        errors += 1

    # 3. First-request prompt compilation
    snap = provider_registry.snapshot("deepseek", "deepseek-flash")
    t0 = time.perf_counter()
    compiled = await compile_for_session(state, "在干嘛", provider=snap)
    compile_ms = (time.perf_counter() - t0) * 1000.0
    sys_chars = len(compiled.system_prompt) if hasattr(compiled, "system_prompt") else len(str(compiled))
    if sys_chars < 100:
        errors += 1

    # 4. Old-chat lookup (hit & miss)
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")
    t0 = time.perf_counter()
    lk_hit = old_chats.parse({"words": [hit_query]})
    passages_hit = await old_chats.find(scope, lk_hit, conversation_id=pick_cid, in_view_from=None)
    rendered_hit = await old_chats.render(scope, passages_hit)
    old_hit_ms = (time.perf_counter() - t0) * 1000.0
    if len(passages_hit) == 0:
        errors += 1

    t0 = time.perf_counter()
    lk_miss = old_chats.parse({"words": [miss_query]})
    passages_miss = await old_chats.find(scope, lk_miss, conversation_id=pick_cid, in_view_from=None)
    _ = await old_chats.render(scope, passages_miss)
    old_miss_ms = (time.perf_counter() - t0) * 1000.0
    if len(passages_miss) != 0:
        errors += 1

    rss_kb, hwm_kb = _read_rss_kb()
    return {
        "ok": errors == 0,
        "errors": errors,
        "switch_load_ms": round(switch_ms, 2),
        "search_hit_ms": round(search_hit_ms, 2),
        "search_miss_ms": round(search_miss_ms, 2),
        "compile_prompt_ms": round(compile_ms, 2),
        "old_chat_hit_ms": round(old_hit_ms, 2),
        "old_chat_miss_ms": round(old_miss_ms, 2),
        "work": {
            "listed_convs": len(convs),
            "loaded_msgs": loaded_msgs,
            "search_hit_count": len(hit_convs),
            "search_miss_count": len(miss_convs),
            "compiled_sys_chars": sys_chars,
            "old_chat_hit_passages": len(passages_hit),
            "old_chat_hit_chars": len(str(rendered_hit)),
            "old_chat_miss_passages": len(passages_miss),
        },
        "rss_mb": round(rss_kb / 1024, 2),
        "peak_rss_mb": round(hwm_kb / 1024, 2),
    }


async def _worker_soak(data_dir: Path, extra: dict[str, Any]) -> dict[str, Any]:
    from app.db import init_db
    from app.services import old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope
    from app.services.prompt_compiler import compile_for_session
    from app.services.provider_runtime import provider_registry
    from app.services.turn_pipeline.session_state import SessionState

    await init_db()
    iters = int(extra.get("iters", 30))
    owner = "trial"
    convs = await conversation_service.list_for_session(owner, "steins_gate")
    snap = provider_registry.snapshot("deepseek", "deepseek-flash")
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")

    # Warmup 2 iterations before recording baseline RSS & FDs
    for i in range(2):
        cid = str(convs[i % len(convs)]["id"])
        st = SessionState(owner)
        st.worldline, st.identity_mode, st.provider_id, st.model, st.conversation_id = (
            "steins_gate", "self", "deepseek", "deepseek-flash", cid
        )
        await st.reload_history()
        await compile_for_session(st, "在干嘛", provider=snap)

    start_rss_kb, _ = _read_rss_kb()
    start_fds = _open_fd_count()
    peak_fds = start_fds
    iter_ms: list[float] = []

    for i in range(iters):
        t0 = time.perf_counter()
        cid = str(convs[(i * 7) % len(convs)]["id"])
        _ = await conversation_service.list_for_session(owner, "steins_gate")
        st = SessionState(owner)
        st.worldline, st.identity_mode, st.provider_id, st.model, st.conversation_id = (
            "steins_gate", "self", "deepseek", "deepseek-flash", cid
        )
        await st.reload_history()
        _ = await conversation_service.list_for_session(owner, "steins_gate", query="乌龟")
        _ = await compile_for_session(st, "在干嘛", provider=snap)
        lk = old_chats.parse({"words": ["乌龟"]})
        ps = await old_chats.find(scope, lk, conversation_id=cid, in_view_from=None)
        _ = await old_chats.render(scope, ps)
        iter_ms.append((time.perf_counter() - t0) * 1000.0)
        fds = _open_fd_count()
        if fds > peak_fds:
            peak_fds = fds

    end_rss_kb, hwm_kb = _read_rss_kb()
    end_fds = _open_fd_count()
    return {
        "ok": True,
        "iters": iters,
        "iter_stats": _stats(iter_ms),
        "start_rss_mb": round(start_rss_kb / 1024, 2),
        "end_rss_mb": round(end_rss_kb / 1024, 2),
        "rss_drift_mb": round((end_rss_kb - start_rss_kb) / 1024, 2),
        "peak_rss_mb": round(hwm_kb / 1024, 2),
        "start_fds": start_fds,
        "end_fds": end_fds,
        "peak_fds": peak_fds,
        "fd_drift": end_fds - start_fds,
    }


async def _worker_profile(data_dir: Path) -> dict[str, Any]:
    """Unreported profiling pass to name the exact limiter per benchmark-checklist."""
    from app.db import init_db
    from app.services import old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope
    from app.services.prompt_compiler import compile_for_session
    from app.services.provider_runtime import provider_registry
    from app.services.turn_pipeline.session_state import SessionState

    await init_db()
    owner = "trial"
    convs = await conversation_service.list_for_session(owner, "steins_gate")
    cid = str(convs[len(convs) // 2]["id"])
    snap = provider_registry.snapshot("deepseek", "deepseek-flash")
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")
    st = SessionState(owner)
    st.worldline, st.identity_mode, st.provider_id, st.model, st.conversation_id = (
        "steins_gate", "self", "deepseek", "deepseek-flash", cid
    )
    await st.reload_history()

    pr = cProfile.Profile()
    pr.enable()
    _ = await conversation_service.list_for_session(owner, "steins_gate", query="乌龟")
    _ = await compile_for_session(st, "在干嘛", provider=snap)
    lk = old_chats.parse({"words": ["乌龟"]})
    ps = await old_chats.find(scope, lk, conversation_id=cid, in_view_from=None)
    _ = await old_chats.render(scope, ps)
    pr.disable()

    buf = io.StringIO()
    ps_stats = pstats.Stats(pr, stream=buf).sort_stats("cumulative")
    ps_stats.print_stats(12)
    return {"ok": True, "top_cumulative": buf.getvalue()}


async def _worker_huge_conv(data_dir: Path, extra: dict[str, Any]) -> dict[str, Any]:
    """Create a 3,000-message conversation + 50 attachments and time key operations."""
    import base64
    from app.db import get_db, init_db
    from app.services import attachments, old_chats
    from app.services.conversations import conversation_service
    from app.services.memory_v11.recall import MemoryScope
    from app.services.prompt_compiler import compile_for_session
    from app.services.provider_runtime import provider_registry
    from app.services.turn_pipeline.session_state import SessionState

    await init_db()
    owner = "trial"
    n_turns = int(extra.get("turns", 1500))  # 1500 turns = 3000 messages
    n_attachments = int(extra.get("attachments", 50))
    blank_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAD0lEQVR42mP4jwMwDC0JALoev0GJ6La7AAAAAElFTkSuQmCC"
    )

    t_gen = time.perf_counter()
    rec = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="huge-3000-msg-conv",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid = str(rec["id"])
    base = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(n_turns):
        turn_id = str(uuid.uuid4())
        ts_u = (base + timedelta(minutes=2 * i)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        ts_a = (base + timedelta(minutes=2 * i, seconds=20)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        needle = "huge_needle_quartz_99" if i == n_turns // 2 else f"第{i}轮日常记录"
        rows.append((owner, cid, "user", f"长对话测试 {needle}，聊一下实验进度。", None, turn_id, ts_u))
        rows.append((owner, cid, "assistant", f"[EMO:neutral] {i}番目の実験ログね、確認したわ。", f"第{i}条实验记录确认了。", turn_id, ts_a))

    db = await get_db("steins_gate", "history")
    try:
        await db.executemany(
            "INSERT INTO messages(session_id,conversation_id,role,content,translation,turn_id,created_at) VALUES(?,?,?,?,?,?,?)",
            rows,
        )
        await db.execute(
            "UPDATE conversations SET created_at=?,updated_at=?,last_active_at=? WHERE id=?",
            (rows[0][-1], rows[-1][-1], rows[-1][-1], cid),
        )
        await db.commit()
        user_ids = [
            r[0]
            for r in await (
                await db.execute(
                    "SELECT id FROM messages WHERE conversation_id=? AND role='user' ORDER BY id LIMIT ?",
                    (cid, n_attachments),
                )
            ).fetchall()
        ]
    finally:
        await db.close()

    att_updates: list[tuple[int, str]] = []
    for idx, mid in enumerate(user_ids):
        kept = await attachments.store(
            "steins_gate",
            owner,
            cid,
            kind="image",
            name=f"img_{idx}.png",
            mime="image/png",
            data=blank_png,
            thumbnail=blank_png,
        )
        att_updates.append((mid, kept["id"]))

    db = await get_db("steins_gate", "history")
    try:
        await db.executemany("UPDATE attachments SET delivered=1, message_id=? WHERE id=?", att_updates)
        await db.commit()
    finally:
        await db.close()
    gen_s = time.perf_counter() - t_gen

    # Create a second tiny conv for old_chats lookup against the huge conv
    rec2 = await conversation_service.create(
        owner, "steins_gate", identity_mode="self", title="ask-huge",
        provider_id="deepseek", model_id="deepseek-flash",
    )
    cid2 = str(rec2["id"])

    # Time key ops (5 reps after 1 warmup)
    snap = provider_registry.snapshot("deepseek", "deepseek-flash")
    scope = MemoryScope(session_id=owner, identity_mode="self", worldline="steins_gate")

    reload_ms, search_ms, compile_ms, old_ms = [], [], [], []
    loaded_count = 0
    for r in range(6):
        t0 = time.perf_counter()
        st = SessionState(owner)
        st.worldline, st.identity_mode, st.provider_id, st.model, st.conversation_id = (
            "steins_gate", "self", "deepseek", "deepseek-flash", cid
        )
        await st.reload_history()
        dt_reload = (time.perf_counter() - t0) * 1000.0
        loaded_count = len(st.history)

        t0 = time.perf_counter()
        hits = await conversation_service.list_for_session(owner, "steins_gate", query="huge_needle_quartz_99")
        dt_search = (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        _ = await compile_for_session(st, "总结一下刚才的实验", provider=snap)
        dt_compile = (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        lk = old_chats.parse({"words": ["huge_needle_quartz_99"]})
        ps = await old_chats.find(scope, lk, conversation_id=cid2, in_view_from=None)
        _ = await old_chats.render(scope, ps)
        dt_old = (time.perf_counter() - t0) * 1000.0

        if r >= 1:
            reload_ms.append(dt_reload)
            search_ms.append(dt_search)
            compile_ms.append(dt_compile)
            old_ms.append(dt_old)

    rss_kb, hwm_kb = _read_rss_kb()
    return {
        "ok": loaded_count > 0 and len(hits) > 0,
        "messages": n_turns * 2,
        "attachments": n_attachments,
        "gen_seconds": round(gen_s, 2),
        "size_mb": round(_dir_size_bytes(data_dir) / (1024 * 1024), 2),
        "loaded_history_len": loaded_count,
        "reload_history": _stats(reload_ms),
        "search_hit": _stats(search_ms),
        "compile_prompt": _stats(compile_ms),
        "old_chat_hit": _stats(old_ms),
        "peak_rss_mb": round(hwm_kb / 1024, 2),
    }


# ---------------------------------------------------------------------------
# Main benchmark orchestrator
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reps", type=int, default=5, help="Timed repetitions per side (>=5)")
    parser.add_argument("--warmup", type=int, default=1, help="Warmup runs per side")
    parser.add_argument("--seed", type=int, default=101, help="World generator seed")
    parser.add_argument("--skip-10yr", action="store_true", help="Skip 10-year library generation")
    parser.add_argument("--worker", type=str, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--data-dir", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--extra", type=str, default="{}", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.worker is not None:
        assert args.data_dir is not None
        _init_worker_env(args.data_dir)
        extra = json.loads(args.extra)
        if args.worker == "cold":
            res = asyncio.run(_worker_cold_start(args.data_dir))
        elif args.worker == "ops":
            res = asyncio.run(_worker_ops(args.data_dir, extra))
        elif args.worker == "soak":
            res = asyncio.run(_worker_soak(args.data_dir, extra))
        elif args.worker == "profile":
            res = asyncio.run(_worker_profile(args.data_dir))
        elif args.worker == "huge":
            res = asyncio.run(_worker_huge_conv(args.data_dir, extra))
        else:
            raise ValueError(args.worker)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    machine = _machine_info()
    work_root = Path(tempfile.mkdtemp(prefix="amadeus_bench_scale_"))
    try:
        dir_1yr = work_root / "lib_1yr"
        dir_3yr = work_root / "lib_3yr"
        dir_huge = work_root / "lib_huge"

        meta_1yr = _generate_world(dir_1yr, 365, args.seed)
        meta_3yr = _generate_world(dir_3yr, 1095, args.seed)

        # Alternating warmup + timed repetitions (1yr, 3yr, 1yr, 3yr, ...)
        metrics = [
            "cold_start_ms",
            "switch_load_ms",
            "search_hit_ms",
            "search_miss_ms",
            "compile_prompt_ms",
            "old_chat_hit_ms",
            "old_chat_miss_ms",
        ]
        samples: dict[str, dict[str, list[float]]] = {
            "1yr": {m: [] for m in metrics},
            "3yr": {m: [] for m in metrics},
        }
        errors_total = {"1yr": 0, "3yr": 0}
        last_work: dict[str, Any] = {}
        peak_rss = {"1yr": 0.0, "3yr": 0.0}

        total_rounds = args.warmup + args.reps
        for r in range(total_rounds):
            is_warmup = r < args.warmup
            for label, d in (("1yr", dir_1yr), ("3yr", dir_3yr)):
                cold = _run_worker("cold", d)
                ops = _run_worker("ops", d)
                if not cold.get("ok"):
                    errors_total[label] += 1
                if not ops.get("ok"):
                    errors_total[label] += int(ops.get("errors", 1))
                if not is_warmup:
                    samples[label]["cold_start_ms"].append(float(cold["cold_start_ms"]))
                    for m in metrics[1:]:
                        samples[label][m].append(float(ops[m]))
                    peak_rss[label] = max(peak_rss[label], float(ops.get("peak_rss_mb", 0.0)))
                    last_work[label] = {"cold": cold.get("work"), "ops": ops.get("work")}

        comparison: dict[str, Any] = {}
        for m in metrics:
            s1 = _stats(samples["1yr"][m])
            s3 = _stats(samples["3yr"][m])
            ratio = round(s3["median_ms"] / s1["median_ms"], 2) if s1["median_ms"] > 0 else 0.0
            comparison[m] = {"1yr": s1, "3yr": s3, "ratio_3yr_over_1yr": ratio}

        soak_1yr = _run_worker("soak", dir_1yr, {"iters": 30})
        soak_3yr = _run_worker("soak", dir_3yr, {"iters": 30})
        profile_3yr = _run_worker("profile", dir_3yr)
        huge_res = _run_worker("huge", dir_huge, {"turns": 1500, "attachments": 50})

        ten_yr: dict[str, Any] | None = None
        if not args.skip_10yr:
            dir_10yr = work_root / "lib_10yr"
            meta_10yr = _generate_world(dir_10yr, 3650, args.seed)
            cold_10 = _run_worker("cold", dir_10yr)
            ops_10 = _run_worker("ops", dir_10yr)
            ten_yr = {
                "meta": meta_10yr,
                "cold_start_ms": cold_10.get("cold_start_ms"),
                "ops": {k: ops_10.get(k) for k in metrics[1:]},
                "peak_rss_mb": ops_10.get("peak_rss_mb"),
                "work": ops_10.get("work"),
                "ok": bool(cold_10.get("ok") and ops_10.get("ok")),
            }

        report = {
            "machine": machine,
            "config": {"warmup": args.warmup, "reps": args.reps, "seed": args.seed},
            "libraries": {"1yr": meta_1yr, "3yr": meta_3yr},
            "errors": errors_total,
            "work_verification": last_work,
            "comparison_1yr_vs_3yr": comparison,
            "peak_rss_mb": peak_rss,
            "soak_30_iters": {"1yr": soak_1yr, "3yr": soak_3yr},
            "huge_conversation": huge_res,
            "ten_year": ten_yr,
            "limiter_profile_3yr": profile_3yr.get("top_cumulative", ""),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if (errors_total["1yr"] == 0 and errors_total["3yr"] == 0) else 1
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
