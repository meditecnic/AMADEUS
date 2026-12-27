import asyncio
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
import io
import sqlite3
from threading import Event
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
import wave

import pytest

from pipeline_patch import patch_pipeline
from app import db, models
from app.routers import chat_ws
from app.services import chat_sessions
from app.services import tts_queue, voice_cache
from app.services.chat_turn_queue import ChatTurnQueue
from app.services.conversations import ConversationNotFound, conversation_service
from app.services.memory_v11 import jobs
from app.services.memory_v11.jobs import enqueue_memory_job
from app.services.model_usage import usage_call
from foreground_gates import said, select_conversation


def _wav(duration_ms: int = 53, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * int(sample_rate * duration_ms / 1000))
    return buf.getvalue()


def _db_file(worldline: str, kind: str):
    root = db.get_data_root()
    if kind == "control":
        return root / "control.sqlite3"
    namespace = "sg" if worldline == SG else "beta"
    return root / "worldlines" / namespace / f"{kind}.sqlite3"


pytestmark = pytest.mark.timeout(45)
SG, BETA = "steins_gate", "beta"
REPLY = "最初の結果よ。次の手順も確認したわ。"


@dataclass
class ReplyGate:
    started: Event = field(default_factory=Event)
    finish: Event = field(default_factory=Event)
    cancelled: Event = field(default_factory=Event)
    history: list = field(default_factory=list)
    model: str = ""
    key: str = ""
    reasoning_effort: str | None = None
    system_prompt: str = ""
    prefix: str = ""
    reply: str = REPLY


class Provider:
    def __init__(self):
        self.replies = {}
        self.translator = AsyncMock(return_value="译文")

    def gate(self, text):
        return self.replies.setdefault(text, ReplyGate())

    async def get_chat_stream(self, active_history, model, api_key, **kwargs):
        user_text = said([message["content"] for message in active_history if message["role"] == "user"][-1])
        gate = self.replies[user_text]
        gate.history = active_history
        gate.model, gate.key = model, api_key
        gate.reasoning_effort = kwargs.get("reasoning_effort")
        gate.system_prompt = kwargs.get("system_prompt", "")
        gate.started.set()
        async with usage_call("deepseek", model) as usage:
            usage.started = True
            if gate.prefix:
                yield {"content": gate.prefix, "tool_calls": None}
            try:
                while not gate.finish.is_set():
                    await asyncio.sleep(0.005)
            except asyncio.CancelledError:
                gate.cancelled.set()
                raise
            usage.observe({"usage": {"prompt_tokens": 8, "completion_tokens": 5}})
            yield {"content": gate.reply.removeprefix(gate.prefix), "tool_calls": None}

    async def translate_to_zh(self, text, api_key=None, **kwargs):
        return await self.translator(text, api_key)


@pytest.fixture
def chat(app_client, monkeypatch):
    provider = Provider()
    voice = AsyncMock(return_value=_wav(53))
    title = Mock()
    extraction = AsyncMock()
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value=""))
    monkeypatch.setattr(type(tts_queue.tts_manager), "synthesize_async", voice)
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", title)
    monkeypatch.setattr(jobs, "enqueue_memory_job", extraction)
    owner = f"queue-{uuid4()}"
    yield app_client, owner, provider, voice, title, extraction
    chat_sessions.sessions.pop(owner, None)


def conv(client, owner, worldline=SG, **fields):
    response = client.post(
        "/api/conversations", json={"session_id": owner, "worldline": worldline, **fields}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def params(owner, worldline=SG):
    return {"session_id": owner, "worldline": worldline}


def history(client, owner, cid, worldline=SG):
    response = client.get(f"/api/conversations/{cid}/messages", params=params(owner, worldline))
    assert response.status_code == 200, response.text
    return response.json()


def receive(ws, kind, **fields):
    frames = []
    for _ in range(200):
        frame = ws.receive_json()
        assert frame["type"] != "error", frame
        frames.append(frame)
        if frame["type"] == kind and all(
            frame.get(key) == value for key, value in fields.items()
        ):
            return frames
    raise AssertionError(
        f"Did not receive {kind!r} matching {fields!r}; got {[f.get('type') for f in frames]}"
    )


def auth(ws, cid, *, tts=False, worldline=SG, reasoning_effort=None):
    ws.send_json(
        {
            "type": "auth",
            "client": "desktop",
            "conversation_id": cid,
            "conversation_mode": "history",
            "enable_tts": tts,
            "worldline": worldline,
            "reasoning_effort": reasoning_effort,
        }
    )
    receive(ws, "session.ready", conversation_id=cid)
    return ws


def select(ws, cid):
    ws.send_json({"type": "conversation.switch", "conversation_id": cid, "request_id": cid})
    return receive(ws, "conversation.switched", conversation_id=cid)


def shift(ws, worldline):
    ws.send_json(
        {"type": "worldline.switch", "target_worldline": worldline, "conversation_mode": "draft"}
    )
    return receive(ws, "worldline.switched", worldline=worldline)


def submit(ws, text, *, queued=False):
    ws.send_json({"type": "chat.send", "content": text})
    if queued:
        return receive(ws, "turn.accepted", queued=True)[-1]
    return receive(ws, "turn.started")[-1]


def start(ws, text, gate):
    ws.send_json({"type": "chat.send", "content": text})
    assert gate.started.wait(5)
    return receive(ws, "turn.started")[-1]


def set_runtime(ws, *, reply="session.runtime_updated", **fields):
    request_id = str(uuid4())
    ws.send_json({"type": "session.set_runtime", "request_id": request_id, **fields})
    return receive(ws, reply, request_id=request_id)[-1]


def runtime(ws, **scope):
    frame = set_runtime(ws, read_only=True, **scope)
    return frame["provider_id"], frame["model"], frame["reasoning_effort"]


def test_runtime_provider_switch_keeps_other_conversations_running_and_queued(chat):
    client, _default_owner, provider, *_ = chat
    for worldline in (SG, BETA):
        owner = f"queue-rt-wl-{worldline}-{uuid4()}"
        running, queued, selected = [conv(client, owner, worldline) for _ in range(3)]
        first, second = map(provider.gate, (f"進行中の質問-{worldline}", f"待機中の質問-{worldline}"))
        try:
            with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
                ws = auth(socket, running, worldline=worldline)
                submit(ws, f"進行中の質問-{worldline}")
                assert first.started.wait(5)
                select(ws, queued)
                submit(ws, f"待機中の質問-{worldline}", queued=True)
                select(ws, selected)

                applied = set_runtime(ws, provider_id=" custom ")
                assert (applied["provider_id"], applied["model"], applied["reasoning_effort"]) == (
                    "custom", "local-model", None
                )
                assert applied["effective"] == "immediate"
                row = client.get(f"/api/conversations/{selected}", params=params(owner, worldline)).json()
                assert (row["provider_id"], row["model_id"]) == ("custom", "local-model")

                assert not first.cancelled.is_set() and not second.started.is_set()
                first.finish.set()
                receive(ws, "turn.history_saved", conversation_id=running)
                assert second.started.wait(5)
                second.finish.set()
                receive(ws, "turn.history_saved", conversation_id=queued)
                for cid in (running, queued):
                    assert history(client, owner, cid, worldline)[-1]["content"].endswith(REPLY)
        finally:
            chat_sessions.sessions.pop(owner, None)


def test_runtime_errors_preserve_history_and_socket_state(chat):
    client, owner, _, *_ = chat
    cid = conv(client, owner, model_id="deepseek-flash")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid, reasoning_effort="low")
        url = f"/api/conversations/{cid}"
        original_row = client.get(url, params=params(owner)).json()
        original = runtime(ws)
        with closing(sqlite3.connect(_db_file(SG, "history"))) as database:
            database.execute("""
                CREATE TRIGGER reject_runtime BEFORE UPDATE OF model_id ON conversations
                BEGIN SELECT RAISE(ABORT, 'test write failure'); END
            """)
        for fields, code in (
            ({"provider_id": "openai", "reasoning_effort": "max"}, "missing_credential"),
            ({"model": "unknown-model", "reasoning_effort": "max"}, "model_unavailable"),
            ({"provider_id": 1, "model": "deepseek-v4-pro"}, "invalid_request"),
            ({"model": "deepseek-v4-pro", "reasoning_effort": "max"}, "runtime_update_failed"),
        ):
            assert set_runtime(ws, reply="session.runtime_error", **fields)["code"] == code
            assert client.get(url, params=params(owner)).json() == original_row
            assert runtime(ws) == original

        applied = set_runtime(ws, reasoning_effort="disabled")
        assert applied["reasoning_effort"] == runtime(ws)[2] == "disabled"
        assert client.get(url, params=params(owner)).json() == original_row


