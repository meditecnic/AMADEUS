"""Gate cases of the foreground design (599, section 3), driven over WS and HTTP.

Case ids match the design's table; each docstring names the timing it pins.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from contextlib import ExitStack

import pytest

from app import db
from app.services import conversation_erasure
from app.services.conversations import ConversationNotFound, conversation_service
from foreground_gates import (  # noqa: F401  (env is a fixture)
    BETA,
    SG,
    auth,
    env,
    send,
    switch,
    turn_frames,
    voice_commit,
)

pytestmark = pytest.mark.timeout(30)


def _restart(env) -> None:
    """Run the startup erasure recovery the way a fresh process does."""
    from app.services.conversation_erasure import resume_erasures

    for worldline in (SG, BETA):
        env.client.portal.call(lambda wl=worldline: resume_erasures(worldline=wl))


# --- C group: erasure, deletion and drafts -----------------------------------


def test_c10_delete_stuck_in_history_keeps_the_conversation_sealed(env):
    """C10: DELETE A whose history step keeps failing after the request is stored."""
    a, neighbour = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        assert send(chat, "最初の質問")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        real = conversation_erasure.get_db
        calls = {"history": 0}

        async def failing(worldline="steins_gate", kind="history"):
            if kind == "history":
                calls["history"] += 1
                if calls["history"] > 1:
                    raise sqlite3.OperationalError("database is locked")
            return await real(worldline, kind)

        env.monkeypatch.setattr(conversation_erasure, "get_db", failing)
        deleted = env.client.delete(f"/api/conversations/{a}", params=env.params())
        assert deleted.status_code == 409
        assert deleted.json()["detail"]["code"] == "conversation_erasure_pending"
        rejected = [send(chat, "封印中の質問"), send(chat, "封印中の質問2", a)]
        assert [frame.get("code") for frame in rejected] == ["send_erasure_pending"] * 2
        voice_commit(voice)
        voice.expect("voice.discarded", reason="context_changed")
        assert a not in [row["id"] for row in env.listing()]
        env.monkeypatch.setattr(conversation_erasure, "get_db", real)
        _restart(env)
    assert env.client.get(f"/api/conversations/{a}/messages", params=env.params()).status_code == 404
    with ExitStack() as stack:
        chat = env.chat(stack)
        ready = auth(chat)
        assert ready.get("conversation_id") in (None, neighbour)
    assert {row["id"] for row in env.listing()} <= {neighbour}


@pytest.mark.parametrize("action", ["forget", "truncate"])
def test_c11_forget_or_truncate_stuck_in_history_blocks_sends_until_committed(env, action):
    """C11: forget or truncate A while its history step fails; N waits for the commit."""
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "凍結する質問")
        chat.expect("turn.completed", conversation_id=a)
        rows = env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json()
        real = conversation_erasure.get_db
        calls = {"history": 0}

        async def failing(worldline="steins_gate", kind="history"):
            if kind == "history":
                calls["history"] += 1
                if calls["history"] > 1 and failing.active:
                    raise sqlite3.OperationalError("database is locked")
            return await real(worldline, kind)

        failing.active = True
        env.monkeypatch.setattr(conversation_erasure, "get_db", failing)
        if action == "forget":
            response = env.client.post(
                f"/api/conversations/{a}/forget", params=env.params(), json={"forget_long_term": False},
            )
        else:
            response = env.client.post(
                f"/api/conversations/{a}/truncate", params=env.params(),
                json={"from_message_id": rows[0]["id"], "expected_last_message_id": rows[-1]["id"]},
            )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "conversation_erasure_pending"
        assert send(chat, "封印中の質問").get("code") == "send_erasure_pending"
        failing.active = False
        for _ in range(200):
            settled = send(chat, "解封後の質問")
            if settled["type"] == "turn.accepted":
                break
            assert settled.get("code") == "send_erasure_pending"
            chat.drain(0.1)
        else:
            pytest.fail("the conversation was never unsealed")
        chat.expect("turn.completed", conversation_id=a)
    _restart(env)
    stored = env.history(a)
    assert ("user", "解封後の質問") in stored
    assert ("user", "凍結する質問") not in stored


def test_c12_failed_request_store_unseals_at_once(env):
    """C12: the memory step that stores the request fails, so nothing was changed."""
    from app.services.memory import memory_service

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "残る質問")
        chat.expect("turn.completed", conversation_id=a)

        async def fail(*_args, **_kwargs):
            raise RuntimeError("memory step failed")

        env.monkeypatch.setattr(memory_service, "forget_exclusive_sources", fail)
        with pytest.raises(RuntimeError, match="memory step failed"):
            env.client.post(
                f"/api/conversations/{a}/forget", params=env.params(), json={"forget_long_term": True},
            )
        assert send(chat, "すぐ送る質問")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
    _restart(env)
    assert [text for role, text in env.history(a) if role == "user"] == ["残る質問", "すぐ送る質問"]
    with sqlite3.connect(db.get_data_root() / "worldlines" / "sg" / "memory.sqlite3") as conn:
        assert conn.execute("SELECT COUNT(*) FROM conversation_erasure_requests").fetchone() == (0,)


# --- D group: voice ----------------------------------------------------------


def test_d1_chat_cancel_stops_only_the_chat_turn(env):
    """D1: beta chat runs in the background, SG chat in front; chat cancel stops only SG."""
    beta = env.conv(BETA)
    sg = env.conv()
    beta_reply, sg_reply = env.provider.hold("β の質問"), env.provider.hold("SG の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, beta, worldline=BETA)
        send(chat, "β の質問")
        assert beta_reply.started.wait(5)
        chat.send({"type": "worldline.switch", "target_worldline": SG, "conversation_mode": "history",
                   "conversation_id": sg, "request_id": "to-sg"})
        chat.expect("worldline.switched", worldline=SG)
        switch(chat, sg)
        chat.expect("conversation.switched", conversation_id=sg)
        send(chat, "SG の質問")
        assert sg_reply.started.wait(5)
        voice = env.voice(stack, BETA)
        voice.send({"type": "ping"})
        voice.expect("pong")
        chat.send({"type": "turn.cancel"})
        assert sg_reply.cancelled.wait(5)
        assert not beta_reply.cancelled.is_set()
        beta_reply.finish.set()
        chat.expect("turn.history_saved", conversation_id=beta)
    assert env.history(beta, BETA)[-1][0] == "assistant"


def test_d2_voice_and_chat_share_only_different_conversations(env):
    """D2: same conversation -> the later one is busy; different conversations both run."""
    a, b = env.conv(), env.conv()
    held = env.provider.hold("チャットが先")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "チャットが先")
        assert held.started.wait(5)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        voice.expect("stt.final")
        busy = voice.expect("error")
        assert busy["code"] == "conversation_busy" and busy["recoverable"] is True
        held.finish.set()
        chat.expect("turn.completed", conversation_id=a)
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        voice_reply = env.provider.hold("音声の質問")
        voice_commit(voice)
        assert voice_reply.started.wait(5)
        assert send(chat, "別の会話で並行")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=b)
        voice_reply.finish.set()
        voice.expect("turn.completed")
    assert ("user", "音声の質問") in env.history(a)
    assert ("user", "別の会話で並行") in env.history(b)


def test_d3_busy_conversation_keeps_text_and_emotion_on_both_sides(env):
    """D3: voice holds A while chat sends to A, then chat (queued) holds A while voice commits."""
    a, other = env.conv(), env.conv()
    voice_reply = env.provider.hold("音声の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        assert voice_reply.started.wait(5)
        assert send(chat, "音声中のチャット").get("code") == "send_conversation_busy"
        voice_reply.finish.set()
        voice.expect("turn.completed")
        first, queued = env.provider.hold("先のチャット"), env.provider.hold("並んだチャット")
        send(chat, "先のチャット")
        assert first.started.wait(5)
        assert send(chat, "並んだチャット")["queued"] is True
        voice_commit(voice)
        final = voice.expect("stt.final")
        assert final["content"] == "音声の質問"
        assert voice.expect("error")["code"] == "conversation_busy"
        first.finish.set()
        queued.finish.set()
        chat.expect("turn.completed", conversation_id=a)
        chat.expect("turn.completed", conversation_id=a)
        switch(chat, other)
        chat.expect("conversation.switched", conversation_id=other)
        assert send(chat, "他の会話")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=other)
    users = [text for role, text in env.history(a) if role == "user"]
    assert users == ["音声の質問", "先のチャット", "並んだチャット"]


# --- A group: delivery and settlement ----------------------------------------


def test_a13_draft_send_behind_a_running_box_is_queued_with_its_conversation(env):
    """A13: A generates; back to a draft on the same box, X is queued with its own id."""
    a = env.conv(identity_mode="okabe")
    held = env.provider.hold("A の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "A の質問")
        assert held.started.wait(5)
        chat.send({"type": "worldline.switch", "target_worldline": SG, "conversation_mode": "draft",
                   "request_id": "draft"})
        chat.expect("worldline.switched", worldline=SG)
        accepted = send(chat, "X の質問")
        assert accepted["type"] == "turn.accepted" and accepted["queued"] is True
        x = accepted["conversation_id"]
        assert x and x != a
        held.finish.set()
        chat.expect("turn.started", conversation_id=x)
        chat.expect("turn.completed", conversation_id=x)
    assert env.history(x)[0] == ("user", "X の質問")


def test_a15_second_compression_sees_rows_added_after_the_first(env):
    """A15: one conversation compresses again over rows added after its first summary.

    With the default threshold the first compression runs on turn 25 and the
    second on turn 32, so the case sends 32 turns rather than the design's 30.
    """
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        for index in range(32):
            assert send(chat, f"質問{index:02d}")["type"] == "turn.accepted"
            chat.expect("turn.completed", conversation_id=a)
    assert len(env.provider.summaries) >= 2
    first = {row["content"] for row in env.provider.summaries[0]}
    second = {row["content"] for row in env.provider.summaries[1]}
    assert second - first, "the second compression only saw rows the first one summarised"


def _runner_read(conversation_id: str):
    """Match the second ownership read of a conversation: the runner's, after the send's."""
    return lambda cid, *_a, **_k: cid == conversation_id


def test_a4_failed_switch_before_the_turn_starts_keeps_it_in_front(env):
    """A4: B has no ticket; the switch to C fails before B starts; B then runs in front."""
    b, c = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, b)
        gate = env.gate(conversation_service, "require_owned", _runner_read(b), skip=1)
        accepted = send(chat, "B の質問")
        assert accepted["queued"] is False
        gate.wait()
        env.fault(conversation_service, "select", RuntimeError("select failed"),
                  lambda _s, _w, cid, *_a, **_k: cid == c)
        switch(chat, c)
        chat.expect("conversation.switch_error")
        gate.open()
        started = chat.expect("turn.started", conversation_id=b)
        assert started["turn_id"] == accepted["task_id"]
        chat.expect("turn.completed", conversation_id=b)
        assert send(chat, "次の質問")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=b)
    assert [text for role, text in env.history(b) if role == "user"] == ["B の質問", "次の質問"]


def test_a6_completion_ends_the_task_accepted_before_a_failed_switch(env):
    """A6: the send settles at acceptance; B's completion ends that task by turn id."""
    b, c = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, b)
        gate = env.gate(conversation_service, "require_owned", _runner_read(b), skip=1)
        accepted = send(chat, "B の質問")
        gate.wait()
        env.fault(conversation_service, "select", RuntimeError("select failed"),
                  lambda _s, _w, cid, *_a, **_k: cid == c)
        switch(chat, c)
        chat.expect("conversation.switch_error")
        gate.open()
        completed = chat.expect("turn.completed", conversation_id=b)
    assert completed["turn_id"] == accepted["task_id"]
    ends = [f for f in chat.frames if f["type"] in ("turn.completed", "turn.history_saved", "turn.cancelled")]
    assert [f["turn_id"] for f in ends] == [accepted["task_id"]]


