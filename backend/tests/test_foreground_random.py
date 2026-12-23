"""F1 of the foreground design (599, section 3): a fixed-seed random interleaving.

Two chat connections, one voice connection and HTTP requests act on one
session in a seeded order, with lease replacements, one-shot read and write
faults and requesters that leave mid-request. Every wait is bounded. Once the
run is quiet the case checks the invariants from outside: one settlement per
send, one ending per accepted task while its connection owns the session,
user rows only where their send was accepted (never from voice alone), at
most one chat owner, and a session that is idle and consistent for a fresh
connection.
"""

from __future__ import annotations

import json
import random
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from app.services import foreground, foreground_flows
from app.services.conversations import conversation_service
from foreground_gates import BETA, LEASE_LOST, SG, WAIT, Peer, env, send, voice_commit  # noqa: F401  (env is a fixture)

pytestmark = pytest.mark.timeout(240)

SEEDS = (608, pytest.param(5, id="auth-read-fails"), 6)
STEPS = 200
ENDINGS = ("turn.completed", "turn.history_saved", "turn.cancelled")
INJECTED = ("read failed", "control write failed")
RUNTIME_LOCK_TEST_SECONDS = 0.5


class TimedPeer(Peer):
    def _read(self) -> None:
        try:
            while True:
                message = self.session.receive()
                now = time.monotonic()
                if message["type"] == "websocket.close":
                    self.close_code = message.get("code")
                    self.inbox.put({"type": "<closed>", "code": self.close_code, "@t": now})
                    return
                if message.get("text") is not None:
                    frame = json.loads(message["text"])
                    frame["@t"] = now
                    self.inbox.put(frame)
        except Exception as exc:
            self.inbox.put({"type": "<closed>", "error": type(exc).__name__, "@t": time.monotonic()})

    left = False

    @property
    def closed(self) -> bool:
        return self.left or any(f["type"] == "<closed>" for f in self.frames)

    def leave(self) -> None:
        self.left = True
        self.session.close()


@dataclass
class Chat:
    peer: TimedPeer
    sends: list[str] = field(default_factory=list)
    ready: bool = False


@dataclass
class Erasure:
    conversation_id: str
    started: float
    finished: float | None = None
    erases: bool = False


