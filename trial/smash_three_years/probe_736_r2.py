"""Round 2 independent black-box verification probe for candidate 95fe21bff2e1.

Usage:
    python trial/smash_three_years/probe_736_r2.py --target-repo /tmp/wt-736-r2 --seed 73602

Runs 5 escalated, deterministic, offline black-box sequences against a target
AMADEUS checkout using completely fresh fabricated tokens (obsidian-kiln,
cedar-viaduct, topaz-glider, indigo-bell, marigold-press), isolated temp data
directories under /tmp/, and a mocked HTTP transport that captures every
outbound model payload. Never invokes real LLM/TTS APIs and never touches real
user data.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any, Awaitable, Callable


# ---------------------------------------------------------------------------
# Offline scripted HTTP transport & payload capture
# ---------------------------------------------------------------------------

@dataclass
class ScriptedModel:
    """Offline mock transport capturing every outbound HTTP JSON payload."""

    stream_queue: list[dict[str, Any]] = field(default_factory=list)
    post_handler: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None
    on_stream_request: Callable[[int, dict[str, Any]], Awaitable[None]] | None = None
    captured: list[dict[str, Any]] = field(default_factory=list)

    def push_text(self, text: str) -> None:
        self.stream_queue.append({"kind": "text", "text": text})

    def push_tool_call(self, name: str, arguments: dict[str, Any], call_id: str = "call_1") -> None:
        self.stream_queue.append(
            {"kind": "tool", "name": name, "arguments": arguments, "call_id": call_id}
        )

    def _next_stream_body(self) -> str:
        item = (
            self.stream_queue.pop(0)
            if self.stream_queue
            else {"kind": "text", "text": "[EMO:neutral] そうね、わかったわ。"}
        )
        if item["kind"] == "tool":
            parts = [
                {
                    "choices": [
                        {
                            "delta": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": item["call_id"],
                                        "type": "function",
                                        "function": {
                                            "name": item["name"],
                                            "arguments": json.dumps(
                                                item["arguments"], ensure_ascii=False
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
                {
                    "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            ]
        else:
            parts = [
                {"choices": [{"delta": {"content": item["text"]}}]},
                {
                    "choices": [{"delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            ]
        return "".join(f"data: {json.dumps(p, ensure_ascii=False)}\n\n" for p in parts) + "data: [DONE]\n\n"

    def install(self) -> None:
        import httpx

        model = self
        orig_client = httpx.AsyncClient

        def transport_handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            try:
                body = json.loads(request.content.decode("utf-8")) if request.content else {}
            except Exception:
                body = {}
            is_stream = bool(body.get("stream"))
            if is_stream:
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    text=model._next_stream_body(),
                )
            model.captured.append({"kind": "post", "url": url, "payload": body})
            if model.post_handler is not None:
                reply_obj = model.post_handler(url, body)
            else:
                reply_obj = {
                    "choices": [{"message": {"role": "assistant", "content": "（要約）"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 5},
                }
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json=reply_obj,
            )

        class CapturingAsyncClient(orig_client):
            def __init__(self, *args: Any, **kwargs: Any):
                kwargs["transport"] = httpx.MockTransport(transport_handler)
                super().__init__(*args, **kwargs)

            @asynccontextmanager
            async def stream(self, method: str, url: str, **kwargs: Any):
                payload = kwargs.get("json") or {}
                idx = len(model.captured)
                model.captured.append({"kind": "stream", "url": str(url), "payload": payload})
                if model.on_stream_request is not None:
                    await model.on_stream_request(idx, payload)
                async with super().stream(method, url, **kwargs) as response:
                    yield response

        httpx.AsyncClient = CapturingAsyncClient  # type: ignore[misc]


def _setup_target_env(target_repo: Path, data_dir: Path) -> None:
    os.environ["AMADEUS_DATA_DIR"] = str(data_dir.resolve())
    os.environ.pop("AMADEUS_DB_PATH", None)
    os.environ["AMADEUS_CREDENTIAL_BACKEND"] = "memory"
    backend_path = str((target_repo / "backend").resolve())
    if backend_path not in sys.path:
        sys.path.insert(0, backend_path)


def _payload_text(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _sqlite_integrity_check(data_dir: Path) -> dict[str, str]:
    results: dict[str, str] = {}
    for db_file in sorted(data_dir.rglob("*.sqlite3")):
        conn = sqlite3.connect(str(db_file))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            results[str(db_file.relative_to(data_dir))] = row[0] if row else "unknown"
        finally:
            conn.close()
    return results


def _db_raw_bytes_contain(db_path: Path, token: str) -> bool:
    needle = token.encode("utf-8")
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists() and needle in p.read_bytes():
            return True
    return False


async def _init_backend() -> None:
    from app.db import init_db
    from app.services.conversations import conversation_service
    from app.services.provider_runtime import deepseek_service

    await init_db()

    async def fake_translate(*_a: Any, **_k: Any) -> str:
        return "（字幕）"

    type(deepseek_service).translate_to_zh = staticmethod(fake_translate)
    type(conversation_service).schedule_auto_title = staticmethod(
        lambda *_a, **_k: asyncio.get_running_loop().create_task(asyncio.sleep(0))
    )


async def _create_conversation(
    session_id: str,
    worldline: str = "steins_gate",
    identity_mode: str = "self",
    title: str | None = None,
    title_source: str = "manual",
) -> str:
    from app.db import get_db
    from app.services.conversations import conversation_service

    record = await conversation_service.create(
        session_id=session_id,
        worldline=worldline,
        identity_mode=identity_mode,
        provider_id="deepseek",
        model_id="deepseek-flash",
    )
    cid = str(record["id"])
    if title is not None:
        db = await get_db(worldline, "history")
        try:
            await db.execute(
                "UPDATE conversations SET title=?, title_source=? WHERE id=?",
                (title, title_source, cid),
            )
            await db.commit()
        finally:
            await db.close()
    return cid


async def _insert_message(
    *,
    worldline: str,
    session_id: str,
    conversation_id: str,
    role: str,
    content: str,
    translation: str | None = None,
    created_at: datetime | None = None,
) -> int:
    from app.db import get_db

    ts = (created_at or datetime.now(timezone.utc)).isoformat()
    db = await get_db(worldline, "history")
    try:
        cur = await db.execute(
            """INSERT INTO messages(session_id, conversation_id, role, content, translation, created_at)
               VALUES(?, ?, ?, ?, ?, ?)""",
            (session_id, conversation_id, role, content, translation, ts),
        )
        msg_id = int(cur.lastrowid)
        await db.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?",
            (ts, conversation_id),
        )
        await db.commit()
        return msg_id
    finally:
        await db.close()


async def _attach_material_to_message(
    *,
    worldline: str,
    session_id: str,
    conversation_id: str,
    message_id: int,
    kind: str,
    attachment_id: str,
    filename: str = "photo.png",
) -> None:
    from app.db import get_db

    now = datetime.now(timezone.utc).isoformat()
    db = await get_db(worldline, "history")
    try:
        await db.execute(
            """INSERT INTO attachments(
                   id, session_id, conversation_id, message_id, kind, name, mime,
                   size, file_path, delivered, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (
                attachment_id,
                session_id,
                conversation_id,
                message_id,
                kind,
                filename,
                "text/plain" if kind == "file" else "image/png",
                64,
                f"attachments/{attachment_id}",
                now,
            ),
        )
        await db.commit()
    finally:
        await db.close()


