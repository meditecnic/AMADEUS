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

from app import db, models
from app.services import conversation_erasure, foreground
from app.services.conversations import ConversationNotFound, conversation_service
from foreground_gates import (  # noqa: F401  (env is a fixture)
    BETA,
    LEASE_LOST,
    SG,
    WAIT,
    Peer,
    auth,
    env,
    send,
    switch,
    turn_frames,
    voice_commit,
)

pytestmark = pytest.mark.timeout(30)


def _restart(env) -> None:
    from app.services.conversation_erasure import cancel_settles, recover_erasures
    from app.services.conversation_slots import registry

    async def start() -> None:
        cancel_settles()
        registry.clear()
        for worldline in (SG, BETA):
            await recover_erasures(worldline)

    env.client.portal.call(start)


def truncate(env, cid: str, rows: list[dict]):
    body = {"from_message_id": rows[0]["id"], "expected_last_message_id": rows[-1]["id"]}
    for _ in range(100):
        response = env.client.post(f"/api/conversations/{cid}/truncate", params=env.params(), json=body)
        if response.status_code != 409 or response.json()["detail"]["code"] != "conversation_busy":
            break
        time.sleep(0.05)
    return response


def test_c10_delete_stuck_in_history_keeps_the_conversation_sealed(env):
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
            response = truncate(env, a, rows)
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


def _cancel_request(env, method: str, path: str, held, **kwargs) -> None:
    import httpx

    from app.main import app

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost",
                                     headers={"origin": "http://localhost:1420"}) as client:
            request = asyncio.create_task(client.request(method, path, params=env.params(), **kwargs))
            while not held.is_set():
                assert not request.done(), request.result()
                await asyncio.sleep(0.01)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request

    env.client.portal.call(lambda: asyncio.wait_for(scenario(), 3 * WAIT))


def _settlement(peer: Peer) -> dict:
    while True:
        frame = peer.next()
        if frame["type"] == "turn.accepted" or str(frame.get("code", "")).startswith("send_"):
            return frame


def _refused_until_released(chat: Peer, cid: str, text: str) -> dict:
    for _ in range(200):
        settled = send(chat, text, cid)
        if settled.get("code") != "send_erasure_pending":
            return settled
        chat.drain(0.05)
    pytest.fail("the conversation stayed sealed")


@pytest.mark.parametrize("point", ["after_memory_commit", "before_history_commit", "after_history_commit"])
def test_c10_cancelling_a_delete_never_lets_a_later_turn_be_lost(env, point):
    """P0-1: the DELETE request is cancelled around its commits; A stays sealed and the delete still finishes."""
    a, neighbour = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "消える質問")
        chat.expect("turn.completed", conversation_id=a)
        if point == "after_memory_commit":
            held = env.gate(conversation_erasure, "_commit_erasure_memory", after=True)
        else:
            held = env.gate(conversation_erasure, "_erase_history", after=point == "after_history_commit")
        _cancel_request(env, "DELETE", f"/api/conversations/{a}", held.arrived)
        chat.send({"type": "chat.send", "content": "取消の後の質問", "conversation_id": a})
        held.open()
        refused = _settlement(chat)
        assert refused.get("code") in ("send_erasure_pending", "send_conversation_not_found"), refused
        settled = _refused_until_released(chat, a, "封印が解けた後の質問")
        assert settled["type"] == "error", settled
    for _ in range(100):
        if selected_id(env) != a:
            break
        time.sleep(0.05)
    else:
        pytest.fail("the stored selection still points at the deleted conversation")
    with ExitStack() as stack:
        assert auth(env.chat(stack)).get("conversation_id") in (None, neighbour)
    assert env.client.get(f"/api/conversations/{a}/messages", params=env.params()).status_code == 404
    _restart(env)
    assert env.client.get(f"/api/conversations/{a}/messages", params=env.params()).status_code == 404
    assert {row["id"] for row in env.listing()} == {neighbour}


def test_c10_a_delete_failing_before_its_request_unseals_at_once(env):
    """P1-1: reading the selection fails after A was sealed for checking; nothing was stored."""
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        env.fault(conversation_service, "read_selected", sqlite3.OperationalError("database is locked"))
        with pytest.raises(sqlite3.OperationalError):
            env.client.delete(f"/api/conversations/{a}", params=env.params())
        assert send(chat, "消えなかった会話", a)["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
    assert env.client.delete(f"/api/conversations/{a}", params=env.params()).status_code == 204


def _rows(path, sql: str, *args) -> int:
    with sqlite3.connect(path) as connection:
        return connection.execute(sql, args).fetchone()[0]


@pytest.mark.parametrize("order", ["history_first", "memory_first"])
@pytest.mark.parametrize("outlives", ["requester_left", "retrying", "admitted_before_the_move"])
def test_c10_a_move_refuses_while_an_erasure_can_still_write(env, order, outlives):
    """[613] P1-1: A's erasure outlives its DELETE and is let through between the two SG snapshots of a move."""
    from uuid import uuid4

    from app.services import backups, data_location, data_relocation

    a = env.conv()
    root = db.get_data_root()
    history, memory = (root / db._resolve_path(SG, kind) for kind in ("history", "memory"))
    target = root.parent / f"moved-{uuid4()}"
    env.monkeypatch.setenv("AMADEUS_LOCATION_FILE", str(root.parent / f"location-{uuid4()}.json"))
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        send(chat, "消すべき原文")
        chat.expect("turn.completed", conversation_id=a)
    failing = len(conversation_erasure._HISTORY_RETRY_DELAYS) + 1
    if outlives == "requester_left":
        held = env.gate(conversation_erasure, "_erase_history")
        _cancel_request(env, "DELETE", f"/api/conversations/{a}", held.arrived)
    elif outlives == "admitted_before_the_move":
        env.fault(conversation_erasure, "_erase_history", sqlite3.OperationalError("database is locked"),
                  times=failing)
        held = env.gate(conversation_service, "read_selected")
        deleting = in_thread(env.client.delete, f"/api/conversations/{a}", params=env.params())
        held.wait()
    else:
        env.fault(conversation_erasure, "_erase_history", sqlite3.OperationalError("database is locked"),
                  times=failing)
        response = env.client.delete(f"/api/conversations/{a}", params=env.params())
        assert response.json()["detail"]["code"] == "conversation_erasure_pending"
        held = env.gate(conversation_erasure, "_erase_history")
        held.wait(3 * WAIT)

    real_walk, real_snapshot = data_location.walk_files, backups._snapshot

    def walk(source, **kwargs):
        yield from sorted(real_walk(source, **kwargs), key=lambda item: item[0].as_posix(),
                          reverse=order == "memory_first")

    def snapshot(source, copy, *args, **kwargs):
        result = real_snapshot(source, copy, *args, **kwargs)
        if source in (history, memory) and not held.release.is_set():
            held.open()
            deadline = time.monotonic() + WAIT
            while _rows(memory, "SELECT count(*) FROM conversation_erasure_requests WHERE state='completed'") == 0:
                assert time.monotonic() < deadline, "the erasure never finished"
                time.sleep(0.05)
        return result

    env.monkeypatch.setattr(data_location, "walk_files", walk)
    env.monkeypatch.setattr(backups, "_snapshot", snapshot)
    move = {"path": str(target), "acknowledge_warnings": True}
    if outlives == "admitted_before_the_move":
        moving = in_thread(env.client.post, "/api/data/location/move", json=move)
        deadline = time.monotonic() + WAIT
        while not data_relocation.relocating():
            assert time.monotonic() < deadline, "the move never closed admission"
            time.sleep(0.01)
        held.open()
        response = moving(3 * WAIT)
        assert deleting().json()["detail"]["code"] == "conversation_erasure_pending"
    else:
        response = env.client.post("/api/data/location/move", json=move)
    assert (response.status_code, response.json().get("detail", {}).get("code")) == (409, "conversation_active")
    assert not data_relocation.relocating()
    held.open()
    deadline = time.monotonic() + 3 * WAIT
    while (response := env.client.post("/api/data/location/move", json=move)).status_code == 409:
        assert time.monotonic() < deadline, response.text
        time.sleep(0.1)
    assert response.status_code == 200, response.text
    data_relocation.abort()
    env.client.portal.call(data_relocation.resume_background)
    copied = target / history.relative_to(root)
    assert _rows(copied, "SELECT count(*) FROM messages WHERE conversation_id=?", a) == 0
    assert _rows(target / memory.relative_to(root),
                 "SELECT count(*) FROM conversation_erasure_requests WHERE state='completed'") == 1


def test_c10_cancelling_a_delete_while_turns_leave_unseals_at_once(env):
    from app import models

    a = env.conv()
    held = env.provider.hold("止められる質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "止められる質問")
        assert held.started.wait(5)
        notice = env.gate(models, "save_message", lambda _s, role, *_a, **_k: role == "assistant")
        _cancel_request(env, "DELETE", f"/api/conversations/{a}", notice.arrived)
        notice.open()
        settled = _refused_until_released(chat, a, "待ちを取り消した後の質問")
        assert settled["type"] == "turn.accepted", settled
        chat.expect("turn.completed", conversation_id=a)
    assert "待ちを取り消した後の質問" in [text for role, text in env.history(a) if role == "user"]


def test_c10_an_unknown_request_store_that_never_landed_keeps_the_conversation(env):
    """P1-1: the request insert fails and the read-back fails too; once known missing, A is kept in front."""
    a, b = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "残すべき質問")
        chat.expect("turn.completed", conversation_id=a)
        env.fault(conversation_erasure, "_record_erasure", sqlite3.OperationalError("disk I/O error"))
        env.fault(conversation_erasure, "get_db", sqlite3.OperationalError("database is locked"),
                  lambda _w="steins_gate", kind="history": kind == "memory", skip=2)
        deleted = env.client.delete(f"/api/conversations/{a}", params=env.params())
        assert deleted.status_code == 409
        assert deleted.json()["detail"]["code"] == "conversation_erasure_pending"
        settled = _refused_until_released(chat, a, "消えていない会話")
        assert settled["type"] == "turn.accepted", settled
        chat.expect("turn.completed", conversation_id=a)
        assert send(chat, "ID なしの続き")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
    assert [text for role, text in env.history(a) if role == "user"] == ["残すべき質問", "消えていない会話", "ID なしの続き"]
    assert selected_id(env) == a
    assert b in {row["id"] for row in env.listing()}


def test_c11_a_forget_whose_last_step_fails_is_finished_in_the_background(env):
    """P1-1: history is erased but refreshing the content epoch fails once; someone retries it."""
    from app import models

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "忘れる質問")
        chat.expect("turn.completed", conversation_id=a)
        env.fault(models, "get_conversation_content_epoch", sqlite3.OperationalError("database is locked"))
        forgot = env.client.post(f"/api/conversations/{a}/forget", params=env.params(),
                                 json={"forget_long_term": False})
        assert forgot.status_code == 200, forgot.text
        assert env.history(a) == []
        settled = _refused_until_released(chat, a, "忘れた後の質問")
        assert settled["type"] == "turn.accepted", settled
        chat.expect("turn.completed", conversation_id=a)
    assert [text for role, text in env.history(a) if role == "user"] == ["忘れた後の質問"]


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