def test_replacement_auth_keeps_its_runtime_during_old_socket_write(chat, monkeypatch):
    client, owner, *_ = chat
    original, replacement = [conv(client, owner, model_id="deepseek-flash") for _ in range(2)]
    write_started = Event()
    auth_progress = Event()
    finish_write = asyncio.Event()
    update = conversation_service.update
    acquire_lease = chat_ws.session_coordinator.acquire_lease

    async def pause_runtime_write(*args, **kwargs):
        write_started.set()
        await finish_write.wait()
        return await update(*args, **kwargs)

    async def observe_auth_lease(*args, **kwargs):
        auth_progress.set()
        return await acquire_lease(*args, **kwargs)

    url = f"/ws/chat?session_id={owner}"
    with ExitStack() as sockets:
        old_socket = sockets.enter_context(ExitStack())
        old = auth(old_socket.enter_context(client.websocket_connect(url)), original)
        new = sockets.enter_context(client.websocket_connect(url))
        sockets.callback(client.portal.call, finish_write.set)
        lock = chat_sessions.sessions[owner].runtime_lock
        acquire = lock.acquire

        async def observe_lock_wait():
            if lock.locked():
                auth_progress.set()
            return await acquire()

        monkeypatch.setattr(lock, "acquire", observe_lock_wait)
        monkeypatch.setattr(conversation_service, "update", pause_runtime_write)
        monkeypatch.setattr(chat_ws.session_coordinator, "acquire_lease", observe_auth_lease)
        old.send_json({
            "type": "session.set_runtime", "request_id": "old-update",
            "model": "deepseek-v4-pro", "reasoning_effort": "max",
        })
        assert write_started.wait(7)
        new.send_json({
            "type": "auth", "client": "desktop",
            "conversation_id": replacement, "reasoning_effort": "low", "enable_tts": False,
        })
        # The replacement either waits on the lock or already applied its runtime at lease acquisition.
        assert auth_progress.wait(7)
        client.portal.call(finish_write.set)
        receive(new, "session.ready", conversation_id=replacement)
        old_socket.close()

        current = set_runtime(new)
        assert (current["model"], current["reasoning_effort"]) == ("deepseek-flash", "low")
        original_row = client.get(f"/api/conversations/{original}", params=params(owner)).json()
        replacement_row = client.get(f"/api/conversations/{replacement}", params=params(owner)).json()
        assert (original_row["model_id"], replacement_row["model_id"]) == (
            "deepseek-v4-pro", "deepseek-flash"
        )


def test_runtime_during_reply_rejects_provider_and_applies_model_to_next_turn(
    chat, isolated_provider_credentials
):
    client, _default_owner, provider, *_ = chat
    for leave_conversation in (False, True):
        owner = f"queue-rt-reply-{leave_conversation}-{uuid4()}"
        cid = conv(client, owner, model_id="deepseek-flash")
        other = conv(client, owner, model_id="deepseek-flash")
        q1, q2 = f"変更前の質問-{leave_conversation}", f"変更後の質問-{leave_conversation}"
        first, second = map(provider.gate, (q1, q2))
        provider.translator.reset_mock()
        isolated_provider_credentials.set("deepseek", "old-stub")
        try:
            with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
                ws = auth(socket, cid, reasoning_effort="low")
                submit(ws, q1)
                assert first.started.wait(5)
                submit(ws, q2, queued=True)
                error = set_runtime(ws, reply="session.runtime_error", provider_id="custom")
                assert error["code"] == "provider_busy"
                assert runtime(ws)[0] == "deepseek"
                assert client.get(f"/api/conversations/{cid}", params=params(owner)).json()["provider_id"] == "deepseek"

                isolated_provider_credentials.set("deepseek", "new-stub")
                applied = set_runtime(ws, model="deepseek-v4-pro", reasoning_effort="xhigh")
                assert (applied["model"], applied["reasoning_effort"], applied["effective"]) == (
                    "deepseek-v4-pro", "high", "next_turn"
                )
                if leave_conversation:
                    ws.send_json({"type": "conversation.switch", "conversation_id": other, "reasoning_effort": "low"})
                    receive(ws, "conversation.switched", conversation_id=other)
                assert not second.started.is_set()
                first.finish.set()
                if leave_conversation:
                    receive(ws, "turn.history_saved", conversation_id=cid)
                assert second.started.wait(5)
                second.finish.set()
                receive(ws, "turn.history_saved" if leave_conversation else "turn.completed", conversation_id=cid)
        finally:
            chat_sessions.sessions.pop(owner, None)

        assert (first.model, first.key, first.reasoning_effort) == ("deepseek-flash", "old-stub", "low")
        assert (second.model, second.key, second.reasoning_effort) == ("deepseek-v4-pro", "new-stub", "high")
        assert provider.translator.await_args_list[0].args[1] == "old-stub"


def test_config_update_effort_reaches_queued_turn_in_background(chat):
    client, owner, provider, *_ = chat
    original, other = [conv(client, owner, model_id="deepseek-v4-pro") for _ in range(2)]
    first, second = map(provider.gate, ("実行中の質問", "待機中の質問"))
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, original, reasoning_effort="low")
        submit(ws, "実行中の質問")
        assert first.started.wait(5)
        submit(ws, "待機中の質問", queued=True)
        ws.send_json({"type": "config_update", "reasoning_effort": "max"})
        receive(ws, "config_applied", reasoning_effort="max")
        select(ws, other)

        first.finish.set()
        receive(ws, "turn.history_saved", conversation_id=original)
        assert second.started.wait(5)
        second.finish.set()
        receive(ws, "turn.history_saved", conversation_id=original)

    assert first.reasoning_effort == "low"
    assert second.reasoning_effort == "max"


def test_draft_runtime_is_materialized_on_first_send(chat):
    client, owner, provider, *_ = chat
    cid = conv(client, owner, model_id="deepseek-flash")
    first = provider.gate("草稿の初回送信")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        shift(ws, SG)
        applied = set_runtime(ws, model="deepseek-v4-pro", reasoning_effort="xhigh")
        assert (applied["model"], applied["reasoning_effort"], applied["effective"]) == (
            "deepseek-v4-pro", "high", "immediate"
        )
        assert runtime(ws, worldline=SG, conversation_id=None)[1] == "deepseek-v4-pro"
        assert client.get(f"/api/conversations/{cid}", params=params(owner)).json()["model_id"] == "deepseek-flash"

        materialized = submit(ws, "草稿の初回送信")["conversation_id"]
        assert materialized != cid
        assert first.started.wait(5)
        first.finish.set()
        receive(ws, "turn.completed", conversation_id=materialized)
        row = client.get(f"/api/conversations/{materialized}", params=params(owner)).json()
        assert (row["provider_id"], row["model_id"]) == ("deepseek", "deepseek-v4-pro")
        assert (first.model, first.reasoning_effort) == ("deepseek-v4-pro", "high")


def test_switch_normalizes_reasoning_for_each_target_model(chat):
    client, owner, *_ = chat
    pro = conv(client, owner, model_id="deepseek-v4-pro")
    flash = conv(client, owner, model_id="deepseek-flash")
    beta_pro = conv(client, owner, BETA, model_id="deepseek-v4-pro")
    client.portal.call(select_conversation, owner, BETA, beta_pro)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, pro, reasoning_effort="max")
        ws.send_json({"type": "conversation.switch", "conversation_id": flash, "reasoning_effort": "xhigh"})
        applied = receive(ws, "conversation.switched", conversation_id=flash)[-1]
        assert applied["reasoning_effort"] == runtime(ws)[2] == "high"

        ws.send_json({
            "type": "worldline.switch", "target_worldline": BETA,
            "conversation_mode": "history", "reasoning_effort": None,
        })
        applied = receive(ws, "worldline.switched", conversation_id=beta_pro)[-1]
        assert applied["reasoning_effort"] == runtime(ws)[2] == "low"
        assert (applied["provider_id"], applied["model"]) == ("deepseek", "deepseek-v4-pro")


def test_worldline_switch_draft_reports_target_selected_runtime(chat):
    client, owner, *_ = chat
    sg_flash = conv(client, owner, SG, provider_id="deepseek", model_id="deepseek-flash")
    beta_custom = conv(client, owner, BETA, provider_id="custom", model_id="local-beta-model")
    client.portal.call(select_conversation, owner, BETA, beta_custom)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, sg_flash, reasoning_effort="low")
        ws.send_json({
            "type": "worldline.switch",
            "request_id": "wl-draft-1",
            "target_worldline": BETA,
            "conversation_mode": "draft",
            "reasoning_effort": None,
        })
        applied = receive(ws, "worldline.switched", request_id="wl-draft-1")[-1]
        assert applied["worldline"] == BETA
        assert applied["conversation_mode"] == "draft"
        assert applied["conversation_id"] is None
        assert (applied["provider_id"], applied["model"]) == ("custom", "local-beta-model")
        assert runtime(ws)[:2] == ("custom", "local-beta-model")


def test_unauthenticated_ping_is_silent_and_runtime_error_is_correlated(chat):
    client, owner, *_ = chat
    cid = conv(client, owner)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as ws:
        ws.send_json({"type": "ping"})
        error = set_runtime(ws, reply="session.runtime_error", model="deepseek-v4-pro")
        assert error["code"] == "unauthenticated"
        auth(ws, cid)


