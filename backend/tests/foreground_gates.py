"""Shared gate fixture for the foreground acceptance cases (design 599, section 3).

A case drives real /ws/chat, /ws/voice and HTTP traffic, pauses the server at a
named service call with a ``Gate`` or makes one call fail with a ``Fault``, and
asserts only frames, HTTP responses and stored history. Every wait asserts it
returned in time.
"""

from __future__ import annotations

import asyncio
import io
import json
import queue
import threading
import time
import wave
from dataclasses import dataclass, field
from threading import Event
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline

SG, BETA = "steins_gate", "beta"
WAIT = 5.0
REPLY = "結果はこうよ。次も確認したわ。"


def wav(duration_ms: int = 53, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * int(sample_rate * duration_ms / 1000))
    return buf.getvalue()


class Gate:
    """Pause the nth matching call of an async callable until released; with ``after``, once it returned."""

    def __init__(self, when=None, *, skip: int = 0, times: int = 1, after: bool = False):
        self.when = when or (lambda *_a, **_k: True)
        self.skip = skip
        self.times = times
        self.after = after
        self.arrived = Event()
        self.release = Event()
        self.passed = Event()

    async def _hold(self) -> None:
        self.arrived.set()
        while not self.release.is_set():
            await asyncio.sleep(0.005)

    def wrap(self, original):
        async def gated(*args, **kwargs):
            hold = False
            if self.times and self.when(*args, **kwargs):
                if self.skip:
                    self.skip -= 1
                else:
                    self.times -= 1
                    hold = True
            if hold and not self.after:
                await self._hold()
            try:
                result = await original(*args, **kwargs)
            finally:
                self.passed.set()
            if hold and self.after:
                await self._hold()
            return result

        return gated

    def wait(self, timeout: float = WAIT) -> None:
        assert self.arrived.wait(timeout), "the gate was never reached"

    def open(self) -> None:
        self.release.set()


class Fault:
    """Make matching calls of an async callable raise, a set number of times."""

    def __init__(self, error: BaseException, when=None, *, skip: int = 0, times: int = 1,
                 after: bool = False):
        self.error = error
        self.when = when or (lambda *_a, **_k: True)
        self.skip = skip
        self.times = times
        self.after = after
        self.hits = 0

    def wrap(self, original):
        async def faulty(*args, **kwargs):
            if self.times and self.when(*args, **kwargs):
                if self.skip:
                    self.skip -= 1
                    return await original(*args, **kwargs)
                self.times -= 1
                self.hits += 1
                if self.after:
                    await original(*args, **kwargs)
                raise self.error
            return await original(*args, **kwargs)

        return faulty


def install(monkeypatch, target, name: str, hook):
    monkeypatch.setattr(target, name, hook.wrap(getattr(target, name)))
    return hook


@dataclass
class Reply:
    started: Event = field(default_factory=Event)
    finish: Event = field(default_factory=Event)
    cancelled: Event = field(default_factory=Event)
    history: list = field(default_factory=list)
    model: str = ""
    reasoning_effort: str | None = None
    text: str = REPLY
    tagged: bool = True


class Provider:
    """Scripted chat provider: replies are immediate unless a test holds them."""

    def __init__(self):
        self.replies: dict[str, Reply] = {}
        self.calls: list[dict] = []
        self.summaries: list[list[dict]] = []

    def release_all(self) -> None:
        for reply in self.replies.values():
            reply.finish.set()

    def hold(self, text: str) -> Reply:
        return self.replies.setdefault(text, Reply())

    async def get_chat_stream(self, active_history, model=None, api_key=None, **kwargs):
        user_text = [m["content"] for m in active_history if m["role"] == "user"][-1]
        reply = self.replies.get(user_text)
        if reply is None:
            reply = Reply()
            reply.finish.set()
        reply.history = active_history
        reply.model, reply.reasoning_effort = model, kwargs.get("reasoning_effort")
        self.calls.append({"text": user_text, "history": active_history, "model": model,
                           "reasoning_effort": kwargs.get("reasoning_effort")})
        reply.started.set()
        try:
            while not reply.finish.is_set():
                await asyncio.sleep(0.005)
        except asyncio.CancelledError:
            reply.cancelled.set()
            raise
        yield {"content": f"[EMO:neutral] {reply.text}" if reply.tagged else reply.text, "tool_calls": None}

    async def translate_to_zh(self, text, api_key=None, **kwargs):
        return "译文"

    async def compress_history(self, history, old_summary="", **kwargs):
        self.summaries.append(list(history))
        return "要約: 進行中の話題"