def test_a8_background_turn_losing_its_row_only_ends_quietly(env):
    """A8: C is in front with a ticket; queued B loses its row; B only gets turn.cancelled."""
    a, b, c = env.conv(), env.conv(), env.conv()
    held = env.provider.hold("A の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "A の質問")
        assert held.started.wait(5)
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        queued_b = send(chat, "B の質問")
        assert queued_b["queued"] is True
        switch(chat, c)
        chat.expect("conversation.switched", conversation_id=c)
        queued_c = send(chat, "C の質問")
        assert queued_c["queued"] is True
        env.fault(conversation_service, "require_owned", ConversationNotFound(b),
                  lambda cid, *_a, **_k: cid == b)
        mark = chat.mark()
        held.finish.set()
        chat.expect("turn.completed", conversation_id=c)
        after = chat.since(mark)
    assert turn_frames(after, queued_b["task_id"]) == ["turn.cancelled"]
    assert not [f for f in after if f["type"] == "error"]
    assert ("user", "B の質問") not in env.history(b)


@pytest.mark.parametrize("failure", ["missing", "identity", "error"])
@pytest.mark.parametrize("ticket", [False, True])
def test_a10_runner_preparation_failure_only_ends_that_send(env, failure, ticket):
    """A10: the runner's preparation fails; only that send ends, in front or behind."""
    a, b, other = env.conv(), env.conv(), env.conv(identity_mode="self")
    if failure == "missing":
        error = ConversationNotFound(b)
    elif failure == "identity":
        error = None
    else:
        error = RuntimeError("prepare failed")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        held = env.provider.hold("A の質問")
        if ticket:
            send(chat, "A の質問")
            assert held.started.wait(5)
        else:
            held.finish.set()
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        if error is None:
            real = conversation_service.require_owned
            calls = {"n": 0}

            async def other_identity(cid, *args, **kwargs):
                record = await real(cid, *args, **kwargs)
                if cid == b:
                    calls["n"] += 1
                    if calls["n"] == 2:
                        return {**record, "identity_mode": "self"}
                return record

            env.monkeypatch.setattr(conversation_service, "require_owned", other_identity)
        else:
            env.fault(conversation_service, "require_owned", error, _runner_read(b), skip=1)
        accepted = send(chat, "B の質問")
        assert accepted["queued"] is ticket
        held.finish.set()
        chat.expect("turn.cancelled", turn_id=accepted["task_id"])
        errors = [f for f in chat.frames if f["type"] == "error" and not str(f.get("code", "")).startswith("send_")]
        assert len(errors) == 1 and errors[0]["recoverable"] is True
        switch(chat, other)
        chat.expect("conversation.switched", conversation_id=other)
        assert send(chat, "他の会話")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=other)
    assert ("user", "B の質問") not in env.history(b)