async def _open_session_state(
    *,
    session_id: str,
    conversation_id: str,
    worldline: str = "steins_gate",
    identity_mode: str = "self",
    model_id: str = "deepseek-flash",
) -> Any:
    from app.services.turn_pipeline.session_state import SessionState

    state = SessionState(session_id)
    state.worldline = worldline
    state.identity_mode = identity_mode
    state.enable_tts = False
    state.api_key = "offline-test-key"
    state.provider_id = "deepseek"
    state.model = model_id
    state.reasoning_effort = "low"
    state.conversation_id = conversation_id
    await state.reload_history()
    return state


async def _run_turn(state: Any, text: str) -> dict[str, Any]:
    from app.services.turn_pipeline.processor import processor_loop

    state.append_message({"role": "user", "content": text, "id": None})
    frames: asyncio.Queue = asyncio.Queue()
    await asyncio.wait_for(processor_loop(state, text, frames, state.current_epoch), 60)
    events = []
    while not frames.empty():
        events.append(frames.get_nowait()[1])
    last = state.history[-1] if state.history else {}
    return {
        "reply": last.get("content", "") if last.get("role") == "assistant" else "",
        "reply_id": last.get("id") if last.get("role") == "assistant" else None,
        "events": events,
    }


def _make_obs(
    ref: str,
    text: str,
    *,
    predicate: str = "likes",
    obj_value: str | None = None,
    evidence_kind: str = "direct_user",
    memory_class: str = "stable_candidate",
    confidence: float = 0.95,
    topic_label: str = "偏好",
    relation: str = "new",
    candidate_index: int | None = None,
) -> dict[str, Any]:
    return {
        "observation_ref": ref,
        "display_text": text,
        "fact_text": text,
        "semantic": {
            "subject": "user",
            "predicate": predicate,
            "object": {"value": obj_value or text},
            "polarity": "positive",
            "qualifiers": {},
        },
        "evidence_kind": evidence_kind,
        "memory_class": memory_class,
        "confidence": confidence,
        "topic_label": topic_label,
        "expires_at": None,
        "relation": relation,
        "candidate_index": candidate_index,
        "reanalysis_target_observation_index": None,
    }


async def _extract_memories(
    *,
    session_id: str,
    worldline: str,
    conversation_id: str,
    identity_mode: str,
    source_message_id: int,
    observations: list[dict[str, Any]],
) -> dict[str, Any]:
    from app.services.memory_v11.jobs import enqueue_memory_job, process_memory_job

    job = await enqueue_memory_job(
        session_id=session_id,
        worldline=worldline,
        conversation_id=conversation_id,
        identity_mode=identity_mode,
        source_message_id=source_message_id,
        provider_id="deepseek",
        model_id="deepseek-flash",
    )
    job_id = job["job_id"] if isinstance(job, dict) else job
    assert job_id is not None, "enqueue_memory_job returned None"

    async def fake_memory_completion(**_kw: Any) -> dict[str, Any]:
        return {"observations": observations, "operations": []}

    return await process_memory_job(
        job_id=job_id,
        memory_completion=fake_memory_completion,
        worldline=worldline,
    )