@pytest.mark.parametrize("command", ["turn.cancel", "voice.stop"])
def test_d1_a_stale_screen_cannot_stop_a_turn_on_the_other_line(env, command):
    """P1-3: each line has a turn; HTTP moves the front back to beta; the old screen's stop touches neither."""
    beta = env.conv(BETA)
    sg = env.conv()
    beta_reply, sg_reply = env.provider.hold("β の質問"), env.provider.hold("SG の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, beta, worldline=BETA)
        on_beta = send(chat, "β の質問")
        assert beta_reply.started.wait(5)
        chat.send({"type": "worldline.switch", "target_worldline": SG, "conversation_mode": "history",
                   "conversation_id": sg, "request_id": "to-sg"})
        chat.expect("worldline.switched", worldline=SG)
        switch(chat, sg)
        chat.expect("conversation.switched", conversation_id=sg)
        on_sg = send(chat, "SG の質問")
        assert sg_reply.started.wait(5)
        assert http_switch(env, BETA).status_code == 200
        mark = chat.mark()
        chat.send({"type": command})
        refused = chat.expect("error")
        assert refused["code"] == "turn_scope_mismatch" and refused["recoverable"] is True, refused
        assert not [f for f in chat.since(mark) if f["type"] == "status" and f.get("state") in ("cancelled", "voice_stopped")]
        assert not beta_reply.cancelled.is_set() and not sg_reply.cancelled.is_set()
        beta_reply.finish.set()
        sg_reply.finish.set()
        for accepted in (on_beta, on_sg):
            while not ends(chat.frames, accepted["task_id"]):
                chat.next()
            assert ends(chat.frames, accepted["task_id"]) != ["turn.cancelled"]
    assert [role for role, _text in env.history(beta, BETA)] == ["user", "assistant"]
    assert [role for role, _text in env.history(sg)] == ["user", "assistant"]


def test_d2_voice_and_chat_share_only_different_conversations(env):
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


def test_a13_draft_send_behind_a_running_box_is_queued_with_its_conversation(env):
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
    return lambda cid, *_a, **_k: cid == conversation_id


def fail_selection_write(env):
    env.fault(foreground, "get_db", RuntimeError("control write failed"), lambda _w, kind, *_a, **_k: kind == "control")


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
        fail_selection_write(env)
        switch(chat, c)
        chat.expect("conversation.switch_error")
        gate.open()
        started = chat.expect("turn.started", conversation_id=b)
        assert started["turn_id"] == accepted["task_id"]
        chat.expect("turn.completed", conversation_id=b)
        assert send(chat, "次の質問", b)["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=b)
    assert [text for role, text in env.history(b) if role == "user"] == ["B の質問", "次の質問"]


def test_a6_completion_ends_the_task_accepted_before_a_failed_switch(env):
    b, c = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, b)
        gate = env.gate(conversation_service, "require_owned", _runner_read(b), skip=1)
        accepted = send(chat, "B の質問")
        gate.wait()
        fail_selection_write(env)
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
        chat.expect("turn.cancelled", turn_id=accepted["task_id"], reason="failed")
        errors = [f for f in chat.frames if f["type"] == "error" and not str(f.get("code", "")).startswith("send_")]
        assert len(errors) == 1 and errors[0]["recoverable"] is True
        switch(chat, other)
        chat.expect("conversation.switched", conversation_id=other)
        assert send(chat, "他の会話")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=other)
    assert ("user", "B の質問") not in env.history(b)



def test_a11_reply_finished_in_the_background_reaches_the_next_turn(env):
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


def test_a14_a_completion_dropped_by_a_slow_writer_still_ends_the_task_once(env):
    """P1-5: A's turn.completed is queued behind a held status(done); a switch to B lands first."""
    from starlette.websockets import WebSocket

    a, b = env.conv(), env.conv()
    real = WebSocket.send_json
    writer = env.event()
    held_frame = threading.Event()

    async def send_json(self, data, mode="text"):
        if data.get("type") == "status" and data.get("state") == "done" and not held_frame.is_set():
            held_frame.set()
            while not writer.is_set():
                await asyncio.sleep(0.005)
        return await real(self, data, mode)

    env.monkeypatch.setattr(WebSocket, "send_json", send_json)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        accepted = send(chat, "A の質問")
        assert held_frame.wait(WAIT)
        for _ in range(200):
            if [role for role, _text in env.history(a)] == ["user", "assistant"]:
                break
            time.sleep(0.02)
        time.sleep(0.3)
        switch(chat, b)
        for _ in range(200):
            if selected_id(env) == b:
                break
            time.sleep(0.02)
        writer.set()
        chat.expect("conversation.switched", conversation_id=b)
        chat.drain(0.5)
    assert ends(chat.frames, accepted["task_id"]) == ["turn.history_saved"]
    assert [role for role, _text in env.history(a)] == ["user", "assistant"]


