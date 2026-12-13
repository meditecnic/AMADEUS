"""Black-box regression suite for the 3 real backend incidents in docs/engineering/cases/.

Each test exercises only public interfaces (HTTP, WebSocket, ASGI, and public
speech-surface boundary), touches zero private attributes/helpers, and is
verified to fail RED on the corresponding pre-fix commit and pass GREEN on main:

1. pr-101 (docs/engineering/cases/pr-101-dual-review-same-bug.md):
   Deleting a memory fact mid-stream during a v2 chat reply must not swallow the
   assistant reply, must deliver turn.completed + persisted message IDs, and
   must stop turn.heartbeat once the turn completes.
2. pr-106 (docs/engineering/cases/pr-106-py313-teardown-cancel.md):
   Cancelling the surrounding AnyIO scope during WebSocket disconnect teardown
   must still finish cleanup and release the session lease (no leaked 4409 on
   dead socket and next connection works immediately).
3. pr-107 (docs/engineering/cases/pr-107-renderer-real-replay.md, deterministic):
   (a) The Japanese guardrail rewriter must never receive the user's original
       Chinese request text.
   (b) Quoted Chinese TTS segmentation must isolate simplified/quoted Chinese
       spans (including mixed kana+Han and narrowed mixed runs) without
       mis-splitting genuine Japanese words ("所以", "充塡して").
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

import anyio
import httpx
import pytest

from pipeline_patch import patch_pipeline
from app.domain.segments import AudioErrorCode, SegmentPipeline
from app.main import app
from app.services.tts_queue import TTSServiceError, tts_speech_surface

ORIGIN = {"origin": "http://localhost:1420"}


async def _seed_active_fact(
    *,
    session_id: str,
    worldline: str = "steins_gate",
    identity_mode: str = "okabe",
    fact_id: str = "fact-pr101-seed",
    display_text: str = "Likes Dr Pepper",
) -> None:
    """Seed one active memory fact using only the public DB connection."""
    from app.db import get_db

    now = datetime.now(timezone.utc).isoformat()
    db = await get_db(worldline, "memory")
    try:
        await db.execute(
            """INSERT INTO stable_facts
               (fact_id, session_id, identity_mode, topic_id, state, active_version,
                is_pinned, created_at, updated_at, deleted_at)
               VALUES (?, ?, ?, NULL, 'active', 1, 0, ?, ?, NULL)""",
            (fact_id, session_id, identity_mode, now, now),
        )
        await db.execute(
            """INSERT INTO stable_fact_versions
               (fact_id, version_no, display_text, semantic_json, semantic_fingerprint,
                confidence, change_kind, previous_version, valid_from, invalid_at,
                created_by_job_id, restored_from_version)
               VALUES (?, 1, ?, '{}', 'fp-pr101', 0.95, 'create', NULL, ?, NULL, NULL, NULL)""",
            (fact_id, display_text, now),
        )
        await db.commit()
    finally:
        await db.close()


class _SilentTTSStub:
    """Offline TTS transport stub returning deterministic user_disabled skip."""

    sovits_url = "http://127.0.0.1:9880"

    async def synthesize_async(self, text: str, emotion_tag: str, sovits_url: str | None = None, **kwargs) -> bytes:
        raise TTSServiceError(AudioErrorCode.USER_DISABLED)

    def cancel_pending(self, session_key: str) -> None:
        return None


# ---------------------------------------------------------------------------
# Case 1: PR #101 — Mid-stream memory delete must not swallow reply or leak heartbeat
# ---------------------------------------------------------------------------

def test_pr101_memory_delete_mid_stream_preserves_reply_and_stops_heartbeat(monkeypatch):
    from app.db import init_db, reset_initialization_cache
    from app.routers import chat_ws

    owner = "pr101-blackbox"
    fact_id = "fact-pr101-delete-mid-stream"
    expected_ja = "心配しなくても、ちゃんと記録は残っているわ。"
    reset_initialization_cache()

    async def _run_single_loop() -> None:
        await init_db()
        await _seed_active_fact(session_id=owner, fact_id=fact_id)

        stream_entered = asyncio.Event()
        allow_finish = asyncio.Event()

        class _GatedProvider:
            api_key = ""
            base_url = "https://api.deepseek.com"

            async def get_chat_stream(self, active_history, **kwargs):
                stream_entered.set()
                await asyncio.wait_for(allow_finish.wait(), timeout=15.0)
                yield {"content": f"[EMO:neutral] {expected_ja}", "tool_calls": None}

            async def translate_to_zh(self, text, **kwargs):
                return "不用担心，记录好好留着呢。"

            async def compress_history(self, history, **kwargs):
                return ""

        class _FastHeartbeatPipeline(SegmentPipeline):
            def __init__(self, *args, **kwargs):
                kwargs["heartbeat_interval"] = 0.05
                super().__init__(*args, **kwargs)

        patch_pipeline(monkeypatch, "deepseek_service", _GatedProvider())
        monkeypatch.setattr(chat_ws, "tts_manager", _SilentTTSStub())
        monkeypatch.setattr(chat_ws, "SegmentPipeline", _FastHeartbeatPipeline)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost",
            headers={"host": "localhost", "origin": "http://localhost:1420"},
        ) as http:
            created = await http.post(
                "/api/conversations",
                json={"session_id": owner, "worldline": "steins_gate", "identity_mode": "okabe"},
            )
            assert created.status_code == 201, created.text
            conv_id = created.json()["id"]

            ws_scope: dict[str, Any] = {
                "type": "websocket",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "scheme": "ws",
                "path": "/ws/chat",
                "raw_path": b"/ws/chat",
                "query_string": f"session_id={owner}".encode("utf-8"),
                "root_path": "",
                "headers": [
                    (b"host", b"localhost"),
                    (b"origin", b"http://localhost:1420"),
                ],
                "client": ("127.0.0.1", 50101),
                "server": ("localhost", 80),
                "subprotocols": [],
            }

            inbound: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            outbound: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

            async def receive() -> dict[str, Any]:
                return await inbound.get()

            async def send(message: dict[str, Any]) -> None:
                if message.get("type") == "websocket.send" and message.get("text"):
                    await outbound.put(json.loads(message["text"]))

            async def send_frame(payload: dict[str, Any]) -> None:
                await inbound.put({"type": "websocket.receive", "text": json.dumps(payload)})

            async def recv_until_deadline(deadline: float) -> dict[str, Any]:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                return await asyncio.wait_for(outbound.get(), timeout=remaining)

            await inbound.put({"type": "websocket.connect"})
            ws_task = asyncio.create_task(app(ws_scope, receive, send))
            try:
                await send_frame(
                    {
                        "type": "auth",
                        "protocol_version": 2,
                        "conversation_mode": "history",
                        "conversation_id": conv_id,
                        "worldline": "steins_gate",
                        "client": "desktop",
                        "enable_tts": False,
                    }
                )
                ready = await recv_until_deadline(asyncio.get_running_loop().time() + 5.0)
                assert ready["type"] == "session.ready"

                await send_frame({"type": "chat.send", "content": "边聊边删记忆测试"})
                await asyncio.wait_for(stream_entered.wait(), timeout=5.0)

                # Delete an active memory fact strictly while the v2 turn is gated mid-stream.
                delete_resp = await http.delete(
                    f"/api/memory/facts/{fact_id}",
                    params={
                        "session_id": owner,
                        "worldline": "steins_gate",
                        "identity_mode": "okabe",
                        "expected_version": "1",
                    },
                )
                assert delete_resp.status_code == 200, delete_resp.text
                assert delete_resp.json()["deleted"] is True

                # Release the LLM stream and drain by wall-clock deadline (cancellable; no fixed frame quota
                # so legal heartbeats queued during a slow delete never cause false failures).
                allow_finish.set()
                seen_types: list[str] = []
                deadline = asyncio.get_running_loop().time() + 4.0
                while True:
                    try:
                        frame = await recv_until_deadline(deadline)
                    except asyncio.TimeoutError:
                        pytest.fail(
                            f"pr-101 regression: turn.completed never arrived after mid-stream memory delete; "
                            f"frames seen={seen_types}"
                        )
                    seen_types.append(frame["type"])
                    if frame["type"] == "turn.completed":
                        break

                assert "turn.completed" in seen_types
                assert "segment.ready" in seen_types

                # Heartbeat must have stopped: after sleeping >3x heartbeat_interval,
                # a synchronous config_update reply must arrive with zero trailing turn.heartbeat frames.
                await asyncio.sleep(0.2)
                await send_frame({"type": "config_update", "reasoning_effort": "high"})
                trailing: list[str] = []
                trail_deadline = asyncio.get_running_loop().time() + 3.0
                while True:
                    try:
                        frame = await recv_until_deadline(trail_deadline)
                    except asyncio.TimeoutError:
                        pytest.fail(
                            f"pr-101 regression: config_applied never arrived after turn.completed; "
                            f"trailing frames={trailing}"
                        )
                    trailing.append(frame["type"])
                    if frame["type"] == "config_applied":
                        break
                assert "turn.heartbeat" not in trailing, (
                    f"pr-101 regression: leaked turn.heartbeat frames after turn.completed: {trailing}"
                )
            finally:
                allow_finish.set()
                await inbound.put({"type": "websocket.disconnect", "code": 1000})
                try:
                    await asyncio.wait_for(ws_task, timeout=2.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    ws_task.cancel()
                    await asyncio.gather(ws_task, return_exceptions=True)

            # Reply must be persisted in history and every message must carry a positive integer id.
            hist = await http.get(
                f"/api/conversations/{conv_id}/messages",
                params={"session_id": owner, "worldline": "steins_gate"},
            )
            assert hist.status_code == 200
            rows = hist.json()
            roles = [row["role"] for row in rows]
            assert roles == ["user", "assistant"], f"pr-101 regression: reply swallowed, rows={rows}"
            assert expected_ja in rows[1]["content"]
            assert all(isinstance(row.get("id"), int) and row["id"] > 0 for row in rows)

    try:
        asyncio.run(_run_single_loop())
    finally:
        reset_initialization_cache()


# ---------------------------------------------------------------------------
# Case 2: PR #106 — Disconnect teardown under AnyIO cancel scope must release lease
# ---------------------------------------------------------------------------

def test_pr106_scope_cancellation_during_disconnect_releases_lease(monkeypatch):
    from app.db import init_db, reset_initialization_cache
    from app.routers import chat_ws

    owner = "pr106-blackbox"
    reset_initialization_cache()

    async def _run_single_loop() -> None:
        await init_db()
        stream_entered = asyncio.Event()
        hold_turn = asyncio.Event()

        class _BlockingProvider:
            api_key = ""
            base_url = "https://api.deepseek.com"

            async def get_chat_stream(self, active_history, **kwargs):
                stream_entered.set()
                await hold_turn.wait()
                yield {"content": "[EMO:neutral] unreachable", "tool_calls": None}

            async def translate_to_zh(self, text, **kwargs):
                return ""

            async def compress_history(self, history, **kwargs):
                return ""

        patch_pipeline(monkeypatch, "deepseek_service", _BlockingProvider())
        monkeypatch.setattr(chat_ws, "tts_manager", _SilentTTSStub())

        def _ws_scope(client_port: int) -> dict[str, Any]:
            return {
                "type": "websocket",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "scheme": "ws",
                "path": "/ws/chat",
                "raw_path": b"/ws/chat",
                "query_string": f"session_id={owner}".encode("utf-8"),
                "root_path": "",
                "headers": [
                    (b"host", b"localhost"),
                    (b"origin", b"http://localhost:1420"),
                ],
                "client": ("127.0.0.1", client_port),
                "server": ("localhost", 80),
                "subprotocols": [],
            }

        # Connection 1: authenticate, start a turn, then disconnect + cancel scope in finally teardown.
        inbound1: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        sent_by_conn1: list[dict[str, Any]] = []
        conn1_ready = asyncio.Event()
        conn1_turn_started = asyncio.Event()
        disconnect_delivered = asyncio.Event()

        async def receive1() -> dict[str, Any]:
            msg = await inbound1.get()
            if msg["type"] == "websocket.disconnect":
                disconnect_delivered.set()
            return msg

        async def send1(message: dict[str, Any]) -> None:
            sent_by_conn1.append(message)
            if message.get("type") == "websocket.send" and message.get("text"):
                frame = json.loads(message["text"])
                if frame.get("type") == "session.ready":
                    conn1_ready.set()
                elif frame.get("type") == "turn.started":
                    conn1_turn_started.set()

        await inbound1.put({"type": "websocket.connect"})
        await inbound1.put(
            {
                "type": "websocket.receive",
                "text": json.dumps(
                    {
                        "type": "auth",
                        "protocol_version": 2,
                        "conversation_mode": "draft",
                        "worldline": "steins_gate",
                        "client": "desktop",
                        "enable_tts": False,
                    }
                ),
            }
        )

        with anyio.CancelScope() as cancel_scope:
            async def _drive_conn1() -> None:
                await app(_ws_scope(50001), receive1, send1)

            async def _controller1() -> None:
                await asyncio.wait_for(conn1_ready.wait(), timeout=5.0)
                await inbound1.put(
                    {
                        "type": "websocket.receive",
                        "text": json.dumps({"type": "chat.send", "content": "断连取消测试"}),
                    }
                )
                await asyncio.wait_for(conn1_turn_started.wait(), timeout=5.0)
                await asyncio.wait_for(stream_entered.wait(), timeout=5.0)
                # Trigger disconnect and immediately cancel the outer scope right as finally runs.
                await inbound1.put({"type": "websocket.disconnect", "code": 1000})
                await asyncio.wait_for(disconnect_delivered.wait(), timeout=5.0)
                await asyncio.sleep(0)
                cancel_scope.cancel()

            async with anyio.create_task_group() as tg:
                tg.start_soon(_drive_conn1)
                tg.start_soon(_controller1)

        # Connection 2 on the exact same event loop: if conn1 leaked its lease,
        # conn2's auth will trigger websocket.close(code=4409) on dead conn1!
        class _QuickProvider:
            api_key = ""
            base_url = "https://api.deepseek.com"

            async def get_chat_stream(self, active_history, **kwargs):
                yield {"content": "[EMO:neutral] 再接続できたわよ。", "tool_calls": None}

            async def translate_to_zh(self, text, **kwargs):
                return "重新连上了哦。"

            async def compress_history(self, history, **kwargs):
                return ""

        patch_pipeline(monkeypatch, "deepseek_service", _QuickProvider())
        hold_turn.set()

        inbound2: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        conn2_ready = asyncio.Event()
        conn2_completed = asyncio.Event()

        async def receive2() -> dict[str, Any]:
            return await inbound2.get()

        async def send2(message: dict[str, Any]) -> None:
            if message.get("type") == "websocket.send" and message.get("text"):
                frame = json.loads(message["text"])
                if frame.get("type") == "session.ready":
                    conn2_ready.set()
                elif frame.get("type") == "turn.completed":
                    conn2_completed.set()

        await inbound2.put({"type": "websocket.connect"})
        await inbound2.put(
            {
                "type": "websocket.receive",
                "text": json.dumps(
                    {
                        "type": "auth",
                        "protocol_version": 2,
                        "conversation_mode": "draft",
                        "worldline": "steins_gate",
                        "client": "desktop",
                        "enable_tts": False,
                    }
                ),
            }
        )

        conn2_task = asyncio.create_task(app(_ws_scope(50002), receive2, send2))
        try:
            await asyncio.wait_for(conn2_ready.wait(), timeout=5.0)
            leaked_close_4409 = [
                msg for msg in sent_by_conn1
                if msg.get("type") == "websocket.close" and msg.get("code") == 4409
            ]
            assert not leaked_close_4409, (
                f"pr-106 regression: conn1 leaked its session lease during cancelled teardown; "
                f"conn2 triggered 4409 on dead socket: {leaked_close_4409}"
            )

            await inbound2.put(
                {
                    "type": "websocket.receive",
                    "text": json.dumps({"type": "chat.send", "content": "恢复测试"}),
                }
            )
            await asyncio.wait_for(conn2_completed.wait(), timeout=5.0)
        finally:
            await inbound2.put({"type": "websocket.disconnect", "code": 1000})
            await asyncio.wait_for(conn2_task, timeout=5.0)

    try:
        asyncio.run(_run_single_loop())
    finally:
        reset_initialization_cache()


# ---------------------------------------------------------------------------
# Case 3: PR #107 (deterministic) — Rewriter user-echo isolation & quoted Chinese TTS split
# ---------------------------------------------------------------------------

def test_pr107_rewriter_never_receives_original_user_request(app_client, monkeypatch):
    from app.routers import chat_ws

    owner = "pr107-rewriter-blackbox"
    canary = "量子香蕉实验秘密代号XYZ987"
    captured_calls: list[dict[str, Any]] = []

    class _DriftThenRewriteProvider:
        api_key = ""
        base_url = "https://api.deepseek.com"

        async def get_chat_stream(self, active_history, **kwargs):
            captured_calls.append(
                {
                    "active_history": list(active_history),
                    "system_prompt": kwargs.get("system_prompt") or "",
                    "isolated": kwargs.get("isolated", False),
                }
            )
            if len(captured_calls) == 1:
                # Primary reply drifts into Chinese prose -> triggers Japanese guardrail rewriter.
                yield {
                    "content": "[EMO:annoyed] 摸鱼什么的才没有呢，你自己去看那份数据报告吧，别总是来烦我。",
                    "tool_calls": None,
                }
                return
            # Rewriter call returns valid Japanese.
            yield {
                "content": "別にサボっているわけではないわ。自分でデータを確認しなさい。",
                "tool_calls": None,
            }

        async def translate_to_zh(self, text, **kwargs):
            return "我才没有在摸鱼，你自己去确认数据吧。"

        async def compress_history(self, history, **kwargs):
            return ""

    patch_pipeline(monkeypatch, "deepseek_service", _DriftThenRewriteProvider())
    monkeypatch.setattr(chat_ws, "tts_manager", _SilentTTSStub())

    with app_client.websocket_connect(f"/ws/chat?session_id={owner}", headers=ORIGIN) as ws:
        ws.send_json(
            {
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "draft",
                "worldline": "steins_gate",
                "client": "desktop",
                "enable_tts": False,
            }
        )
        assert ws.receive_json()["type"] == "session.ready"

        ws.send_json({"type": "chat.send", "content": f"帮我看看{canary}的进度，顺便别摸鱼了"})
        seen_ja: list[str] = []
        for _ in range(30):
            frame = ws.receive_json()
            if frame["type"] == "segment.ready":
                seen_ja.append(frame["ja"])
            if frame["type"] == "turn.completed":
                break

    assert len(captured_calls) >= 2, "Expected Japanese guardrail rewriter to run on Chinese drift"
    assert any("サボ" in text for text in seen_ja), f"Expected rewritten Japanese output, got {seen_ja}"

    rewriter_call = captured_calls[1]
    serialized = json.dumps(rewriter_call, ensure_ascii=False)
    assert canary not in serialized, (
        "pr-107 regression: original user Chinese request leaked into Japanese rewriter payload"
    )
    assert "user_request" not in serialized, (
        "pr-107 regression: deprecated user_request field still passed to Japanese rewriter"
    )


def test_pr107_quoted_chinese_tts_segmentation_and_japanese_counterexamples():
    # 1. Mixed kana + simplified Chinese inside quotes must isolate the Chinese span with auto lang.
    mixed_text, mixed_lang = tts_speech_surface(
        "「职场摸鱼してる」なんて言わないで。",
        quoted_source="今天想在职场摸鱼",
    )
    assert mixed_lang == "auto"
    assert "\u200b职场摸鱼\u200b" in mixed_text
    assert "してる" in mixed_text and "\u200bしてる\u200b" not in mixed_text

    # 2. Pure simplified Chinese inside quotes with Japanese outer frame -> auto + zero-width boundaries.
    quoted_text, quoted_lang = tts_speech_surface(
        "「摆烂」って言葉、あまり好きじゃないわ。",
        quoted_source="今天好想摆烂",
    )
    assert quoted_lang == "auto"
    assert "\u200b摆烂\u200b" in quoted_text

    # 3. Mixed JP+CN compound inside quotes narrows strictly to the Chinese span ("摸鱼"), keeping "職場" Japanese.
    narrow_text, narrow_lang = tts_speech_surface(
        "「職場摸鱼」はやめなさい。",
        quoted_source="不要摸鱼",
    )
    assert narrow_lang == "auto"
    assert "\u200b摸鱼\u200b" in narrow_text
    assert "\u200b職場摸鱼\u200b" not in narrow_text

    # 4. Counterexamples from PR #107 review: legitimate Japanese words must NOT be mis-tagged as Chinese ("auto").
    for jp_only in (
        "「所以」って言葉を使うのね。",
        "「充塡して」とメモに書いてあったわ。",
    ):
        surface, lang = tts_speech_surface(jp_only, quoted_source="帮我解释一下这句话")
        assert lang == "ja", f"pr-107 regression: genuine Japanese mis-classified as {lang!r}: {jp_only}"
        assert "\u200b" not in surface, f"pr-107 regression: unexpected Chinese boundary in {surface!r}"