def test_a11_reply_finished_in_the_background_reaches_the_next_turn(env):
    """A11: A's reply is stored while the socket looks elsewhere; A's next turn sees it."""
    a, b = env.conv(), env.conv()
    held = env.provider.hold("A の質問")
    held.text = "背景で書いた返事よ。"
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "A の質問")
        assert held.started.wait(5)
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        switch(chat, a)
        chat.expect("conversation.switched", conversation_id=a)
        held.finish.set()
        chat.expect("turn.history_saved", conversation_id=a)
        send(chat, "A の次の質問")
        chat.expect("turn.completed", conversation_id=a)
        context = [m["content"] for m in env.provider.calls[-1]["history"]]
        assert any("背景で書いた返事よ。" in text for text in context)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        spoken = env.provider.hold("音声の質問")
        spoken.text = "音声で返した言葉よ。"
        spoken.finish.set()
        voice_commit(voice)
        voice.expect("turn.completed")
        send(chat, "音声の後の質問")
        chat.expect("turn.completed", conversation_id=a)
        context = [m["content"] for m in env.provider.calls[-1]["history"]]
        assert any("音声で返した言葉よ。" in text for text in context)


@pytest.mark.parametrize("switch_succeeds", [False, True])
def test_a14_accepted_turn_ends_once_whether_or_not_the_switch_lands(env, switch_succeeds):
    """A14: B is accepted, a switch to C fails (or lands) while B runs; B ends exactly once."""
    b, c = env.conv(), env.conv()
    held = env.provider.hold("B の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, b)
        accepted = send(chat, "B の質問")
        assert accepted["queued"] is False
        assert held.started.wait(5)
        if not switch_succeeds:
            env.fault(conversation_service, "require_owned", ConversationNotFound(c),
                      lambda cid, *_a, **_k: cid == c)
        switch(chat, c)
        chat.expect("conversation.switched" if switch_succeeds else "conversation.switch_error")
        held.finish.set()
        end = "turn.history_saved" if switch_succeeds else "turn.completed"
        chat.expect(end, turn_id=accepted["task_id"])
        chat.drain(0.3)
    ends = [f["type"] for f in chat.frames
            if f.get("turn_id") == accepted["task_id"]
            and f["type"] in ("turn.completed", "turn.history_saved", "turn.cancelled")]
    assert ends == [end]


def test_a16_writer_failure_does_not_hang_the_turn_or_its_conversation(env):
    """A16: the writer dies on one frame with audio and completion behind it."""
    from starlette.websockets import WebSocket

    a = env.conv()
    real = WebSocket.send_json
    broken = {"done": False}

    async def send_json(self, data, mode="text"):
        if data.get("type") == "segment.ready" and not broken["done"]:
            broken["done"] = True
            raise RuntimeError("transport failed")
        return await real(self, data, mode)

    env.monkeypatch.setattr(WebSocket, "send_json", send_json)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "壊れる送信")
        for _ in range(200):
            if [role for role, _ in env.history(a)] == ["user", "assistant"]:
                break
            chat.drain(0.05)
        else:
            pytest.fail("the turn never stored its reply")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        rows = env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json()
        truncated = env.client.post(
            f"/api/conversations/{a}/truncate", params=env.params(),
            json={"from_message_id": rows[0]["id"], "expected_last_message_id": rows[-1]["id"]},
        )
        assert truncated.status_code == 200, truncated.text
        assert send(chat, "新しい接続で送る")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)