def test_a14_a_cancelled_turn_ends_once_after_its_notice_is_stored(env):
    """P1-5: the user row is stored and the provider started; a plain turn.cancel ends the task once."""
    a = env.conv()
    held = env.provider.hold("止める質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        accepted = send(chat, "止める質問")
        assert held.started.wait(WAIT)
        chat.send({"type": "turn.cancel"})
        while not ends(chat.frames, accepted["task_id"]):
            chat.next()
        chat.drain(0.5)
        assert send(chat, "次の質問")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
    assert ends(chat.frames, accepted["task_id"]) == ["turn.history_saved"]
    assert [role for role, _text in env.history(a)][:2] == ["user", "assistant"]


@pytest.mark.parametrize("pause", ["before_completion", "inside_completion"])
def test_a14_a_cancel_after_the_completion_is_queued_still_ends_once(env, pause):
    """[613] P1-3: the writer is held before or inside sending A's turn.completed when turn.cancel arrives."""
    from starlette.websockets import WebSocket

    a = env.conv()
    real = WebSocket.send_json
    writer = env.event()
    held_frame = threading.Event()
    held_type = ("status", "done") if pause == "before_completion" else ("turn.completed", None)

    async def send_json(self, data, mode="text"):
        if (data.get("type"), data.get("state")) == held_type and not held_frame.is_set():
            held_frame.set()
            while not writer.is_set():
                await asyncio.sleep(0.005)
        return await real(self, data, mode)

    env.monkeypatch.setattr(WebSocket, "send_json", send_json)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        accepted = send(chat, "A の質問")
        assert held_frame.wait(WAIT)
        deadline = time.monotonic() + WAIT
        while [role for role, _text in env.history(a)] != ["user", "assistant"]:
            assert time.monotonic() < deadline, "the reply was never stored"
            time.sleep(0.02)
        time.sleep(0.3)
        chat.send({"type": "turn.cancel"})
        deadline = time.monotonic() + WAIT
        while env.client.post("/api/data/backups").status_code == 409:
            assert time.monotonic() < deadline, "the cancelled turn never left the registry"
            time.sleep(0.05)
        writer.set()
        chat.drain(0.8)
    assert ends(chat.frames, accepted["task_id"]) == ["turn.completed"]
    assert [role for role, _text in env.history(a)] == ["user", "assistant"]


@pytest.mark.parametrize("save", ["returns", "raises"])
def test_a14_a_cancel_while_the_user_row_commits_ends_as_saved(env, save):
    """[613] P1-5: A's user row is committed but its save has not reached the processor when turn.cancel arrives."""
    a = env.conv()
    real = models.save_message
    committed = threading.Event()
    release = env.event()

    async def save_message(session_id, role, *args, **kwargs):
        message_id = await real(session_id, role, *args, **kwargs)
        if role == "user" and not committed.is_set():
            committed.set()
            while not release.is_set():
                await asyncio.sleep(0.005)
            if save == "raises":
                raise sqlite3.OperationalError("disk I/O error")
        return message_id

    env.monkeypatch.setattr(models, "save_message", save_message)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        accepted = send(chat, "保存される質問")
        assert committed.wait(WAIT)
        assert [role for role, _text in env.history(a)] == ["user"]
        chat.send({"type": "turn.cancel"})
        time.sleep(0.3)
        release.set()
        deadline = time.monotonic() + WAIT
        while not ends(chat.frames, accepted["task_id"]):
            assert time.monotonic() < deadline, "the task never ended"
            chat.next()
        chat.drain(0.5)
    assert ends(chat.frames, accepted["task_id"]) == ["turn.history_saved"]
    assert [role for role, _text in env.history(a)] == ["user", "assistant"]


@pytest.mark.parametrize("failures", [1, 100])
def test_a14_an_interruption_notice_is_only_reported_saved_once_it_is_stored(env, failures):
    """[613] P1-5: the provider started, turn.cancel arrives and the interruption notice write fails once or keeps failing."""
    a = env.conv()
    held = env.provider.hold("止める質問")
    env.fault(models, "save_message", sqlite3.OperationalError("database is locked"),
              lambda _sid, role, *_a, **_k: role == "assistant", times=failures)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        accepted = send(chat, "止める質問")
        assert held.started.wait(WAIT)
        chat.send({"type": "turn.cancel"})
        deadline = time.monotonic() + 3 * WAIT
        while not ends(chat.frames, accepted["task_id"]):
            assert time.monotonic() < deadline, "the task never ended"
            chat.next(timeout=3 * WAIT)
        chat.drain(0.5)
    assert ends(chat.frames, accepted["task_id"]) == ["turn.history_saved"]
    errors = [f.get("code") for f in chat.frames if f["type"] == "error"]
    if failures == 1:
        assert [role for role, _text in env.history(a)] == ["user", "assistant"]
        assert errors == []
    else:
        assert [role for role, _text in env.history(a)] == ["user"]
        assert errors == ["turn_failed"]


@pytest.mark.parametrize("failure", ["prepare_read", "erasure_cursor", "user_row", "delete_read"])
def test_a10_a_queued_line_that_fails_before_its_row_is_stored_is_offered_back(env, failure):
    """[613] P1-4: A runs, B's long line waits behind it in the same box, then one read or write for B fails."""
    from app.services.turn_pipeline import processor

    a, b = env.conv(), env.conv()
    line = "長いメッセージ" * 40
    held = env.provider.hold("A の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        send(chat, "A の質問")
        assert held.started.wait(WAIT)
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        accepted = send(chat, line)
        assert accepted["queued"] is True
        if failure == "prepare_read":
            env.fault(conversation_service, "require_owned", sqlite3.OperationalError("disk I/O error"),
                      _runner_read(b), skip=1)
        elif failure == "erasure_cursor":
            env.fault(processor, "history_erasure_cursor", sqlite3.OperationalError("disk I/O error"),
                      lambda _wl, _sid, cid, *_a, **_k: cid == b)
        elif failure == "user_row":
            env.fault(models, "save_message", sqlite3.OperationalError("disk I/O error"),
                      lambda _sid, role, *_a, **k: role == "user" and k.get("conversation_id") == b)
        else:
            env.fault(conversation_service, "read_selected", sqlite3.OperationalError("database is locked"))
            with pytest.raises(sqlite3.OperationalError):
                env.client.delete(f"/api/conversations/{b}", params=env.params())
        held.finish.set()
        deadline = time.monotonic() + 2 * WAIT
        while not ends(chat.frames, accepted["task_id"]):
            assert time.monotonic() < deadline, "B's task never ended"
            chat.next()
        chat.drain(0.5)
    ending = [f for f in chat.frames if f.get("turn_id") == accepted["task_id"]
              and f["type"] in ("turn.completed", "turn.history_saved", "turn.cancelled")]
    if failure == "delete_read":
        assert [f["type"] for f in ending] == ["turn.completed"]
        assert line in [text for role, text in env.history(b) if role == "user"]
    else:
        assert [(f["type"], f.get("reason")) for f in ending] == [("turn.cancelled", "failed")]
        assert env.history(b) == []


def test_a16_writer_failure_does_not_hang_the_turn_or_its_conversation(env):
    """A16: the writer dies on one frame only once the completion is queued behind it."""
    _writer_fails_behind_a_queued_completion(env)


def test_a16_a_completion_that_never_reaches_the_queue_fails_the_check(env):
    from app.services.chat_turn_queue import ChatTurn

    real_put = ChatTurn.put
    dropped = {"done": False}

    async def put(self, message):
        if message[1]["type"] == "turn.completed" and not dropped["done"]:
            dropped["done"] = True
            return False
        return await real_put(self, message)

    env.monkeypatch.setattr(ChatTurn, "put", put)
    with pytest.raises(AssertionError, match="never queued its completion"):
        _writer_fails_behind_a_queued_completion(env)
    assert dropped["done"]


def _writer_fails_behind_a_queued_completion(env) -> None:
    from starlette.websockets import WebSocket

    a = env.conv()
    real_send, real_insert = WebSocket.send_json, asyncio.Queue.put_nowait
    broken = {"done": False}
    queued_completions: list[str] = []
    completion_queued = threading.Event()

    async def send_json(self, data, mode="text"):
        if data.get("type") == "segment.ready" and not broken["done"]:
            broken["done"] = True
            deadline = time.monotonic() + WAIT
            while not completion_queued.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            raise RuntimeError("transport failed")
        return await real_send(self, data, mode)

    def put_nowait(self, item):
        real_insert(self, item)
        frame = item[1] if isinstance(item, tuple) and len(item) > 1 else None
        if isinstance(frame, dict) and frame.get("type") == "turn.completed":
            queued_completions.append(frame.get("turn_id"))
            completion_queued.set()

    env.monkeypatch.setattr(WebSocket, "send_json", send_json)
    env.monkeypatch.setattr(asyncio.Queue, "put_nowait", put_nowait)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        accepted = send(chat, "壊れる送信")
        assert completion_queued.wait(WAIT), "the turn never queued its completion"
        assert queued_completions == [accepted["task_id"]]
        assert "turn.completed" not in [f["type"] for f in chat.drain(0.5)]
        assert broken["done"]
        assert [role for role, _ in env.history(a)] == ["user", "assistant"]
        with ExitStack() as later:
            fresh = env.chat(later)
            auth(fresh, a)
            rows = env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json()
            truncated = truncate(env, a, rows)
            assert truncated.status_code == 200, truncated.text
            assert send(fresh, "新しい接続で送る")["type"] == "turn.accepted"
            fresh.expect("turn.completed", conversation_id=a)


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
        expected = {"delete": 204, "forget": 200, "truncate": 409}[action]
        assert response.status_code == expected, response.text
        if action == "truncate":
            assert response.json()["detail"]["code"] == "conversation_busy"
        gate.open()
        chat.expect("conversation.switched", conversation_id=b)
        spoken.finish.set()
        voice.drain(0.5)
    if action == "delete":
        assert env.client.get(f"/api/conversations/{a}/messages", params=env.params()).status_code == 404
    elif action == "forget":
        assert env.history(a) == []
    else:
        assert env.history(a)[0] == ("user", "音声の質問")


def test_c7_deleting_a_background_worldline_conversation_does_not_block_the_front(env):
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
    with ExitStack() as stack:
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        voice.expect("status", dsk="idle")
    spoken = [row for row in env.listing() if env.history(row["id"])[:1] == [("user", "音声の質問")]]
    assert len(spoken) == 1 and spoken[0]["is_selected"] is False


@pytest.mark.parametrize("ending", ["withdraw", "missing", "disconnect", "cancel", "created", "attached"])
def test_c14_a_removed_queued_turn_releases_its_conversation(env, ending):
    """C14: D waits behind A in one box; however D leaves, its conversation is free again: voice can
    speak there, it can be truncated, a backup is taken and a move drains and copies the data."""
    from uuid import uuid4

    from app.services import conversation_slots, data_relocation

    a, d = env.conv(), env.conv()
    held = env.provider.hold("A の質問")
    root = db.get_data_root()
    env.monkeypatch.setenv("AMADEUS_LOCATION_FILE", str(root.parent / f"location-{uuid4()}.json"))
    if ending == "created":
        from app.services.turn_pipeline import processor

        created = env.gate(processor, "process_queued_turn", lambda state, *_a, **_k: state.conversation_id == d)
    if ending == "attached":
        real_attach = conversation_slots.SlotEntry.attach

        def attach(entry, task):
            real_attach(entry, task)
            if entry.kind == "chat" and entry.slot.key[2] == d:
                task.cancel()

        env.monkeypatch.setattr(conversation_slots.SlotEntry, "attach", attach)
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
        elif ending == "created":
            held.finish.set()
            created.wait()
            chat.send({"type": "turn.cancel"})
        elif ending in ("missing", "attached"):
            held.finish.set()
        if ending != "disconnect":
            reason = {"withdraw": "withdrawn", "missing": "failed", "cancel": "stopped", "created": "stopped",
                      "attached": "stopped"}[ending]
            chat.expect("turn.cancelled", turn_id=queued["task_id"], reason=reason)
            assert "turn.started" not in turn_frames(chat.frames, queued["task_id"])
    held.finish.set()
    with ExitStack() as stack:
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        voice.expect("turn.completed")
    rows = env.client.get(f"/api/conversations/{d}/messages", params=env.params()).json()
    truncated = truncate(env, d, rows)
    assert truncated.status_code == 200, truncated.text
    assert users(env, d) == []
    deadline = time.monotonic() + WAIT
    while (backup := env.client.post("/api/data/backups")).status_code == 409 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert backup.status_code == 200, backup.text
    target = root.parent / f"moved-{uuid4()}"
    moved = env.client.post("/api/data/location/move", json={"path": str(target), "acknowledge_warnings": True})
    assert moved.status_code == 200, moved.text
    data_relocation.abort()
    env.client.portal.call(data_relocation.resume_background)
    moved_history = target / "worldlines" / "sg" / "history.sqlite3"
    with sqlite3.connect(f"{moved_history.as_uri()}?mode=ro", uri=True) as copied:
        conversations = {row[0] for row in copied.execute("SELECT id FROM conversations")}
        counts = dict(copied.execute("SELECT conversation_id, COUNT(*) FROM messages GROUP BY conversation_id"))
    assert {a, d} <= conversations
    assert counts.get(a) == 2
    assert d not in counts


def test_c14_a_queued_turn_dropped_by_a_delete_is_ended_as_erased(env):
    a, d = env.conv(), env.conv()
    held = env.provider.hold("A の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        send(chat, "A の質問")
        assert held.started.wait(5)
        switch(chat, d)
        chat.expect("conversation.switched", conversation_id=d)
        queued = send(chat, "D の質問")
        assert queued["queued"] is True
        deleted = env.client.delete(f"/api/conversations/{d}", params=env.params())
        assert deleted.status_code == 204, deleted.text
        chat.expect("turn.cancelled", turn_id=queued["task_id"], reason="erased")
        held.finish.set()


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
        done = truncate(env, a, rows)
        assert done.status_code == 200, done.text


def test_c15_frames_queued_before_a_forget_are_not_delivered_after_it(env):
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


@pytest.mark.parametrize("action", ["forget", "truncate"])
def test_c15_a_reused_voice_connection_never_replays_frames_from_before_a_clear(env, action):
    from app.routers import voice_ws

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        writer = env.gate(voice_ws, "_send_voice_payload", lambda _ws, payload: payload.get("type") == "turn.started")
        voice_commit(voice)
        writer.wait()
        for _ in range(200):
            if [role for role, _text in env.history(a)] == ["user", "assistant"]:
                break
            time.sleep(0.02)
        if action == "forget":
            cleared = env.client.post(f"/api/conversations/{a}/forget", params=env.params(),
                                      json={"forget_long_term": False})
        else:
            cleared = truncate(env, a, env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json())
        assert cleared.status_code == 200, cleared.text
        assert env.history(a) == []
        second = env.provider.hold("音声の質問")
        voice_commit(voice)
        assert second.started.wait(WAIT)
        mark = voice.mark()
        writer.open()
        first = voice.expect("turn.started")
        frame = voice.next()
        while not (frame["type"] == "turn.started" and frame.get("turn_id") != first["turn_id"]):
            frame = voice.next()
        between = [f for f in voice.since(mark) if f is not first and f is not frame]
        assert [f["type"] for f in between if f.get("turn_id") == first["turn_id"] or f["type"] == "<binary>"] == []
        second.finish.set()
        voice.expect("turn.completed", turn_id=frame["turn_id"])
    assert [role for role, _text in env.history(a)] == ["user", "assistant"]


def _erase_through_a_conflict(env, cid: str, action: str) -> None:
    rows = env.client.get(f"/api/conversations/{cid}/messages", params=env.params()).json()
    env.fault(conversation_erasure, "_erase_history", sqlite3.OperationalError("database is locked"),
              times=len(conversation_erasure._HISTORY_RETRY_DELAYS) + 1)
    for _ in range(200):
        if action == "forget":
            response = env.client.post(f"/api/conversations/{cid}/forget", params=env.params(),
                                       json={"forget_long_term": False})
        elif action == "delete":
            response = env.client.delete(f"/api/conversations/{cid}", params=env.params())
        else:
            response = truncate(env, cid, rows)
        if response.status_code != 409 or response.json()["detail"]["code"] != "conversation_busy":
            break
        time.sleep(0.05)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "conversation_erasure_pending"
    for _ in range(400):
        if not conversation_erasure.settles_pending():
            break
        time.sleep(0.05)
    else:
        pytest.fail("the erasure was never finished in the background")
    if action == "delete":
        assert env.client.get(f"/api/conversations/{cid}/messages", params=env.params()).status_code == 404
    else:
        assert env.history(cid) == []


@pytest.mark.parametrize("action", ["forget", "delete"])
def test_c15_chat_frames_from_before_an_erasure_finished_in_the_background_are_not_delivered(env, action):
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
        auth(chat, a, tts=False)
        accepted = send(chat, "後で消える質問")
        assert held_frame.wait(WAIT)
        for _ in range(200):
            if [role for role, _text in env.history(a)] == ["user", "assistant"]:
                break
            time.sleep(0.02)
        _erase_through_a_conflict(env, a, action)
        writer.set()
        frames = chat.drain(1.0)
    leaked = [f["type"] for f in frames if f.get("turn_id") == accepted["task_id"]
              and f["type"] in ("segment.ready", "segment.audio", "turn.completed")]
    assert leaked == []


@pytest.mark.parametrize("action", ["forget", "delete", "truncate"])
def test_c15_voice_frames_from_before_an_erasure_finished_in_the_background_are_not_delivered(env, action):
    from app.routers import voice_ws

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        writer = env.gate(voice_ws, "_send_voice_payload", lambda _ws, payload: payload.get("type") == "turn.started")
        voice_commit(voice)
        writer.wait()
        for _ in range(200):
            if [role for role, _text in env.history(a)] == ["user", "assistant"]:
                break
            time.sleep(0.02)
        _erase_through_a_conflict(env, a, action)
        writer.open()
        first = voice.expect("turn.started")
        frames = voice.drain(1.0)
    leaked = [f["type"] for f in frames if f.get("turn_id") == first["turn_id"] or f["type"] == "<binary>"]
    assert leaked == []


def _settled_in_the_background() -> None:
    for _ in range(400):
        if not conversation_erasure.settles_pending():
            return
        time.sleep(0.05)
    pytest.fail("the erasure was never finished in the background")


def _erasure_requests() -> list[tuple[str, str]]:
    memory = db.get_data_root() / "worldlines" / "sg" / "memory.sqlite3"
    with sqlite3.connect(f"{memory.as_uri()}?mode=ro", uri=True) as stored:
        return stored.execute("SELECT action, state FROM conversation_erasure_requests ORDER BY created_at").fetchall()


def _forget_leaving_its_cleanup(env, cid: str, *, failures: int = 1) -> None:
    env.fault(conversation_erasure, "remove_truncated_audio", RuntimeError("audio cleanup failed"), times=failures)
    forgot = env.client.post(f"/api/conversations/{cid}/forget", params=env.params(), json={"forget_long_term": False})
    assert forgot.status_code == 200, forgot.text
    assert env.history(cid) == []
    assert _erasure_requests() == [("forget", "pending")]


def _answered(chat: Peer, cid: str, text: str) -> dict:
    for _ in range(200):
        accepted = send(chat, text, cid)
        if accepted["type"] == "turn.accepted":
            chat.expect("turn.completed", turn_id=accepted["task_id"])
            return accepted
        assert accepted.get("code") == "send_conversation_busy", accepted
        time.sleep(0.05)
    pytest.fail("the conversation stayed busy")


def _history_step_fails(env) -> None:
    env.fault(conversation_erasure, "_erase_history", sqlite3.OperationalError("database is locked"),
              times=len(conversation_erasure._HISTORY_RETRY_DELAYS) + 1)


def test_c15_an_older_cleanup_resumed_by_a_truncate_keeps_the_voice_turn_it_retains(env):
    """[626] P1-1: a truncate of M fails while it resumes the cleanup of an earlier forget; V is kept."""
    from app.routers import voice_ws

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        _answered(chat, a, "忘れる質問")
        _forget_leaving_its_cleanup(env, a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        writer = env.gate(voice_ws, "_send_voice_payload", lambda _ws, payload: payload.get("type") == "turn.started")
        voice_commit(voice)
        writer.wait()
        for _ in range(200):
            if [role for role, _text in env.history(a)] == ["user", "assistant"]:
                break
            time.sleep(0.02)
        _answered(chat, a, "切られる質問")
        kept = env.history(a)
        rows = env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json()
        assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
        _history_step_fails(env)
        truncated = truncate(env, a, rows[2:])
        assert truncated.status_code == 409, truncated.text
        assert truncated.json()["detail"]["code"] == "conversation_erasure_pending"
        _settled_in_the_background()
        assert env.history(a) == kept
        assert _erasure_requests() == [("forget", "completed")]
        mark = voice.mark()
        writer.open()
        first = voice.expect("turn.started")
        voice.expect("turn.completed", turn_id=first["turn_id"])
        kinds = [frame["type"] for frame in voice.since(mark) if frame.get("turn_id") == first["turn_id"]]
    assert {"segment.ready", "segment.audio", "turn.completed"} <= set(kinds)


def test_c15_two_committed_erasures_move_the_delivery_mark_twice(env):
    """[626] P1-1: the second forget is stored, fails in history and resumes the first one's cleanup with it."""
    from app.services.conversation_slots import registry

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        _answered(chat, a, "一度目に忘れる質問")
        _forget_leaving_its_cleanup(env, a, failures=2)
        _answered(chat, a, "二度目に忘れる質問")
        env.fault(conversation_erasure, "_erase_history", sqlite3.OperationalError("database is locked"),
                  skip=1, times=len(conversation_erasure._HISTORY_RETRY_DELAYS) + 1)
        forgot = env.client.post(f"/api/conversations/{a}/forget", params=env.params(),
                                 json={"forget_long_term": False})
        assert forgot.status_code == 409, forgot.text
        assert forgot.json()["detail"]["code"] == "conversation_erasure_pending"
        _settled_in_the_background()
        assert env.history(a) == []
        assert _erasure_requests() == [("forget", "completed"), ("forget", "completed")]
        assert registry.erasures(SG, env.owner, a) == 2


def test_c15_a_forget_whose_history_commit_lands_before_its_error_still_drops_older_frames(env):
    """[626] P1-1: the retry finds its own request already committed and must still invalidate once."""
    from app.routers import voice_ws

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        writer = env.gate(voice_ws, "_send_voice_payload", lambda _ws, payload: payload.get("type") == "turn.started")
        voice_commit(voice)
        writer.wait()
        for _ in range(200):
            if [role for role, _text in env.history(a)] == ["user", "assistant"]:
                break
            time.sleep(0.02)
        env.fault(conversation_erasure, "_erase_history", sqlite3.OperationalError("database is locked"), after=True)
        for _ in range(200):
            forgot = env.client.post(f"/api/conversations/{a}/forget", params=env.params(),
                                     json={"forget_long_term": False})
            if forgot.status_code != 409 or forgot.json()["detail"]["code"] != "conversation_busy":
                break
            time.sleep(0.05)
        assert forgot.status_code == 200, forgot.text
        assert env.history(a) == []
        writer.open()
        first = voice.expect("turn.started")
        frames = voice.drain(1.0)
    assert [f["type"] for f in frames if f.get("turn_id") == first["turn_id"] or f["type"] == "<binary>"] == []


def test_c15_chat_frames_from_before_a_truncate_finished_in_the_background_are_not_delivered(env):
    """[626] P2-2: truncate is refused as busy, the turn is cancelled with its completion still queued, then
    the truncate answers erasure pending and finishes in the background."""
    from starlette.websockets import WebSocket

    a = env.conv()
    real_send, real_insert = WebSocket.send_json, asyncio.Queue.put_nowait
    writer = env.event()
    held_frame = threading.Event()
    queued_completions: list[str] = []

    async def send_json(self, data, mode="text"):
        if data.get("type") == "turn.started" and not held_frame.is_set():
            held_frame.set()
            while not writer.is_set():
                await asyncio.sleep(0.005)
        return await real_send(self, data, mode)

    def put_nowait(self, item):
        real_insert(self, item)
        frame = item[1] if isinstance(item, tuple) and len(item) > 1 else None
        if isinstance(frame, dict) and frame.get("type") == "turn.completed":
            queued_completions.append(frame.get("turn_id"))

    env.monkeypatch.setattr(WebSocket, "send_json", send_json)
    env.monkeypatch.setattr(asyncio.Queue, "put_nowait", put_nowait)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a, tts=False)
        accepted = send(chat, "後で切られる質問")
        assert held_frame.wait(WAIT)
        deadline = time.monotonic() + WAIT
        while accepted["task_id"] not in queued_completions:
            assert time.monotonic() < deadline, "the turn never queued its completion"
            time.sleep(0.02)
        rows = env.client.get(f"/api/conversations/{a}/messages", params=env.params()).json()
        assert [row["role"] for row in rows] == ["user", "assistant"]
        body = {"from_message_id": rows[0]["id"], "expected_last_message_id": rows[-1]["id"]}
        busy = env.client.post(f"/api/conversations/{a}/truncate", params=env.params(), json=body)
        assert busy.status_code == 409, busy.text
        assert busy.json()["detail"]["code"] == "conversation_busy"
        chat.send({"type": "turn.cancel"})
        _history_step_fails(env)
        truncated = truncate(env, a, rows)
        assert truncated.status_code == 409, truncated.text
        assert truncated.json()["detail"]["code"] == "conversation_erasure_pending"
        _settled_in_the_background()
        assert env.history(a) == []
        writer.set()
        frames = chat.drain(1.0)
    leaked = [f["type"] for f in frames if f.get("turn_id") == accepted["task_id"]
              and f["type"] in ("segment.ready", "segment.audio", "turn.completed")]
    assert leaked == []


def test_c10_a_delete_that_never_ran_leaves_its_conversation_in_front(env):
    """[626] P2-1: DELETE fails while it resumes an earlier forget's cleanup; only that cleanup finishes."""
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        _answered(chat, a, "忘れる質問")
        _forget_leaving_its_cleanup(env, a)
        _answered(chat, a, "残る質問")
        kept = env.history(a)
        _history_step_fails(env)
        deleted = env.client.delete(f"/api/conversations/{a}", params=env.params())
        assert deleted.status_code == 409, deleted.text
        assert deleted.json()["detail"]["code"] == "conversation_erasure_pending"
        _settled_in_the_background()
        assert env.history(a) == kept
        assert _erasure_requests() == [("forget", "completed")]
        assert selected_id(env) == a
        _answered(chat, a, "削除されなかった会話")
    assert users(env, a) == ["残る質問", "削除されなかった会話"]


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
        gate = env.gate(type(voice_ws.speech_service), "transcribe_pcm")
        voice_commit(voice)
        gate.wait()
        forgot = env.client.post(f"/api/conversations/{a}/forget", params=env.params(),
                                 json={"forget_long_term": False})
        assert forgot.status_code == 200
        gate.open()
        voice.expect("voice.discarded", reason="context_changed")
        assert env.history(a) == []

        gate = env.gate(type(voice_ws.speech_service), "transcribe_pcm")
        voice_commit(voice)
        gate.wait()
        replacement = env.voice(stack)
        replacement.send({"type": "auth"})
        replacement.expect("voice.ready")
        gate.open()
        voice.drain(0.5)
        assert env.history(a) == []

        first = env.gate(type(voice_ws.speech_service), "transcribe_pcm")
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


def selected_id(env, worldline: str = SG) -> str | None:
    return next((row["id"] for row in env.listing(worldline) if row["is_selected"]), None)


def stored(env) -> dict:
    response = env.client.get("/api/worldline/current", params={"session_id": env.owner})
    assert response.status_code == 200, response.text
    return response.json()


def http_switch(env, worldline: str):
    return env.client.post("/api/worldline/switch", json={"session_id": env.owner, "worldline": worldline})


def in_thread(call, *args, **kwargs):
    result = {}

    def run():
        try:
            result["value"] = call(*args, **kwargs)
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def join(timeout: float = WAIT):
        thread.join(timeout)
        assert not thread.is_alive(), "the call did not finish in time"
        if "error" in result:
            raise result["error"]
        return result["value"]

    join.thread = thread
    return join


def switch_line(peer: Peer, worldline: str, mode: str = "draft") -> None:
    peer.send({"type": "worldline.switch", "target_worldline": worldline, "conversation_mode": mode,
               "request_id": f"{worldline}-{mode}"})


def users(env, cid: str, worldline: str = SG) -> list[str]:
    return [text for role, text in env.history(cid, worldline) if role == "user"]


def ends(frames: list[dict], turn_id: str) -> list[str]:
    return [t for t in turn_frames(frames, turn_id) if t in ("turn.completed", "turn.history_saved", "turn.cancelled")]


def hold_control_lock(seconds: float):
    connection = sqlite3.connect(db.get_data_root() / "control.sqlite3", timeout=1, check_same_thread=False)
    connection.execute("BEGIN IMMEDIATE")
    timer = threading.Timer(seconds, lambda: (connection.rollback(), connection.close()))
    timer.start()
    return timer


def test_a1_turn_without_a_ticket_that_starts_after_the_next_switch_stays_in_the_background(env):
    a, b, c = env.conv(identity_mode="self"), env.conv(), env.conv()
    held = env.provider.hold("A の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        assert send(chat, "A の質問")["type"] == "turn.accepted"
        assert held.started.wait(WAIT)
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        gate = env.gate(conversation_service, "require_owned", _runner_read(b), skip=1)
        accepted = send(chat, "B の質問")
        assert accepted["queued"] is False
        gate.wait()
        switch(chat, c)
        chat.expect("conversation.switched", conversation_id=c)
        gate.open()
        chat.expect("turn.history_saved", turn_id=accepted["task_id"])
        assert turn_frames(chat.frames, accepted["task_id"]) == ["turn.history_saved"]
        assert env.tts.await_count == 0
    assert [role for role, _ in env.history(b)] == ["user", "assistant"]


def test_a2_queued_turn_that_starts_while_the_switch_prepares_loses_the_front_at_commit(env):
    b, c = env.conv(), env.conv()
    first, second = env.provider.hold("D の質問"), env.provider.hold("B の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, b)
        assert send(chat, "D の質問")["type"] == "turn.accepted"
        assert first.started.wait(WAIT)
        queued = send(chat, "B の質問")
        assert queued["queued"] is True
        gate = env.gate(conversation_service, "require_owned", _runner_read(c))
        switch(chat, c)
        gate.wait()
        first.finish.set()
        assert second.started.wait(WAIT)
        gate.open()
        switched = chat.expect("conversation.switched", conversation_id=c)
        after = chat.mark()
        second.finish.set()
        chat.expect("turn.history_saved", turn_id=queued["task_id"])
        late = [f["type"] for f in chat.since(after) if f.get("turn_id") == queued["task_id"]]
        assert late == ["turn.history_saved"]
        assert switched["generation"] > 0
    assert users(env, b) == ["D の質問", "B の質問"]


@pytest.mark.parametrize("release", ["before_finalize", "after_finalize"])
def test_a3_reply_released_around_the_switch_finalize_is_not_delivered(env, release):
    from app.routers import chat_ws

    b, c = env.conv(), env.conv()
    held = env.provider.hold("B の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, b)
        accepted = send(chat, "B の質問")
        chat.expect("turn.started", turn_id=accepted["task_id"])
        assert held.started.wait(WAIT)
        gate = env.gate(chat_ws, "settle_change")
        switch(chat, c)
        chat.expect("conversation.switched", conversation_id=c)
        gate.wait()
        if release == "after_finalize":
            gate.open()
            assert gate.passed.wait(WAIT)
        voices = env.tts.await_count
        held.finish.set()
        chat.expect("turn.history_saved", turn_id=accepted["task_id"])
        gate.open()
        assert turn_frames(chat.frames, accepted["task_id"]) == ["turn.started", "turn.history_saved"]
        assert env.tts.await_count == voices
    assert users(env, b) == ["B の質問"]


def test_a5_failed_switch_after_the_turn_started_keeps_it_in_front(env):
    b, c = env.conv(), env.conv()
    held = env.provider.hold("B の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, b)
        accepted = send(chat, "B の質問")
        assert held.started.wait(WAIT)
        fail_selection_write(env)
        switch(chat, c)
        chat.expect("conversation.switch_error")
        held.finish.set()
        completed = chat.expect("turn.completed", conversation_id=b)
        assert completed["turn_id"] == accepted["task_id"]
    assert env.tts.await_count > 0


def test_a12_every_send_settles_once_in_order_and_other_errors_never_use_send_codes(env):
    """A12: a persona reset's error before a send, and a failed preparation between two sends."""
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        chat.send({"type": "config_update", "system_prompt": "新しい人格の設定"})
        chat.send({"type": "chat.send", "content": "人格変更後の質問"})
        chat.expect("turn.completed", conversation_id=a)
        chat.drain(0.5)
        env.fault(conversation_service, "require_owned", RuntimeError("read failed"), _runner_read(a), skip=1)
        preparing = env.gate(conversation_service, "require_owned", _runner_read(a), skip=1)
        chat.send({"type": "chat.send", "content": "一つ目"})
        preparing.wait()
        chat.send({"type": "chat.send", "content": "二つ目"})
        assert [f["type"] for f in chat.drain(0.3)] == ["turn.accepted"]
        preparing.open()
        chat.expect("turn.completed", conversation_id=a)
    frames = chat.frames
    settled = [f for f in frames if f["type"] == "turn.accepted"
               or (f["type"] == "error" and str(f.get("code", "")).startswith("send_"))]
    assert [f["type"] for f in settled] == ["turn.accepted"] * 3
    persona, one, two = (f["task_id"] for f in settled)

    def at(test) -> int:
        return next(i for i, frame in enumerate(frames) if test(frame))

    assert at(lambda f: f.get("code") == "turn_interrupted") < at(lambda f: f.get("task_id") == persona)
    assert (at(lambda f: f.get("task_id") == one) < at(lambda f: f.get("code") == "turn_failed")
            < at(lambda f: f["type"] == "turn.cancelled" and f["turn_id"] == one))
    assert (at(lambda f: f["type"] == "turn.cancelled" and f["turn_id"] == one)
            < at(lambda f: f.get("task_id") == two))
    assert [ends(frames, task) for task in (persona, one, two)] == [
        ["turn.completed"], ["turn.cancelled"], ["turn.completed"],
    ]
    assert users(env, a) == ["人格変更後の質問", "二つ目"]


def _history_read(cid: str):
    return lambda *_a, **kwargs: kwargs.get("conversation_id") == cid


@pytest.mark.parametrize("explicit_first", [True, False])
@pytest.mark.parametrize("order", ["auth_first", "switch_first"])
def test_b1_auth_and_an_old_switch_are_serialized(env, order, explicit_first):
    """B1: a new auth and the old connection's switch never interleave; sends land where the new one confirmed."""
    from app import models

    a, b, c = env.conv(), env.conv(), env.conv(identity_mode="self")
    with ExitStack() as stack:
        old = env.chat(stack)
        auth(old, a)
        new = env.chat(stack)
        held = c if order == "auth_first" else b
        gate = env.gate(models, "get_recent_messages", _history_read(held))
        if order == "auth_first":
            new.send({"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_id": c,
                      "conversation_mode": "history", "worldline": SG})
            gate.wait()
            switch(old, b)
            assert not [f for f in old.drain(0.3) if f["type"].startswith("conversation.switch")]
            gate.open()
            new.expect("session.ready", conversation_id=c)
            assert old.next() == {"type": "<closed>", "code": LEASE_LOST}
        else:
            switch(old, b)
            gate.wait()
            new.send({"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_id": c,
                      "conversation_mode": "history", "worldline": SG})
            assert not [f for f in new.drain(0.3) if f["type"] == "session.ready"]
            gate.open()
            old.expect("conversation.switched", conversation_id=b)
            new.expect("session.ready", conversation_id=c)
        first = send(new, "C への一通目", c if explicit_first else None)
        assert first["type"] == "turn.accepted"
        new.expect("turn.completed", conversation_id=c)
        second = send(new, "C への二通目", None if explicit_first else c)
        assert second["type"] == "turn.accepted"
        new.expect("turn.completed", conversation_id=c)
    assert selected_id(env) == c
    assert users(env, c) == ["C への一通目", "C への二通目"]
    assert users(env, b) == []
    for accepted in (first, second):
        assert "segment.audio" in turn_frames(new.frames, accepted["task_id"])


@pytest.mark.parametrize("same_target", [True, False])
def test_b2_auth_waits_for_a_held_switch_then_its_first_turn_runs_in_front(env, same_target):
    from app import models

    a, b = env.conv(), env.conv()
    with ExitStack() as stack:
        old = env.chat(stack)
        auth(old, a)
        gate = env.gate(models, "get_recent_messages", _history_read(b))
        switch(old, b)
        gate.wait()
        new = env.chat(stack)
        target = b if same_target else a
        new.send({"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_id": target,
                  "conversation_mode": "history", "worldline": SG, "enable_tts": True})
        assert not [f for f in new.drain(0.3) if f["type"] == "session.ready"]
        gate.open()
        new.expect("session.ready", conversation_id=target)
        accepted = send(new, "新しい接続の一通目")
        assert accepted["type"] == "turn.accepted"
        new.expect("turn.completed", conversation_id=target)
        assert "turn.started" in turn_frames(new.frames, accepted["task_id"])
        assert env.tts.await_count > 0
        assert send(new, "二通目")["type"] == "turn.accepted"
        new.expect("turn.completed", conversation_id=target)


def test_b3_an_old_switch_finishing_after_a_new_auth_touches_nothing_of_the_new_owner(env):
    """B3: the old worldline switch committed and waits in its finalize while a new connection claims."""
    from app.routers import chat_ws

    a = env.conv()
    beta = env.conv(BETA)
    with ExitStack() as stack:
        old = env.chat(stack)
        auth(old, a)
        gate = env.gate(chat_ws, "settle_change")
        switch_line(old, BETA, "history")
        gate.wait()
        new = env.chat(stack)
        ready = auth(new, a)
        assert ready["conversation_id"] == a
        held = env.provider.hold("新しい接続の質問")
        accepted = send(new, "新しい接続の質問")
        assert held.started.wait(WAIT)
        gate.open()
        assert gate.passed.wait(WAIT)
        held.finish.set()
        new.expect("turn.completed", turn_id=accepted["task_id"])
        assert new.close_code is None
        assert send(new, "もう一通")["type"] == "turn.accepted"
        new.expect("turn.completed", conversation_id=a)
    assert users(env, a) == ["新しい接続の質問", "もう一通"]
    assert users(env, beta, BETA) == []


def test_b3_a_late_auth_finish_leaves_a_newer_owners_turn_alone(env):
    """P1-2: connection 2 waits to close connection 1 while connection 3 claims C and starts a turn."""
    from app.services.session_manager import session_coordinator

    a, b, c = env.conv(), env.conv(), env.conv()
    models_before = {row["id"]: (row["provider_id"], row["model_id"]) for row in env.listing()}
    with ExitStack() as stack:
        first = env.chat(stack)
        auth(first, a)
        closing = env.gate(type(session_coordinator), "close_replaced", lambda _self, _sid, old: bool(old))
        second = env.chat(stack)
        in_thread(auth, second, b)
        closing.wait()
        third = env.chat(stack)
        auth(third, c)
        held = env.provider.hold("三番目の質問")
        accepted = send(third, "三番目の質問")
        assert held.started.wait(WAIT)
        closing.open()
        assert closing.passed.wait(WAIT)
        time.sleep(0.3)
        held.finish.set()
        third.expect("turn.completed", turn_id=accepted["task_id"])
        assert "turn.cancelled" not in turn_frames(third.frames, accepted["task_id"])
        assert third.close_code is None
        again = send(third, "続けて")
        assert again["type"] == "turn.accepted" and again["conversation_id"] == c, again
        third.expect("turn.completed", conversation_id=c)
    assert [role for role, _text in env.history(c)] == ["user", "assistant", "user", "assistant"]
    assert users(env, c) == ["三番目の質問", "続けて"]
    assert {row["id"]: (row["provider_id"], row["model_id"]) for row in env.listing()} == models_before


@pytest.mark.parametrize("start", ["draft", "history"])
def test_b4_send_without_id_after_an_http_switch_is_refused(env, start):
    a = env.conv()
    beta = env.conv(BETA)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a if start == "history" else None)
        env.client.get("/api/conversations", params=env.params(BETA))
        assert http_switch(env, BETA).status_code == 200
        refused = send(chat, "どこに行く？")
        assert refused.get("code") == "send_conversation_mismatch"
    assert users(env, beta, BETA) == []
    if start == "history":
        assert users(env, a) == []


@pytest.mark.parametrize("entry", ["ws", "config_update", "http"])
def test_b6_failed_worldline_switch_changes_nothing(env, entry):
    a = env.conv()
    env.conv(BETA)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        before = stored(env)
        fail_selection_write(env)
        if entry == "ws":
            switch_line(chat, BETA, "history")
            chat.expect("worldline.switch_error")
        elif entry == "config_update":
            chat.send({"type": "config_update", "worldline": BETA})
            chat.expect("error")
        else:
            assert http_switch(env, BETA).status_code == 409
        assert stored(env) == before
        assert selected_id(env) == a
        assert send(chat, "まだ SG よ", a)["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
    assert users(env, a) == ["まだ SG よ"]


def test_b6_failed_catalog_probe_at_auth_changes_nothing(env):
    from app.routers import providers
    from app.services.model_catalog import ModelUnavailableError

    a = env.conv()
    before = stored(env)
    env.fault(providers, "snapshot_with_model_discovery", ModelUnavailableError("model_unavailable"))
    with ExitStack() as stack:
        chat = env.chat(stack)
        chat.send({"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_id": a,
                   "conversation_mode": "history", "worldline": SG})
        assert chat.expect("error").get("code") == "model_unavailable"
    assert stored(env) == before


def test_b7_http_switch_waits_for_a_runtime_write_and_each_conversation_keeps_its_model(env):
    a = env.conv()
    b = env.conv(BETA)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        gate = env.gate(conversation_service, "update", lambda cid, *_a, **_k: cid == a)
        chat.send({"type": "session.set_runtime", "request_id": "r1", "provider_id": "deepseek",
                   "model": "deepseek-v4-pro", "worldline": SG, "conversation_id": a})
        gate.wait()
        env.client.get("/api/conversations", params=env.params(BETA))
        moved = in_thread(http_switch, env, BETA)
        time.sleep(0.3)
        assert stored(env)["worldline"] == SG
        gate.open()
        assert chat.expect("session.runtime_updated")["model"] == "deepseek-v4-pro"
        assert moved().status_code == 200
        assert stored(env)["worldline"] == BETA
    rows = {row["id"]: row for row in env.listing()}
    assert rows[a]["model_id"] == "deepseek-v4-pro"
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, b, worldline=BETA)
        assert send(chat, "β の質問")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=b)
    assert env.provider.calls[-1]["model"] != "deepseek-v4-pro"


def test_b8_runtime_update_at_auth_is_written_after_the_claim_and_retried(env):
    """B8: a retried auth carries runtime_update; a failed probe leaves the row, a failed row write gives no ready."""
    from app.routers import providers
    from app.services.model_catalog import ModelUnavailableError

    a = env.conv()
    original = {row["id"]: row for row in env.listing()}[a]["model_id"]
    frame = {"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_id": a,
             "conversation_mode": "history", "worldline": SG}
    update = {"request_id": "u1", "model": "deepseek-v4-pro", "worldline": SG, "conversation_id": a}
    with ExitStack() as stack:
        chat = env.chat(stack)
        env.fault(providers, "snapshot_with_model_discovery", ModelUnavailableError("model_unavailable"))
        chat.send(frame)
        assert chat.expect("error").get("code") == "model_unavailable"
        env.fault(providers, "snapshot_with_model_discovery", ModelUnavailableError("model_unavailable"))
        chat.send({**frame, "runtime_update": update})
        assert chat.expect("error").get("code") == "model_unavailable"
        assert {row["id"]: row for row in env.listing()}[a]["model_id"] == original
        env.fault(conversation_service, "update", RuntimeError("row write failed"))
        chat.send({**frame, "runtime_update": update})
        assert chat.expect("error").get("code") == "runtime_update_failed"
        assert not [f for f in chat.drain(0.3) if f["type"] == "session.ready"]
        chat.send({**frame, "runtime_update": update})
        assert chat.expect("session.ready")["model"] == "deepseek-v4-pro"
        assert send(chat, "新しいモデルで")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
    assert env.provider.calls[-1]["model"] == "deepseek-v4-pro"
    assert {row["id"]: row for row in env.listing()}[a]["model_id"] == "deepseek-v4-pro"


def test_b8_a_held_runtime_update_cannot_change_the_next_owners_first_turn(env):
    """[613] P1-2: connection 2's auth writes B's model; connection 3 takes B over while that write is held."""
    from app.routers import providers
    from app.services.model_catalog import ModelUnavailableError

    a, b = env.conv(), env.conv()
    frame = {"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_id": b,
             "conversation_mode": "history", "worldline": SG, "enable_tts": False}
    update = {"request_id": "u1", "model": "deepseek-v4-pro", "worldline": SG, "conversation_id": b}
    with ExitStack() as stack:
        one = env.chat(stack)
        auth(one, a, tts=False)
        two = env.chat(stack)
        env.fault(providers, "snapshot_with_model_discovery", ModelUnavailableError("model_unavailable"))
        two.send(frame)
        assert two.expect("error").get("code") == "model_unavailable"
        held = env.gate(conversation_service, "update", lambda cid, *_a, **_k: cid == b)
        two.send({**frame, "runtime_update": update})
        held.wait()
        three = env.chat(stack)
        three.send(frame)
        time.sleep(0.3)
        held.open()
        ready = three.expect("session.ready")
        assert send(three, "三番目の最初の質問")["type"] == "turn.accepted"
        three.expect("turn.completed", conversation_id=b)
    row = {row["id"]: row for row in env.listing()}[b]["model_id"]
    assert (ready["model"], row, env.provider.calls[-1]["model"]) == (row, row, row)


@pytest.mark.parametrize("outcome", ["fails", "lands", "fail_then_land", "land_then_fail", "fails_then_id"])
def test_b9_send_written_right_after_a_switch_follows_the_switch_outcome(env, outcome):
    """B9: a draft switch to β and an implicit send written back to back."""
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        plan = {"fails": [False], "lands": [True], "fail_then_land": [False, True],
                "land_then_fail": [True, False], "fails_then_id": [False]}[outcome]
        for lands in plan:
            if not lands:
                fail_selection_write(env)
            switch_line(chat, BETA if lands else SG, "draft")
            expected = "worldline.switched" if lands else "worldline.switch_error"
            chat.expect(expected)
        frame = send(chat, "β への一通目", a if outcome == "fails_then_id" else None)
        if outcome in ("lands", "fail_then_land"):
            assert frame["type"] == "turn.accepted"
            chat.expect("turn.completed", conversation_id=frame["conversation_id"])
            assert frame["worldline"] == BETA
        elif outcome == "fails_then_id":
            assert frame["type"] == "turn.accepted" and frame["conversation_id"] == a
            chat.expect("turn.completed", conversation_id=a)
        else:
            assert frame.get("code") == "send_conversation_mismatch"
    if outcome in ("fails", "land_then_fail"):
        assert users(env, a) == []
    if outcome == "fails_then_id":
        assert users(env, a) == ["β への一通目"]


@pytest.mark.parametrize("mode", ["history", "draft"])
def test_b2_an_auth_whose_read_fails_is_answered_and_can_be_retried(env, mode):
    a = env.conv()
    target = a if mode == "history" else None
    if mode == "history":
        env.fault(conversation_service, "require_owned", RuntimeError("read failed"), lambda cid, *_a, **_k: cid == a)
    else:
        env.fault(conversation_service, "get_selected", RuntimeError("read failed"))
    with ExitStack() as stack:
        chat = env.chat(stack)
        chat.send({"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_id": target,
                   "conversation_mode": mode, "worldline": SG})
        refused = chat.expect("error")
        assert refused["recoverable"] is True and not str(refused.get("code", "")).startswith("send_")
        assert auth(chat, target)["conversation_mode"] == mode
        assert send(chat, "読めた後で", target)["type"] == "turn.accepted"
        chat.expect("turn.completed")


@pytest.mark.parametrize("lands", [True, False])
def test_b9_an_implicit_send_written_behind_a_beta_switch_waits_for_its_answer(env, lands):
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        if not lands:
            fail_selection_write(env)
        switch_line(chat, BETA, "draft")
        chat.send({"type": "chat.send", "content": "β への一通目"})
        chat.expect("worldline.switched" if lands else "worldline.switch_error")
        while True:
            frame = chat.next()
            if frame["type"] == "turn.accepted" or str(frame.get("code", "")).startswith("send_"):
                break
        if lands:
            assert (frame["type"], frame["worldline"]) == ("turn.accepted", BETA)
            chat.expect("turn.completed", conversation_id=frame["conversation_id"])
        else:
            assert frame.get("code") == "send_conversation_mismatch"
    assert users(env, a) == []
    beta = [row["id"] for row in env.listing(BETA) if users(env, row["id"], BETA)]
    assert len(beta) == (1 if lands else 0)


def test_c1_switch_to_a_conversation_being_deleted_is_refused_and_the_front_turns_draft(env):
    """C1: A open; DELETE A and DELETE C held; the switch to the sealed C is refused."""
    from app.services import conversation_erasure as erasure

    a, b, c = env.conv(), env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        gate_a = env.gate(erasure, "request_erasure", lambda *_a, **k: k.get("conversation_id") == a)
        delete_a = in_thread(env.client.delete, f"/api/conversations/{a}", params=env.params())
        gate_a.wait()
        gate_c = env.gate(erasure, "request_erasure", lambda *_a, **k: k.get("conversation_id") == c)
        delete_c = in_thread(env.client.delete, f"/api/conversations/{c}", params=env.params())
        gate_c.wait()
        switch(chat, c)
        assert chat.expect("conversation.switch_error")["code"] == "conversation_not_found"
        gate_a.open()
        gate_c.open()
        assert delete_a().status_code == 204
        assert delete_c().status_code == 204
        assert send(chat, "どこへ？").get("code") == "send_conversation_mismatch"
    assert selected_id(env) == b
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat)
        accepted = send(chat, "草稿から")
        assert accepted["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=accepted["conversation_id"])
    assert selected_id(env) == accepted["conversation_id"]


@pytest.mark.parametrize("order", ["delete_during_check", "delete_after_commit"])
def test_c2_switch_and_delete_of_its_target_end_consistent(env, order):
    """C2: the switch's re-check and a DELETE of its target never interleave."""
    a, c = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        if order == "delete_during_check":
            gate = env.gate(conversation_service, "require_owned", _runner_read(c), skip=1)
            switch(chat, c)
            gate.wait()
            deleted = in_thread(env.client.delete, f"/api/conversations/{c}", params=env.params())
            time.sleep(0.2)
            gate.open()
            reply = chat.next()
            while reply["type"] not in ("conversation.switched", "conversation.switch_error"):
                reply = chat.next()
            assert deleted().status_code == 204
        else:
            switch(chat, c)
            chat.expect("conversation.switched", conversation_id=c)
            assert env.client.delete(f"/api/conversations/{c}", params=env.params()).status_code == 204
        assert send(chat, "削除後").get("code") == "send_conversation_mismatch"
    assert c not in [row["id"] for row in env.listing()]


def test_c3_deleting_the_open_conversation_lets_other_turns_finish_in_the_background(env):
    """C3: D runs, B queues, X is open; DELETE X; B completes in the background."""
    from app.services import conversation_erasure as erasure

    d, b, x = env.conv(), env.conv(), env.conv()
    held = env.provider.hold("D の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, d)
        assert send(chat, "D の質問")["type"] == "turn.accepted"
        assert held.started.wait(WAIT)
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        queued = send(chat, "B の質問")
        assert queued["queued"] is True
        switch(chat, x)
        chat.expect("conversation.switched", conversation_id=x)
        gate = env.gate(erasure, "request_erasure", lambda *_a, **k: k.get("conversation_id") == x)
        deleted = in_thread(env.client.delete, f"/api/conversations/{x}", params=env.params())
        gate.wait()
        held.finish.set()
        chat.expect("turn.history_saved", turn_id=queued["task_id"])
        gate.open()
        assert deleted().status_code == 204
        assert send(chat, "X はもうない").get("code") == "send_conversation_mismatch"
    assert selected_id(env) in (d, b, None)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat)
        accepted = send(chat, "新しい会話")
        chat.expect("turn.completed", conversation_id=accepted["conversation_id"])
    assert selected_id(env) == accepted["conversation_id"]
    assert users(env, b) == ["B の質問"]


def pause_after_create(env):
    created: list[str] = []
    gate = env.event()
    arrived = threading.Event()
    real_create = conversation_service.create

    async def create(*args, **kwargs):
        record = await real_create(*args, **kwargs)
        created.append(record["id"])
        arrived.set()
        while not gate.is_set():
            await asyncio.sleep(0.005)
        return record

    env.monkeypatch.setattr(conversation_service, "create", create)
    gate.arrived = arrived
    return created, gate


@pytest.mark.parametrize("position", ["before_read", "after_create", "after_select"])
def test_c5_http_switch_during_a_draft_first_send_keeps_the_created_conversation(env, position):
    """C5: HTTP moves to β before the frame is read, after the row is created, or after it is selected.
    An open SG voice connection then speaks: it stays on SG and never writes β or the chat's draft."""
    keep = selected_id(env)
    env.client.get("/api/conversations", params=env.params(BETA))
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        mark = chat.mark()
        if position == "before_read":
            assert http_switch(env, BETA).status_code == 200
            assert send(chat, "草稿の一通目").get("code") == "send_conversation_mismatch"
            created = []
        elif position == "after_create":
            created, gate = pause_after_create(env)
            chat.send({"type": "chat.send", "content": "草稿の一通目"})
            assert gate.arrived.wait(WAIT)
            assert http_switch(env, BETA).status_code == 200
            gate.set()
            assert chat.expect("error").get("code") == "send_conversation_mismatch"
        else:
            created = []
            real_create = conversation_service.create

            async def create(*args, **kwargs):
                record = await real_create(*args, **kwargs)
                created.append(record["id"])
                return record

            env.monkeypatch.setattr(conversation_service, "create", create)
            gate = env.gate(conversation_service, "require_owned", lambda cid, *_a, **_k: cid in created, skip=1)
            chat.send({"type": "chat.send", "content": "草稿の一通目"})
            gate.wait()
            assert http_switch(env, BETA).status_code == 200
            gate.open()
            assert chat.expect("error").get("code") == "send_conversation_mismatch"
        late = chat.since(mark) + chat.drain(0.3)
        voice_commit(voice)
        spoken = voice.expect("turn.completed")["conversation_id"]
    assert not [f for f in late if f.get("worldline") == BETA and f.get("conversation_id") in created]
    assert spoken not in created and users(env, spoken) == ["音声の質問"]
    rows = [row["id"] for row in env.listing()]
    assert all(x in rows for x in created)
    assert all(users(env, x) == [] for x in created)
    assert all(users(env, row["id"], BETA) == [] for row in env.listing(BETA))
    assert keep is not None and selected_id(env) in [keep, *created]


def test_c5_voice_waiting_on_an_opened_conversation_writes_it_after_the_chat_send_is_refused(env):
    """C5: a draft-first send has created and opened X; voice speaks before the send is queued."""
    env.client.get("/api/conversations", params=env.params(BETA))
    created: list[str] = []
    real_create = conversation_service.create

    async def create(*args, **kwargs):
        record = await real_create(*args, **kwargs)
        created.append(record["id"])
        return record

    env.monkeypatch.setattr(conversation_service, "create", create)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat)
        gate = env.gate(conversation_service, "require_owned", lambda cid, *_a, **_k: cid in created, skip=1)
        chat.send({"type": "chat.send", "content": "草稿の一通目"})
        gate.wait()
        x = created[0]
        assert selected_id(env) == x
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        voice.expect("stt.status")
        assert "stt.final" not in [f["type"] for f in voice.drain(0.3)]
        assert http_switch(env, BETA).status_code == 200
        gate.open()
        assert chat.expect("error").get("code") == "send_conversation_mismatch"
        voice.expect("turn.completed", conversation_id=x)
    assert users(env, x) == ["音声の質問"]
    assert all(users(env, row["id"], BETA) == [] for row in env.listing(BETA))


def test_c5_voice_is_busy_on_an_opened_conversation_whose_chat_turn_finishes_after_a_switch(env):
    """C5: the draft-first send's turn holds X; voice is refused; HTTP moves to β; the turn still lands on X."""
    env.client.get("/api/conversations", params=env.params(BETA))
    held = env.provider.hold("草稿の一通目")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat)
        accepted = send(chat, "草稿の一通目")
        assert accepted["type"] == "turn.accepted"
        x = accepted["conversation_id"]
        assert held.started.wait(WAIT)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        assert voice.expect("error").get("code") == "conversation_busy"
        assert http_switch(env, BETA).status_code == 200
        held.finish.set()
        deadline = time.monotonic() + WAIT
        while [role for role, _ in env.history(x)] != ["user", "assistant"]:
            assert time.monotonic() < deadline, "the chat turn never stored its reply"
            time.sleep(0.05)
    assert users(env, x) == ["草稿の一通目"]
    assert all(users(env, row["id"], BETA) == [] for row in env.listing(BETA))


def test_c6_draft_send_after_an_http_switch_never_writes_into_beta(env):
    """C6: the HTTP switch lands between the draft's create and its commit; β gets nothing until confirmed."""
    created, gate = pause_after_create(env)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat)
        chat.send({"type": "chat.send", "content": "SG の草稿"})
        assert gate.arrived.wait(WAIT)
        assert http_switch(env, BETA).status_code == 200
        gate.set()
        assert chat.expect("error").get("code") == "send_conversation_mismatch"
        assert all(users(env, row["id"], BETA) == [] for row in env.listing(BETA))
        switch_line(chat, BETA, "draft")
        chat.expect("worldline.switched", worldline=BETA)
        accepted = send(chat, "β の一通目")
        assert accepted["worldline"] == BETA
        chat.expect("turn.completed", conversation_id=accepted["conversation_id"])
    assert users(env, accepted["conversation_id"], BETA) == ["β の一通目"]
    assert users(env, created[0]) == []


def test_c8_deleting_the_open_conversation_and_its_neighbour_leaves_an_existing_selection(env):
    """C8: the neighbour is deleted while the open conversation is being deleted."""
    from app.services import conversation_erasure as erasure

    keep, neighbour, a = env.conv(), env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        gate = env.gate(erasure, "request_erasure", lambda *_a, **k: k.get("conversation_id") == a)
        deleted = in_thread(env.client.delete, f"/api/conversations/{a}", params=env.params())
        gate.wait()
        assert env.client.delete(f"/api/conversations/{neighbour}", params=env.params()).status_code == 204
        gate.open()
        assert deleted().status_code == 204
    assert selected_id(env) in (keep, None)


def test_c9_list_repair_never_overwrites_a_chat_commit(env):
    """C9: the list meets a broken selection and pauses before its write; chat commits C; the list writes nothing."""
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        assert env.client.delete(f"/api/conversations/{a}", params=env.params()).status_code == 204
        time.sleep(0.3)
        c = env.conv()
        gate = env.gate(conversation_service, "replace_selection")
        listing = in_thread(env.listing)
        gate.wait()
        auth(env.chat(stack), c)
        gate.open()
        rows = listing()
    assert [row["id"] for row in rows if row["is_selected"]] == [c]
    assert selected_id(env) == c


@pytest.mark.parametrize("variant", ["http_switch", "other_owner"])
def test_c13_a_refused_draft_commit_keeps_the_created_conversation(env, variant):
    """C13: the draft's conversation X is kept with what others did to it when its commit is refused."""
    created, gate = pause_after_create(env)
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat)
        chat.send({"type": "chat.send", "content": "草稿の質問"})
        assert gate.arrived.wait(WAIT)
        x = created[0]
        if variant == "http_switch":
            patched = env.client.patch(f"/api/conversations/{x}", params=env.params(),
                                       json={"title": "別の題", "is_pinned": True})
            assert patched.status_code == 200
            assert http_switch(env, BETA).status_code == 200
            gate.set()
            assert chat.expect("error").get("code") == "send_conversation_mismatch"
        else:
            other = env.chat(stack)
            auth(other, x)
            gate.set()
            reply = chat.next()
            while reply["type"] not in ("error", "<closed>"):
                reply = chat.next()
            assert reply["type"] == "<closed>" or reply.get("code") == "send_conversation_mismatch"
    rows = {row["id"]: row for row in env.listing()}
    assert x in rows
    assert users(env, x) == []
    if variant == "http_switch":
        assert rows[x]["title"] == "別の題" and rows[x]["is_pinned"] is True
    else:
        assert rows[x]["is_selected"] is True


def test_e1_switch_against_a_locked_control_database_fails_within_the_budget(env):
    """E1 ①: another connection holds the control write lock for 5 s; the switch fails within 3 + 1 s."""
    a, c = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        before = stored(env)
        timer = hold_control_lock(5)
        started = time.monotonic()
        switch(chat, c)
        chat.expect("conversation.switch_error", timeout=6)
        assert time.monotonic() - started < 4.0
        timer.join()
        assert stored(env) == before
        assert selected_id(env) == a
        switch(chat, c)
        chat.expect("conversation.switched", conversation_id=c)


def hold_history_lock(seconds: float):
    path = db.get_data_root() / "worldlines" / "sg" / "history.sqlite3"
    connection = sqlite3.connect(path, timeout=1, check_same_thread=False)
    connection.execute("PRAGMA locking_mode=EXCLUSIVE")
    connection.execute("BEGIN EXCLUSIVE")
    timer = threading.Timer(seconds, lambda: (connection.rollback(), connection.close()))
    timer.start()
    return timer


def _line_answer(peer, request_id: str, *, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        frame = peer.next(max(0.01, deadline - time.monotonic()))
        if frame.get("request_id") == request_id and frame["type"] in ("worldline.switched", "worldline.switch_error"):
            return frame


def _commit_read(cid: str):
    def when(conversation_id, *_a, **_k) -> bool:
        task = asyncio.current_task()
        return conversation_id == cid and task is not None and task.get_name().startswith("foreground-commit:")

    return when


def test_e1_a_locked_history_read_inside_the_commit_answers_within_the_budget(env):
    """U8: the history database is taken exclusively while the commit re-checks B. The switch fails
    within 3 + 1 s, a worldline switch queued on the same session answers within its own budget,
    another session moves at once, and switching to B again after the lock is gone lands."""
    other_owner = f"{env.owner}-other"
    a, b = env.conv(), env.conv()
    other_a = env.client.post("/api/conversations", json={"session_id": other_owner}).json()["id"]
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        other = env.chat(stack, session_id=other_owner)
        auth(other, other_a)
        gate = env.gate(conversation_service, "require_owned", _commit_read(b))
        switch(chat, b)
        gate.wait()
        timer = hold_history_lock(6)
        started = time.monotonic()
        gate.open()
        chat.send({"type": "worldline.switch", "request_id": "line", "target_worldline": BETA})
        other.send({"type": "worldline.switch", "request_id": "other", "target_worldline": BETA})
        other.expect("worldline.switched", request_id="other")
        assert time.monotonic() - started < 1.0
        chat.expect("conversation.switch_error", timeout=8)
        assert time.monotonic() - started < 4.0
        _line_answer(chat, "line", timeout=8)
        assert time.monotonic() - started < 4.5
        timer.join()
        chat.send({"type": "worldline.switch", "request_id": "back", "target_worldline": SG})
        chat.expect("worldline.switched", request_id="back")
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
    assert selected_id(env) == b


def test_e1_switch_behind_a_held_runtime_lock_fails_within_its_wait(env):
    """E1 ②: the runtime lock is held for 6 s; the switch fails within 5 + 1 s."""
    a, b, c = env.conv(), env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        gate = env.gate(conversation_service, "update", lambda cid, *_a, **_k: cid == a)
        chat.send({"type": "session.set_runtime", "request_id": "r", "model": "deepseek-v4-pro",
                   "worldline": SG, "conversation_id": a})
        gate.wait()
        other = env.chat(stack)
        started = time.monotonic()
        other.send({"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_id": b,
                    "conversation_mode": "history", "worldline": SG})
        other.expect("error", timeout=7)
        assert time.monotonic() - started < 6.0
        gate.open()
        chat.expect("session.runtime_updated")
        switch(chat, c)
        chat.expect("conversation.switched", conversation_id=c)
    assert selected_id(env) == c


def test_e2_a_locked_control_database_bounds_both_sessions(env):
    other_owner = f"{env.owner}-other"
    a, c = env.conv(), env.conv()
    other_a = env.client.post("/api/conversations", json={"session_id": other_owner}).json()["id"]
    other_c = env.client.post("/api/conversations", json={"session_id": other_owner}).json()["id"]
    with ExitStack() as stack:
        first = env.chat(stack)
        auth(first, a)
        second = env.chat(stack, session_id=other_owner)
        auth(second, other_a)
        timer = hold_control_lock(5)
        started = time.monotonic()
        switch(first, c)
        switch(second, other_c)
        first.expect("conversation.switch_error", timeout=6)
        second.expect("conversation.switch_error", timeout=6)
        assert time.monotonic() - started < 4.5
        timer.join()
    assert selected_id(env) == a


def test_e5_runtime_change_waits_for_a_held_commit_instead_of_failing(env):
    """E5: an HTTP switch holds the locks for 2.5 s and then fails; set_runtime waits and succeeds.

    Every commit a bound connection's set_runtime can meet holds the runtime lock as well: a draft's
    first send, the only commit outside it, runs on the same reader as set_runtime."""
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        env.fault(foreground, "_write_foreground", RuntimeError("held commit fails"))
        gate = env.gate(foreground, "_write_foreground")
        moving = in_thread(http_switch, env, SG)
        gate.wait()
        threading.Timer(2.5, gate.open).start()
        started = time.monotonic()
        chat.send({"type": "session.set_runtime", "request_id": "r", "model": "deepseek-v4-pro",
                   "reasoning_effort": "high", "worldline": SG, "conversation_id": a})
        updated = chat.expect("session.runtime_updated", timeout=6)
        assert time.monotonic() - started >= 2.3, "set_runtime did not wait for the held commit"
        assert updated["model"] == "deepseek-v4-pro"
        assert not [f for f in chat.frames if f["type"] == "session.runtime_error"]
        assert moving().status_code == 409
        chat.send({"type": "session.set_runtime", "request_id": "q", "read_only": True,
                   "worldline": SG, "conversation_id": a})
        current = chat.expect("session.runtime_updated", request_id="q")
        assert (current["model"], current["reasoning_effort"]) == ("deepseek-v4-pro", "high")
        assert send(chat, "新しい設定で")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
    assert (env.provider.calls[-1]["model"], env.provider.calls[-1]["reasoning_effort"]) == ("deepseek-v4-pro", "high")


def test_e5_runtime_change_waits_for_another_commit_holding_only_the_commit_lock(env):
    """E5: a commit outside the runtime lock holds the commit lock for 2.5 s; set_runtime waits and succeeds."""
    from app.services.conversation_slots import commit_lock

    a = env.conv()
    holding = threading.Event()

    async def hold_commit_lock():
        async with commit_lock(env.owner):
            holding.set()
            await asyncio.sleep(2.5)

    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        env.client.portal.start_task_soon(hold_commit_lock)
        assert holding.wait(WAIT)
        started = time.monotonic()
        chat.send({"type": "session.set_runtime", "request_id": "r", "model": "deepseek-v4-pro",
                   "reasoning_effort": "high", "worldline": SG, "conversation_id": a})
        updated = chat.expect("session.runtime_updated", timeout=6)
        assert time.monotonic() - started >= 2.3, "set_runtime did not wait for the held commit"
        assert (updated["model"], updated["reasoning_effort"]) == ("deepseek-v4-pro", "high")
        assert not [f for f in chat.frames if f["type"] == "session.runtime_error"]
        chat.send({"type": "session.set_runtime", "request_id": "q", "read_only": True,
                   "worldline": SG, "conversation_id": a})
        current = chat.expect("session.runtime_updated", request_id="q")
        assert (current["model"], current["reasoning_effort"]) == ("deepseek-v4-pro", "high")
        assert send(chat, "新しい設定で")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=a)
    assert (env.provider.calls[-1]["model"], env.provider.calls[-1]["reasoning_effort"]) == ("deepseek-v4-pro", "high")


def test_e6_delete_answers_at_once_while_the_selection_repair_waits(env):
    """E6: the control database is locked after the history step; DELETE answers 204 and the repair lands later."""
    from app.services import conversation_erasure as erasure

    neighbour, a = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        timers = []
        real = erasure.request_erasure

        async def then_lock(*args, **kwargs):
            result = await real(*args, **kwargs)
            timers.append(hold_control_lock(5))
            return result

        env.monkeypatch.setattr(erasure, "request_erasure", then_lock)
        started = time.monotonic()
        assert env.client.delete(f"/api/conversations/{a}", params=env.params()).status_code == 204
        assert time.monotonic() - started < 2.0
        assert send(chat, "削除直後").get("code") == "send_conversation_mismatch"
        timers[0].join()
    deadline = time.monotonic() + 10
    while selected_id(env) != neighbour and time.monotonic() < deadline:
        time.sleep(0.2)
    assert selected_id(env) == neighbour


@pytest.mark.parametrize("failure", ["missing", "error"])
def test_a9_enqueue_read_failure_refuses_only_that_send(env, failure):
    a, b = env.conv(), env.conv()
    held = env.provider.hold("A の質問")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        first = send(chat, "A の質問")
        assert held.started.wait(WAIT)
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        error = ConversationNotFound(b) if failure == "missing" else RuntimeError("read failed")
        env.fault(conversation_service, "require_owned", error, _runner_read(b))
        refused = send(chat, "B の質問")
        assert refused.get("code") == ("send_conversation_not_found" if failure == "missing" else "send_failed")
        assert refused.get("recoverable") is True
        held.finish.set()
        chat.expect("turn.history_saved", turn_id=first["task_id"])
        assert send(chat, "B の質問")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=b)
    assert users(env, a) == ["A の質問"]
    assert users(env, b) == ["B の質問"]