def test_reconnect_ready_and_next_turn_follow_persisted_runtime_after_lost_ack(chat):
    client, owner, provider, *_ = chat
    cid = conv(client, owner, model_id="deepseek-flash")
    url = f"/ws/chat?session_id={owner}"
    address = f"/api/conversations/{cid}"
    old_auth = {
        "type": "auth", "client": "desktop", "worldline": SG,
        "conversation_mode": "history", "conversation_id": cid, "enable_tts": False,
        "provider_id": "deepseek", "model": "deepseek-flash", "reasoning_effort": "max",
    }
    with client.websocket_connect(url) as first:
        first.send_json(old_auth)
        receive(first, "session.ready", model="deepseek-flash")
        first.send_json({
            "type": "session.set_runtime", "request_id": "lost-ack", "worldline": SG,
            "conversation_id": cid, "model": "deepseek-v4-pro",
        })

        async def wait_for_persisted_model():
            async with asyncio.timeout(5):
                while True:
                    row = await conversation_service.require_owned(cid, owner, SG)
                    if row["model_id"] == "deepseek-v4-pro":
                        return
                    await asyncio.sleep(0.005)

        client.portal.call(wait_for_persisted_model)

    gate = provider.gate("再接続したモデルは？")
    with client.websocket_connect(url) as replacement:
        replacement.send_json(old_auth)
        ready = receive(replacement, "session.ready")[-1]
        assert (ready["provider_id"], ready["model"], ready["reasoning_effort"]) == (
            "deepseek", "deepseek-v4-pro", "low",
        )
        submit(replacement, "再接続したモデルは？")
        try:
            assert gate.started.wait(5)
            assert (gate.model, gate.reasoning_effort) == (ready["model"], ready["reasoning_effort"])
            assert client.get(address, params=params(owner)).json()["model_id"] == ready["model"]
        finally:
            gate.finish.set()
        receive(replacement, "turn.completed", conversation_id=cid)


def test_rejected_runtime_recovery_persists_on_auth_and_cannot_replay_after_new_owner(chat):
    client, owner, *_ = chat
    cid = conv(client, owner, provider_id="openai", model_id="gpt-5.6-luna")
    url = f"/ws/chat?session_id={owner}"
    address = f"/api/conversations/{cid}"
    initial = {
        "type": "auth", "client": "desktop", "worldline": SG,
        "conversation_mode": "history", "conversation_id": cid,
    }
    request = {
        "request_id": "recovery", "worldline": SG, "conversation_id": cid,
        "provider_id": "deepseek", "model": "deepseek-v4-pro", "reasoning_effort": "max",
    }
    with client.websocket_connect(url) as stale, client.websocket_connect(url) as recovery:
        for ws in (stale, recovery):
            ws.send_json(initial)
            assert "API Key" in ws.receive_json()["message"]

        recovery.send_json({**initial, "runtime_update": request})
        ready = receive(recovery, "session.ready")[-1]
        assert (ready["provider_id"], ready["model"], ready["reasoning_effort"]) == (
            "deepseek", "deepseek-v4-pro", "max",
        )
        set_runtime(recovery, worldline=SG, conversation_id=cid, model="deepseek-flash")
        stale.send_json({**initial, "runtime_update": request})
        assert stale.receive_json()["code"] == "runtime_scope_mismatch"
        assert client.get(address, params=params(owner)).json()["model_id"] == "deepseek-flash"
        assert runtime(recovery)[1] == "deepseek-flash"


def test_runtime_scope_guard_rejects_mismatched_conversation_and_worldline(chat):
    client, owner, *_ = chat
    conv_a = conv(client, owner, SG, model_id="deepseek-flash")
    conv_b = conv(client, owner, SG, model_id="deepseek-flash")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, conv_a, reasoning_effort="low")

        # Matching scope updates conv_a normally.
        applied = set_runtime(
            ws,
            worldline=SG,
            conversation_id=conv_a,
            model="deepseek-v4-pro",
            reasoning_effort="high",
        )
        assert (applied["model"], applied["reasoning_effort"]) == ("deepseek-v4-pro", "high")
        assert client.get(f"/api/conversations/{conv_a}", params=params(owner)).json()["model_id"] == "deepseek-v4-pro"

        # Invalid optional scope fields are rejected without mutating session/DB.
        for bad_fields in (
            {"worldline": "alpha", "model": "deepseek-flash"},
            {"worldline": [], "model": "deepseek-flash"},
            {"conversation_id": "", "model": "deepseek-flash"},
            {"conversation_id": 123, "model": "deepseek-flash"},
        ):
            assert set_runtime(ws, reply="session.runtime_error", **bad_fields)["code"] == "invalid_request"
        assert runtime(ws)[1] == "deepseek-v4-pro"

        # Switch to conv_b, then send stale conv_a set_runtime -> rejected, conv_b stays deepseek-flash.
        select(ws, conv_b)
        mismatch = set_runtime(
            ws,
            reply="session.runtime_error",
            worldline=SG,
            conversation_id=conv_a,
            model="deepseek-v4-pro",
        )
        assert mismatch["code"] == "runtime_scope_mismatch"
        assert runtime(ws, worldline=SG, conversation_id=conv_b)[1] == "deepseek-flash"
        assert client.get(f"/api/conversations/{conv_b}", params=params(owner)).json()["model_id"] == "deepseek-flash"

        snapshot = set_runtime(ws, worldline=SG, conversation_id=conv_b, read_only=True)
        assert (snapshot["provider_id"], snapshot["model"]) == ("deepseek", "deepseek-flash")
        assert set_runtime(
            ws, reply="session.runtime_error", worldline=SG, conversation_id=conv_a, read_only=True,
        )["code"] == "runtime_scope_mismatch"

        # Draft conversation_id=None must also fail while on history conv_b.
        draft_mismatch = set_runtime(
            ws,
            reply="session.runtime_error",
            worldline=SG,
            conversation_id=None,
            model="deepseek-v4-pro",
        )
        assert draft_mismatch["code"] == "runtime_scope_mismatch"
        assert runtime(ws)[1] == "deepseek-flash"

        # Shift to beta draft, then send stale SG / conv_a / conv_b set_runtime -> rejected.
        shift(ws, BETA)
        beta_model_before = runtime(ws)[1]
        for stale_scope in (
            {"worldline": SG, "conversation_id": conv_a},
            {"worldline": BETA, "conversation_id": conv_a},
            {"worldline": SG, "conversation_id": None},
        ):
            err = set_runtime(
                ws,
                reply="session.runtime_error",
                model="deepseek-v4-pro",
                **stale_scope,
            )
            assert err["code"] == "runtime_scope_mismatch"
        assert runtime(ws, worldline=BETA, conversation_id=None)[1] == beta_model_before

        # Matching beta draft scope (conversation_id=None) succeeds.
        ok_draft = set_runtime(
            ws,
            worldline=BETA,
            conversation_id=None,
            model="deepseek-v4-pro",
        )
        assert ok_draft["model"] == runtime(ws, worldline=BETA, conversation_id=None)[1] == "deepseek-v4-pro"


@pytest.mark.parametrize("action", ["voice.stop", "chat.send"])
def test_interrupt_speech_from_another_conversation(chat, action):
    client, owner, provider, voice, *_ = chat
    a, b = conv(client, owner), conv(client, owner)
    gate = provider.gate("第一問")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a, tts=True)
        turn = submit(ws, "第一問")
        assert gate.started.wait(5)
        select(ws, b)
        if action == "voice.stop":
            ws.send_json({"type": action})
            receive(ws, "status", state="voice_stopped")
        else:
            submit(ws, "第二問", queued=True)
        gate.finish.set()
        frames = receive(ws, "turn.history_saved", conversation_id=a, turn_id=turn["turn_id"])
        assert not any(f["type"].startswith("segment.") and f["conversation_id"] == a for f in frames)
        assert history(client, owner, a)[-1]["content"].endswith(REPLY)
        if action == "voice.stop":
            voice.assert_not_awaited()


def test_switch_preserves_speech_cache_and_followups(chat):
    client, owner, provider, voice, title, extraction = chat
    a, b = conv(client, owner), conv(client, owner)
    gate = provider.gate("第一問")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a, tts=True)
        turn = submit(ws, "第一問")
        assert gate.started.wait(5)
        select(ws, b)
        gate.finish.set()
        frames = receive(ws, "turn.history_saved", conversation_id=a, turn_id=turn["turn_id"])
        said = [frame for frame in frames if frame["type"].startswith("segment.")]
        assert {(f["conversation_id"], f["turn_id"], f["generation"]) for f in said} == {
            (a, turn["turn_id"], turn["generation"])}
        # Every sentence with its subtitle, and none is heard before the page knows it.
        order = [(f["segment_id"], f["type"].partition(".")[2]) for f in said]
        assert sorted(order) == [(n, kind) for n in (0, 1) for kind in ("audio", "ready", "translated")]
        assert all(order.index((n, "ready")) < order.index((n, "audio")) for n in (0, 1))
        assert "".join(f["ja"] for f in said if f["type"] == "segment.ready") == REPLY
        receive(ws, "conversation.turn_state", conversation_id=a, running=False)
        rows = history(client, owner, a)
        assert [row["role"] for row in rows] == ["user", "assistant"]
        assert rows[-1]["content"].endswith(REPLY)
        assert rows[-1]["translation"] == "".join(f["zh"] for f in said if f["type"] == "segment.translated")
        assert rows[-1]["turn_id"] == turn["turn_id"] and rows[-1]["id"] > rows[0]["id"]
        voice.assert_awaited()
        assert list(voice_cache.message_cache_dir(a, rows[-1]["id"]).glob("*.wav"))
        assert extraction.await_args.kwargs["conversation_id"] == a
        assert title.call_args.args[:3] == (a, owner, SG)