@dataclass
class Run:
    env: object
    rng: random.Random
    stack: ExitStack
    seed: int = 0
    log: list[str] = field(default_factory=list)
    chats: list[Chat | None] = field(default_factory=lambda: [None, None])
    every_chat: list[Chat] = field(default_factory=list)
    voice: TimedPeer | None = None
    voices: list[TimedPeer] = field(default_factory=list)
    conversations: dict[str, list[str]] = field(default_factory=lambda: {SG: [], BETA: []})
    deleted: dict[str, float] = field(default_factory=dict)
    erasures: list[Erasure] = field(default_factory=list)
    interrupts: list[tuple[float, Chat | None]] = field(default_factory=list)
    withdrawn: set[str] = field(default_factory=set)
    held: list = field(default_factory=list)
    faults: list = field(default_factory=list)
    threads: list = field(default_factory=list)
    counter: int = 0

    def text(self) -> str:
        self.counter += 1
        return f"質問{self.counter:03d}"

    def pick_conversation(self) -> tuple[str, str]:
        worldline = self.rng.choice((SG, SG, BETA))
        live = self.conversations[worldline]
        if not live or self.rng.random() < 0.1:
            return worldline, self.rng.choice([*self.deleted, "missing-conversation"] or ["missing-conversation"])
        return worldline, self.rng.choice(live)

    def interrupt(self, chat: Chat | None) -> None:
        self.interrupts.append((time.monotonic(), chat))

    def erase(self, cid: str, call, *, done: tuple[int, ...]) -> None:
        erasure = Erasure(cid, time.monotonic())
        self.erasures.append(erasure)

        def tracked():
            try:
                response = call()
            finally:
                erasure.finished = time.monotonic()
            pending = response.status_code == 409 and response.json()["detail"]["code"] == "conversation_erasure_pending"
            if response.status_code in done or pending:
                erasure.erases = True
                if pending:
                    erasure.finished = None
            return response

        self.background(tracked)

    def connect_chat(self, slot: int) -> Chat:
        session = self.stack.enter_context(
            self.env.client.websocket_connect(f"/ws/chat?session_id={self.env.owner}")
        )
        chat = Chat(TimedPeer(session))
        self.chats[slot] = chat
        self.every_chat.append(chat)
        return chat

    def open_chat(self) -> Chat | None:
        candidates = [c for c in self.chats if c is not None and not c.peer.closed]
        return self.rng.choice(candidates) if candidates else None

    def background(self, call, *args, **kwargs) -> None:
        result = {}

        def run():
            try:
                result["value"] = call(*args, **kwargs)
            except BaseException as exc:
                result["error"] = exc

        thread = threading.Thread(target=run, daemon=True, name=self.log[-1])
        thread.start()
        self.threads.append((thread, result))

    def join(self) -> None:
        for thread, result in self.threads:
            thread.join(WAIT * 2)
            assert not thread.is_alive(), f"{thread.name} did not finish in time\n{self.server_tasks()}\n{self.trace()}"
            error = result.get("error")
            assert error is None or str(error) in INJECTED, f"{error!r}\n{self.trace()}"
        self.threads.clear()

    def pump(self, within: float = 0.0) -> None:
        peers = [c.peer for c in self.every_chat] + self.voices
        deadline = time.monotonic() + within
        while True:
            for peer in peers:
                while not peer.inbox.empty():
                    peer.frames.append(peer.inbox.get_nowait())
            if time.monotonic() >= deadline:
                return
            time.sleep(0.01)

    def server_tasks(self) -> str:
        async def graphs():
            import asyncio
            return "\n".join(asyncio.format_call_graph(task) for task in asyncio.all_tasks())

        return self.env.client.portal.call(graphs)

    def trace(self) -> str:
        return f"seed={self.seed}; events:\n" + "\n".join(self.log)

    def act(self, step: int) -> None:
        roll = self.rng.random()
        for threshold, action in (
            (0.30, self.chat_send), (0.40, self.switch_conversation), (0.46, self.switch_worldline),
            (0.54, self.reauth), (0.62, self.voice_commit), (0.67, self.delete), (0.70, self.forget),
            (0.73, self.truncate), (0.78, self.config_update), (0.82, self.cancel), (0.86, self.withdraw),
            (0.90, self.http_switch), (0.94, self.fault), (0.97, self.hold), (1.01, self.leave_mid_request),
        ):
            if roll < threshold:
                self.log.append(f"{step:03d} {action.__name__}")
                action()
                return

    def chat_send(self) -> None:
        chat = self.open_chat()
        if chat is None:
            return
        text = self.text()
        frame = {"type": "chat.send", "content": text}
        if self.rng.random() < 0.5:
            frame["conversation_id"] = self.pick_conversation()[1]
        chat.sends.append(text)
        chat.peer.send(frame)
        self.log[-1] += f" {text} {frame.get('conversation_id', '-')}"

    def switch_conversation(self) -> None:
        chat = self.open_chat()
        if chat is not None:
            _, cid = self.pick_conversation()
            self.interrupt(chat)
            chat.peer.send({"type": "conversation.switch", "conversation_id": cid, "request_id": f"s{self.counter}"})
            self.log[-1] += f" {cid}"

    def switch_worldline(self) -> None:
        chat = self.open_chat()
        if chat is not None:
            worldline, mode = self.rng.choice((SG, BETA)), self.rng.choice(("draft", "history"))
            self.interrupt(chat)
            chat.peer.send({"type": "worldline.switch", "target_worldline": worldline,
                            "conversation_mode": mode, "request_id": f"w{self.counter}"})
            self.log[-1] += f" {worldline} {mode}"

    def reauth(self) -> None:
        slot = self.rng.randrange(2)
        chat = self.chats[slot]
        if chat is None or chat.peer.closed or self.rng.random() < 0.3:
            if chat is not None and not chat.peer.closed:
                chat.peer.leave()
            chat = self.connect_chat(slot)
        worldline, cid = self.pick_conversation()
        mode = self.rng.choice(("draft", "history", "history"))
        frame = {"type": "auth", "client": "desktop", "enable_tts": True,
                 "worldline": worldline, "conversation_mode": mode}
        if mode == "history" and self.rng.random() < 0.7:
            frame["conversation_id"] = cid
        self.interrupt(None)
        chat.peer.send(frame)
        self.log[-1] += f" slot{slot} {worldline} {mode} {frame.get('conversation_id', '-')}"

    def voice_commit(self) -> None:
        if self.voice is None or self.voice.closed or self.rng.random() < 0.2:
            self.voice = TimedPeer(self.stack.enter_context(self.env.client.websocket_connect(
                f"/ws/voice?session_id={self.env.owner}&worldline={self.rng.choice((SG, BETA))}"
            )))
            self.voices.append(self.voice)
            self.voice.send({"type": "auth"})
        voice_commit(self.voice)

    def delete(self) -> None:
        worldline, cid = self.pick_conversation()
        if cid not in self.conversations[worldline]:
            return
        self.conversations[worldline].remove(cid)

        def call():
            response = self.env.client.delete(f"/api/conversations/{cid}", params=self.env.params(worldline))
            if response.status_code == 204:
                self.deleted[cid] = time.monotonic()
            elif cid not in self.deleted:
                self.conversations[worldline].append(cid)
            return response

        self.erase(cid, call, done=(204,))
        self.log[-1] += f" {cid}"
        if len(self.conversations[worldline]) < 2:
            self.conversations[worldline].append(self.env.conv(worldline))

    def forget(self) -> None:
        worldline, cid = self.pick_conversation()
        self.erase(cid, lambda: self.env.client.post(f"/api/conversations/{cid}/forget",
                                                    params=self.env.params(worldline),
                                                    json={"forget_long_term": False}), done=(200,))
        self.log[-1] += f" {cid}"

    def truncate(self) -> None:
        worldline, cid = self.pick_conversation()

        def call():
            rows = self.env.client.get(f"/api/conversations/{cid}/messages", params=self.env.params(worldline))
            if rows.status_code != 200 or not rows.json():
                return rows
            ids = [row["id"] for row in rows.json()]
            return self.env.client.post(
                f"/api/conversations/{cid}/truncate", params=self.env.params(worldline),
                json={"from_message_id": ids[-1], "expected_last_message_id": ids[-1]},
            )

        self.erase(cid, call, done=(200,))
        self.log[-1] += f" {cid}"

    def config_update(self) -> None:
        chat = self.open_chat()
        if chat is None:
            return
        frame = self.rng.choice((
            {"type": "config_update", "reasoning_effort": self.rng.choice(("high", "max"))},
            {"type": "config_update", "default_identity_mode": self.rng.choice(("okabe", "self"))},
            {"type": "config_update", "worldline": self.rng.choice((SG, BETA))},
        ))
        if "worldline" in frame:
            self.interrupt(chat)
        chat.peer.send(frame)
        self.log[-1] += f" {sorted(frame)}"

    def cancel(self) -> None:
        chat = self.open_chat()
        if chat is not None:
            self.interrupt(chat)
            chat.peer.send({"type": "turn.cancel"})

    def withdraw(self) -> None:
        chat = self.open_chat()
        if chat is None:
            return
        self.pump()
        accepted = [f["task_id"] for f in chat.peer.frames if f["type"] == "turn.accepted"]
        if accepted:
            task = self.rng.choice(accepted)
            self.withdrawn.add(task)
            chat.peer.send({"type": "turn.withdraw", "task_id": task})

    def http_switch(self) -> None:
        worldline = self.rng.choice((SG, BETA))
        self.interrupt(None)
        self.background(self.env.client.post, "/api/worldline/switch",
                        json={"session_id": self.env.owner, "worldline": worldline})
        self.log[-1] += f" {worldline}"

    def fault(self) -> None:
        if self.rng.random() < 0.5:
            self.faults.append(self.env.fault(conversation_service, "require_owned", RuntimeError("read failed")))
            self.log[-1] += " read"
        else:
            self.faults.append(self.env.fault(
                foreground, "get_db", RuntimeError("control write failed"),
                lambda _w="steins_gate", kind="history", *_a, **_k: kind == "control",
            ))
            self.log[-1] += " control"

    def hold(self) -> None:
        if self.held and self.rng.random() < 0.6:
            self.held.pop(0).finish.set()
            self.log[-1] += " release"
            return
        self.held.append(self.env.provider.hold(f"質問{self.counter + 1:03d}"))
        self.log[-1] += f" 質問{self.counter + 1:03d}"

    def leave_mid_request(self) -> None:
        chat = self.open_chat()
        if chat is None:
            return
        _, cid = self.pick_conversation()
        self.interrupt(chat)
        chat.peer.send({"type": "conversation.switch", "conversation_id": cid, "request_id": "leaving"})
        chat.peer.leave()
        self.log[-1] += f" {cid}"