@pytest.mark.parametrize("action", ["delete", "forget", "truncate"])
def test_c4_erasing_a_voice_conversation_during_a_held_switch_ends_in_time(env, action):
    """C4: voice wrote its user row on A; a chat switch to B waits; A is erased."""
    a, b = env.conv(), env.conv()
    spoken = env.provider.hold("音声の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        assert spoken.started.wait(5)
        rows = env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json()
        assert [row["role"] for row in rows] == ["user"]
        gate = env.gate(conversation_service, "require_owned", lambda cid, *_a, **_k: cid == b)
        switch(chat, b)
        gate.wait()
        started = time.monotonic()
        if action == "delete":
            response = env.client.delete(f"/api/conversations/{a}", params=env.params())
        elif action == "forget":
            response = env.client.post(f"/api/conversations/{a}/forget", params=env.params(),
                                       json={"forget_long_term": False})
        else:
            response = env.client.post(
                f"/api/conversations/{a}/truncate", params=env.params(),
                json={"from_message_id": rows[0]["id"], "expected_last_message_id": rows[0]["id"]},
            )
        assert time.monotonic() - started < 15
        assert response.status_code in (200, 204, 409), response.text
        gate.open()
        chat.expect("conversation.switched", conversation_id=b)
        spoken.finish.set()
        voice.drain(0.5)
        erased = response.status_code != 409
    if action == "delete" and erased:
        assert env.client.get(f"/api/conversations/{a}/messages", params=env.params()).status_code == 404
    elif erased:
        assert env.history(a) == []


def test_c7_deleting_a_background_worldline_conversation_does_not_block_the_front(env):
    """C7: a delete held on the other worldline never delays the front worldline's turn."""
    beta = env.conv(BETA)
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        gate = env.gate(conversation_erasure, "_erase_history",
                        lambda _request, worldline: worldline == BETA)
        held = env.provider.hold("前の質問")
        deleting = threading.Thread(
            target=lambda: env.client.delete(f"/api/conversations/{beta}", params=env.params(BETA)),
        )
        deleting.start()
        gate.wait()
        send(chat, "前の質問")
        assert held.started.wait(5)
        gate.open()
        held.finish.set()
        chat.expect("turn.completed", conversation_id=a)
        deleting.join(10)
        assert not deleting.is_alive()


def test_c8_audio_cleanup_failure_after_history_commit_is_finished_by_resume(env):
    """C8: the history step commits, then audio cleanup fails; resume only finishes cleanup."""
    a, neighbour = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "消える質問")
        chat.expect("turn.completed", conversation_id=a)
        env.fault(conversation_erasure, "remove_truncated_audio", RuntimeError("audio cleanup failed"))
        deleted = env.client.delete(f"/api/conversations/{a}", params=env.params())
        assert deleted.status_code == 204, deleted.text
    assert env.client.get(f"/api/conversations/{a}/messages", params=env.params()).status_code == 404
    memory = db.get_data_root() / "worldlines" / "sg" / "memory.sqlite3"
    with sqlite3.connect(memory) as conn:
        assert conn.execute("SELECT state FROM conversation_erasure_requests").fetchall() == [("pending",)]
    _restart(env)
    with sqlite3.connect(memory) as conn:
        assert conn.execute("SELECT state FROM conversation_erasure_requests").fetchall() == [("completed",)]
    assert [row["id"] for row in env.listing()] == [neighbour]