def test_same_worldline_fifo_withdraws_only_the_requested_turn(chat):
    client, owner, provider, *_ = chat
    a, b, c, d = [conv(client, owner) for _ in range(4)]
    first, second, third, withdrawn = map(
        provider.gate, ("一問目", "二問目", "三問目", "撤回する文")
    )
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "一問目")
        assert first.started.wait(5)
        select(ws, b)
        submit(ws, "二問目", queued=True)
        select(ws, d)
        undone = submit(ws, "撤回する文", queued=True)
        select(ws, c)
        submit(ws, "三問目", queued=True)
        assert not second.started.is_set() and not third.started.is_set()
        assert history(client, owner, b) == []
        ws.send_json({"type": "turn.withdraw", "task_id": undone["task_id"]})
        receive(ws, "conversation.turn_state", conversation_id=d, running=False, queued=[])
        first.finish.set()
        assert second.started.wait(5)
        assert not third.started.is_set() and not withdrawn.started.is_set()
        second.finish.set()
        assert third.started.wait(5)
        third.finish.set()
        receive(ws, "turn.completed", conversation_id=c)
        assert not withdrawn.started.is_set()
        assert history(client, owner, d) == []


def test_queued_draft_binds_at_enqueue_and_uses_latest_history_without_selecting_it(chat):
    client, owner, provider, *_ = chat
    a, c = conv(client, owner), conv(client, owner)
    first, draft = provider.gate("先に送る文"), provider.gate("草稿で送る文")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "先に送る文")
        assert first.started.wait(5)
        shift(ws, SG)
        b = submit(ws, "草稿で送る文", queued=True)["conversation_id"]
        assert b not in {a, c}
        selected = client.portal.call(conversation_service.get_selected, owner, SG)
        assert selected["id"] == b
        assert history(client, owner, b) == []
        select(ws, c)
        asyncio.run(models.save_message(owner, "user", "待機中に保存した文", conversation_id=b))
        first.finish.set()
        assert draft.started.wait(5)
        assert any(said(row["content"]) == "待機中に保存した文" for row in draft.history)
        draft.finish.set()
        receive(ws, "turn.history_saved", conversation_id=b)
        assert client.portal.call(conversation_service.get_selected, owner, SG)["id"] == c
        assert history(client, owner, c) == []
        assert [row["role"] for row in history(client, owner, b)] == ["user", "user", "assistant"]


def test_replacing_socket_cancels_both_worldlines_and_all_queued_turns(chat):
    client, owner, provider, *_ = chat
    a, c = conv(client, owner), conv(client, owner)
    b, d = conv(client, owner, BETA), conv(client, owner, BETA)
    active_a, active_b, queued_a, queued_b, newest = map(
        provider.gate, ("甲", "乙", "丙", "丁", "次の質問")
    )
    with ExitStack() as sockets:
        old_socket = sockets.enter_context(ExitStack())
        old = auth(
            old_socket.enter_context(client.websocket_connect(f"/ws/chat?session_id={owner}")), a
        )
        submit(old, "甲")
        assert active_a.started.wait(5)
        select(old, c)
        submit(old, "丙", queued=True)
        shift(old, BETA)
        select(old, b)
        submit(old, "乙")
        assert active_b.started.wait(5)
        select(old, d)
        submit(old, "丁", queued=True)

        new = auth(
            sockets.enter_context(client.websocket_connect(f"/ws/chat?session_id={owner}")), c
        )
        assert active_a.cancelled.wait(5) and active_b.cancelled.wait(5)
        submit(new, "次の質問")
        assert newest.started.wait(5)
        old_socket.close()
        newest.finish.set()
        receive(new, "turn.completed", conversation_id=c)
        assert not newest.cancelled.is_set()
        assert not queued_a.started.is_set() and not queued_b.started.is_set()
        assert history(client, owner, d, BETA) == []
        assert [row["content"] for row in history(client, owner, c) if row["role"] == "user"] == [
            "次の質問"
        ]


def test_worldlines_generate_concurrently(chat):
    client, owner, provider, *_ = chat
    a, b = conv(client, owner), conv(client, owner, BETA)
    first, second = provider.gate("α の質問"), provider.gate("β の質問")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "α の質問")
        assert first.started.wait(5)
        shift(ws, BETA)
        select(ws, b)
        submit(ws, "β の質問")
        assert second.started.wait(5)
        second.finish.set()
        receive(ws, "turn.completed", conversation_id=b)
        assert [row["role"] for row in history(client, owner, a)] == ["user"]
        first.finish.set()
        receive(ws, "turn.history_saved", conversation_id=a)
        assert history(client, owner, b, BETA)[-1]["role"] == "assistant"


def test_switch_back_to_running_turn_gets_one_complete_saved_reply(chat):
    client, owner, provider, *_ = chat
    a, b = conv(client, owner), conv(client, owner)
    gate = provider.gate("確認したいこと")
    gate.prefix = "最初の結果よ。"
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        accepted = submit(ws, "確認したいこと")
        receive(ws, "segment.ready", ja=gate.prefix)
        select(ws, b)
        select(ws, a)
        assert [row["role"] for row in history(client, owner, a)] == ["user"]
        gate.finish.set()
        frames = receive(ws, "conversation.turn_state", conversation_id=a, running=False)
        assert [frame["type"] for frame in frames].count("turn.history_saved") == 1
        assert not any(frame["type"] == "turn.started" for frame in frames)
        # It goes on with the sentence still to come; what was sent before is not sent again.
        assert [f["ja"] for f in frames if f["type"] == "segment.ready"] == [REPLY.removeprefix(gate.prefix)]
        rows = history(client, owner, a)
        assert [row["turn_id"] for row in rows] == [accepted["turn_id"]] * 2
        assert rows[-1]["content"].endswith(REPLY)


def test_erase_cancels_target_running_and_queued_turns(chat):
    client, _default_owner, provider, *_ = chat
    for operation in ("delete", "forget"):
        owner = f"queue-erase-{operation}-{uuid4()}"
        a, b = conv(client, owner), conv(client, owner)
        q1, q2 = f"消す文-{operation}", f"待機する文-{operation}"
        running, queued = provider.gate(q1), provider.gate(q2)
        try:
            with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
                ws = auth(socket, a)
                submit(ws, q1)
                assert running.started.wait(5)
                submit(ws, q2, queued=True)
                select(ws, b)
                target = f"/api/conversations/{a}"
                if operation == "delete":
                    result = client.delete(target, params=params(owner))
                    assert result.status_code == 204
                    assert client.get(f"{target}/messages", params=params(owner)).status_code == 404
                else:
                    result = client.post(
                        f"{target}/forget", params=params(owner), json={"forget_long_term": True}
                    )
                    assert result.status_code == 200, result.text
                assert running.cancelled.wait(5) and not queued.started.is_set()
                with closing(sqlite3.connect(_db_file(SG, "history"))) as database:
                    assert database.execute(
                        "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (a,)
                    ).fetchone() == (0,)
        finally:
            chat_sessions.sessions.pop(owner, None)


def test_running_turn_freezes_model_and_credentials_until_translation_finishes(
    chat, isolated_provider_credentials
):
    client, owner, provider, *_ = chat
    a, b = (
        conv(client, owner, model_id="deepseek-flash"),
        conv(client, owner, model_id="deepseek-v4-pro"),
    )
    first, second = provider.gate("最初の設定"), provider.gate("次の設定")
    isolated_provider_credentials.set("deepseek", "old-stub")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "最初の設定")
        assert first.started.wait(5)
        select(ws, b)
        isolated_provider_credentials.set("deepseek", "new-stub")
        submit(ws, "次の設定", queued=True)
        first.finish.set()
        receive(ws, "turn.history_saved", conversation_id=a)
        assert second.started.wait(5)
        second.finish.set()
        receive(ws, "turn.completed", conversation_id=b)
    assert (first.model, first.key) == ("deepseek-flash", "old-stub")
    assert (second.model, second.key) == ("deepseek-v4-pro", "new-stub")
    translation_keys = [call.args[1] for call in provider.translator.await_args_list]
    assert translation_keys[0] == "old-stub" and translation_keys[-1] == "new-stub"


def test_background_usage_is_persisted_to_its_frozen_conversation(chat):
    client, owner, provider, *_ = chat
    a = conv(client, owner)
    gate = provider.gate("用量を記録する文")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "用量を記録する文")
        assert gate.started.wait(5)
        shift(ws, BETA)
        gate.finish.set()
        receive(ws, "turn.history_saved", conversation_id=a)
        with closing(sqlite3.connect(_db_file(SG, "control"))) as database:
            row = database.execute(
                "SELECT worldline, conversation_id, category, input_tokens FROM model_usage"
            ).fetchone()
        assert row == (SG, a, "chat", 8)