def settlements(peer: Peer) -> list[dict]:
    return [f for f in peer.frames
            if f["type"] == "turn.accepted" or (f["type"] == "error" and str(f.get("code", "")).startswith("send_"))]


def user_rows(env, worldline: str, cid: str) -> list[str]:
    response = env.client.get(f"/api/conversations/{cid}/messages", params=env.params(worldline))
    if response.status_code == 404:
        return []
    assert response.status_code == 200, response.text
    return [row["content"] for row in response.json() if row["role"] == "user"]


@pytest.mark.parametrize("seed", SEEDS)
def test_f1_random_interleaving_keeps_the_invariants(env, seed):
    env.monkeypatch.setattr(foreground, "RUNTIME_LOCK_SECONDS", RUNTIME_LOCK_TEST_SECONDS)
    env.monkeypatch.setattr(foreground_flows, "RUNTIME_LOCK_SECONDS", RUNTIME_LOCK_TEST_SECONDS)
    quiet = RUNTIME_LOCK_TEST_SECONDS + 0.3
    rng = random.Random(seed)
    with ExitStack() as stack:
        run = Run(env, rng, stack, seed=seed)
        for worldline, count in ((SG, 3), (BETA, 2)):
            run.conversations[worldline] = [env.conv(worldline) for _ in range(count)]
        first = run.connect_chat(0)
        first.peer.send({"type": "auth", "client": "desktop", "enable_tts": True,
                         "worldline": SG, "conversation_mode": "history",
                         "conversation_id": run.conversations[SG][0]})
        for step in range(STEPS):
            run.act(step)
            if rng.random() < 0.3:
                run.join()
            run.pump()
        run.join()
        for fault in run.faults:
            fault.times = 0
        env.release_all()
        for reply in run.held:
            reply.finish.set()
        give_up = time.monotonic() + 90
        seen = -1
        while time.monotonic() < give_up:
            run.pump(quiet)
            total = sum(len(c.peer.frames) for c in run.every_chat) + sum(len(v.frames) for v in run.voices)
            if total == seen:
                break
            seen = total
        assert total == seen, f"the run never went quiet\n{run.trace()}"
        failures = check(run, env)
    assert not failures, "\n".join(failures) + "\n" + run.trace()
    check_registries(run, env)
    check_idle(run, env)