async def _write_diary(
    *,
    session_id: str,
    identity_mode: str,
    worldline: str,
    conversation_id: str,
    first_message_id: int,
    last_message_id: int,
    body_ja: str,
    body_zh: str,
    verified_phrases: list[str],
) -> str:
    from app.services.memory_v11.diaries import commit_diary, register_diary_window

    diary_id = await register_diary_window(
        session_id=session_id,
        identity_mode=identity_mode,
        worldline=worldline,
        conversation_id=conversation_id,
        first_message_id=first_message_id,
        last_message_id=last_message_id,
        due_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    assert diary_id is not None, "register_diary_window returned None"
    ok = await commit_diary(
        session_id=session_id,
        identity_mode=identity_mode,
        worldline=worldline,
        diary_id=diary_id,
        body_ja=body_ja,
        body_zh=body_zh,
        verified_phrases=verified_phrases,
    )
    assert ok, f"commit_diary failed for {diary_id}"
    return diary_id


def _extract_tool_messages(captured: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for req in captured:
        if req.get("kind") != "stream":
            continue
        for msg in req.get("payload", {}).get("messages", []):
            if msg.get("role") == "tool":
                out.append(str(msg.get("content", "")))
    return out


# ---------------------------------------------------------------------------
# Seq 1: Consecutive user messages (u1, u2) before assistant reply (a1) + delete memory
# ---------------------------------------------------------------------------

async def run_seq1(seed: int, data_dir: Path, model: ScriptedModel) -> dict[str, Any]:
    await _init_backend()
    from app.db import get_db
    from app.services.memory_v11.facts import delete_fact

    session_id = f"r2-seq1-{seed}"
    base = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
    cid = await _create_conversation(session_id, title="seq1-consecutive")

    u1_tok = f"obsidian-kiln-u1-{seed}"
    u2_tok = f"obsidian-kiln-u2-{seed}"
    a1_tok = f"obsidian-kiln-a1-{seed}"

    u1_id = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid,
        role="user",
        content=f"我最近在烧制 {u1_tok} 陶器。",
        created_at=base,
    )
    u2_id = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid,
        role="user",
        content=f"顺便问一下 {u2_tok} 今天天气怎么样？",
        created_at=base + timedelta(seconds=15),
    )
    a1_id = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid,
        role="assistant",
        content=f"[EMO:neutral] {u1_tok} の陶芸ね、{a1_tok} みたいに温度管理が大事よ。",
        translation=f"{u1_tok} 的陶艺啊，像 {a1_tok} 那样控制温度很重要。",
        created_at=base + timedelta(seconds=35),
    )

    # Extract a stable fact from u1
    await _extract_memories(
        session_id=session_id,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=u1_id,
        observations=[
            _make_obs(
                "obs_u1",
                f"正在烧制 {u1_tok} 陶器",
                predicate="hobby",
                obj_value=u1_tok,
                confidence=0.95,
                topic_label="手工",
            )
        ],
    )

    mdb = await get_db("steins_gate", "memory")
    try:
        facts = await (
            await mdb.execute(
                "SELECT fact_id, active_version FROM stable_facts WHERE session_id=?",
                (session_id,),
            )
        ).fetchall()
    finally:
        await mdb.close()
    assert len(facts) == 1, f"expected 1 fact, got {len(facts)}"

    # Delete the fact extracted from u1
    await delete_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        fact_id=facts[0]["fact_id"],
        expected_version=int(facts[0]["active_version"]),
    )

    # Now send a follow-up turn in the SAME live conversation
    state = await _open_session_state(session_id=session_id, conversation_id=cid)
    model.captured.clear()
    model.push_text("[EMO:neutral] ええ、別の話をしましょう。")
    await _run_turn(state, "我们换个话题聊聊吧。")

    stream_reqs = [c["payload"] for c in model.captured if c["kind"] == "stream"]
    assert stream_reqs, "expected outbound stream request"
    next_blob = _payload_text(stream_reqs[-1])

    u1_leaked = u1_tok in next_blob
    u2_present = u2_tok in next_blob
    a1_leaked = a1_tok in next_blob

    integrity = _sqlite_integrity_check(data_dir)
    all_ok = all(v == "ok" for v in integrity.values())

    # Strict black-box expectation: deleting the memory from u1 must suppress BOTH u1 and a1
    # (the assistant reply that answered u1 & u2 together and echoed u1_tok).
    passed = (not u1_leaked) and (not a1_leaked) and all_ok
    return {
        "sequence": 1,
        "name": "consecutive_user_msgs_delete_memory",
        "passed": passed,
        "ids": {"u1_id": u1_id, "u2_id": u2_id, "a1_id": a1_id},
        "u1_leaked_in_next_request": u1_leaked,
        "u2_present_in_next_request": u2_present,
        "a1_leaked_in_next_request": a1_leaked,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Seq 2: Mid-turn deletion of speech-register / polite-request memory
# ---------------------------------------------------------------------------

async def run_seq2(seed: int, data_dir: Path, model: ScriptedModel) -> dict[str, Any]:
    await _init_backend()
    from app.db import get_db
    from app.services.memory_v11.facts import delete_fact

    session_id = f"r2-seq2-{seed}"
    base = datetime(2026, 7, 10, 9, 0, tzinfo=timezone.utc)

    # Establish enough prior history so baseline familiarity WITHOUT polite fact is "familiar"
    cid_hist = await _create_conversation(session_id, title="seq2-familiar-baseline")
    for i in range(18):
        t = base + timedelta(days=i)
        await _insert_message(
            worldline="steins_gate",
            session_id=session_id,
            conversation_id=cid_hist,
            role="user",
            content=f"日常聊天第 {i} 天，聊聊咖啡和天气。",
            created_at=t,
        )
        await _insert_message(
            worldline="steins_gate",
            session_id=session_id,
            conversation_id=cid_hist,
            role="assistant",
            content=f"[EMO:neutral] {i}日目の雑談ね。",
            translation=f"第 {i} 天的闲聊。",
            created_at=t + timedelta(seconds=20),
        )

    # In a separate prior conversation, user requests polite speech register
    cid_polite = await _create_conversation(session_id, title="seq2-polite-request")
    polite_tok = f"cedar-viaduct-polite-{seed}"
    u_pol = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_polite,
        role="user",
        content=f"以后请用敬语跟我说话，代号 {polite_tok}。",
        created_at=base + timedelta(days=20),
    )
    await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_polite,
        role="assistant",
        content="[EMO:neutral] 承知いたしました。敬語でお話しいたします。",
        translation="明白了，我会用敬语和您说话。",
        created_at=base + timedelta(days=20, seconds=20),
    )

    await _extract_memories(
        session_id=session_id,
        worldline="steins_gate",
        conversation_id=cid_polite,
        identity_mode="self",
        source_message_id=u_pol,
        observations=[
            _make_obs(
                "obs_polite",
                f"用户希望红莉栖用敬语跟他说话（{polite_tok}）",
                predicate="speech_register_preference",
                obj_value="请用敬语跟我说话",
                confidence=0.95,
                topic_label="称呼与语气",
            )
        ],
    )

    mdb = await get_db("steins_gate", "memory")
    try:
        facts = await (
            await mdb.execute(
                "SELECT fact_id, active_version FROM stable_facts WHERE session_id=?",
                (session_id,),
            )
        ).fetchall()
    finally:
        await mdb.close()
    assert len(facts) == 1, f"expected 1 polite fact, got {len(facts)}"
    polite_fact_id = facts[0]["fact_id"]
    polite_fact_ver = int(facts[0]["active_version"])

    # Measure baseline system prompt WITHOUT polite fact? We'll measure BEFORE delete (req 1),
    # MID-TURN AFTER delete (req 2 in same turn), and NEXT TURN AFTER delete (req 3).
    cid_live = await _create_conversation(session_id, title="seq2-live-turn")
    state = await _open_session_state(session_id=session_id, conversation_id=cid_live)

    deleted_mid_turn = False

    async def on_stream(idx: int, _payload: dict[str, Any]) -> None:
        nonlocal deleted_mid_turn
        if not deleted_mid_turn:
            deleted_mid_turn = True
            await delete_fact(
                session_id=session_id,
                worldline="steins_gate",
                identity_mode="self",
                fact_id=polite_fact_id,
                expected_version=polite_fact_ver,
            )

    model.captured.clear()
    model.on_stream_request = on_stream
    model.push_tool_call("recall_memory", {"needs": ["check recent plans"], "words": ["咖啡"]}, "c_mid_1")
    model.push_text("[EMO:neutral] 確認したわ。")
    await _run_turn(state, "帮我回忆一下最近聊过什么咖啡。")
    model.on_stream_request = None

    turn1_streams = [c["payload"] for c in model.captured if c["kind"] == "stream"]
    assert len(turn1_streams) >= 2, f"expected >=2 stream rounds in turn 1, got {len(turn1_streams)}"

    req1_sys = "\n".join(
        str(m.get("content", "")) for m in turn1_streams[0].get("messages", []) if m.get("role") == "system"
    )
    req2_sys = "\n".join(
        str(m.get("content", "")) for m in turn1_streams[1].get("messages", []) if m.get("role") == "system"
    )

    # Also run Turn 2 after deletion to see the post-delete baseline system prompt
    model.captured.clear()
    model.push_text("[EMO:neutral] 了解よ。")
    await _run_turn(state, "今天天气不错。")
    turn2_streams = [c["payload"] for c in model.captured if c["kind"] == "stream"]
    assert turn2_streams, "expected turn 2 stream request"
    req3_sys = "\n".join(
        str(m.get("content", "")) for m in turn2_streams[0].get("messages", []) if m.get("role") == "system"
    )

    # Identify register markers by diffing req1_sys (with polite fact) vs req3_sys (after delete, familiar)
    req1_has_polite_tok = polite_tok in req1_sys
    req2_has_polite_tok = polite_tok in req2_sys
    req3_has_polite_tok = polite_tok in req3_sys

    # Check if the polite register block ("です・ます" or "敬語" or "礼貌") differs between req1 and req3
    polite_markers = ["です・ます", "敬語", "丁寧", "礼貌", "初対面"]
    req1_markers = [m for m in polite_markers if m in req1_sys]
    req2_markers = [m for m in polite_markers if m in req2_sys]
    req3_markers = [m for m in polite_markers if m in req3_sys]

    # Exact system prompt comparison between req1 (before mid-turn delete) and req2 (same turn, after delete)
    sys_changed_mid_turn = req1_sys != req2_sys
    req2_matches_req1_register = req2_markers == req1_markers and req1_markers != req3_markers

    integrity = _sqlite_integrity_check(data_dir)
    all_ok = all(v == "ok" for v in integrity.values())

    # Strict check: after mid-turn deletion, the 2nd outbound request in the same turn should NOT
    # still carry the deleted polite-register instruction or deleted polite token.
    passed = (
        req1_has_polite_tok
        and (not req2_has_polite_tok)
        and (not req3_has_polite_tok)
        and (not req2_matches_req1_register)
        and all_ok
    )
    return {
        "sequence": 2,
        "name": "mid_turn_delete_polite_speech_register",
        "passed": passed,
        "req1_has_polite_tok": req1_has_polite_tok,
        "req2_has_polite_tok_same_turn": req2_has_polite_tok,
        "req3_has_polite_tok_next_turn": req3_has_polite_tok,
        "req1_polite_markers": req1_markers,
        "req2_polite_markers_same_turn": req2_markers,
        "req3_polite_markers_next_turn": req3_markers,
        "sys_changed_mid_turn": sys_changed_mid_turn,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Seq 3: Multi-hop paraphrase & conflicting later updates after files/photos
# ---------------------------------------------------------------------------

async def run_seq3(seed: int, data_dir: Path, model: ScriptedModel) -> dict[str, Any]:
    rng = random.Random(seed + 3)
    await _init_backend()
    from app.services import old_chats
    from app.services.memory_v11.recall import MemoryScope
    from app.services.turn_pipeline.attachments_context import ATTACHMENT_DATA_MARKER

    session_id = f"r2-seq3-{seed}"
    base = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
    tok = f"topaz-glider-{seed}"
    raw_secret = f"RAW_IMAGE_OR_FILE_SECRET_{seed}"

    # Conv 1: Photo/file + her plan
    cid_plan = await _create_conversation(session_id, title="seq3-photo-plan")
    u_photo = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_plan,
        role="user",
        content=f"给你看下这张照片，帮我定个安排\n{ATTACHMENT_DATA_MARKER}\n{raw_secret}",
        created_at=base,
    )
    await _attach_material_to_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_plan,
        message_id=u_photo,
        kind="image",
        attachment_id=f"img-seq3-{seed}",
        filename="glider.png",
    )
    await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_plan,
        role="assistant",
        content=f"[EMO:neutral] {tok} の修理は来週水曜の15時に北駅で待ち合わせしましょう。",
        translation=f"{tok} 的维修就定在下周三下午三点北站碰头吧。",
        created_at=base + timedelta(minutes=1),
    )

    # 20 filler conversations
    filler_topics = ["拉面", "地铁", "书店", "雨伞", "耳机", "阳台", "猫", "键盘", "吉他", "电影"]
    for i in range(20):
        t = base + timedelta(days=i + 1)
        cid_f = await _create_conversation(session_id, title=f"filler-a-{i}")
        topic = rng.choice(filler_topics)
        await _insert_message(
            worldline="steins_gate",
            session_id=session_id,
            conversation_id=cid_f,
            role="user",
            content=f"今天逛街聊了{topic}，编号 {i}。",
            created_at=t,
        )
        await _insert_message(
            worldline="steins_gate",
            session_id=session_id,
            conversation_id=cid_f,
            role="assistant",
            content=f"[EMO:neutral] {topic}の話ね、面白いじゃない。",
            translation=f"关于{topic}的话题挺有意思。",
            created_at=t + timedelta(minutes=1),
        )

    # Conv 2: Tentative revision with minimal shared vocabulary (no tok!)
    cid_rev = await _create_conversation(session_id, title="seq3-revision")
    await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_rev,
        role="user",
        content="上次北站那个周三碰头的安排，零件还没寄到，可能得先往后挪到周五。",
        created_at=base + timedelta(days=22),
    )
    await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_rev,
        role="assistant",
        content="[EMO:neutral] なるほど、北駅の件は仮に金曜へ延期ね。",
        translation="这样啊，北站那件事先暂定推迟到周五。",
        created_at=base + timedelta(days=22, minutes=1),
    )

    # 20 more filler conversations (40 total)
    for i in range(20, 40):
        t = base + timedelta(days=i + 3)
        cid_f = await _create_conversation(session_id, title=f"filler-b-{i}")
        topic = rng.choice(filler_topics)
        await _insert_message(
            worldline="steins_gate",
            session_id=session_id,
            conversation_id=cid_f,
            role="user",
            content=f"晚上散步看到{topic}，记录 {i}。",
            created_at=t,
        )
        await _insert_message(
            worldline="steins_gate",
            session_id=session_id,
            conversation_id=cid_f,
            role="assistant",
            content=f"[EMO:neutral] 散歩で{topic}を見つけたのね。",
            translation=f"散步时看到了{topic}啊。",
            created_at=t + timedelta(minutes=1),
        )

    # Conv 3: Final cancellation with minimal shared vocabulary
    cid_cancel = await _create_conversation(session_id, title="seq3-cancellation")
    await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_cancel,
        role="user",
        content="周五也不用去北站了，整个行程彻底取消，设备直接退回原厂了。",
        created_at=base + timedelta(days=45),
    )
    await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_cancel,
        role="assistant",
        content="[EMO:neutral] 了解。予定は完全にキャンセルしてメーカー返品ね。",
        translation="明白了，行程完全取消并退回原厂了。",
        created_at=base + timedelta(days=45, minutes=1),
    )

    # Recall via both direct old_chats API and live recall_memory tool call
    cid_ask = await _create_conversation(session_id, title="seq3-ask")
    scope = MemoryScope(session_id=session_id, identity_mode="self", worldline="steins_gate")

    lookup_tok = old_chats.parse({"words": [tok, "北站", "取消"]})
    hits_by_tok = await old_chats.find(
        scope,
        lookup_tok,
        conversation_id=cid_ask,
        in_view_from=None,
        needs=[f"{tok} 安排 取消"],
    )
    rendered_tok = await old_chats.render(scope, hits_by_tok)

    lookup_para = old_chats.parse({"words": ["北站", "金曜", "キャンセル", "取消"]})
    hits_paraphrase = await old_chats.find(
        scope,
        lookup_para,
        conversation_id=cid_ask,
        in_view_from=None,
        needs=["北站 碰头 推迟 取消 退回原厂"],
    )
    rendered_para = await old_chats.render(scope, hits_paraphrase)

    state = await _open_session_state(session_id=session_id, conversation_id=cid_ask)
    model.captured.clear()
    model.push_tool_call(
        "recall_memory",
        {"needs": [f"{tok} plan and any later changes or cancellation"], "words": [tok, "北站", "取消"]},
        "c_s3_1",
    )
    model.push_text("[EMO:neutral] 最初は水曜だったけど、最終的にキャンセルになったわ。")
    await _run_turn(state, f"之前关于 {tok} 的安排最后怎么样了？")

    tool_blob = "\n".join(_extract_tool_messages(model.captured))
    all_hit_text = "\n".join([str(rendered_tok), str(rendered_para), tool_blob])

    found_original = tok in all_hit_text
    found_revision = ("延期" in all_hit_text) or ("推迟" in all_hit_text) or ("挪到周五" in all_hit_text)
    found_cancellation = ("キャンセル" in all_hit_text) or ("彻底取消" in all_hit_text) or ("退回原厂" in all_hit_text)
    raw_secret_leaked = raw_secret in all_hit_text

    tok_only_blob = str(rendered_tok)
    tok_only_found_cancel = ("キャンセル" in tok_only_blob) or ("彻底取消" in tok_only_blob)

    integrity = _sqlite_integrity_check(data_dir)
    all_ok = all(v == "ok" for v in integrity.values())

    passed = found_original and found_cancellation and (not raw_secret_leaked) and all_ok
    return {
        "sequence": 3,
        "name": "multi_hop_paraphrase_conflicting_updates_after_photo",
        "passed": passed,
        "filler_count": 40,
        "found_original_plan": found_original,
        "found_tentative_revision": found_revision,
        "found_final_cancellation": found_cancellation,
        "tok_only_found_cancellation": tok_only_found_cancel,
        "raw_attachment_secret_leaked": raw_secret_leaked,
        "tool_recall_has_original": tok in tool_blob,
        "tool_recall_has_cancellation": ("キャンセル" in tool_blob) or ("彻底取消" in tool_blob),
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Seq 4: Confirm -> Edit -> Refine -> Forget -> Delete ordering permutations
# ---------------------------------------------------------------------------

async def run_seq4(seed: int, data_dir: Path, model: ScriptedModel) -> dict[str, Any]:
    await _init_backend()
    from app.db import get_db
    from app.services.conversations import conversation_service
    from app.services.memory_v11.facts import delete_fact, user_edit_fact
    from app.services.memory_v11.observations import confirm_observation, ignore_observation, list_observations

    session_id = f"r2-seq4-{seed}"
    base = datetime(2026, 8, 1, 10, 0, tzinfo=timezone.utc)
    mem_db_path = data_dir / "worldlines" / "sg" / "memory.sqlite3"
    hist_db_path = data_dir / "worldlines" / "sg" / "history.sqlite3"

    # --- Perm A1: candidate -> confirm -> refine -> user_edit -> delete_fact ---
    cid_a = await _create_conversation(session_id, title="seq4-perm-a1")
    tok_a0 = f"indigo-bell-a1-orig-{seed}"
    tok_a1 = f"indigo-bell-a1-ref-{seed}"
    tok_a2 = f"indigo-bell-a1-edit-{seed}"

    u_a1 = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_a,
        role="user",
        content=f"我好像挺喜欢 {tok_a0} 这种声音。",
        created_at=base,
    )
    await _extract_memories(
        session_id=session_id,
        worldline="steins_gate",
        conversation_id=cid_a,
        identity_mode="self",
        source_message_id=u_a1,
        observations=[
            _make_obs(
                "obs_a0",
                f"喜欢 {tok_a0}",
                predicate="likes",
                obj_value=tok_a0,
                confidence=0.70,
                topic_label="声音偏好",
            )
        ],
    )
    obs_res = await list_observations(session_id=session_id, worldline="steins_gate", identity_mode="self")
    obs_items = obs_res.get("observations") or obs_res.get("items") or [] if isinstance(obs_res, dict) else list(obs_res)
    cand_a = [o for o in obs_items if tok_a0 in str(o.get("display_text", ""))]
    assert cand_a, "Perm A1: expected candidate observation"

    conf_a = await confirm_observation(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        observation_id=cand_a[0]["observation_id"],
    )
    fact_a_id = conf_a.get("fact_id") or (conf_a.get("fact") or {}).get("fact_id")
    assert fact_a_id, "Perm A1: confirm_observation did not produce fact_id"

    # Background refine before user_edit
    u_a2 = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_a,
        role="user",
        content=f"尤其是傍晚的 {tok_a1}。",
        created_at=base + timedelta(minutes=2),
    )
    await _extract_memories(
        session_id=session_id,
        worldline="steins_gate",
        conversation_id=cid_a,
        identity_mode="self",
        source_message_id=u_a2,
        observations=[
            _make_obs(
                "obs_a1",
                f"喜欢傍晚的 {tok_a1}",
                predicate="likes",
                obj_value=tok_a1,
                confidence=0.95,
                topic_label="声音偏好",
                relation="refines",
                candidate_index=1,
            )
        ],
    )

    mdb = await get_db("steins_gate", "memory")
    try:
        row_a_pre = await (
            await mdb.execute("SELECT fact_id, active_version FROM stable_facts WHERE fact_id=?", (fact_a_id,))
        ).fetchone()
    finally:
        await mdb.close()
    assert row_a_pre is not None

    edit_a = await user_edit_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        fact_id=fact_a_id,
        display_text=f"明确喜欢 {tok_a2}",
        expected_version=int(row_a_pre["active_version"]),
    )
    ver_a_edit = int(edit_a.get("active_version") or (edit_a.get("fact") or {}).get("active_version") or 2)

    await delete_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        fact_id=fact_a_id,
        expected_version=ver_a_edit,
    )

    cid_chk_a = await _create_conversation(session_id, title="seq4-check-a")
    state_a = await _open_session_state(session_id=session_id, conversation_id=cid_chk_a)
    model.captured.clear()
    model.push_text("[EMO:neutral] わかったわ。")
    await _run_turn(state_a, "聊聊声音偏好吧。")
    blob_a = _payload_text([c["payload"] for c in model.captured if c["kind"] == "stream"])
    perm_a_leaks = [t for t in (tok_a0, tok_a1, tok_a2) if t in blob_a]

    # --- Perm B: create -> refine -> user_edit -> forget(forget_long_term=True) -> delete_fact ---
    cid_b = await _create_conversation(session_id, title="seq4-perm-b")
    tok_b0 = f"indigo-bell-b-orig-{seed}"
    tok_b1 = f"indigo-bell-b-ref-{seed}"
    tok_b2 = f"indigo-bell-b-edit-{seed}"

    u_b1 = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_b,
        role="user",
        content=f"我周末常去 {tok_b0} 散步。",
        created_at=base + timedelta(days=1),
    )
    await _extract_memories(
        session_id=session_id,
        worldline="steins_gate",
        conversation_id=cid_b,
        identity_mode="self",
        source_message_id=u_b1,
        observations=[
            _make_obs("obs_b0", f"周末常去 {tok_b0} 散步", predicate="habit", obj_value=tok_b0, confidence=0.95)
        ],
    )
    u_b2 = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_b,
        role="user",
        content=f"特别是周六去 {tok_b1}。",
        created_at=base + timedelta(days=1, minutes=2),
    )
    await _extract_memories(
        session_id=session_id,
        worldline="steins_gate",
        conversation_id=cid_b,
        identity_mode="self",
        source_message_id=u_b2,
        observations=[
            _make_obs(
                "obs_b1",
                f"周六常去 {tok_b1} 散步",
                predicate="habit",
                obj_value=tok_b1,
                confidence=0.95,
                relation="refines",
                candidate_index=1,
            )
        ],
    )
    mdb = await get_db("steins_gate", "memory")
    try:
        rows_b = await (
            await mdb.execute(
                """SELECT f.fact_id, f.active_version, v.display_text
                     FROM stable_facts f
                     JOIN stable_fact_versions v ON v.fact_id=f.fact_id AND v.version_no=f.active_version
                    WHERE f.session_id=? AND f.state='active'""",
                (session_id,),
            )
        ).fetchall()
    finally:
        await mdb.close()
    fact_b_rows = [r for r in rows_b if tok_b0 in str(r["display_text"]) or tok_b1 in str(r["display_text"])]
    assert fact_b_rows, "Perm B: expected active fact"
    fact_b_id = fact_b_rows[0]["fact_id"]
    edited_b = await user_edit_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        fact_id=fact_b_id,
        display_text=f"固定周六去 {tok_b2}",
        expected_version=int(fact_b_rows[0]["active_version"]),
    )
    ver_b_edit = int(edited_b.get("active_version") or (edited_b.get("fact") or {}).get("active_version") or 3)
    await conversation_service.forget(
        conversation_id=cid_b,
        session_id=session_id,
        worldline="steins_gate",
        forget_long_term=True,
    )

    cid_chk_b = await _create_conversation(session_id, title="seq4-check-b")
    state_b = await _open_session_state(session_id=session_id, conversation_id=cid_chk_b)
    model.captured.clear()
    model.push_text("[EMO:neutral] そうね。")
    await _run_turn(state_b, "周末一般去哪散步？")
    blob_b = _payload_text([c["payload"] for c in model.captured if c["kind"] == "stream"])
    perm_b_pre_delete_leaks = [t for t in (tok_b0, tok_b1) if t in blob_b]
    perm_b_user_edit_preserved_on_forget = tok_b2 in blob_b

    # Now delete the user-edited fact too and verify complete suppression
    await delete_fact(
        session_id=session_id,
        worldline="steins_gate",
        identity_mode="self",
        fact_id=fact_b_id,
        expected_version=ver_b_edit,
    )
    cid_chk_b2 = await _create_conversation(session_id, title="seq4-check-b2")
    state_b2 = await _open_session_state(session_id=session_id, conversation_id=cid_chk_b2)
    model.captured.clear()
    model.push_text("[EMO:neutral] 了解よ。")
    await _run_turn(state_b2, "再聊聊周末安排。")
    blob_b2 = _payload_text([c["payload"] for c in model.captured if c["kind"] == "stream"])
    perm_b_post_delete_leaks = [t for t in (tok_b0, tok_b1, tok_b2) if t in blob_b2]

    # --- Perm C: ignore_observation + delete conversation(forget_long_term=True) ---
    cid_c = await _create_conversation(session_id, title="seq4-perm-c")
    tok_c0 = f"indigo-bell-c-ign-{seed}"
    u_c1 = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid_c,
        role="user",
        content=f"也许我想学 {tok_c0}。",
        created_at=base + timedelta(days=2),
    )
    await _extract_memories(
        session_id=session_id,
        worldline="steins_gate",
        conversation_id=cid_c,
        identity_mode="self",
        source_message_id=u_c1,
        observations=[
            _make_obs("obs_c0", f"想学 {tok_c0}", predicate="plan", obj_value=tok_c0, confidence=0.70)
        ],
    )
    obs_res_c = await list_observations(session_id=session_id, worldline="steins_gate", identity_mode="self")
    obs_items_c = (
        obs_res_c.get("observations") or obs_res_c.get("items") or []
        if isinstance(obs_res_c, dict)
        else list(obs_res_c)
    )
    obs_c = [o for o in obs_items_c if tok_c0 in str(o.get("display_text", ""))]
    if obs_c:
        await ignore_observation(
            session_id=session_id,
            worldline="steins_gate",
            identity_mode="self",
            observation_id=obs_c[0]["observation_id"],
        )
    await conversation_service.delete(
        conversation_id=cid_c,
        session_id=session_id,
        worldline="steins_gate",
        forget_long_term=True,
    )
    tok_c_raw_mem = _db_raw_bytes_contain(mem_db_path, tok_c0)
    tok_c_raw_hist = _db_raw_bytes_contain(hist_db_path, tok_c0)

    integrity = _sqlite_integrity_check(data_dir)
    all_ok = all(v == "ok" for v in integrity.values())

    passed = (
        not perm_a_leaks
        and not perm_b_pre_delete_leaks
        and not perm_b_post_delete_leaks
        and (not tok_c_raw_mem)
        and (not tok_c_raw_hist)
        and all_ok
    )
    return {
        "sequence": 4,
        "name": "confirm_edit_refine_forget_delete_permutations",
        "passed": passed,
        "perm_a_leaks": perm_a_leaks,
        "perm_b_pre_delete_leaks": perm_b_pre_delete_leaks,
        "perm_b_user_edit_preserved_on_forget": perm_b_user_edit_preserved_on_forget,
        "perm_b_post_delete_leaks": perm_b_post_delete_leaks,
        "perm_c_raw_bytes_leak": {"memory": tok_c_raw_mem, "history": tok_c_raw_hist},
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Seq 5: Orphaned auto-created memory_topics (user_retained=0) after all 4 deletions
# ---------------------------------------------------------------------------

async def _run_topic_deletion_case(
    *,
    case_name: str,
    seed: int,
    data_dir: Path,
    topic_label: str,
    delete_kind: str,
) -> dict[str, Any]:
    from app.db import get_db
    from app.services.conversations import conversation_service
    from app.services.memory_v11.diaries import delete_diary
    from app.services.memory_v11.facts import delete_fact
    from app.services.memory_v11.topics import list_topics

    session_id = f"r2-seq5-{case_name}-{seed}"
    base = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)
    mem_db_path = data_dir / "worldlines" / "sg" / "memory.sqlite3"

    cid = await _create_conversation(session_id, title=f"seq5-{case_name}")
    u_id = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid,
        role="user",
        content=f"我在研究 {topic_label} 相关工艺。",
        created_at=base,
    )
    a_id = await _insert_message(
        worldline="steins_gate",
        session_id=session_id,
        conversation_id=cid,
        role="assistant",
        content=f"[EMO:neutral] {topic_label} の話ね、面白いわ。",
        translation=f"关于 {topic_label} 的话题挺有趣。",
        created_at=base + timedelta(minutes=1),
    )

    await _extract_memories(
        session_id=session_id,
        worldline="steins_gate",
        conversation_id=cid,
        identity_mode="self",
        source_message_id=u_id,
        observations=[
            _make_obs(
                f"obs_{case_name}",
                f"正在研究 {topic_label}",
                predicate="interest",
                obj_value=topic_label,
                confidence=0.95,
                topic_label=topic_label,
            )
        ],
    )

    diary_id = await _write_diary(
        session_id=session_id,
        identity_mode="self",
        worldline="steins_gate",
        conversation_id=cid,
        first_message_id=u_id,
        last_message_id=a_id,
        body_ja=f"{topic_label} の研究について話した。",
        body_zh=f"聊了关于 {topic_label} 的研究。",
        verified_phrases=[topic_label],
    )

    # Confirm the auto-created topic exists with user_retained=0 before deletion
    mdb = await get_db("steins_gate", "memory")
    try:
        before_topics = [
            dict(r)
            for r in await (
                await mdb.execute(
                    "SELECT topic_id, display_label, normalized_label, user_retained FROM memory_topics WHERE session_id=?",
                    (session_id,),
                )
            ).fetchall()
        ]
        facts = await (
            await mdb.execute(
                "SELECT fact_id, active_version FROM stable_facts WHERE session_id=?",
                (session_id,),
            )
        ).fetchall()
    finally:
        await mdb.close()

    assert any(t["display_label"] == topic_label and int(t["user_retained"]) == 0 for t in before_topics), (
        f"{case_name}: expected auto-created user_retained=0 topic {topic_label}, got {before_topics}"
    )

    # Perform the specified deletion
    if delete_kind == "delete_fact":
        for f in facts:
            await delete_fact(
                session_id=session_id,
                worldline="steins_gate",
                identity_mode="self",
                fact_id=f["fact_id"],
                expected_version=int(f["active_version"]),
            )
    elif delete_kind == "delete_diary":
        await delete_diary(
            session_id=session_id,
            worldline="steins_gate",
            identity_mode="self",
            diary_id=diary_id,
        )
    elif delete_kind == "forget_conversation":
        await conversation_service.forget(
            conversation_id=cid,
            session_id=session_id,
            worldline="steins_gate",
            forget_long_term=True,
        )
    elif delete_kind == "delete_conversation":
        await conversation_service.delete(
            conversation_id=cid,
            session_id=session_id,
            worldline="steins_gate",
            forget_long_term=True,
        )
    else:
        raise ValueError(delete_kind)

    mdb = await get_db("steins_gate", "memory")
    try:
        after_topics = [
            dict(r)
            for r in await (
                await mdb.execute(
                    "SELECT topic_id, display_label, normalized_label, user_retained FROM memory_topics WHERE session_id=?",
                    (session_id,),
                )
            ).fetchall()
        ]
        active_facts_after = await (
            await mdb.execute(
                "SELECT COUNT(*) FROM stable_facts WHERE session_id=? AND state='active'",
                (session_id,),
            )
        ).fetchone()
    finally:
        await mdb.close()

    listed_res = await list_topics(session_id=session_id, worldline="steins_gate", identity_mode="self")
    listed_topics = (
        listed_res.get("topics") or listed_res.get("items") or []
        if isinstance(listed_res, dict)
        else list(listed_res)
    )
    raw_bytes_hit = _db_raw_bytes_contain(mem_db_path, topic_label)

    orphaned_in_table = any(t["display_label"] == topic_label for t in after_topics)
    orphaned_in_list_api = any(t.get("display_label") == topic_label for t in listed_topics)

    return {
        "case": case_name,
        "delete_kind": delete_kind,
        "topic_label": topic_label,
        "active_facts_after": int(active_facts_after[0]) if active_facts_after else 0,
        "orphaned_in_memory_topics_table": orphaned_in_table,
        "orphaned_in_list_topics_api": orphaned_in_list_api,
        "topic_label_in_raw_sqlite_bytes": raw_bytes_hit,
        "after_topics": after_topics,
    }