def _consistent(env, expected_cid: str) -> None:
    current = stored(env)
    with ExitStack() as stack:
        chat = env.chat(stack)
        chat.send({"type": "auth", "protocol_version": 2, "client": "desktop", "conversation_mode": "history",
                   "worldline": current["worldline"], "enable_tts": True})
        ready = chat.expect("session.ready")
        assert (ready["worldline"], ready["conversation_id"]) == (current["worldline"], expected_cid)
        assert send(chat, "続き")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=expected_cid)
    assert selected_id(env, current["worldline"]) == expected_cid


@pytest.mark.parametrize("where", ["writing", "waiting"])
def test_e3_closing_the_requesting_socket_leaves_memory_and_storage_agreeing(env, where):
    a, c = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        gate = env.gate(foreground, "_write_foreground")
        if where == "writing":
            switch(chat, c)
            gate.wait()
            chat.session.close()
            gate.open()
            assert gate.passed.wait(WAIT)
            expected = c
        else:
            moving = in_thread(http_switch, env, SG)
            gate.wait()
            switch(chat, c)
            time.sleep(0.2)
            chat.session.close()
            gate.open()
            assert moving().status_code == 200
            expected = None
    time.sleep(0.3)
    _consistent(env, expected or selected_id(env))


def test_e3_cancelled_request_cannot_release_the_commit(env):
    """E3 ②: the HTTP switch's task is cancelled while its COMMIT is held; a second switch waits for it."""
    import httpx

    from app.main import app

    a = env.conv()
    env.client.get("/api/conversations", params=env.params(BETA))
    with ExitStack() as stack:
        auth(env.chat(stack), a)
    gate = hold_control_commit(env)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost",
                                     headers={"origin": "http://localhost:1420"}) as client:
            body = {"session_id": env.owner, "worldline": BETA}
            first = asyncio.create_task(client.post("/api/worldline/switch", json=body))
            while not gate.arrived.is_set():
                assert not first.done(), first.result()
                await asyncio.sleep(0.01)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(
                client.post("/api/worldline/switch", json={"session_id": env.owner, "worldline": SG}),
            )
            await asyncio.sleep(0.3)
            waited = not second.done()
            gate.open()
            response = await asyncio.wait_for(second, WAIT)
            return waited, response.status_code, response.json()

    waited, status, body = env.client.portal.call(lambda: asyncio.wait_for(scenario(), 3 * WAIT))
    assert waited, "the second switch finished while the first commit still held the lock"
    assert status == 200 and body["worldline"] == SG
    assert stored(env)["worldline"] == SG
    _consistent(env, a)