def check(run: Run, env) -> list[str]:
    failures = []
    chats = run.every_chat
    owners = [c for c in chats if not c.peer.closed and any(f["type"] == "session.ready" for f in c.peer.frames)]
    if len(owners) > 1:
        failures.append(f"{len(owners)} chat connections still own the session")
    accepted: dict[str, dict] = {}
    for chat in chats:
        settled = settlements(chat.peer)
        if chat.peer.closed:
            if len(settled) > len(chat.sends):
                failures.append(f"a closed connection got {len(settled)} settlements for {len(chat.sends)} sends")
        elif len(settled) != len(chat.sends):
            failures.append(f"{len(chat.sends)} sends got {len(settled)} settlements")
        for text, frame in zip(chat.sends, settled):
            if frame["type"] == "turn.accepted":
                accepted[text] = frame
        if chat in owners:
            for text, frame in accepted.items():
                if frame not in settled:
                    continue
                endings = [f["type"] for f in chat.peer.frames
                           if f.get("turn_id") == frame["task_id"] and f["type"] in ENDINGS]
                if len(endings) != 1:
                    failures.append(f"{text} ended {endings}")
        for frame in chat.peer.frames:
            if frame["type"] == "<closed>" and frame.get("code") not in (None, LEASE_LOST, 1000):
                failures.append(f"a chat connection closed with {frame.get('code')}")
    rows: dict[str, list[tuple[str, str]]] = {}
    for worldline in (SG, BETA):
        for row in env.listing(worldline):
            for text in user_rows(env, worldline, row["id"]):
                rows.setdefault(text, []).append((worldline, row["id"]))
    if "音声の質問" in rows:
        failures.append(f"a voice transcript was stored without a send: {rows['音声の質問']}")
    for text, places in rows.items():
        if not text.startswith("質問"):
            continue
        frame = accepted.get(text)
        if frame is None:
            failures.append(f"{text} was stored in {places} without being accepted there")
        elif places != [(frame["worldline"], frame["conversation_id"])]:
            failures.append(f"{text} was accepted into {frame['conversation_id']} but stored in {places}")
    for text, frame in accepted.items():
        erased_at = run.deleted.get(frame["conversation_id"])
        if erased_at is not None and frame["@t"] > erased_at + 0.2:
            failures.append(f"{text} was accepted into {frame['conversation_id']} after it was deleted")
    for chat in chats:
        for text, frame in zip(chat.sends, settlements(chat.peer)):
            if frame["type"] == "turn.accepted":
                failures.extend(reconcile(run, env, chat, text, frame))
    return failures