def test_truncate_returns_busy_for_hidden_and_queued_conversations(chat):
    client, owner, provider, *_ = chat
    a, b = conv(client, owner), conv(client, owner)
    gate = provider.gate("回覆中")
    first = asyncio.run(models.save_message(owner, "user", "旧文", conversation_id=b))
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "回覆中")
        assert gate.started.wait(5)
        select(ws, b)
        submit(ws, "待つ文", queued=True)
        active_row = history(client, owner, a)[0]["id"]
        for cid, cut in ((a, active_row), (b, first)):
            result = client.post(
                f"/api/conversations/{cid}/truncate",
                params=params(owner),
                json={"from_message_id": cut, "expected_last_message_id": cut},
            )
            assert result.status_code == 409
            assert result.json()["detail"]["code"] == "conversation_busy"


def test_cancel_before_start_does_not_write_the_user_line(chat, monkeypatch):
    client, owner, provider, *_ = chat
    a = conv(client, owner)
    gate = provider.gate("開始前に止める文")
    entered, release = Event(), asyncio.Event()
    original = ChatTurnQueue.snapshot

    async def pause_snapshot(queue, turn, record):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await original(queue, turn, record)

    monkeypatch.setattr(ChatTurnQueue, "snapshot", pause_snapshot)
    following = provider.gate("止めた後に送る文")
    following.finish.set()
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        ws.send_json({"type": "chat.send", "content": "開始前に止める文"})
        try:
            assert entered.wait(5)
            ws.send_json({"type": "turn.cancel"})
            receive(ws, "turn.cancelled", conversation_id=a)
            receive(ws, "status", state="cancelled")
        finally:
            gate.finish.set()
            client.portal.call(release.set)
        submit(ws, "止めた後に送る文")
        receive(ws, "turn.completed", conversation_id=a)
    assert not gate.started.is_set()
    assert [(row["role"], row["content"]) for row in history(client, owner, a)][0] == (
        "user",
        "止めた後に送る文",
    )
    assert [row["role"] for row in history(client, owner, a)] == ["user", "assistant"]


def test_completion_keeps_summary_invalidation_during_reply(chat, monkeypatch):
    from app.services.session_manager import clear_working_summaries

    client, owner, provider, *_ = chat
    cid = conv(client, owner)
    old_summary = "OLD-SUMMARY-WITH-DELETED-FACT"
    gate, following = provider.gate("要約を確認する"), provider.gate("次の質問をする")
    summaries = []

    async def record_compression(slot, *_args, **_kwargs):
        summaries.append(slot.cache.memory_summary if slot.cache is not None else None)

    async def compile_with_summary(session, *_args, **_kwargs):
        return f"working summary: {session.memory_summary}"

    patch_pipeline(
        monkeypatch, "schedule_history_compression", AsyncMock(side_effect=record_compression)
    )
    patch_pipeline(monkeypatch, "compile_for_session", compile_with_summary)
    assert client.portal.call(models.save_memory_summary, owner, old_summary, SG, cid)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        submit(ws, "要約を確認する")
        assert gate.started.wait(5)
        assert old_summary in gate.system_prompt
        client.portal.call(clear_working_summaries, owner, SG, None)
        gate.finish.set()
        receive(ws, "turn.completed", conversation_id=cid)
        following.finish.set()
        submit(ws, "次の質問をする")
        receive(ws, "turn.completed", conversation_id=cid)
    assert old_summary not in following.system_prompt
    assert [(row["role"], said(row["content"])) for row in following.history[:2]] == [
        ("user", "要約を確認する"),
        ("assistant", following.history[1]["content"]),
    ]
    assert following.history[1]["content"].endswith(REPLY)
    assert summaries and old_summary not in summaries


def test_erasing_visible_conversation_keeps_other_queued_turn(chat, monkeypatch):
    from app.routers import conversations

    client, _default_owner, provider, *_ = chat
    service_type = type(conversation_service)
    for worldline, operation in ((SG, "forget"), (BETA, "delete")):
        owner = f"queue-vis-erase-{worldline}-{operation}-{uuid4()}"
        visible = conv(client, owner)
        first, queued = conv(client, owner, worldline), conv(client, owner, worldline)
        q1, q2 = f"先の観測-{worldline}", f"残す観測-{worldline}"
        earlier, later = provider.gate(q1), provider.gate(q2)
        erasing, release = Event(), asyncio.Event()
        original = getattr(service_type, operation)

        async def hold_erasure(service, *args, _orig=original, _erasing=erasing, _release=release, **kwargs):
            _erasing.set()
            await _release.wait()
            return await _orig(service, *args, **kwargs)

        try:
            with monkeypatch.context() as mp:
                mp.setattr(service_type, operation, hold_erasure)
                with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
                    ws = auth(socket, visible)
                    if worldline == BETA:
                        shift(ws, BETA)
                    select(ws, first)
                    submit(ws, q1)
                    assert earlier.started.wait(5)
                    select(ws, queued)
                    submit(ws, q2, queued=True)
                    if worldline == BETA:
                        shift(ws, SG)
                    select(ws, visible)
                    if operation == "forget":
                        erasure = client.portal.start_task_soon(
                            conversations.forget_conversation, visible, conversations.ConversationForget(), owner, SG,
                        )
                    else:
                        erasure = client.portal.start_task_soon(
                            conversations.delete_conversation, visible, owner, SG, False,
                        )
                    try:
                        assert erasing.wait(5)
                        earlier.finish.set()
                        assert later.started.wait(5)
                        later.finish.set()
                        receive(ws, "turn.history_saved", conversation_id=queued)
                    finally:
                        earlier.finish.set()
                        later.finish.set()
                        client.portal.call(release.set)
                        erasure.result(timeout=7)
                    assert [row["role"] for row in history(client, owner, queued, worldline)] == ["user", "assistant"]
        finally:
            chat_sessions.sessions.pop(owner, None)


def test_queued_head_can_be_stopped_during_snapshot(chat, monkeypatch):
    client, _default_owner, provider, *_ = chat
    original_snapshot = ChatTurnQueue.snapshot
    original_withdraw = ChatTurnQueue.withdraw
    for action in ("turn.cancel", "turn.withdraw"):
        owner = f"queue-snap-stop-{action}-{uuid4()}"
        a, b = conv(client, owner), conv(client, owner)
        q1, q2 = f"先に答える-{action}", f"待機中に止める-{action}"
        active, later = provider.gate(q1), provider.gate(q2)
        entered, withdrawing = Event(), Event()
        release = asyncio.Event()

        async def pause_snapshot(queue, turn, record, _b=b, _entered=entered, _release=release):
            if turn.conversation_id == _b:
                _entered.set()
                await _release.wait()
            return await original_snapshot(queue, turn, record)

        async def observe_withdraw(*args, _withdrawing=withdrawing):
            _withdrawing.set()
            await original_withdraw(*args)

        try:
            with monkeypatch.context() as mp:
                mp.setattr(ChatTurnQueue, "snapshot", pause_snapshot)
                mp.setattr(ChatTurnQueue, "withdraw", observe_withdraw)
                with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
                    ws = auth(socket, a)
                    submit(ws, q1)
                    assert active.started.wait(5)
                    select(ws, b)
                    queued = submit(ws, q2, queued=True)
                    active.finish.set()
                    try:
                        assert entered.wait(5)
                        if action == "turn.cancel":
                            ws.send_json({"type": action})
                            receive(ws, "status", state="cancelled")
                        else:
                            ws.send_json({"type": action, "task_id": queued["task_id"]})
                            assert withdrawing.wait(5)
                    finally:
                        later.finish.set()
                        client.portal.call(release.set)
                    receive(ws, "conversation.turn_state", conversation_id=b, running=False, queued=[])
                    assert not later.started.is_set()
                    assert history(client, owner, b) == []
        finally:
            chat_sessions.sessions.pop(owner, None)


def test_turn_starting_in_background_uses_target_identity_and_stays_silent(chat):
    client, owner, provider, voice, _, extraction = chat
    a = conv(client, owner, identity_mode="self")
    b = conv(client, owner, identity_mode="self")
    c = conv(client, owner, identity_mode="okabe")
    first, background = provider.gate("先に返事する"), provider.gate("静かに返事する")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a, tts=True)
        submit(ws, "先に返事する")
        assert first.started.wait(5)
        select(ws, b)
        submit(ws, "静かに返事する", queued=True)
        select(ws, c)
        first.finish.set()
        assert background.started.wait(5)
        background.finish.set()
        receive(ws, "turn.history_saved", conversation_id=b)
        receive(ws, "conversation.turn_state", conversation_id=b, running=False)
        assert history(client, owner, b)[-1]["content"].endswith(REPLY)
        scoped = [call.kwargs for call in extraction.await_args_list if call.kwargs["conversation_id"] == b]
        assert [kwargs["identity_mode"] for kwargs in scoped] == ["self"]
        voice.assert_not_awaited()
        assert not (voice_cache.voice_cache_root() / b).exists()