class _ControlConnection:
    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    async def commit(self):
        await self._connection.commit()


def hold_control_commit(env):
    real = foreground.get_db

    async def get_db(worldline="steins_gate", kind="history", **options):
        connection = await real(worldline, kind, **options)
        return _ControlConnection(connection) if kind == "control" else connection

    env.monkeypatch.setattr(foreground, "get_db", get_db)
    return env.gate(_ControlConnection, "commit")


class _CommitThenRaise:
    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    async def commit(self):
        await self._connection.commit()
        raise sqlite3.OperationalError("disk I/O error after commit")


def commit_lands_then_raises(env, *, reads_fail: threading.Event | None = None):
    real = foreground.get_db
    state = {"armed": True}

    async def get_db(worldline="steins_gate", kind="history", **options):
        if kind == "control" and reads_fail is not None and reads_fail.is_set() and not state["armed"]:
            raise sqlite3.OperationalError("control read failed")
        connection = await real(worldline, kind, **options)
        if kind == "control" and state["armed"]:
            state["armed"] = False
            return _CommitThenRaise(connection)
        return connection

    env.monkeypatch.setattr(foreground, "get_db", get_db)


def test_e7_commit_that_landed_before_its_error_is_reported_as_applied(env):
    a, c = env.conv(), env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        commit_lands_then_raises(env)
        switch(chat, c)
        switched = chat.expect("conversation.switched", conversation_id=c)
        assert stored(env)["revision"] == switched["generation"]
        assert send(chat, "C で")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=c)
    assert selected_id(env) == c