def test_c9_voice_draft_creates_without_selecting(env):
    """C9: a voice draft's first utterance creates a conversation but never selects it."""
    with ExitStack() as stack:
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        voice.expect("status", dsk="idle")
    spoken = [row for row in env.listing() if env.history(row["id"])[:1] == [("user", "音声の質問")]]
    assert len(spoken) == 1 and spoken[0]["is_selected"] is False


@pytest.mark.parametrize("ending", ["withdraw", "missing", "disconnect", "cancel"])
def test_c14_a_removed_queued_turn_releases_its_conversation(env, ending):
    """C14: D waits behind A in one box; however D leaves, its conversation is free again."""
    a, d = env.conv(), env.conv()
    held = env.provider.hold("A の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "A の質問")
        assert held.started.wait(5)
        switch(chat, d)
        chat.expect("conversation.switched", conversation_id=d)
        if ending == "missing":
            env.fault(conversation_service, "require_owned", ConversationNotFound(d),
                      lambda cid, *_a, **_k: cid == d, skip=1)
        queued = send(chat, "D の質問")
        assert queued["queued"] is True
        if ending == "withdraw":
            chat.send({"type": "turn.withdraw", "task_id": queued["task_id"]})
        elif ending == "cancel":
            gate = env.gate(conversation_service, "require_owned", lambda cid, *_a, **_k: cid == d)
            held.finish.set()
            gate.wait()
            chat.send({"type": "turn.cancel"})
            gate.open()
        elif ending == "missing":
            held.finish.set()
        if ending != "disconnect":
            chat.expect("turn.cancelled", turn_id=queued["task_id"])
    held.finish.set()
    with ExitStack() as stack:
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        voice.expect("turn.completed")
    rows = env.client.get(f"/api/conversations/{d}/messages", params=env.params()).json()
    truncated = env.client.post(
        f"/api/conversations/{d}/truncate", params=env.params(),
        json={"from_message_id": rows[0]["id"], "expected_last_message_id": rows[-1]["id"]},
    )
    assert truncated.status_code == 200, truncated.text


def test_c14_truncate_waits_for_a_late_interruption_notice(env):
    """C14: after a double cancel the notice is still being written; truncate is busy until it lands."""
    from app import models

    a = env.conv()
    held = env.provider.hold("止める質問")
    notice = env.gate(models, "save_message", lambda _s, role, *_a, **_k: role == "assistant")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "止める質問")
        assert held.started.wait(5)
        chat.send({"type": "turn.cancel"})
        chat.send({"type": "turn.cancel"})
        notice.wait()
        rows = env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json()
        body = {"from_message_id": rows[0]["id"], "expected_last_message_id": rows[-1]["id"]}
        busy = env.client.post(f"/api/conversations/{a}/truncate", params=env.params(), json=body)
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "conversation_busy"
        notice.open()
        chat.expect("turn.history_saved", conversation_id=a)
        rows = env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json()
        body = {"from_message_id": rows[0]["id"], "expected_last_message_id": rows[-1]["id"]}
        done = env.client.post(f"/api/conversations/{a}/truncate", params=env.params(), json=body)
        assert done.status_code == 200, done.text