def reconcile(run: Run, env, chat: Chat, text: str, frame: dict) -> list[str]:
    """One accepted send, from its acceptance: its ending must agree with what was stored.

    A send whose connection lost the session may have no ending; every ending names what happened:
    stored (completed or saved), or not stored because it was stopped, withdrawn, erased or failed.
    """
    task, worldline, cid = frame["task_id"], frame["worldline"], frame["conversation_id"]
    endings = [f for f in chat.peer.frames if f.get("turn_id") == task and f["type"] in ENDINGS]
    if not endings:
        return []
    ending = endings[0]
    stored = text in user_rows(env, worldline, cid)
    requested = [e for e in run.erasures if e.conversation_id == cid and e.started <= ending["@t"]]
    if ending["type"] != "turn.cancelled":
        erased_later = any(e.erases and (e.finished is None or e.finished >= frame["@t"])
                           for e in run.erasures if e.conversation_id == cid)
        if not stored and not erased_later:
            return [f"{text} ended {ending['type']} but is not stored in {cid}"]
        return []
    reason = ending.get("reason")
    if stored:
        return [f"{text} ended cancelled ({reason}) but is stored in {cid}"]
    if reason == "withdrawn" and task not in run.withdrawn:
        return [f"{text} ended withdrawn but was never withdrawn"]
    if reason == "erased" and not requested:
        return [f"{text} ended erased but {cid} was never erased before it"]
    if reason == "stopped" and not requested and not any(
        at <= ending["@t"] and source in (None, chat) for at, source in run.interrupts
    ):
        return [f"{text} ended stopped but nothing stopped it"]
    if reason not in ("stopped", "withdrawn", "erased", "failed"):
        return [f"{text} ended cancelled with reason {reason}"]
    return []



def _one_send(env, ending: dict) -> tuple[Run, Chat, dict]:
    cid = env.conv()
    accepted = {"type": "turn.accepted", "task_id": "t1", "worldline": SG, "conversation_id": cid, "@t": 10.0}
    chat = Chat(SimpleNamespace(frames=[accepted, {**ending, "conversation_id": cid, "turn_id": "t1", "@t": 11.0}]))
    return Run(env, random.Random(0), ExitStack()), chat, accepted