class Peer:
    """A WebSocket test session read by a background thread, so waits can time out."""

    def __init__(self, session):
        self.session = session
        self.inbox: queue.Queue = queue.Queue()
        self.frames: list[dict] = []
        self.close_code = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        try:
            while True:
                message = self.session.receive()
                if message["type"] == "websocket.close":
                    self.close_code = message.get("code")
                    self.inbox.put({"type": "<closed>", "code": self.close_code})
                    return
                if message.get("text") is not None:
                    self.inbox.put(json.loads(message["text"]))
                elif message.get("bytes") is not None:
                    self.inbox.put({"type": "<binary>"})
        except Exception as exc:  # the socket was closed by the client side
            self.inbox.put({"type": "<closed>", "error": type(exc).__name__})

    def send(self, frame: dict) -> None:
        self.session.send_json(frame)

    def next(self, timeout: float = WAIT) -> dict:
        try:
            frame = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"no frame within {timeout}s; seen {[f['type'] for f in self.frames]}") from None
        self.frames.append(frame)
        return frame

    def expect(self, kind: str, timeout: float = WAIT, **fields) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(
                    f"no {kind} {fields} within {timeout}s; seen {[f['type'] for f in self.frames[-30:]]}"
                )
            frame = self.next(left)
            if frame["type"] == kind and all(frame.get(k) == v for k, v in fields.items()):
                return frame

    def drain(self, within: float = 0.3) -> list[dict]:
        frames = []
        deadline = time.monotonic() + within
        while (left := deadline - time.monotonic()) > 0:
            try:
                frames.append(self.next(left))
            except AssertionError:
                break
        return frames

    def mark(self) -> int:
        return len(self.frames)

    def since(self, mark: int) -> list[dict]:
        return self.frames[mark:]