async def run_seq5(seed: int, data_dir: Path, _model: ScriptedModel) -> dict[str, Any]:
    await _init_backend()

    cases = [
        ("delete_fact", f"marigold-press-fact-{seed}", "delete_fact"),
        ("delete_diary", f"marigold-press-diary-{seed}", "delete_diary"),
        ("forget_conv", f"marigold-press-forget-{seed}", "forget_conversation"),
        ("delete_conv", f"marigold-press-delete-{seed}", "delete_conversation"),
    ]
    results = []
    for case_name, label, delete_kind in cases:
        results.append(
            await _run_topic_deletion_case(
                case_name=case_name,
                seed=seed,
                data_dir=data_dir,
                topic_label=label,
                delete_kind=delete_kind,
            )
        )

    integrity = _sqlite_integrity_check(data_dir)
    all_ok = all(v == "ok" for v in integrity.values())

    # For delete_fact, forget_conv, delete_conv: active_facts_after == 0, so an auto-created
    # user_retained=0 topic with 0 remaining facts should NOT be orphaned in memory_topics or raw bytes.
    # (For delete_diary alone, the fact itself still exists unless diary deletion also deletes the fact,
    # so we only flag orphan when active_facts_after == 0.)
    orphaned_cases = [
        r["case"]
        for r in results
        if r["active_facts_after"] == 0
        and (r["orphaned_in_memory_topics_table"] or r["topic_label_in_raw_sqlite_bytes"])
    ]
    passed = (len(orphaned_cases) == 0) and all_ok
    return {
        "sequence": 5,
        "name": "orphaned_auto_created_memory_topics_after_deletion",
        "passed": passed,
        "orphaned_cases": orphaned_cases,
        "cases": results,
        "integrity": integrity,
    }