def test_c15_frames_queued_before_a_forget_are_not_delivered_after_it(env):
    """C15: A's text and audio wait behind a held writer; forget A; nothing of A follows."""
    from starlette.websockets import WebSocket

    a = env.conv()
    real = WebSocket.send_json
    writer = env.event()
    held_frame = threading.Event()

    async def send_json(self, data, mode="text"):
        if data.get("type") == "turn.started" and not held_frame.is_set():
            held_frame.set()
            while not writer.is_set():
                await asyncio.sleep(0.005)
        return await real(self, data, mode)

    env.monkeypatch.setattr(WebSocket, "send_json", send_json)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        accepted = send(chat, "忘れる質問")
        assert held_frame.wait(5)
        forgot = env.client.post(f"/api/conversations/{a}/forget", params=env.params(),
                                 json={"forget_long_term": False})
        assert forgot.status_code == 200, forgot.text
        writer.set()
        frames = chat.drain(1.0)
    leaked = [f["type"] for f in frames if f.get("turn_id") == accepted["task_id"]
              and f["type"] in ("segment.ready", "segment.audio", "turn.completed")]
    assert leaked == []
    assert env.history(a) == []


def test_d4_recognition_lands_only_where_it_started(env):
    """D4: forget during recognition, a replaced lease, and back-to-back commits."""
    from app.routers import voice_ws

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        gate = env.gate(voice_ws.speech_service, "transcribe_pcm")
        voice_commit(voice)
        gate.wait()
        forgot = env.client.post(f"/api/conversations/{a}/forget", params=env.params(),
                                 json={"forget_long_term": False})
        assert forgot.status_code == 200
        gate.open()
        voice.expect("voice.discarded", reason="context_changed")
        assert env.history(a) == []

        gate = env.gate(voice_ws.speech_service, "transcribe_pcm")
        voice_commit(voice)
        gate.wait()
        replacement = env.voice(stack)
        replacement.send({"type": "auth"})
        replacement.expect("voice.ready")
        gate.open()
        voice.drain(0.5)
        assert env.history(a) == []

        first = env.gate(voice_ws.speech_service, "transcribe_pcm")
        voice_commit(replacement)
        first.wait()
        voice_commit(replacement)
        replacement.drain(0.3)
        calls = len([1 for f in replacement.frames if f["type"] == "stt.final"])
        assert calls == 0
        first.open()
        replacement.expect("turn.completed")
    users = [text for role, text in env.history(a) if role == "user"]
    assert users and len(users) <= 2