@dataclass
class Env:
    client: object
    owner: str
    provider: Provider
    tts: AsyncMock
    monkeypatch: object
    holds: list = field(default_factory=list)

    def event(self) -> Event:
        """A test-owned event that is set before any socket closes."""
        held = Event()
        self.holds.append(held)
        return held

    def release_all(self) -> None:
        self.provider.release_all()
        for held in self.holds:
            held.set()

    def conv(self, worldline: str = SG, **fields) -> str:
        response = self.client.post(
            "/api/conversations", json={"session_id": self.owner, "worldline": worldline, **fields},
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def params(self, worldline: str = SG) -> dict:
        return {"session_id": self.owner, "worldline": worldline}

    def history(self, cid: str, worldline: str = SG) -> list[tuple[str, str]]:
        response = self.client.get(f"/api/conversations/{cid}/messages", params=self.params(worldline))
        assert response.status_code == 200, response.text
        return [(row["role"], row["content"]) for row in response.json()]

    def listing(self, worldline: str = SG) -> list[dict]:
        response = self.client.get("/api/conversations", params=self.params(worldline))
        assert response.status_code == 200, response.text
        return response.json()

    def chat(self, stack, *, session_id: str | None = None) -> Peer:
        session = stack.enter_context(
            self.client.websocket_connect(f"/ws/chat?session_id={session_id or self.owner}")
        )
        stack.callback(self.release_all)
        return Peer(session)

    def voice(self, stack, worldline: str = SG) -> Peer:
        session = stack.enter_context(
            self.client.websocket_connect(f"/ws/voice?session_id={self.owner}&worldline={worldline}")
        )
        stack.callback(self.release_all)
        return Peer(session)

    def gate(self, target, name: str, when=None, **kwargs) -> Gate:
        gate = install(self.monkeypatch, target, name, Gate(when, **kwargs))
        self.holds.append(gate.release)
        return gate

    def fault(self, target, name: str, error: BaseException, when=None, **kwargs) -> Fault:
        return install(self.monkeypatch, target, name, Fault(error, when, **kwargs))


def auth(peer: Peer, cid: str | None = None, *, worldline: str = SG, tts: bool = True) -> dict:
    peer.send({
        "type": "auth", "protocol_version": 2, "client": "desktop",
        "conversation_id": cid, "conversation_mode": "history" if cid else "draft",
        "enable_tts": tts, "worldline": worldline,
    })
    return peer.expect("session.ready")


def send(peer: Peer, text: str, cid: str | None = None) -> dict:
    """Send and return its settlement: turn.accepted or the rejecting error."""
    frame = {"type": "chat.send", "content": text}
    if cid is not None:
        frame["conversation_id"] = cid
    peer.send(frame)
    while True:
        settled = peer.next()
        if settled["type"] == "turn.accepted":
            return settled
        if settled["type"] == "error" and str(settled.get("code", "")).startswith("send_"):
            return settled


def switch(peer: Peer, cid: str) -> None:
    peer.send({"type": "conversation.switch", "conversation_id": cid, "request_id": cid})


def voice_commit(peer: Peer) -> None:
    peer.send({"type": "voice.start", "sample_rate": 16000, "channels": 1})
    peer.session.send_bytes(b"\x01\x00" * 16000)
    peer.send({"type": "voice.commit"})


def turn_frames(frames: list[dict], turn_id: str) -> list[str]:
    return [f["type"] for f in frames if f.get("turn_id") == turn_id]


@pytest.fixture
def env(app_client, monkeypatch):
    from app.routers import chat_ws, voice_ws
    from app.services.conversations import conversation_service
    from app.services.memory_v11 import jobs

    provider = Provider()
    tts = AsyncMock(return_value=wav())
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value=""))
    monkeypatch.setattr(type(chat_ws.tts_manager), "synthesize_async", tts)
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", lambda *_a, **_k: None)
    monkeypatch.setattr(jobs, "enqueue_memory_job", AsyncMock())
    transcript = {"text": "音声の質問"}

    async def transcribe(_self, pcm, sample_rate, channels):
        return transcript["text"], "happy", 0.9

    monkeypatch.setattr(type(voice_ws.speech_service), "transcribe_pcm", transcribe)
    env = Env(app_client, f"gate-{uuid4()}", provider, tts, monkeypatch)
    yield env
    env.release_all()


async def select_conversation(session_id: str, worldline: str, conversation_id: str) -> dict:
    """Test setup: store a durable selection before any chat connection exists."""
    from datetime import datetime, timezone

    from app.db import get_db, normalize_worldline
    from app.services.conversations import conversation_service

    wl = normalize_worldline(worldline)
    record = await conversation_service.require_owned(conversation_id, session_id, wl)
    db = await get_db("steins_gate", "control")
    try:
        await db.execute(
            """INSERT INTO session_conversation_selections(session_id,worldline,conversation_id,updated_at_utc)
               VALUES(?,?,?,?) ON CONFLICT(session_id,worldline) DO UPDATE SET
                   conversation_id=excluded.conversation_id, updated_at_utc=excluded.updated_at_utc""",
            (session_id, wl, conversation_id, datetime.now(timezone.utc).isoformat()),
        )
        await db.commit()
    finally:
        await db.close()
    return record


async def create_selected(session_id: str, worldline: str, **fields) -> dict:
    """Test setup: create a conversation and store it as the selection."""
    from app.services.conversations import conversation_service

    created = await conversation_service.create(session_id, worldline, **fields)
    return await select_conversation(session_id, worldline, str(created["id"]))


async def load_selected(state, worldline: str = SG) -> None:
    """Test setup: fill a turn state from the selected conversation, as a queued turn's snapshot does."""
    from app.db import normalize_identity_mode
    from app.services.conversation_slots import load_turn_state
    from app.services.conversations import conversation_service

    selected = await conversation_service.get_selected(state.session_id, worldline)
    state.worldline = worldline
    state.conversation_id = str(selected["id"])
    state.conversation_mode = "history"
    state.identity_mode = normalize_identity_mode(selected.get("identity_mode"))
    await load_turn_state(state, worldline, state.conversation_id)