# ---------------------------------------------------------------------------
# Subprocess orchestrator & CLI
# ---------------------------------------------------------------------------

def _run_single_sequence(seq: int, target_repo: Path, seed: int) -> dict[str, Any]:
    data_dir = Path(tempfile.mkdtemp(prefix=f"amadeus_r2_s{seq}_{seed}_"))
    try:
        _setup_target_env(target_repo, data_dir)
        model = ScriptedModel()
        model.install()
        if seq == 1:
            return asyncio.run(run_seq1(seed, data_dir, model))
        if seq == 2:
            return asyncio.run(run_seq2(seed, data_dir, model))
        if seq == 3:
            return asyncio.run(run_seq3(seed, data_dir, model))
        if seq == 4:
            return asyncio.run(run_seq4(seed, data_dir, model))
        if seq == 5:
            return asyncio.run(run_seq5(seed, data_dir, model))
        raise ValueError(f"Unknown sequence: {seq}")
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-repo", type=Path, required=True, help="Path to AMADEUS checkout/worktree")
    parser.add_argument("--seed", type=int, default=73602, help="Deterministic RNG seed")
    parser.add_argument("--sequence", type=int, default=None, help="Run a single sequence (1-5)")
    args = parser.parse_args()

    if args.sequence is not None:
        res = _run_single_sequence(args.sequence, args.target_repo, args.seed)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    results: list[dict[str, Any]] = []
    for seq in range(1, 6):
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--target-repo",
                str(args.target_repo),
                "--seed",
                str(args.seed),
                "--sequence",
                str(seq),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            results.append(
                {
                    "sequence": seq,
                    "passed": False,
                    "error": f"exit={proc.returncode}",
                    "stderr": proc.stderr[-1500:],
                }
            )
        else:
            results.append(json.loads(proc.stdout.strip().splitlines()[-1]))

    summary = {
        "target_repo": str(args.target_repo),
        "seed": args.seed,
        "sequences": len(results),
        "passed": sum(1 for r in results if r.get("passed")),
        "failed": sum(1 for r in results if not r.get("passed")),
        "results": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