def test_e7_unknown_outcome_blocks_switches_until_memory_realigns(env):
    a, b, c = env.conv(), env.conv(), env.conv()
    reads_fail = threading.Event()
    reads_fail.set()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        before = stored(env)["revision"]
        commit_lands_then_raises(env, reads_fail=reads_fail)
        switch(chat, c)
        chat.expect("conversation.switch_error")
        switch(chat, b)
        chat.expect("conversation.switch_error")
        reads_fail.clear()
        deadline = time.monotonic() + WAIT
        while stored(env)["revision"] <= before + 1 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert stored(env)["revision"] > before + 1
        assert send(chat, "どこ？").get("code") == "send_conversation_mismatch"
    assert selected_id(env) == c
    _consistent(env, c)


def test_e7_an_unknown_draft_switch_realigns_to_that_draft(env):
    """E7 ③: β keeps B(self) selected; a switch to β's draft lands with an unknown outcome. Memory
    realigns to that draft, not to B: deleting B afterwards leaves the foreground alone."""
    a, b = env.conv(), env.conv(BETA, identity_mode="self")
    reads_fail = threading.Event()
    reads_fail.set()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        switch_line(chat, BETA, "history")
        chat.expect("worldline.switched")
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        switch_line(chat, SG, "history")
        chat.expect("worldline.switched", worldline=SG)
        before = stored(env)["revision"]
        commit_lands_then_raises(env, reads_fail=reads_fail)
        switch_line(chat, BETA, "draft")
        chat.expect("worldline.switch_error")
        reads_fail.clear()
        deadline = time.monotonic() + WAIT
        while stored(env)["revision"] <= before + 1 and time.monotonic() < deadline:
            time.sleep(0.1)
        realigned = stored(env)
        assert (realigned["worldline"], realigned["revision"] > before + 1) == (BETA, True)
        deleted = env.client.delete(f"/api/conversations/{b}", params=env.params(BETA))
        assert deleted.status_code == 204, deleted.text
        assert stored(env) == realigned