def test_other_identity_on_same_worldline_generates_without_waiting(chat):
    client, owner, provider, *_ = chat
    a = conv(client, owner, identity_mode="self")
    b = conv(client, owner, identity_mode="okabe")
    c = conv(client, owner, identity_mode="self")
    held, other, waiting = map(provider.gate, ("止まる自分の文", "別の身分の文", "同じ箱で待つ文"))
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "止まる自分の文")
        assert held.started.wait(5)
        select(ws, b)
        assert start(ws, "別の身分の文", other)["conversation_id"] == b
        assert not held.finish.is_set()
        select(ws, c)
        ticket = submit(ws, "同じ箱で待つ文", queued=True)
        assert ticket["conversation_id"] == c
        ws.send_json({"type": "turn.withdraw", "task_id": ticket["task_id"]})
        receive(ws, "conversation.turn_state", conversation_id=c, running=False, queued=[])
        other.finish.set()
        receive(ws, "turn.history_saved", conversation_id=b)
        held.finish.set()
        receive(ws, "turn.history_saved", conversation_id=a)
        receive(ws, "conversation.turn_state", conversation_id=a, running=False)
    assert not waiting.started.is_set()
    assert history(client, owner, c) == []
    for cid in (a, b):
        assert [row["role"] for row in history(client, owner, cid)] == ["user", "assistant"]


def test_box_lanes_survive_worldline_switch_and_keep_background_silent(chat):
    client, owner, provider, voice, *_ = chat
    a = conv(client, owner, identity_mode="self")
    b = conv(client, owner, identity_mode="okabe")
    c = conv(client, owner, identity_mode="self")
    first, second, third = map(provider.gate, ("自分の箱", "岡部の箱", "自分の箱の続き"))
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a, tts=True)
        start(ws, "自分の箱", first)
        select(ws, b)
        start(ws, "岡部の箱", second)
        select(ws, c)
        submit(ws, "自分の箱の続き", queued=True)
        shift(ws, BETA)
        second.finish.set()
        receive(ws, "turn.history_saved", conversation_id=b)
        assert not third.started.is_set()
        first.finish.set()
        receive(ws, "turn.history_saved", conversation_id=a)
        assert third.started.wait(5)
        third.finish.set()
        receive(ws, "turn.history_saved", conversation_id=c)
    for cid in (a, b, c):
        assert [row["role"] for row in history(client, owner, cid)] == ["user", "assistant"]
        assert not (voice_cache.voice_cache_root() / cid).exists()
    voice.assert_not_awaited()


def test_replacing_or_closing_socket_clears_every_box(chat):
    client, _default_owner, provider, *_ = chat
    for ending in ("replace", "close"):
        owner = f"queue-box-{ending}-{uuid4()}"
        a = conv(client, owner, identity_mode="self")
        b = conv(client, owner, identity_mode="okabe")
        c = conv(client, owner, identity_mode="self")
        d = conv(client, owner, identity_mode="okabe")
        running_a, running_b, queued_c, queued_d = map(
            provider.gate, [f"{label}-{ending}" for label in ("甲", "乙", "丙", "丁")]
        )
        try:
            with ExitStack() as sockets:
                old_socket = sockets.enter_context(ExitStack())
                old = auth(
                    old_socket.enter_context(client.websocket_connect(f"/ws/chat?session_id={owner}")),
                    a,
                )
                start(old, f"甲-{ending}", running_a)
                select(old, b)
                start(old, f"乙-{ending}", running_b)
                select(old, c)
                submit(old, f"丙-{ending}", queued=True)
                select(old, d)
                submit(old, f"丁-{ending}", queued=True)
                if ending == "replace":
                    auth(
                        sockets.enter_context(client.websocket_connect(f"/ws/chat?session_id={owner}")),
                        c,
                    )
                else:
                    old_socket.close()
                assert running_a.cancelled.wait(5) and running_b.cancelled.wait(5)
                running_a.finish.set()
                running_b.finish.set()
                old_socket.close()
            assert not queued_c.started.is_set() and not queued_d.started.is_set()
            assert history(client, owner, c) == [] and history(client, owner, d) == []
        finally:
            chat_sessions.sessions.pop(owner, None)


def test_deleting_one_box_conversation_leaves_the_other_box_running(chat):
    client, owner, provider, *_ = chat
    a = conv(client, owner, identity_mode="self")
    b = conv(client, owner, identity_mode="okabe")
    c = conv(client, owner, identity_mode="self")
    doomed, kept, next_in_box, doomed_followup = map(
        provider.gate, ("消える自分の文", "残る岡部の文", "後に続く自分の文", "消える続き")
    )
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "消える自分の文")
        assert doomed.started.wait(5)
        submit(ws, "消える続き", queued=True)
        select(ws, b)
        start(ws, "残る岡部の文", kept)
        select(ws, c)
        submit(ws, "後に続く自分の文", queued=True)
        assert client.delete(f"/api/conversations/{a}", params=params(owner)).status_code == 204
        assert doomed.cancelled.wait(5)
        assert next_in_box.started.wait(5)
        assert not kept.cancelled.is_set() and not doomed_followup.started.is_set()
        next_in_box.finish.set()
        receive(ws, "turn.completed", conversation_id=c)
        kept.finish.set()
        receive(ws, "turn.history_saved", conversation_id=b)
    assert [row["role"] for row in history(client, owner, b)] == ["user", "assistant"]
    assert [row["role"] for row in history(client, owner, c)] == ["user", "assistant"]
    with closing(sqlite3.connect(_db_file(SG, "history"))) as database:
        assert database.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (a,)
        ).fetchone() == (0,)


def test_four_boxes_generate_at_once_and_keep_memory_apart(chat, monkeypatch):
    client, owner, provider, *_ = chat
    client.portal.call(jobs.stop_background_worker)
    monkeypatch.setattr(jobs, "enqueue_memory_job", enqueue_memory_job)
    boxes = [(worldline, mode) for worldline in (SG, BETA) for mode in ("self", "okabe")]
    cids = {box: conv(client, owner, box[0], identity_mode=box[1]) for box in boxes}
    texts = {box: f"合成入力-{box[0]}-{box[1]}" for box in boxes}
    gates = {box: provider.gate(texts[box]) for box in boxes}
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cids[boxes[0]], tts=True)
        for box in boxes:
            if box[0] == BETA and box[1] == "self":
                shift(ws, BETA)
            select(ws, cids[box])
            start(ws, texts[box], gates[box])
        *background, foreground = boxes
        for box in background:
            gates[box].finish.set()
            receive(ws, "turn.history_saved", conversation_id=cids[box])
        gates[foreground].finish.set()
        receive(ws, "turn.completed", conversation_id=cids[foreground])
    for box in boxes:
        worldline, mode = box
        rows = history(client, owner, cids[box], worldline)
        assert [row["content"] for row in rows if row["role"] == "user"] == [texts[box]]
        status = client.get(
            "/api/memory/status",
            params={"session_id": owner, "worldline": worldline, "identity_mode": mode},
        )
        assert status.status_code == 200, status.text
        assert status.json()["pending_count"] == 1, box
    for box in background:
        assert not (voice_cache.voice_cache_root() / cids[box]).exists()


def frames_until(ws, done):
    frames = []
    for _ in range(300):
        frame = ws.receive_json()
        frames.append(frame)
        if done(frame):
            return frames
    raise AssertionError(f"stopped waiting; got {[f.get('type') for f in frames]}")


@pytest.mark.parametrize(
    ("failure", "message", "code"),
    [
        (sqlite3.OperationalError("database is locked"), "Server error", "send_failed"),
        (ConversationNotFound("gone"), "请求的会话不存在或不属于当前世界线。", "send_conversation_not_found"),
    ],
)
def test_failed_enqueue_read_fails_only_that_send(chat, monkeypatch, failure, message, code):
    client, owner, provider, *_ = chat
    a = conv(client, owner, identity_mode="self")
    b = conv(client, owner, identity_mode="okabe")
    held, retried = provider.gate("止まる生成"), provider.gate("やり直す文")
    service_type = type(conversation_service)
    original = service_type.require_owned
    armed = Event()

    async def locked_once(service, conversation_id, *args, **kwargs):
        if armed.is_set() and conversation_id == b:
            armed.clear()
            raise failure
        return await original(service, conversation_id, *args, **kwargs)

    monkeypatch.setattr(service_type, "require_owned", locked_once)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        start(ws, "止まる生成", held)
        select(ws, b)
        armed.set()
        ws.send_json({"type": "chat.send", "content": "失敗する文"})
        ws.send_json({"type": "probe"})
        assert not held.cancelled.wait(1)
        frames = frames_until(ws, lambda frame: frame["type"] == "error")
        assert frames[-1] == {"type": "error", "code": code, "message": message, "recoverable": True}
        probe = frames_until(ws, lambda frame: frame["type"] == "error")[-1]
        assert probe["message"] == "Unknown frame type: probe"
        retried.finish.set()
        start(ws, "やり直す文", retried)
        receive(ws, "turn.completed", conversation_id=b)
        assert not held.cancelled.is_set()
        held.finish.set()
        receive(ws, "turn.history_saved", conversation_id=a)
    assert [row["role"] for row in history(client, owner, a)] == ["user", "assistant"]
    assert [row["content"] for row in history(client, owner, b) if row["role"] == "user"] == [
        "やり直す文"
    ]