@pytest.mark.parametrize("erasure", ["none", "refused", "finished_before_acceptance"])
def test_f1_reconcile_catches_a_completed_send_whose_row_is_missing(env, erasure):
    """[613] P2-5: a completed send without its user row is excused only by an erasure that
    actually erased the conversation after the send was accepted."""
    run, chat, accepted = _one_send(env, {"type": "turn.completed"})
    cid = accepted["conversation_id"]
    if erasure == "refused":
        run.erasures.append(Erasure(cid, 10.5, 10.6, erases=False))
    elif erasure == "finished_before_acceptance":
        run.erasures.append(Erasure(cid, 8.0, 9.0, erases=True))
    assert reconcile(run, env, chat, "質問001", accepted) == [f"質問001 ended turn.completed but is not stored in {cid}"]
    run.erasures.append(Erasure(cid, 10.5, 10.6, erases=True))
    assert reconcile(run, env, chat, "質問001", accepted) == []


def test_f1_reconcile_catches_a_stop_that_nothing_caused(env):
    """[613] P2-5: a send ended as stopped needs a cancel, a move of the foreground or an erasure of
    its conversation before the ending."""
    run, chat, accepted = _one_send(env, {"type": "turn.cancelled", "reason": "stopped", "generation": 1})
    run.interrupts.append((12.0, chat))
    run.interrupts.append((10.5, Chat(SimpleNamespace(frames=[]))))
    assert reconcile(run, env, chat, "質問001", accepted) == ["質問001 ended stopped but nothing stopped it"]
    run.interrupts.append((10.5, chat))
    assert reconcile(run, env, chat, "質問001", accepted) == []

def check_registries(run: Run, env) -> None:
    """Once quiet, no conversation on either worldline is held by a turn or a seal, and backup sees no work."""
    deadline = time.monotonic() + 60
    while True:
        held = []
        for worldline in (SG, BETA):
            for row in env.listing(worldline):
                probe = env.client.post(
                    f"/api/conversations/{row['id']}/truncate", params=env.params(worldline),
                    json={"from_message_id": 10**9, "expected_last_message_id": 10**9},
                )
                code = probe.json()["detail"]["code"]
                if code in ("conversation_busy", "conversation_erasure_pending"):
                    held.append((worldline, row["id"], code))
        backup = env.client.post("/api/data/backups")
        if not held and backup.status_code == 200:
            return
        assert time.monotonic() < deadline, (held, backup.status_code, run.trace())
        time.sleep(0.05)


def check_idle(run: Run, env) -> None:
    """A fresh connection lands on the stored foreground and every conversation takes a turn at once."""
    current = env.client.get("/api/worldline/current", params={"session_id": env.owner}).json()
    with ExitStack() as stack:
        chat = env.chat(stack)
        chat.send({"type": "auth", "client": "desktop", "enable_tts": True,
                   "worldline": current["worldline"], "conversation_mode": "history"})
        ready = chat.expect("session.ready")
        selected = [row["id"] for row in env.listing(current["worldline"]) if row["is_selected"]]
        assert ready["conversation_id"] in selected, (ready, selected, run.trace())
        for row in env.listing(current["worldline"]):
            chat.send({"type": "conversation.switch", "conversation_id": row["id"], "request_id": row["id"]})
            chat.expect("conversation.switched", conversation_id=row["id"])
            accepted = send(chat, f"確認 {row['id']}")
            assert accepted["type"] == "turn.accepted" and accepted["queued"] is False, (accepted, run.trace())
            chat.expect("turn.completed", turn_id=accepted["task_id"])
        voice = env.voice(stack, current["worldline"])
        voice.send({"type": "auth"})
        voice.expect("voice.ready")
        voice_commit(voice)
        final = voice.expect("stt.final")
        assert final.get("preview_id"), (final, run.trace())
        assert voice.drain(0.1) == [], run.trace()
    for cid in run.deleted:
        for worldline in (SG, BETA):
            assert cid not in [row["id"] for row in env.listing(worldline)]