def test_e7_an_unknown_switch_whose_target_is_deleted_before_realigning_stays_on_that_line(env):
    """E7 ④ / [613] P2-1: β keeps B selected; a switch to β's history lands with an unknown outcome,
    then B is deleted and β's selection moves to C before memory realigns. Memory lands on β, not
    back on SG's A."""
    a = env.conv()
    b, c = env.conv(BETA), env.conv(BETA)
    reads_fail = threading.Event()
    reads_fail.set()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        switch_line(chat, BETA, "history")
        chat.expect("worldline.switched")
        switch(chat, b)
        chat.expect("conversation.switched", conversation_id=b)
        switch_line(chat, SG, "history")
        chat.expect("worldline.switched", worldline=SG)
        before = stored(env)["revision"]
        commit_lands_then_raises(env, reads_fail=reads_fail)
        switch_line(chat, BETA, "history")
        chat.expect("worldline.switch_error")
        deleted = env.client.delete(f"/api/conversations/{b}", params=env.params(BETA))
        assert deleted.status_code == 204, deleted.text
        assert selected_id(env, BETA) == c
        reads_fail.clear()
        deadline = time.monotonic() + WAIT
        while stored(env)["revision"] <= before + 1 and time.monotonic() < deadline:
            time.sleep(0.1)
        realigned = stored(env)
        assert (realigned["worldline"], realigned["revision"] > before + 1) == (BETA, True)
        switch(chat, c)
        chat.expect("conversation.switched", conversation_id=c)