def regenerate(client, owner, cid, mid):
    return client.post(f"/api/conversations/{cid}/regenerate", params=params(owner), json={"message_id": mid})


def seed_exchange(client, owner, cid, text, reply, files=()):
    async def seed():
        pair = str(uuid4())
        user = await models.save_message(owner, "user", text, turn_id=pair, conversation_id=cid, attachment_ids=files)
        assistant = await models.save_message(owner, "assistant", reply, turn_id=pair, conversation_id=cid)
        return user, assistant

    return client.portal.call(seed)


def test_regenerate_stale_busy_cancel_and_background(chat):
    client, owner, provider, *_ = chat
    cid, other = conv(client, owner), conv(client, owner)
    _, stale = seed_exchange(client, owner, cid, "前の話", "前の答え")
    user, last = seed_exchange(client, owner, cid, "次の話", "元の答え")
    before = history(client, owner, cid)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        for invalid in (stale, user):
            response = regenerate(client, owner, cid, invalid)
            assert response.status_code == 409 and response.json()["detail"]["code"] == "stale_message"
        gate = provider.gate("次の話")
        gate.prefix = "最初の結果よ。"
        first = regenerate(client, owner, cid, last)
        assert first.status_code == 202
        assert gate.started.wait(5)
        assert regenerate(client, owner, cid, last).json()["detail"]["code"] == "turn_busy"
        ws.send_json({"type": "turn.cancel"})
        frames = receive(ws, "turn.cancelled", turn_id=first.json()["turn_id"])
        assert not any(f["type"] in ("turn.accepted", "segment.ready") for f in frames)
        assert history(client, owner, cid) == before
        gate.started.clear()
        task = regenerate(client, owner, cid, last).json()["turn_id"]
        assert gate.started.wait(5)
        select(ws, other)
        shift(ws, BETA)
        gate.finish.set()
        receive(ws, "turn.history_saved", conversation_id=cid, turn_id=task)
        assert history(client, owner, other) == []
        after = history(client, owner, cid)
        assert after[:-1] == before[:-1]
        assert after[-1]["id"] > last and REPLY in after[-1]["content"]
        assert after[-1]["turn_id"] == before[-2]["turn_id"] != task


def test_regenerate_secure_erasure_preserves_user_voice_and_sources(chat):
    client, owner, provider, *_ = chat
    cid = conv(client, owner)
    text = "原声の文字起こし"
    uid, old = seed_exchange(client, owner, cid, text, "OLD_REPLY_CANARY")
    with closing(sqlite3.connect(_db_file(SG, "history"))) as conn, conn:
        conn.execute("INSERT INTO message_sheets(id,session_id,conversation_id,message_id,no,kind,payload) "
                     """VALUES('sheet',?,?,?,1,'sources','{"title":"OLD_SHEET","url":"OLD_URL"}')""", (owner, cid, old))
        conn.execute("INSERT INTO memory_summaries(session_id,conversation_id,summary) VALUES(?,?,'OLD_SUMMARY')",
                     (owner, cid))
    with closing(sqlite3.connect(_db_file(SG, "memory"))) as conn, conn:
        conn.execute("""INSERT INTO memory_diaries(diary_id,session_id,identity_mode,conversation_id,
                      first_message_id,last_message_id,source_count,source_fingerprint,content_epoch,due_at,state,
                      body_ja,created_at) VALUES('window',?,'okabe',?,?,?,2,'fp',0,'now','written','OLD_DIARY','now')""",
                     (owner, cid, uid, old))
        conn.execute("""INSERT INTO memory_observations(observation_id,session_id,identity_mode,display_text,
                      evidence_kind,memory_class,status,created_at,updated_at)
                      VALUES('obs',?,'okabe','USER_MEMORY','direct_user','stable_candidate','attached','now','now')""",
                     (owner,))
        conn.execute("""INSERT INTO memory_observation_sources VALUES('obs',?,?,'user','fp','now','present',?)""",
                     (uid, cid, text))
        source = conn.execute("SELECT * FROM memory_observation_sources").fetchall()
    for mid, marker in [(uid, b"USER_VOICE"), (old, b"OLD_VOICE")]:
        folder = voice_cache.message_cache_dir(cid, mid)
        folder.mkdir(parents=True)
        (folder / "000.wav").write_bytes(marker)
    before = history(client, owner, cid)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        provider.gate(text).finish.set()
        task = regenerate(client, owner, cid, old).json()["turn_id"]
        receive(ws, "turn.history_saved", turn_id=task)
        after = history(client, owner, cid)
        assert len(after) == 2 and after[0] == before[0]
        assert not after[1].get("sheets")
        assert (voice_cache.message_cache_dir(cid, uid) / "000.wav").read_bytes() == b"USER_VOICE"
        assert not voice_cache.message_cache_dir(cid, old).exists()
        with closing(sqlite3.connect(_db_file(SG, "memory"))) as conn:
            assert conn.execute("SELECT * FROM memory_observation_sources").fetchall() == source
            assert conn.execute("SELECT display_text FROM memory_observations").fetchone() == ("USER_MEMORY",)
        from test_secure_erasure import _files_holding

        assert not _files_holding(_db_file(SG, "history").parent, "OLD_")
        assert not _files_holding(voice_cache.voice_cache_root(), "OLD_VOICE")


def test_what_is_asked_again_goes_along_though_its_memory_was_deleted(chat, monkeypatch):
    client, owner, provider, *_ = chat
    cid = conv(client, owner, identity_mode="self")
    earlier, _ = seed_exchange(client, owner, cid, "我讨厌芹菜", "子供ね。")
    asked, old = seed_exchange(client, owner, cid, "我想学吉他", "いいわね。")
    with closing(sqlite3.connect(_db_file(SG, "memory"))) as conn, conn:
        conn.executemany("INSERT INTO memory_deleted_sources VALUES(?,'self',?,?,?,'now')",
                         [(owner, cid, earlier, "f1"), (owner, cid, asked, "f2")])
    calls = []

    async def answer(active_history, **kwargs):
        calls.append(str(active_history))
        yield {"content": REPLY, "tool_calls": None}

    monkeypatch.setattr(provider, "get_chat_stream", answer)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        task = regenerate(client, owner, cid, old).json()["turn_id"]
        receive(ws, "turn.history_saved", turn_id=task)
    assert "我想学吉他" in calls[0] and "我讨厌芹菜" not in calls[0] and "子供ね" not in calls[0]


def test_regenerate_attachment_stays_out_of_next_memory_request(chat, monkeypatch):
    client, owner, provider, *_ = chat
    client.portal.call(jobs.stop_background_worker)
    cid = conv(client, owner, identity_mode="self")
    marker = "紫色の秘密の観測記録"
    upload = client.post(f"/api/conversations/{cid}/attachments", params={**params(owner), "name": "note.txt"},
                         content=marker.encode(), headers={"content-type": "text/plain"})
    uid, old = seed_exchange(client, owner, cid, "読んで", "古い返事", [upload.json()["id"]])
    before = history(client, owner, cid)
    calls = []

    async def answer(active_history, **kwargs):
        calls.append(active_history)
        yield {"content": marker + "よ。" if len(calls) == 1 else REPLY, "tool_calls": None}

    monkeypatch.setattr(provider, "get_chat_stream", answer)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        task = regenerate(client, owner, cid, old).json()["turn_id"]
        receive(ws, "turn.history_saved", turn_id=task)
        assert str(calls[0]).count(marker) == 1 and "古い返事" not in str(calls[0])
        after = history(client, owner, cid)
        assert after[0] == before[0] and after[0]["id"] == uid
        assert marker in after[1]["content"]
        submit(ws, "我喜欢美式咖啡。")
        receive(ws, "turn.completed")
        next_id = history(client, owner, cid)[-2]["id"]
        captured = {}

        async def capture(**kwargs):
            captured.update(kwargs)
            return {"observations": [], "operations": []}

        async def extract():
            job = await enqueue_memory_job(session_id=owner, worldline=SG, conversation_id=cid,
                                           identity_mode="self", source_message_id=next_id,
                                           provider_id="deepseek", model_id="deepseek-chat")
            await jobs.process_memory_job(job_id=job["job_id"], memory_completion=capture)

        client.portal.call(extract)
        assert "咖啡" in captured["user_text"] and marker not in str(captured)


def test_regenerate_long_conversation_keeps_context(chat):
    client, owner, provider, *_ = chat
    cid = conv(client, owner)
    for index in range(21):
        _, old = seed_exchange(client, owner, cid, f"観測番号{index}", f"観測済み{index}")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        gate = provider.gate("観測番号20")
        gate.finish.set()
        task = regenerate(client, owner, cid, old).json()["turn_id"]
        receive(ws, "turn.history_saved", turn_id=task)
        assert "観測済み20" not in str(gate.history)
        following = provider.gate("続きを教えて")
        following.finish.set()
        submit(ws, "続きを教えて")
        receive(ws, "turn.completed")
        assert "観測番号0" in str(following.history)
        assert "観測番号20" in str(following.history) and REPLY in str(following.history)
        assert "観測済み20" not in str(following.history)
        assert len(history(client, owner, cid)) == 44