class _CloseThenRaise:
    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    async def close(self):
        await self._connection.close()
        raise sqlite3.OperationalError("disk I/O error on close")


def test_e7_a_close_error_after_the_commit_landed_still_applies_the_switch(env):
    """E7 ⑤ / [613] P2-2: the control commit lands and only closing the connection raises. The
    switch is answered as applied and memory follows storage."""
    a, b = env.conv(), env.conv()
    real = foreground.get_db
    armed = {"close": True}

    async def get_db(worldline="steins_gate", kind="history", **options):
        connection = await real(worldline, kind, **options)
        if kind == "control" and armed["close"]:
            armed["close"] = False
            return _CloseThenRaise(connection)
        return connection

    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        env.monkeypatch.setattr(foreground, "get_db", get_db)
        switch(chat, b)
        switched = chat.expect("conversation.switched", conversation_id=b)
        assert stored(env)["revision"] == switched["generation"]
        assert send(chat, "B で")["type"] == "turn.accepted"
        chat.expect("turn.completed", conversation_id=b)
    assert selected_id(env) == b


@pytest.mark.parametrize("writers", [1, 4])
def test_e4_switch_wait_while_generation_writes_the_control_database(env, writers):
    """E4 (measured): turns run while model_usage rows are written; each switch's wait is recorded."""
    from app.services.model_usage import Usage

    conversations = [env.conv() for _ in range(3)]
    stop = threading.Event()
    written = []

    def write_usage():
        while not stop.is_set():
            usage = Usage("deepseek", "deepseek-v4-flash")
            usage.input = usage.output = 1
            usage.save()
            written.append(1)

    threads = [threading.Thread(target=write_usage, daemon=True) for _ in range(writers)]
    for thread in threads:
        thread.start()
    waits = []
    try:
        with ExitStack() as stack:
            chat = env.chat(stack)
            auth(chat, conversations[0])
            for step in range(60):
                if step % 2 == 0:
                    assert send(chat, f"E4 の質問 {step}")["type"] == "turn.accepted"
                target = conversations[(step + 1) % 3]
                started = time.monotonic()
                switch(chat, target)
                chat.expect("conversation.switched", conversation_id=target, timeout=2 * WAIT)
                waits.append(time.monotonic() - started)
            chat.drain(0.5)
            failed = [f for f in chat.frames if f["type"] == "error" and f.get("code") == "turn_failed"]
    finally:
        stop.set()
        for thread in threads:
            thread.join(WAIT)
    waits.sort()
    print(f"E4 writers={writers} usage_rows={len(written)} switches={len(waits)} "
          f"p50={waits[len(waits) // 2]:.3f}s p95={waits[int(len(waits) * 0.95)]:.3f}s max={waits[-1]:.3f}s")
    assert not failed
    assert waits[-1] < foreground.COMMIT_BUDGET_SECONDS



def test_d2_next_utterance_runs_while_the_previous_turns_memory_job_is_still_queued(env):
    from app.services.memory_v11 import jobs

    with ExitStack() as stack:
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        memory_job = env.gate(jobs, "enqueue_memory_job")
        voice_commit(voice)
        voice.expect("status", state="done")
        memory_job.wait()
        voice_commit(voice)
        voice.expect("stt.final")
        reply = voice.next()
        while reply["type"] not in ("llm.text", "error"):
            reply = voice.next()
        assert reply["type"] == "llm.text", reply
        voice.expect("status", state="done")


def test_d2_chat_sends_right_after_a_voice_turn_whose_memory_job_is_still_queued(env):
    """D2: chat is not told the conversation is busy once the voice turn on it has finished."""
    from app.services.memory_v11 import jobs

    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        voice = env.voice(stack)
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        memory_job = env.gate(jobs, "enqueue_memory_job")
        voice_commit(voice)
        voice.expect("turn.completed")
        memory_job.wait()
        accepted = send(chat, "音声の後のチャット")
        assert accepted["type"] == "turn.accepted", accepted
        chat.expect("turn.completed", conversation_id=a)