@pytest.mark.parametrize("cut", ["staged", "requested", "swapped"])
def test_regenerate_restart_recovers_one_complete_version(tmp_path, monkeypatch, cut):
    from test_secure_erasure import _files_holding, _running_app

    owner = f"restart-{uuid4()}"
    with _running_app(tmp_path, monkeypatch) as client:
        cid = conv(client, owner)
        uid, old = seed_exchange(client, owner, cid, "元の入力", "OLD_REPLY_CANARY")
        with closing(sqlite3.connect(_db_file(SG, "history"))) as conn, conn:
            conn.execute("ALTER TABLE staged_replies DROP COLUMN image_ids")
            conn.execute("ALTER TABLE staged_replies DROP COLUMN ending")
            conn.execute("ALTER TABLE messages DROP COLUMN ending")
            conn.execute("INSERT INTO staged_replies VALUES('v17:test',?,?,'NEW_REPLY_CANARY','译文',?)",
                         (uid, old, '[{"kind":"sources","title":"new sheet"}]'))
        if cut != "staged":
            with closing(sqlite3.connect(_db_file(SG, "memory"))) as conn, conn:
                conn.execute("""INSERT INTO conversation_erasure_requests VALUES(
                             'v17:test',?,'okabe',?,'regenerate',0,?,'pending','now',NULL)""", (owner, cid, f"[{old}]"))
        if cut == "swapped":
            with closing(sqlite3.connect(_db_file(SG, "history"))) as conn, conn:
                conn.execute("PRAGMA secure_delete=ON")
                conn.execute("DELETE FROM messages WHERE id=?", (old,))
                conn.execute("""INSERT INTO messages(session_id,conversation_id,role,content,translation,turn_id)
                             SELECT session_id,conversation_id,'assistant','NEW_REPLY_CANARY','译文',turn_id
                             FROM messages WHERE id=?""", (uid,))
                conn.execute("""INSERT INTO message_sheets(id,session_id,conversation_id,message_id,no,kind,payload)
                             VALUES('sheet',?,?,last_insert_rowid(),1,'sources','{"title":"new sheet"}')""", (owner, cid))
                conn.execute("DELETE FROM staged_replies")
                conn.execute("INSERT INTO conversation_erasure_commits VALUES('v17:test')")
    for _ in range(2):
        with _running_app(tmp_path, monkeypatch) as client:
            rows = history(client, owner, cid)
            assert len(rows) == 2 and rows[0]["id"] == uid
            assert rows[0]["turn_id"] == rows[1]["turn_id"]
            if cut == "staged":
                assert rows[1]["id"] == old
                assert not _files_holding(_db_file(SG, "history").parent, "NEW_REPLY_CANARY")
            else:
                assert rows[1]["content"] == "NEW_REPLY_CANARY"
                assert rows[1]["sheets"][0]["title"] == "new sheet"
                assert not _files_holding(_db_file(SG, "history").parent, "OLD_REPLY_CANARY")


@pytest.mark.parametrize("reply", ["[EMO:neutral] （笑）", "[EMO:neutral]", "！！！"])
def test_regenerate_unpublishable_output_preserves_history(chat, reply):
    client, owner, provider, *_ = chat
    cid = conv(client, owner)
    _, old = seed_exchange(client, owner, cid, "質問です", "以前の回答です")
    before = history(client, owner, cid)
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        gate = provider.gate("質問です")
        gate.reply = reply
        gate.finish.set()
        task = regenerate(client, owner, cid, old).json()["turn_id"]
        receive(ws, "turn.started", turn_id=task)
        frames = receive(ws, "conversation.turn_state", running=False)
        assert not any(f["type"] in ("turn.history_saved", "turn.completed", "segment.ready") for f in frames)
        assert any(f["type"] == "turn.cancelled" and f["reason"] == "failed" for f in frames)
        assert history(client, owner, cid) == before


@pytest.mark.parametrize("blocked", ["none", "delete", "checkpoint"])
def test_regenerate_memory_commit_failure_keeps_old_reply(chat, blocked):
    client, owner, provider, *_ = chat
    cid = conv(client, owner)
    _, old = seed_exchange(client, owner, cid, "質問です", "以前の回答です")
    before = history(client, owner, cid)
    with closing(sqlite3.connect(_db_file(SG, "memory"))) as conn, conn:
        conn.execute("""CREATE TRIGGER stop_replace BEFORE INSERT ON conversation_erasure_requests
                     BEGIN SELECT RAISE(ABORT,'write failed'); END""")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket, closing(
        sqlite3.connect(_db_file(SG, "history"))
    ) as db:
        ws = auth(socket, cid)
        if blocked == "delete":
            db.execute("""CREATE TRIGGER stop_cleanup BEFORE DELETE ON staged_replies
                       BEGIN SELECT RAISE(ABORT,'cleanup failed'); END""")
        elif blocked == "checkpoint":
            db.execute("BEGIN")
            db.execute("SELECT * FROM messages").fetchall()
        provider.gate("質問です").finish.set()
        task = regenerate(client, owner, cid, old).json()["turn_id"]
        receive(ws, "turn.started", turn_id=task)
        if blocked != "none":
            receive(ws, "conversation.turn_state", running=False)
            assert regenerate(client, owner, cid, old).json()["detail"]["code"] == "turn_busy"
            if blocked == "delete":
                assert db.execute("SELECT 1 FROM staged_replies").fetchone()
                db.execute("DROP TRIGGER stop_cleanup")
            else:
                db.rollback()
            with closing(sqlite3.connect(_db_file(SG, "memory"))) as memory:
                memory.execute("DROP TRIGGER stop_replace")
        while True:
            frame = ws.receive_json()
            if frame["type"] == "turn.cancelled":
                assert frame["turn_id"] == task and frame["reason"] == "failed"
                break
            assert frame["type"] not in ("turn.completed", "turn.history_saved")
        assert history(client, owner, cid) == before
        assert client.post("/api/data/backups").status_code == 200
        with closing(sqlite3.connect(_db_file(SG, "history"))) as conn:
            assert not conn.execute("SELECT 1 FROM staged_replies").fetchall()


def test_regenerate_defers_completion_until_pinned_wal_is_clean(chat):
    from test_secure_erasure import _files_holding

    client, owner, provider, *_ = chat
    cid = conv(client, owner)
    for text in ("一つ目", "二つ目"):
        seed_exchange(client, owner, cid, text, "確認しました")
    _, old = seed_exchange(client, owner, cid, "次の観測", "WAL_OLD_REPLY")
    path = _db_file(SG, "history")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)
        provider.gate("次の観測").finish.set()
        with closing(sqlite3.connect(path)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM messages").fetchall()
            task = regenerate(client, owner, cid, old).json()["turn_id"]
            receive(ws, "turn.started", turn_id=task)
            frames = receive(ws, "conversation.turn_state", running=False)
            assert not any(frame["type"] in ("turn.cancelled", "turn.history_saved") for frame in frames)
            assert regenerate(client, owner, cid, old).json()["detail"]["code"] == "turn_busy"
            assert client.post("/api/data/backups").status_code == 409
        receive(ws, "turn.history_saved", turn_id=task)
        assert not _files_holding(path.parent, "WAL_OLD_REPLY")
        rows = history(client, owner, cid)
        assert len(rows) == 6
        with closing(sqlite3.connect(_db_file(SG, "memory"))) as memory:
            assert memory.execute(
                "SELECT last_message_id FROM memory_diaries WHERE conversation_id=?", (cid,),
            ).fetchall() == [(rows[-1]["id"],)]


def test_queued_regenerate_keeps_accepted_model_and_user_pair(chat):
    client, owner, provider, *_ = chat
    first = conv(client, owner)
    cid = conv(client, owner, model_id="deepseek-flash")
    uid, old = seed_exchange(client, owner, cid, "観測を続けて", "以前の回答")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, first)
        running = provider.gate("先行する会話")
        start(ws, "先行する会話", running)
        select(ws, cid)
        task = regenerate(client, owner, cid, old).json()["turn_id"]
        receive(ws, "conversation.turn_state", conversation_id=cid, queued=[task])
        assert regenerate(client, owner, cid, old).json()["detail"]["code"] == "turn_busy"
        changed = client.patch(f"/api/conversations/{cid}", params=params(owner), json={"provider_id": "custom"})
        assert changed.status_code == 200 and changed.json()["model_id"] == "local-model"
        select(ws, first)
        gate = provider.gate("観測を続けて")
        gate.finish.set()
        running.finish.set()
        receive(ws, "turn.history_saved", turn_id=task)
        assert gate.model == "deepseek-flash"
        rows = history(client, owner, cid)
        assert rows[0]["id"] == uid and rows[1]["turn_id"] == rows[0]["turn_id"]
