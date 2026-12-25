"""Real-FastAPI + WebSocket execution harness and 5-invariant oracle for smash-one-second."""

from __future__ import annotations

import base64
from contextlib import ExitStack
from dataclasses import dataclass, field
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import sys
import tempfile
import threading
import time
from typing import Any

from trial.smash_one_second.actions import ActionSpec, IDENTITIES, SequenceSpec, WORLDLINES
from trial.smash_one_second.providers import FakeProviderSuite, FaultProfile, _TOKEN_RE

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.append(str(BACKEND_DIR))

WAIT_TIMEOUT = 8.0
EMO_PREFIX_RE = re.compile(r"^\[EMO:[^\]]+\]\s*")
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAD0lEQVR42mP4jwMwDC0JALoev0GJ6La7AAAAAElFTkSuQmCC"
)
TERMINAL_FRAME_TYPES = frozenset({"turn.completed", "turn.history_saved", "turn.cancelled"})
DEFAULT_KNOWN_DEFECTS: tuple[str, ...] = ("inv1_implicit_conv_resend",)


def matches_known_defect(violation: InvariantViolation, ignored: set[str]) -> bool:
    if not ignored:
        return False
    if violation.invariant in ignored:
        return True
    if (
        "inv1_implicit_conv_resend" in ignored
        and violation.invariant == "INV1_DUPLICATE_USER_MESSAGE"
        and violation.details.get("explicit_conv") is False
        and bool(violation.details.get("send_id"))
    ):
        return True
    return False


@dataclass(frozen=True)
class InvariantViolation:
    invariant: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "invariant": self.invariant,
            "message": self.message,
            "details": self.details,
        }


@dataclass
class RunResult:
    seed: int
    passed: bool
    violations: list[InvariantViolation] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    frames_seen: int = 0
    elapsed_seconds: float = 0.0

    def primary_key(self) -> str | None:
        if not self.violations:
            return None
        return self.violations[0].invariant


class WSClient:
    """Thread-backed WebSocket client for Starlette TestClient with bounded waits."""

    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self._inbox: queue.Queue[dict[str, Any]] = queue.Queue()
        self.frames: list[dict[str, Any]] = []
        self.closed = False
        self.close_code: int | None = None
        self.confirmed_worldline: str = "steins_gate"
        self.confirmed_conversation_id: str | None = None
        self.confirmed_generation: int = 0
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            while True:
                msg = self._ws.receive()
                if msg["type"] == "websocket.close":
                    self.close_code = msg.get("code")
                    self._inbox.put({"type": "<closed>", "code": self.close_code})
                    return
                if msg.get("text") is not None:
                    self._inbox.put(json.loads(msg["text"]))
                elif msg.get("bytes") is not None:
                    self._inbox.put({"type": "<binary>"})
        except Exception as exc:
            self._inbox.put({"type": "<closed>", "error": type(exc).__name__})

    def send(self, frame: dict[str, Any]) -> None:
        self._ws.send_json(frame)

    def close(self) -> None:
        self.closed = True
        try:
            self._ws.close()
        except Exception:
            pass

    def _record(self, frame: dict[str, Any]) -> dict[str, Any]:
        ftype = frame.get("type")
        if ftype == "<closed>":
            self.closed = True
        elif ftype == "session.ready":
            self.confirmed_worldline = str(frame.get("worldline") or self.confirmed_worldline)
            self.confirmed_conversation_id = frame.get("conversation_id")
            self.confirmed_generation = int(frame.get("generation") or 0)
        elif ftype == "conversation.switched":
            self.confirmed_worldline = str(frame.get("worldline") or self.confirmed_worldline)
            self.confirmed_conversation_id = frame.get("conversation_id")
            self.confirmed_generation = int(frame.get("generation") or self.confirmed_generation)
        elif ftype == "worldline.switched":
            self.confirmed_worldline = str(frame.get("worldline") or self.confirmed_worldline)
            self.confirmed_conversation_id = frame.get("conversation_id")
            self.confirmed_generation = int(frame.get("generation") or self.confirmed_generation)
        annotated = {
            **frame,
            "_fg_wl": self.confirmed_worldline,
            "_fg_cid": self.confirmed_conversation_id,
            "_fg_gen": self.confirmed_generation,
            "_idx": len(self.frames),
        }
        self.frames.append(annotated)
        return annotated

    def drain_nowait(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while True:
            try:
                raw = self._inbox.get_nowait()
            except queue.Empty:
                break
            out.append(self._record(raw))
        return out

    def wait_for(self, predicate, timeout: float = WAIT_TIMEOUT) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                raw = self._inbox.get(timeout=min(left, 0.05))
            except queue.Empty:
                if self.closed:
                    return None
                continue
            frame = self._record(raw)
            if predicate(frame):
                return frame
            if frame.get("type") == "<closed>":
                return None


def _backend_supports_cut_in() -> bool:
    return importlib.util.find_spec("app.services.reply_cut") is not None


def _backend_supports_late_subtitles() -> bool:
    try:
        from app.domain.segments import SegmentPipeline

        return hasattr(SegmentPipeline, "translated") and hasattr(SegmentPipeline, "silence")
    except Exception:
        return False


def _accepted_turn_id(frame: dict[str, Any]) -> str | None:
    tid = frame.get("task_id") or frame.get("turn_id")
    return str(tid) if isinstance(tid, str) and tid else None


def _build_cut_payload(
    turn_id: str,
    said: int | None = None,
    heard: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"turn_id": turn_id}
    if said is not None:
        payload["said"] = int(said)
    if heard is not None:
        payload["heard"] = int(heard)
    return payload


def _verify_trial_which_live() -> None:
    which_path = REPO_ROOT / "trial" / "which"
    mode = which_path.read_text(encoding="utf-8").strip()
    if mode != "live":
        raise RuntimeError(f"trial/which must stay 'live', found {mode!r}")


def _reset_backend_caches() -> None:
    from app.services.conversation_slots import registry
    from app.services.chat_sessions import sessions
    from app.services.credentials import credential_store

    sessions.clear()
    registry.clear()
    credential_store.set("deepseek", "fake-offline-token")


class FuzzSession:
    """Executes a single SequenceSpec against a fresh isolated AMADEUS backend."""

    def __init__(self, spec: SequenceSpec) -> None:
        self.spec = spec
        self.owner = f"smash1s-{spec.seed}"
        self.suite = FakeProviderSuite()
        self.trace: list[str] = []
        self.violations: list[InvariantViolation] = []
        self.all_ws_frames: list[dict[str, Any]] = []
        self.token_counter = 0
        self.req_counter = 0
        self.send_id_counter = 0

        # Tracked ground truth
        self.conversations: dict[tuple[str, str], list[str]] = {
            (wl, ident): [] for wl in WORLDLINES for ident in IDENTITIES
        }
        self.conv_scope: dict[str, tuple[str, str]] = {}
        self.erased_conversations: set[str] = set()
        self.partially_truncated_conversations: set[str] = set()
        self.regenerated_conversations: set[str] = set()
        self.sent_tokens: dict[str, dict[str, Any]] = {}
        self.accepted_send_ids: dict[str, str] = {}
        self.cut_turns: dict[str, dict[str, Any]] = {}
        self.cut_in_accepted_tokens: list[dict[str, Any]] = []
        self.late_subtitle_reopen_checks: list[dict[str, Any]] = []
        self.supports_cut_in: bool = _backend_supports_cut_in()
        self.supports_late_subtitles: bool = _backend_supports_late_subtitles()

        self._client: Any = None
        self._client_cm: Any = None
        self._ws_cm: Any = None
        self.ws: WSClient | None = None
        self._headers: dict[str, str] = {}
        self.default_identity_mode: str = "okabe"

    def _next_token(self) -> str:
        self.token_counter += 1
        return f"TOK-S{self.spec.seed}-{self.token_counter:03d}"

    def _next_req(self, prefix: str = "r") -> str:
        self.req_counter += 1
        return f"{prefix}-{self.req_counter}"

    def _next_send_id(self) -> str:
        self.send_id_counter += 1
        return f"sid-{self.spec.seed}-{self.send_id_counter:03d}"

    def _start_server(self) -> None:
        from starlette.testclient import TestClient
        from app.main import app
        from app.security.local_transport import LOCAL_API_TOKEN

        _reset_backend_caches()
        self.default_identity_mode = "okabe"
        headers = {"host": "localhost", "origin": "http://localhost:1420"}
        if LOCAL_API_TOKEN:
            headers["X-Amadeus-Token"] = LOCAL_API_TOKEN
        self._headers = headers
        cm = TestClient(app, base_url="http://localhost", headers=headers)
        self._client = cm.__enter__()
        self._client_cm = cm

    def _stop_server(self) -> None:
        self._close_ws()
        self.suite.release_all()
        if self._client_cm is not None:
            try:
                self._client_cm.__exit__(None, None, None)
            finally:
                self._client_cm = None
                self._client = None

    def _close_ws(self) -> None:
        if self.ws is not None:
            self.ws.drain_nowait()
            self.all_ws_frames.extend(self.ws.frames)
            self.ws.close()
            self.ws = None
        if self._ws_cm is not None:
            try:
                self._ws_cm.__exit__(None, None, None)
            except Exception:
                pass
            self._ws_cm = None

    def _connect_and_auth(
        self,
        *,
        worldline: str = "steins_gate",
        conversation_id: str | None = None,
        mode: str = "history",
        identity_mode: str | None = None,
    ) -> dict[str, Any] | None:
        self._close_ws()
        assert self._client is not None
        self._ws_cm = self._client.websocket_connect(f"/ws/chat?session_id={self.owner}")
        raw_ws = self._ws_cm.__enter__()
        self.ws = WSClient(raw_ws)
        payload: dict[str, Any] = {
            "type": "auth",
            "client": "desktop",
            "enable_tts": True,
            "worldline": worldline,
            "conversation_mode": mode if (mode == "draft" or conversation_id) else "draft",
        }
        if conversation_id and payload["conversation_mode"] == "history":
            payload["conversation_id"] = conversation_id
        if identity_mode:
            payload["default_identity_mode"] = identity_mode
            self.default_identity_mode = identity_mode
        self.ws.send(payload)
        return self.ws.wait_for(lambda f: f.get("type") in ("session.ready", "error"), timeout=WAIT_TIMEOUT)

    def _create_conversation(self, worldline: str, identity_mode: str) -> str:
        assert self._client is not None
        resp = self._client.post(
            "/api/conversations",
            json={
                "session_id": self.owner,
                "worldline": worldline,
                "identity_mode": identity_mode,
            },
        )
        assert resp.status_code == 201, f"create_conversation failed: {resp.status_code} {resp.text}"
        cid = str(resp.json()["id"])
        self.conversations[(worldline, identity_mode)].append(cid)
        self.conv_scope[cid] = (worldline, identity_mode)
        return cid

    def _ensure_conversation(self, worldline: str, identity_mode: str) -> str:
        live = [c for c in self.conversations[(worldline, identity_mode)] if c not in self.erased_conversations]
        if live:
            return live[-1]
        return self._create_conversation(worldline, identity_mode)

    def _current_scope(self) -> tuple[str, str, str | None]:
        assert self.ws is not None
        wl = self.ws.confirmed_worldline
        cid = self.ws.confirmed_conversation_id
        if cid is not None and cid not in self.conv_scope and self._client is not None:
            resp = self._client.get(
                "/api/conversations",
                params={"session_id": self.owner, "worldline": wl},
            )
            if resp.status_code == 200:
                for item in resp.json():
                    if str(item.get("id")) == cid:
                        ident_val = str(item.get("identity_mode") or "okabe")
                        self.conv_scope[cid] = (wl, ident_val)
                        if cid not in self.conversations[(wl, ident_val)]:
                            self.conversations[(wl, ident_val)].append(cid)
                        break
        ident = self.conv_scope.get(cid, (wl, self.default_identity_mode))[1] if cid else self.default_identity_mode
        return wl, ident, cid

    def _send_message(
        self,
        faults: FaultProfile,
        *,
        explicit_conv: bool = True,
        send_id: str | None = None,
        attachment_ids: list[str] | None = None,
        token: str | None = None,
        worldline_override: str | None = None,
        cid_override: str | None = None,
        identity_override: str | None = None,
        cut: dict[str, Any] | None = None,
    ) -> tuple[str, Any]:
        assert self.ws is not None
        tok = token or self._next_token()
        gate = self.suite.register_token(tok, faults)
        wl, ident, cid = self._current_scope()
        target_wl = worldline_override or wl
        target_cid = cid_override if cid_override is not None else cid
        target_ident = identity_override or ident
        if target_cid is None and explicit_conv:
            target_cid = self._ensure_conversation(target_wl, target_ident)
            self._switch_to_conv(target_cid)
            wl, ident, target_cid = self._current_scope()
        if target_cid is not None:
            scope = self.conv_scope.get(target_cid, (target_wl, target_ident))
        else:
            scope = (target_wl, target_ident)

        self.sent_tokens.setdefault(
            tok,
            {
                "worldline": scope[0],
                "identity": scope[1],
                "conversation_id": target_cid,
                "faults": faults,
                "send_id": send_id,
                "explicit_conv": explicit_conv,
            },
        )
        frame: dict[str, Any] = {
            "type": "chat.send",
            "content": f"テスト {tok}",
        }
        if explicit_conv and target_cid is not None:
            frame["conversation_id"] = target_cid
            frame["worldline"] = scope[0]
        if send_id is not None:
            frame["send_id"] = send_id
        if attachment_ids:
            frame["attachment_ids"] = attachment_ids
        if cut is not None:
            frame["cut"] = cut
        self.ws.send(frame)
        return tok, gate

    def _switch_to_conv(self, cid: str) -> dict[str, Any] | None:
        assert self.ws is not None
        req = self._next_req("sw")
        self.ws.send({"type": "conversation.switch", "conversation_id": cid, "request_id": req})
        return self.ws.wait_for(
            lambda f: f.get("type") in ("conversation.switched", "conversation.switch_error")
            and f.get("request_id") == req,
            timeout=WAIT_TIMEOUT,
        )

    def _wait_backend_idle(self, timeout: float = WAIT_TIMEOUT) -> bool:
        from app.services.chat_sessions import sessions

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.ws is not None:
                self.ws.drain_nowait()
            session = sessions.get(self.owner)
            if session is None:
                return True
            has_work = session.turn_queue.has_work()
            bg = [t for t in getattr(session, "background_tasks", set()) if not t.done()]
            if not has_work and not bg:
                if self.ws is not None:
                    self.ws.drain_nowait()
                return True
            time.sleep(0.01)
        return False

    def _perform_takeover_ws(
        self,
        *,
        wl: str,
        cid: str,
        gate: Any,
        reauth_mode: str,
        send_after: bool,
    ) -> None:
        assert self._client is not None
        assert self.ws is not None
        old_ws = self.ws
        old_ws_cm = self._ws_cm

        new_ws_cm = self._client.websocket_connect(f"/ws/chat?session_id={self.owner}")
        raw_ws2 = new_ws_cm.__enter__()
        new_ws = WSClient(raw_ws2)
        auth_payload: dict[str, Any] = {
            "type": "auth",
            "client": "desktop",
            "enable_tts": True,
            "worldline": wl,
            "conversation_mode": reauth_mode,
        }
        if reauth_mode == "history":
            auth_payload["conversation_id"] = cid
        new_ws.send(auth_payload)
        ready = new_ws.wait_for(lambda f: f.get("type") in ("session.ready", "error"), timeout=WAIT_TIMEOUT)

        self.ws = new_ws
        self._ws_cm = new_ws_cm
        gate.release.set()

        closed_frame = old_ws.wait_for(lambda f: f.get("type") == "<closed>", timeout=WAIT_TIMEOUT)
        if closed_frame is None:
            self.violations.append(
                InvariantViolation(
                    "INV2_DISPLACED_WS_NOT_CLOSED",
                    "Displaced WebSocket did not close after second client lease takeover",
                    {"conversation_id": cid, "new_ready": bool(ready and ready.get("type") == "session.ready")},
                )
            )

        post_tok: str | None = None
        if send_after and ready and ready.get("type") == "session.ready":
            post_tok, post_gate = self._send_message(FaultProfile(), explicit_conv=True)
            post_gate.release.set()
            self.ws.wait_for(lambda f: f.get("type") in TERMINAL_FRAME_TYPES, timeout=WAIT_TIMEOUT)

        old_ws.drain_nowait()
        saw_closed = False
        for frame in old_ws.frames:
            ftype = frame.get("type")
            if ftype == "<closed>":
                saw_closed = True
                continue
            if saw_closed and ftype in ("segment.ready", "segment.text", "segment.translation", "segment.translated", "segment.audio"):
                self.violations.append(
                    InvariantViolation(
                        "INV2_DISPLACED_WS_LEAK",
                        f"Displaced WebSocket received {ftype} after close during lease takeover",
                        {"frame_type": ftype, "turn_id": frame.get("turn_id")},
                    )
                )
            frame_payload = f"{frame.get('text') or ''} {frame.get('ja') or ''} {frame.get('zh') or ''}"
            if post_tok and post_tok in frame_payload:
                self.violations.append(
                    InvariantViolation(
                        "INV2_DISPLACED_WS_LEAK",
                        f"Displaced WebSocket received post-takeover token {post_tok}",
                        {"frame_type": ftype, "token": post_tok},
                    )
                )

        self.all_ws_frames.extend(old_ws.frames)
        old_ws.close()
        if old_ws_cm is not None:
            try:
                old_ws_cm.__exit__(None, None, None)
            except Exception:
                pass

    def _check_no_emit_after_truncate(self, cid: str, watermark: int) -> None:
        assert self.ws is not None
        self.ws.drain_nowait()
        for frame in self.ws.frames[watermark:]:
            ftype = frame.get("type")
            if ftype in ("segment.ready", "segment.text", "segment.translation", "segment.translated", "segment.audio"):
                fcid = frame.get("conversation_id") or frame.get("_fg_cid")
                if fcid == cid:
                    self.violations.append(
                        InvariantViolation(
                            "INV2_EMIT_AFTER_TRUNCATE",
                            f"Conversation {cid} emitted {ftype} after HTTP 200 truncate",
                            {"conversation_id": cid, "frame_type": ftype, "turn_id": frame.get("turn_id")},
                        )
                    )

    def _check_no_emit_after_cut_cancel(self, target_tid: str, watermark: int) -> None:
        assert self.ws is not None
        if not self.supports_cut_in and not self.supports_late_subtitles:
            return
        self.ws.drain_nowait()
        for frame in self.ws.frames[watermark:]:
            ftype = frame.get("type")
            if (
                ftype in ("segment.ready", "segment.text", "segment.translation", "segment.translated", "segment.audio")
                and frame.get("turn_id") == target_tid
            ):
                inv = "INV2_LATE_SUBTITLE_AFTER_CANCEL" if ftype == "segment.translated" else "INV2_EMIT_AFTER_CUT_IN"
                self.violations.append(
                    InvariantViolation(
                        inv,
                        f"Cut/cancelled turn {target_tid} emitted {ftype} after turn.cancel",
                        {"turn_id": target_tid, "frame_type": ftype, "via": "turn.cancel"},
                    )
                )

    def _start_cuttable_turn(
        self,
        faults: FaultProfile,
        *,
        wl: str,
        cid: str,
        wait_stage: str = "seg_1",
    ) -> tuple[str, str | None, Any]:
        assert self.ws is not None
        sid = self._next_send_id()
        tok, gate = self._send_message(
            faults,
            explicit_conv=True,
            send_id=sid,
            cid_override=cid,
            worldline_override=wl,
        )
        accepted = self.ws.wait_for(
            lambda f: (f.get("type") == "turn.accepted" and _accepted_turn_id(f) == sid)
            or f.get("type") == "error",
            timeout=WAIT_TIMEOUT,
        )
        if not accepted or accepted.get("type") != "turn.accepted":
            gate.release.set()
            return tok, None, gate

        tid = _accepted_turn_id(accepted)
        if tid is None:
            gate.release.set()
            return tok, None, gate
        if wait_stage == "completed":
            gate.release.set()
            if faults.late_translation and not self.supports_late_subtitles:
                self.suite.get_translation_gate(tok).release.set()
            self.ws.wait_for(
                lambda f: f.get("type") in TERMINAL_FRAME_TYPES and f.get("turn_id") == tid,
                timeout=WAIT_TIMEOUT,
            )
            if faults.late_translation and self.supports_late_subtitles:
                self.suite.get_translation_gate(tok).entered.wait(timeout=1.5)
            else:
                self._wait_backend_idle()
        elif wait_stage == "pre_segment":
            if (
                faults.model in ("slow", "stall")
                or faults.search in ("slow", "stall")
                or faults.translation in ("slow", "stall")
                or faults.tts in ("slow", "stall")
            ):
                wait_gate = self.suite.get_translation_gate(tok) if (faults.late_translation and faults.model not in ("slow", "stall") and faults.search not in ("slow", "stall")) else gate
                wait_gate.entered.wait(timeout=1.5)
            else:
                self.ws.wait_for(
                    lambda f: f.get("type") in ("turn.started", "segment.text", *TERMINAL_FRAME_TYPES)
                    and f.get("turn_id") == tid,
                    timeout=1.5,
                )
        else:
            needed = 2 if wait_stage == "seg_2" else 1
            seen_ready = 0
            deadline = time.monotonic() + 1.5
            while seen_ready < needed and time.monotonic() < deadline:
                if gate.entered.is_set() and seen_ready >= (1 if wait_stage == "seg_2" else 0):
                    break
                frame = self.ws.wait_for(
                    lambda f: f.get("turn_id") == tid
                    and f.get("type") in ("segment.ready", *TERMINAL_FRAME_TYPES),
                    timeout=min(0.25, max(0.02, deadline - time.monotonic())),
                )
                if frame is None:
                    if gate.entered.is_set():
                        break
                    continue
                if frame.get("type") == "segment.ready":
                    seen_ready += 1
                else:
                    break
        return tok, tid, gate

    def _record_cut(
        self,
        *,
        target_tid: str,
        cid: str,
        wl: str,
        said: int | None,
        heard: int | None,
        cut_by_turn_id: str | None = None,
        via_cancel: bool = False,
        disconnected_before_cut: bool = False,
    ) -> None:
        if target_tid in self.cut_turns:
            return
        self.cut_turns[target_tid] = {
            "cid": cid,
            "wl": wl,
            "said": said,
            "heard": heard,
            "cut_by_turn_id": cut_by_turn_id,
            "via_cancel": via_cancel,
            "disconnected_before_cut": disconnected_before_cut,
        }

    def _execute_action(self, step: int, action: ActionSpec) -> None:
        assert self.ws is not None
        op = action.op
        p = action.params
        faults = action.faults
        self.trace.append(f"{step:02d} {op} params={p} faults={faults.to_dict()}")

        self.ws.drain_nowait()
        if self.ws.closed:
            wl = self.ws.confirmed_worldline
            cid = self._ensure_conversation(wl, "okabe")
            self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")

        if op == "send":
            tok, gate = self._send_message(faults, explicit_conv=bool(p.get("explicit_conv", True)))
            if faults.model in ("slow", "stall") or faults.translation in ("slow", "stall") or faults.tts in ("slow", "stall") or faults.search in ("slow", "stall"):
                gate.entered.wait(timeout=2.0)
                gate.release.set()
            if p.get("wait_settle"):
                self.ws.wait_for(
                    lambda f: f.get("type") in TERMINAL_FRAME_TYPES or f.get("type") == "error",
                    timeout=WAIT_TIMEOUT,
                )

        elif op == "rapid_send":
            burst = int(p.get("burst", 2))
            gates = []
            for _ in range(burst):
                _, gate = self._send_message(faults, explicit_conv=bool(p.get("explicit_conv", True)))
                gates.append(gate)
            for gate in gates:
                gate.release.set()

        elif op == "prestart_burst":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            mode = str(p.get("mode", "distinct_send_ids"))
            burst = int(p.get("burst", 2))
            cancel_kind = str(p.get("cancel_kind", "none"))
            gates = []

            if mode == "distinct_send_ids":
                for _ in range(burst):
                    sid = self._next_send_id()
                    _, gate = self._send_message(
                        faults, explicit_conv=True, send_id=sid, cid_override=cid, worldline_override=wl
                    )
                    gates.append(gate)
                if cancel_kind in ("turn.cancel", "voice.stop"):
                    self.ws.send({"type": cancel_kind})
                for gate in gates:
                    gate.release.set()

            elif mode == "same_send_id_explicit":
                sid = self._next_send_id()
                tok = self._next_token()
                for _ in range(burst):
                    _, gate = self._send_message(
                        faults, explicit_conv=True, send_id=sid, token=tok, cid_override=cid, worldline_override=wl
                    )
                    gates.append(gate)
                if cancel_kind in ("turn.cancel", "voice.stop"):
                    self.ws.send({"type": cancel_kind})
                for gate in gates:
                    gate.release.set()

            elif mode == "send_cancel_race":
                sid = self._next_send_id()
                _, gate1 = self._send_message(
                    faults, explicit_conv=True, send_id=sid, cid_override=cid, worldline_override=wl
                )
                gates.append(gate1)
                self.ws.send({"type": cancel_kind if cancel_kind in ("turn.cancel", "voice.stop") else "turn.cancel"})
                if p.get("follow_up_send"):
                    _, gate2 = self._send_message(
                        FaultProfile(), explicit_conv=True, send_id=self._next_send_id(),
                        cid_override=cid, worldline_override=wl,
                    )
                    gates.append(gate2)
                for gate in gates:
                    gate.release.set()

            else:
                self.suite.release_all()
                self._wait_backend_idle()
                msgs = self._client.get(
                    f"/api/conversations/{cid}/messages",
                    params={"session_id": self.owner, "worldline": wl},
                ).json()
                if not (len(msgs) >= 2 and msgs[-1]["role"] == "assistant"):
                    _, g = self._send_message(FaultProfile(), explicit_conv=True, cid_override=cid, worldline_override=wl)
                    g.release.set()
                    self._wait_backend_idle()
                    msgs = self._client.get(
                        f"/api/conversations/{cid}/messages",
                        params={"session_id": self.owner, "worldline": wl},
                    ).json()
                if len(msgs) >= 2 and msgs[-1]["role"] == "assistant":
                    last_asst_id = int(msgs[-1]["id"])
                    last_user_tok = _TOKEN_RE.search(str(msgs[-2].get("content") or ""))
                    regen_gate = self.suite.register_token(last_user_tok.group(0), faults) if last_user_tok else None
                    resp = self._client.post(
                        f"/api/conversations/{cid}/regenerate",
                        params={"session_id": self.owner, "worldline": wl},
                        json={"message_id": last_asst_id},
                    )
                    if resp.status_code == 202:
                        self.regenerated_conversations.add(cid)
                        self.ws.send(
                            {"type": cancel_kind if cancel_kind in ("turn.cancel", "voice.stop") else "turn.cancel"}
                        )
                        if p.get("follow_up_send"):
                            _, gate2 = self._send_message(
                                FaultProfile(), explicit_conv=True, send_id=self._next_send_id(),
                                cid_override=cid, worldline_override=wl,
                            )
                            gate2.release.set()
                    elif resp.status_code >= 500:
                        self.violations.append(
                            InvariantViolation(
                                "INV5_REGENERATE_SERVER_ERROR",
                                f"Regenerate returned HTTP {resp.status_code}: {resp.text[:200]}",
                                {"conversation_id": cid, "status_code": resp.status_code},
                            )
                        )
                    if regen_gate is not None:
                        regen_gate.release.set()

        elif op == "stop":
            kind = str(p.get("kind", "turn.cancel"))
            _, gate = self._send_message(faults, explicit_conv=True)
            gate.entered.wait(timeout=2.0)
            self.ws.send({"type": kind})
            self.ws.wait_for(
                lambda f: (f.get("type") == "status" and f.get("state") in ("cancelled", "voice_stopped"))
                or f.get("type") in ("turn.cancelled", "error"),
                timeout=WAIT_TIMEOUT,
            )
            gate.release.set()

        elif op == "send_while_speaking":
            wait_for = str(p.get("wait_for", "segment.text"))
            _, gate1 = self._send_message(faults, explicit_conv=True)
            self.ws.wait_for(lambda f: f.get("type") in (wait_for, "turn.started", "error"), timeout=2.5)
            _, gate2 = self._send_message(FaultProfile(), explicit_conv=True)
            gate1.release.set()
            gate2.release.set()
            self.ws.wait_for(lambda f: f.get("type") in TERMINAL_FRAME_TYPES, timeout=WAIT_TIMEOUT)

        elif op == "regenerate":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            # Ensure at least one completed user+assistant pair exists
            self.suite.release_all()
            self._wait_backend_idle()
            msgs = self._client.get(
                f"/api/conversations/{cid}/messages",
                params={"session_id": self.owner, "worldline": wl},
            ).json()
            if not (len(msgs) >= 2 and msgs[-1]["role"] == "assistant"):
                _, g = self._send_message(FaultProfile(), explicit_conv=True, cid_override=cid, worldline_override=wl)
                g.release.set()
                self._wait_backend_idle()
                msgs = self._client.get(
                    f"/api/conversations/{cid}/messages",
                    params={"session_id": self.owner, "worldline": wl},
                ).json()
            if len(msgs) >= 2 and msgs[-1]["role"] == "assistant":
                last_asst_id = int(msgs[-1]["id"])
                last_user_tok = _TOKEN_RE.search(str(msgs[-2].get("content") or ""))
                speaking_gate = None
                if p.get("while_speaking"):
                    _, speaking_gate = self._send_message(
                        faults, explicit_conv=True, cid_override=cid, worldline_override=wl
                    )
                    speaking_gate.entered.wait(timeout=1.5)
                regen_gate = None
                if last_user_tok and not p.get("while_speaking"):
                    regen_gate = self.suite.register_token(last_user_tok.group(0), faults)
                resp = self._client.post(
                    f"/api/conversations/{cid}/regenerate",
                    params={"session_id": self.owner, "worldline": wl},
                    json={"message_id": last_asst_id},
                )
                if resp.status_code == 202:
                    self.regenerated_conversations.add(cid)
                    interrupt_with = str(p.get("interrupt_with", "none"))
                    if regen_gate is not None:
                        regen_gate.entered.wait(timeout=1.5)
                    if interrupt_with == "stop":
                        self.ws.send({"type": "turn.cancel"})
                    elif interrupt_with == "switch_conversation":
                        other = self._create_conversation(wl, ident)
                        self._switch_to_conv(other)
                    elif interrupt_with == "delete":
                        del_resp = self._client.delete(
                            f"/api/conversations/{cid}",
                            params={"session_id": self.owner, "worldline": wl, "forget_long_term": "true"},
                        )
                        if del_resp.status_code in (204, 409):
                            self.erased_conversations.add(cid)
                        fresh = self._ensure_conversation(wl, ident)
                        self._switch_to_conv(fresh)
                    elif interrupt_with == "truncate":
                        cur_msgs = self._client.get(
                            f"/api/conversations/{cid}/messages",
                            params={"session_id": self.owner, "worldline": wl},
                        ).json()
                        if cur_msgs:
                            tr_resp = self._client.post(
                                f"/api/conversations/{cid}/truncate",
                                params={"session_id": self.owner, "worldline": wl},
                                json={
                                    "from_message_id": int(cur_msgs[0]["id"]),
                                    "expected_last_message_id": int(cur_msgs[-1]["id"]),
                                },
                            )
                            if tr_resp.status_code >= 500:
                                self.violations.append(
                                    InvariantViolation(
                                        "INV5_TRUNCATE_SERVER_ERROR",
                                        f"Truncate returned HTTP {tr_resp.status_code}: {tr_resp.text[:200]}",
                                        {"conversation_id": cid, "status_code": tr_resp.status_code},
                                    )
                                )
                            elif tr_resp.status_code == 200:
                                self.erased_conversations.add(cid)
                                self.ws.drain_nowait()
                                watermark = len(self.ws.frames)
                                if regen_gate is not None:
                                    regen_gate.release.set()
                                self._wait_backend_idle()
                                self._check_no_emit_after_truncate(cid, watermark)
                    if regen_gate is not None:
                        regen_gate.release.set()
                elif resp.status_code >= 500:
                    self.violations.append(
                        InvariantViolation(
                            "INV5_REGENERATE_SERVER_ERROR",
                            f"Regenerate returned HTTP {resp.status_code}: {resp.text[:200]}",
                            {"conversation_id": cid, "status_code": resp.status_code},
                        )
                    )
                if speaking_gate is not None:
                    speaking_gate.release.set()

        elif op == "switch_conversation":
            wl, ident, cid = self._current_scope()
            gate = None
            if p.get("mid_stream"):
                _, gate = self._send_message(faults, explicit_conv=True)
                gate.entered.wait(timeout=1.5)
            live = [c for c in self.conversations[(wl, ident)] if c not in self.erased_conversations and c != cid]
            if p.get("create_new") or not live:
                target = self._create_conversation(wl, ident)
            else:
                target = live[0]
            self._switch_to_conv(target)
            if gate is not None:
                gate.release.set()

        elif op == "switch_worldline":
            target_wl = str(p.get("target_worldline", "beta"))
            mode = str(p.get("mode", "history"))
            gate = None
            if p.get("mid_stream"):
                _, gate = self._send_message(faults, explicit_conv=True)
                gate.entered.wait(timeout=1.5)
            target_cid = self._ensure_conversation(target_wl, "okabe") if mode == "history" else None
            req = self._next_req("wl")
            frame: dict[str, Any] = {
                "type": "worldline.switch",
                "target_worldline": target_wl,
                "conversation_mode": mode,
                "request_id": req,
            }
            if target_cid is not None:
                frame["conversation_id"] = target_cid
            self.ws.send(frame)
            self.ws.wait_for(
                lambda f: f.get("type") in ("worldline.switched", "worldline.switch_error")
                and f.get("request_id") == req,
                timeout=WAIT_TIMEOUT,
            )
            if gate is not None:
                gate.release.set()

        elif op == "switch_identity":
            target_ident = str(p.get("target_identity", "self"))
            wl, _, _ = self._current_scope()
            mid_gate = None
            if p.get("mid_stream"):
                _, mid_gate = self._send_message(faults, explicit_conv=True)
                mid_gate.entered.wait(timeout=1.5)
            target_cid = self._ensure_conversation(wl, target_ident)
            self._switch_to_conv(target_cid)
            if mid_gate is not None:
                mid_gate.release.set()
            if p.get("send_after", True):
                post_faults = FaultProfile() if p.get("mid_stream") else faults
                _, gate = self._send_message(
                    post_faults, explicit_conv=True, cid_override=target_cid, worldline_override=wl
                )
                gate.release.set()

        elif op == "disconnect_reconnect":
            wl, ident, cid = self._current_scope()
            gate = None
            if p.get("mid_stream"):
                _, gate = self._send_message(faults, explicit_conv=True)
                gate.entered.wait(timeout=1.5)
            self._close_ws()
            if gate is not None:
                gate.release.set()
            reauth_mode = str(p.get("reauth_mode", "history"))
            target_cid = cid if (cid and cid not in self.erased_conversations) else self._ensure_conversation(wl, ident)
            self._connect_and_auth(
                worldline=wl,
                conversation_id=target_cid if reauth_mode == "history" else None,
                mode=reauth_mode,
            )

        elif op == "takeover_ws":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            _, gate = self._send_message(faults, explicit_conv=True, cid_override=cid, worldline_override=wl)
            gate.entered.wait(timeout=1.5)
            self._perform_takeover_ws(
                wl=wl,
                cid=cid,
                gate=gate,
                reauth_mode=str(p.get("reauth_mode", "history")),
                send_after=bool(p.get("send_after", True)),
            )

        elif op == "resend_same_send_id":
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            sid = self._next_send_id()
            tok = self._next_token()
            timing = str(p.get("timing", "immediate"))
            explicit_conv = bool(p.get("explicit_conv", True))
            _, gate = self._send_message(
                faults, explicit_conv=explicit_conv, send_id=sid, token=tok,
                cid_override=cid, worldline_override=wl,
            )
            if timing == "immediate":
                self._send_message(
                    faults, explicit_conv=explicit_conv, send_id=sid, token=tok,
                    cid_override=cid, worldline_override=wl,
                )
                gate.release.set()
            elif timing == "mid_stream":
                gate.entered.wait(timeout=1.5)
                self._send_message(
                    faults, explicit_conv=explicit_conv, send_id=sid, token=tok,
                    cid_override=cid, worldline_override=wl,
                )
                gate.release.set()
            elif timing == "after_reopen":
                gate.release.set()
                self._wait_backend_idle()
                self._stop_server()
                self._start_server()
                self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")
                self._send_message(
                    FaultProfile(), explicit_conv=explicit_conv, send_id=sid, token=tok,
                    cid_override=cid, worldline_override=wl,
                )
            elif timing == "after_reopen_mid_stream":
                gate.entered.wait(timeout=1.5)
                self._stop_server()
                gate.release.set()
                self._start_server()
                self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")
                self._send_message(
                    FaultProfile(), explicit_conv=explicit_conv, send_id=sid, token=tok,
                    cid_override=cid, worldline_override=wl,
                )
            else:
                gate.entered.wait(timeout=1.5)
                self._close_ws()
                gate.release.set()
                self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")
                self._send_message(
                    FaultProfile(), explicit_conv=explicit_conv, send_id=sid, token=tok,
                    cid_override=cid, worldline_override=wl,
                )

        elif op == "delete_speaking_turn":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            att_ids: list[str] | None = None
            if p.get("with_attachment"):
                att_resp = self._client.post(
                    f"/api/conversations/{cid}/attachments",
                    params={"session_id": self.owner, "worldline": wl, "name": "erase_me.txt"},
                    content=b"attachment on speaking turn to be erased",
                    headers={**self._headers, "content-type": "text/plain"},
                )
                if att_resp.status_code == 201:
                    att_ids = [att_resp.json()["id"]]
            _, gate = self._send_message(
                faults, explicit_conv=True, attachment_ids=att_ids, cid_override=cid, worldline_override=wl
            )
            gate.entered.wait(timeout=1.5)
            erasure_op = str(p.get("erasure_op", "delete"))
            if erasure_op == "delete":
                resp = self._client.delete(
                    f"/api/conversations/{cid}",
                    params={"session_id": self.owner, "worldline": wl, "forget_long_term": "true"},
                )
                if resp.status_code in (204, 409):
                    self.erased_conversations.add(cid)
            elif erasure_op == "forget":
                resp = self._client.post(
                    f"/api/conversations/{cid}/forget",
                    params={"session_id": self.owner, "worldline": wl},
                    json={"forget_long_term": True},
                )
                if resp.status_code in (200, 409):
                    self.erased_conversations.add(cid)
            else:
                msgs = self._client.get(
                    f"/api/conversations/{cid}/messages",
                    params={"session_id": self.owner, "worldline": wl},
                ).json()
                if msgs:
                    resp = self._client.post(
                        f"/api/conversations/{cid}/truncate",
                        params={"session_id": self.owner, "worldline": wl},
                        json={
                            "from_message_id": int(msgs[0]["id"]),
                            "expected_last_message_id": int(msgs[-1]["id"]),
                        },
                    )
                    if resp.status_code == 200:
                        self.erased_conversations.add(cid)
            gate.release.set()
            # Ensure we have a live conversation to continue on
            fresh = self._ensure_conversation(wl, ident)
            self._switch_to_conv(fresh)

        elif op == "mid_turn_truncate":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            self.suite.release_all()
            self._wait_backend_idle()
            msgs = self._client.get(
                f"/api/conversations/{cid}/messages",
                params={"session_id": self.owner, "worldline": wl},
            ).json()
            if not (len(msgs) >= 2 and msgs[-1]["role"] == "assistant"):
                _, g = self._send_message(FaultProfile(), explicit_conv=True, cid_override=cid, worldline_override=wl)
                g.release.set()
                self._wait_backend_idle()
                msgs = self._client.get(
                    f"/api/conversations/{cid}/messages",
                    params={"session_id": self.owner, "worldline": wl},
                ).json()

            phase = str(p.get("phase", "mid_stream"))
            mutation = str(p.get("mutation", "truncate_partial"))
            active_gate = None
            if phase == "mid_regenerate" and len(msgs) >= 2 and msgs[-1]["role"] == "assistant":
                last_asst_id = int(msgs[-1]["id"])
                last_user_tok = _TOKEN_RE.search(str(msgs[-2].get("content") or ""))
                if last_user_tok:
                    active_gate = self.suite.register_token(last_user_tok.group(0), faults)
                reg_resp = self._client.post(
                    f"/api/conversations/{cid}/regenerate",
                    params={"session_id": self.owner, "worldline": wl},
                    json={"message_id": last_asst_id},
                )
                if reg_resp.status_code == 202:
                    self.regenerated_conversations.add(cid)
                    if active_gate is not None:
                        active_gate.entered.wait(timeout=1.5)
                elif reg_resp.status_code >= 500:
                    self.violations.append(
                        InvariantViolation(
                            "INV5_REGENERATE_SERVER_ERROR",
                            f"Regenerate returned HTTP {reg_resp.status_code}: {reg_resp.text[:200]}",
                            {"conversation_id": cid, "status_code": reg_resp.status_code},
                        )
                    )
            else:
                _, active_gate = self._send_message(
                    faults, explicit_conv=True, cid_override=cid, worldline_override=wl
                )
                active_gate.entered.wait(timeout=1.5)

            cur_msgs = self._client.get(
                f"/api/conversations/{cid}/messages",
                params={"session_id": self.owner, "worldline": wl},
            ).json()
            if mutation in ("truncate_partial", "truncate_all") and cur_msgs:
                user_msgs = [m for m in cur_msgs if m.get("role") == "user"]
                if mutation == "truncate_partial" and len(user_msgs) >= 2:
                    from_id = int(user_msgs[-1]["id"])
                else:
                    from_id = int(cur_msgs[0]["id"])
                tr_resp = self._client.post(
                    f"/api/conversations/{cid}/truncate",
                    params={"session_id": self.owner, "worldline": wl},
                    json={
                        "from_message_id": from_id,
                        "expected_last_message_id": int(cur_msgs[-1]["id"]),
                    },
                )
                if tr_resp.status_code >= 500:
                    self.violations.append(
                        InvariantViolation(
                            "INV5_TRUNCATE_SERVER_ERROR",
                            f"Truncate returned HTTP {tr_resp.status_code}: {tr_resp.text[:200]}",
                            {"conversation_id": cid, "status_code": tr_resp.status_code},
                        )
                    )
                elif tr_resp.status_code == 200:
                    if from_id == int(cur_msgs[0]["id"]):
                        self.erased_conversations.add(cid)
                    else:
                        self.partially_truncated_conversations.add(cid)
                    self.ws.drain_nowait()
                    watermark = len(self.ws.frames)
                    if active_gate is not None:
                        active_gate.release.set()
                    self._wait_backend_idle()
                    self._check_no_emit_after_truncate(cid, watermark)
            elif mutation == "delete":
                del_resp = self._client.delete(
                    f"/api/conversations/{cid}",
                    params={"session_id": self.owner, "worldline": wl, "forget_long_term": "true"},
                )
                if del_resp.status_code in (204, 409):
                    self.erased_conversations.add(cid)
            elif mutation == "forget":
                fg_resp = self._client.post(
                    f"/api/conversations/{cid}/forget",
                    params={"session_id": self.owner, "worldline": wl},
                    json={"forget_long_term": True},
                )
                if fg_resp.status_code in (200, 409):
                    self.erased_conversations.add(cid)

            if active_gate is not None:
                active_gate.release.set()
            if cid in self.erased_conversations:
                fresh = self._ensure_conversation(wl, ident)
                self._switch_to_conv(fresh)

        elif op == "interrupt_translation_tts":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            _, gate = self._send_message(faults, explicit_conv=True, cid_override=cid, worldline_override=wl)
            if faults.tts == "stall":
                gate.entered.wait(timeout=1.5)
            else:
                self.ws.wait_for(
                    lambda f: f.get("type") in ("segment.text", "segment.translation", "turn.started", "error"),
                    timeout=1.5,
                )

            interrupter = str(p.get("interrupter", "switch_conversation"))
            if interrupter == "switch_conversation":
                target = self._create_conversation(wl, ident)
                self._switch_to_conv(target)
                gate.release.set()
                if p.get("send_after", True):
                    _, g2 = self._send_message(FaultProfile(), explicit_conv=True, cid_override=target, worldline_override=wl)
                    g2.release.set()
            elif interrupter == "switch_worldline":
                target_wl = str(p.get("target_worldline", "beta"))
                mode = str(p.get("reauth_mode", "history"))
                target_cid = self._ensure_conversation(target_wl, "okabe") if mode == "history" else None
                req = self._next_req("wl")
                frame: dict[str, Any] = {
                    "type": "worldline.switch",
                    "target_worldline": target_wl,
                    "conversation_mode": mode,
                    "request_id": req,
                }
                if target_cid is not None:
                    frame["conversation_id"] = target_cid
                self.ws.send(frame)
                self.ws.wait_for(
                    lambda f: f.get("type") in ("worldline.switched", "worldline.switch_error")
                    and f.get("request_id") == req,
                    timeout=WAIT_TIMEOUT,
                )
                gate.release.set()
                if p.get("send_after", True) and target_cid is not None:
                    _, g2 = self._send_message(
                        FaultProfile(), explicit_conv=True, cid_override=target_cid, worldline_override=target_wl
                    )
                    g2.release.set()
            elif interrupter == "switch_identity":
                target_ident = str(p.get("target_identity", "self"))
                target_cid = self._ensure_conversation(wl, target_ident)
                self._switch_to_conv(target_cid)
                gate.release.set()
                if p.get("send_after", True):
                    _, g2 = self._send_message(
                        FaultProfile(), explicit_conv=True, cid_override=target_cid, worldline_override=wl
                    )
                    g2.release.set()
            else:
                self._perform_takeover_ws(
                    wl=wl,
                    cid=cid,
                    gate=gate,
                    reauth_mode=str(p.get("reauth_mode", "history")),
                    send_after=bool(p.get("send_after", True)),
                )

        elif op == "draft_switch_race":
            draft_wl = str(p.get("draft_worldline", "steins_gate"))
            draft_ident = str(p.get("draft_identity", "okabe"))
            racer = str(p.get("racer", "switch_worldline"))
            timing = str(p.get("timing", "pre_start"))
            self._connect_and_auth(
                worldline=draft_wl,
                conversation_id=None,
                mode="draft",
                identity_mode=draft_ident,
            )
            sid = self._next_send_id()
            _, gate = self._send_message(
                faults,
                explicit_conv=False,
                send_id=sid,
                worldline_override=draft_wl,
                cid_override=None,
                identity_override=draft_ident,
            )
            if timing == "mid_stream":
                if (
                    faults.model in ("slow", "stall")
                    or faults.search in ("slow", "stall")
                    or faults.translation in ("slow", "stall")
                    or faults.tts in ("slow", "stall")
                ):
                    gate.entered.wait(timeout=1.5)
                else:
                    self.ws.wait_for(
                        lambda f: f.get("type") in ("turn.started", "segment.text", "error"),
                        timeout=1.5,
                    )

            other_wl = "beta" if draft_wl == "steins_gate" else "steins_gate"
            other_ident = "self" if draft_ident == "okabe" else "okabe"
            switched_wl = draft_wl
            switched_cid: str | None = None
            if racer == "switch_worldline":
                switched_wl = other_wl
                switched_cid = self._ensure_conversation(other_wl, draft_ident)
                req = self._next_req("wl")
                self.ws.send(
                    {
                        "type": "worldline.switch",
                        "target_worldline": other_wl,
                        "conversation_mode": "history",
                        "conversation_id": switched_cid,
                        "request_id": req,
                    }
                )
                self.ws.wait_for(
                    lambda f: f.get("type") in ("worldline.switched", "worldline.switch_error")
                    and f.get("request_id") == req,
                    timeout=WAIT_TIMEOUT,
                )
            elif racer == "switch_identity":
                switched_cid = self._ensure_conversation(draft_wl, other_ident)
                self._switch_to_conv(switched_cid)
            else:
                switched_wl = other_wl
                switched_cid = self._ensure_conversation(other_wl, draft_ident)
                self._close_ws()
                self._connect_and_auth(
                    worldline=other_wl,
                    conversation_id=switched_cid,
                    mode="history",
                )
            gate.release.set()
            if p.get("send_after", True) and switched_cid is not None:
                _, g2 = self._send_message(
                    FaultProfile(),
                    explicit_conv=True,
                    cid_override=switched_cid,
                    worldline_override=switched_wl,
                )
                g2.release.set()

        elif op == "takeover_chain":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)

            # Socket A actively streaming
            ws_a = self.ws
            ws_a_cm = self._ws_cm
            _, gate_a = self._send_message(faults, explicit_conv=True, cid_override=cid, worldline_override=wl)
            gate_a.entered.wait(timeout=1.5)

            # Socket B takes over from Socket A
            ws_b_cm = self._client.websocket_connect(f"/ws/chat?session_id={self.owner}")
            ws_b = WSClient(ws_b_cm.__enter__())
            ws_b.send(
                {
                    "type": "auth",
                    "client": "desktop",
                    "enable_tts": True,
                    "worldline": wl,
                    "conversation_mode": "history",
                    "conversation_id": cid,
                }
            )
            ready_b = ws_b.wait_for(lambda f: f.get("type") in ("session.ready", "error"), timeout=WAIT_TIMEOUT)
            self.ws = ws_b
            self._ws_cm = ws_b_cm
            gate_a.release.set()

            closed_a = ws_a.wait_for(lambda f: f.get("type") == "<closed>", timeout=WAIT_TIMEOUT)
            if closed_a is None:
                self.violations.append(
                    InvariantViolation(
                        "INV2_DISPLACED_WS_NOT_CLOSED",
                        "Displaced Socket A did not close during chained takeover",
                        {"conversation_id": cid, "stage": "A->B", "new_ready": bool(ready_b and ready_b.get("type") == "session.ready")},
                    )
                )

            # Socket B starts streaming
            mid_phase_b = str(p.get("mid_phase_b", "model"))
            faults_b = FaultProfile(
                model="slow" if mid_phase_b == "model" else "ok",
                search="slow" if mid_phase_b == "search" else "ok",
                translation="slow" if mid_phase_b == "translation" else "reorder",
                tts="stall" if mid_phase_b == "tts" else "ok",
                use_search=(mid_phase_b == "search"),
            )
            tok_b, gate_b = self._send_message(faults_b, explicit_conv=True, cid_override=cid, worldline_override=wl)
            gate_b.entered.wait(timeout=1.5)

            # Socket C takes over from Socket B mid-stream
            reauth_mode = str(p.get("reauth_mode", "history"))
            ws_c_cm = self._client.websocket_connect(f"/ws/chat?session_id={self.owner}")
            ws_c = WSClient(ws_c_cm.__enter__())
            auth_c: dict[str, Any] = {
                "type": "auth",
                "client": "desktop",
                "enable_tts": True,
                "worldline": wl,
                "conversation_mode": reauth_mode,
            }
            if reauth_mode == "history":
                auth_c["conversation_id"] = cid
            ws_c.send(auth_c)
            ready_c = ws_c.wait_for(lambda f: f.get("type") in ("session.ready", "error"), timeout=WAIT_TIMEOUT)
            self.ws = ws_c
            self._ws_cm = ws_c_cm
            gate_b.release.set()

            closed_b = ws_b.wait_for(lambda f: f.get("type") == "<closed>", timeout=WAIT_TIMEOUT)
            if closed_b is None:
                self.violations.append(
                    InvariantViolation(
                        "INV2_DISPLACED_WS_NOT_CLOSED",
                        "Displaced Socket B did not close during chained takeover",
                        {"conversation_id": cid, "stage": "B->C", "new_ready": bool(ready_c and ready_c.get("type") == "session.ready")},
                    )
                )

            tok_c: str | None = None
            if p.get("send_after", True) and ready_c and ready_c.get("type") == "session.ready":
                tok_c, gate_c = self._send_message(FaultProfile(), explicit_conv=True)
                gate_c.release.set()
                self.ws.wait_for(lambda f: f.get("type") in TERMINAL_FRAME_TYPES, timeout=WAIT_TIMEOUT)

            for label, displaced_ws, forbidden_tokens in (
                ("A", ws_a, [t for t in (tok_b, tok_c) if t]),
                ("B", ws_b, [t for t in (tok_c,) if t]),
            ):
                displaced_ws.drain_nowait()
                saw_closed = False
                for frame in displaced_ws.frames:
                    ftype = frame.get("type")
                    if ftype == "<closed>":
                        saw_closed = True
                        continue
                    if saw_closed and ftype in ("segment.ready", "segment.text", "segment.translation", "segment.translated", "segment.audio"):
                        self.violations.append(
                            InvariantViolation(
                                "INV2_DISPLACED_WS_LEAK",
                                f"Displaced Socket {label} received {ftype} after close during chained takeover",
                                {"socket": label, "frame_type": ftype, "turn_id": frame.get("turn_id")},
                            )
                        )
                    frame_payload = f"{frame.get('text') or ''} {frame.get('ja') or ''} {frame.get('zh') or ''}"
                    for ft in forbidden_tokens:
                        if ft in frame_payload:
                            self.violations.append(
                                InvariantViolation(
                                    "INV2_DISPLACED_WS_LEAK",
                                    f"Displaced Socket {label} received post-takeover token {ft}",
                                    {"socket": label, "frame_type": ftype, "token": ft},
                                )
                            )

            self.all_ws_frames.extend(ws_a.frames)
            self.all_ws_frames.extend(ws_b.frames)
            for displaced_ws, displaced_cm in ((ws_a, ws_a_cm), (ws_b, ws_b_cm)):
                displaced_ws.close()
                if displaced_cm is not None:
                    try:
                        displaced_cm.__exit__(None, None, None)
                    except Exception:
                        pass

        elif op == "search_attach_regen_reopen":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            self.suite.release_all()
            self._wait_backend_idle()

            kind = str(p.get("kind", "text"))
            if kind == "image":
                att_resp = self._client.post(
                    f"/api/conversations/{cid}/attachments",
                    params={"session_id": self.owner, "worldline": wl, "name": "sourced.png"},
                    content=TINY_PNG,
                    headers={**self._headers, "content-type": "image/png"},
                )
            else:
                att_resp = self._client.post(
                    f"/api/conversations/{cid}/attachments",
                    params={"session_id": self.owner, "worldline": wl, "name": "sourced.txt"},
                    content=b"attachment body paired with search and regenerate",
                    headers={**self._headers, "content-type": "text/plain"},
                )
            att_ids = [att_resp.json()["id"]] if att_resp.status_code == 201 else []

            search_faults = FaultProfile(
                model=faults.model if faults.model in ("ok", "reorder") else "ok",
                translation=faults.translation if faults.translation in ("ok", "error", "reorder") else "error",
                tts=faults.tts if faults.tts in ("ok", "error", "reorder") else "error",
                search="ok",
                use_search=True,
            )
            tok1, gate1 = self._send_message(
                search_faults,
                explicit_conv=True,
                attachment_ids=att_ids,
                cid_override=cid,
                worldline_override=wl,
            )
            gate1.release.set()
            self._wait_backend_idle()

            msgs = self._client.get(
                f"/api/conversations/{cid}/messages",
                params={"session_id": self.owner, "worldline": wl},
            ).json()
            if len(msgs) >= 2 and msgs[-1].get("role") == "assistant":
                last_asst = msgs[-1]
                last_asst_id = int(last_asst["id"])
                asst_text = EMO_PREFIX_RE.sub("", str(last_asst.get("content") or ""))
                searched = any(tok1 in q for q in self.suite.search_calls)
                has_sources = any(
                    isinstance(s, dict) and s.get("kind") == "sources"
                    for s in (last_asst.get("sheets") or [])
                )
                if searched and asst_text.strip() and not has_sources:
                    self.violations.append(
                        InvariantViolation(
                            "INV3_SOURCES_LOST_IN_HISTORY",
                            f"Sourced attachment reply {last_asst_id} missing sources sheet before regenerate",
                            {"conversation_id": cid, "message_id": last_asst_id, "token": tok1},
                        )
                    )

                regen_phase = str(p.get("regen_phase", "model"))
                regen_faults = FaultProfile(
                    model="slow" if regen_phase == "model" else "ok",
                    search="slow" if regen_phase == "search" else "ok",
                    translation="slow" if regen_phase == "translation" else search_faults.translation,
                    tts="stall" if regen_phase == "tts" else search_faults.tts,
                    use_search=True,
                )
                regen_gate = self.suite.register_token(tok1, regen_faults)
                reg_resp = self._client.post(
                    f"/api/conversations/{cid}/regenerate",
                    params={"session_id": self.owner, "worldline": wl},
                    json={"message_id": last_asst_id},
                )
                if reg_resp.status_code == 202:
                    self.regenerated_conversations.add(cid)
                    regen_gate.entered.wait(timeout=1.5)
                    stop_kind = str(p.get("stop_kind", "turn.cancel"))
                    self.ws.send({"type": stop_kind})
                    self.ws.wait_for(
                        lambda f: (f.get("type") == "status" and f.get("state") in ("cancelled", "voice_stopped"))
                        or f.get("type") in ("turn.cancelled", "error"),
                        timeout=WAIT_TIMEOUT,
                    )
                    regen_gate.release.set()
                elif reg_resp.status_code >= 500 and reg_resp.status_code != 501:
                    self.violations.append(
                        InvariantViolation(
                            "INV5_REGENERATE_SERVER_ERROR",
                            f"Regenerate returned HTTP {reg_resp.status_code}: {reg_resp.text[:200]}",
                            {"conversation_id": cid, "status_code": reg_resp.status_code},
                        )
                    )
                    regen_gate.release.set()
                else:
                    regen_gate.release.set()

            self._stop_server()
            self._start_server()
            self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")

            if p.get("reopen_sourced_followup", True):
                fresh_cid = self._create_conversation(wl, ident)
                self._switch_to_conv(fresh_cid)
                _, gate_f = self._send_message(
                    search_faults,
                    explicit_conv=True,
                    cid_override=fresh_cid,
                    worldline_override=wl,
                )
                gate_f.release.set()
                self._wait_backend_idle()

        elif op == "cut_in_reply":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)

            wait_stage = str(p.get("wait_stage", "seg_1"))
            tok1, target_tid, gate1 = self._start_cuttable_turn(
                faults, wl=wl, cid=cid, wait_stage=wait_stage
            )
            tr_gate1 = self.suite.get_translation_gate(tok1) if faults.late_translation else None
            if target_tid is not None:
                if p.get("probe_bad_cut") and self.supports_cut_in:
                    bad_frame = {
                        "type": "chat.send",
                        "content": f"invalid cut probe {self._next_token()}",
                        "conversation_id": cid,
                        "worldline": wl,
                        "cut": {"turn_id": target_tid, "said": -1},
                    }
                    self.ws.send(bad_frame)
                    err = self.ws.wait_for(
                        lambda f: f.get("type") in ("error", "turn.accepted"),
                        timeout=WAIT_TIMEOUT,
                    )
                    if not err or err.get("type") != "error" or err.get("code") != "send_invalid":
                        self.violations.append(
                            InvariantViolation(
                                "INV3_CUT_IN_BAD_PAYLOAD_ACCEPTED",
                                f"Invalid cut payload (said=-1) was not rejected with send_invalid: {err}",
                                {"target_turn_id": target_tid, "response": err},
                            )
                        )

                said = p.get("said")
                heard = p.get("heard")
                cut_payload = _build_cut_payload(target_tid, said=said, heard=heard)
                if p.get("via_cancel"):
                    self.ws.send({"type": "turn.cancel", "cut": cut_payload})
                    self.ws.wait_for(
                        lambda f: (f.get("type") == "status" and f.get("state") in ("cancelled", "idle"))
                        or (f.get("type") in TERMINAL_FRAME_TYPES and f.get("turn_id") == target_tid),
                        timeout=WAIT_TIMEOUT,
                    )
                    self.ws.drain_nowait()
                    watermark = len(self.ws.frames)
                    self._record_cut(
                        target_tid=target_tid,
                        cid=cid,
                        wl=wl,
                        said=said,
                        heard=heard,
                        via_cancel=True,
                    )
                    gate1.release.set()
                    if tr_gate1 is not None:
                        tr_gate1.release.set()
                    self._wait_backend_idle()
                    self._check_no_emit_after_cut_cancel(target_tid, watermark)
                else:
                    explicit_conv = bool(p.get("explicit_conv", True))
                    cut_sid = self._next_send_id() if p.get("with_send_id", True) else None
                    tok2, gate2 = self._send_message(
                        FaultProfile(),
                        explicit_conv=explicit_conv,
                        send_id=cut_sid,
                        cid_override=cid,
                        worldline_override=wl,
                        cut=cut_payload,
                    )
                    acc2 = self.ws.wait_for(
                        lambda f: f.get("type") in ("turn.accepted", "error"),
                        timeout=WAIT_TIMEOUT,
                    )
                    if acc2 and acc2.get("type") == "turn.accepted":
                        cut_by_tid = _accepted_turn_id(acc2)
                        if cut_by_tid:
                            self._record_cut(
                                target_tid=target_tid,
                                cid=cid,
                                wl=wl,
                                said=said,
                                heard=heard,
                                cut_by_turn_id=cut_by_tid,
                            )
                            self.cut_in_accepted_tokens.append(
                                {"token": tok2, "turn_id": cut_by_tid, "cid": cid}
                            )
                    gate1.release.set()
                    if tr_gate1 is not None:
                        tr_gate1.release.set()
                    gate2.release.set()
                    if acc2 and acc2.get("type") == "turn.accepted":
                        cut_by_tid = _accepted_turn_id(acc2)
                        if cut_by_tid:
                            self.ws.wait_for(
                                lambda f: f.get("type") in TERMINAL_FRAME_TYPES and f.get("turn_id") == cut_by_tid,
                                timeout=WAIT_TIMEOUT,
                            )

                if p.get("follow_up_send"):
                    _, gate_f = self._send_message(
                        FaultProfile(), explicit_conv=True, cid_override=cid, worldline_override=wl
                    )
                    gate_f.release.set()
                    self._wait_backend_idle()
            else:
                gate1.release.set()
                if tr_gate1 is not None:
                    tr_gate1.release.set()

        elif op == "cut_in_rapid_chain":
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)

            explicit_conv = bool(p.get("explicit_conv", True))
            with_send_id = bool(p.get("with_send_id", True))
            chain_len = max(2, int(p.get("chain_len", 2)))
            gates: list[Any] = []

            tok0, cur_tid, gate0 = self._start_cuttable_turn(faults, wl=wl, cid=cid, wait_stage="seg_1")
            gates.append(gate0)
            if faults.late_translation:
                gates.append(self.suite.get_translation_gate(tok0))
            said_seq = (p.get("said_first"), p.get("said_second"), 0)

            for idx in range(chain_len):
                if cur_tid is None:
                    break
                said = said_seq[idx % len(said_seq)]
                cut_payload = _build_cut_payload(cur_tid, said=said)
                next_sid = self._next_send_id() if with_send_id else None
                step_faults = faults if idx < chain_len - 1 else FaultProfile()
                tok_n, gate_n = self._send_message(
                    step_faults,
                    explicit_conv=explicit_conv,
                    send_id=next_sid,
                    cid_override=cid,
                    worldline_override=wl,
                    cut=cut_payload,
                )
                gates.append(gate_n)
                if step_faults.late_translation:
                    gates.append(self.suite.get_translation_gate(tok_n))
                acc = self.ws.wait_for(
                    lambda f: f.get("type") in ("turn.accepted", "error"),
                    timeout=WAIT_TIMEOUT,
                )
                if acc and acc.get("type") == "turn.accepted":
                    next_tid = _accepted_turn_id(acc)
                    if not next_tid:
                        break
                    self._record_cut(
                        target_tid=cur_tid,
                        cid=cid,
                        wl=wl,
                        said=said,
                        heard=None,
                        cut_by_turn_id=next_tid,
                    )
                    self.cut_in_accepted_tokens.append(
                        {"token": tok_n, "turn_id": next_tid, "cid": cid}
                    )
                    # Release previous gate so the cut turn settles promptly while next turn starts
                    gates[-2].release.set()
                    if idx < chain_len - 1:
                        gate_n.entered.wait(timeout=0.5)
                    cur_tid = next_tid
                else:
                    break

            for g in gates:
                g.release.set()
            if cur_tid is not None:
                self.ws.wait_for(
                    lambda f: f.get("type") in TERMINAL_FRAME_TYPES and f.get("turn_id") == cur_tid,
                    timeout=WAIT_TIMEOUT,
                )
            if p.get("follow_up_send"):
                _, gate_f = self._send_message(
                    FaultProfile(), explicit_conv=True, cid_override=cid, worldline_override=wl
                )
                gate_f.release.set()
                self._wait_backend_idle()

        elif op == "cut_in_race":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)

            tok1, target_tid, gate1 = self._start_cuttable_turn(faults, wl=wl, cid=cid, wait_stage="seg_1")
            tr_gate1 = self.suite.get_translation_gate(tok1) if faults.late_translation else None
            if target_tid is None:
                gate1.release.set()
                if tr_gate1 is not None:
                    tr_gate1.release.set()
            else:
                said = p.get("said")
                heard = p.get("heard")
                cut_payload = _build_cut_payload(target_tid, said=said, heard=heard)
                racer = str(p.get("racer", "stop"))
                explicit_conv = bool(p.get("explicit_conv", True))
                cut_sid = self._next_send_id() if p.get("with_send_id", True) else None
                gate2: Any = None
                cut_by_tid: str | None = None

                if p.get("via_cancel"):
                    self.ws.send({"type": "turn.cancel", "cut": cut_payload})
                    self._record_cut(
                        target_tid=target_tid,
                        cid=cid,
                        wl=wl,
                        said=said,
                        heard=heard,
                        via_cancel=True,
                        disconnected_before_cut=(racer in ("disconnect_reconnect", "close_and_reopen", "takeover_ws")),
                    )
                else:
                    tok2, gate2 = self._send_message(
                        FaultProfile(model="slow", translation=faults.translation, tts=faults.tts),
                        explicit_conv=explicit_conv,
                        send_id=cut_sid,
                        cid_override=cid,
                        worldline_override=wl,
                        cut=cut_payload,
                    )
                    acc2 = self.ws.wait_for(
                        lambda f: f.get("type") in ("turn.accepted", "error"),
                        timeout=WAIT_TIMEOUT,
                    )
                    if acc2 and acc2.get("type") == "turn.accepted":
                        cut_by_tid = _accepted_turn_id(acc2)
                        if cut_by_tid:
                            self._record_cut(
                                target_tid=target_tid,
                                cid=cid,
                                wl=wl,
                                said=said,
                                heard=heard,
                                cut_by_turn_id=cut_by_tid,
                                disconnected_before_cut=(
                                    racer in ("disconnect_reconnect", "close_and_reopen", "takeover_ws")
                                ),
                            )
                            self.cut_in_accepted_tokens.append(
                                {"token": tok2, "turn_id": cut_by_tid, "cid": cid}
                            )

                gate1.release.set()
                if tr_gate1 is not None:
                    tr_gate1.release.set()

                if racer == "stop":
                    if gate2 is not None:
                        gate2.entered.wait(timeout=1.0)
                    self.ws.send({"type": "turn.cancel"})
                    if gate2 is not None:
                        gate2.release.set()
                elif racer == "delete_speaking_turn":
                    if gate2 is not None:
                        gate2.entered.wait(timeout=1.0)
                    del_resp = self._client.delete(
                        f"/api/conversations/{cid}",
                        params={"session_id": self.owner, "worldline": wl, "forget_long_term": "true"},
                    )
                    if del_resp.status_code in (204, 409):
                        self.erased_conversations.add(cid)
                    if gate2 is not None:
                        gate2.release.set()
                    fresh = self._ensure_conversation(wl, ident)
                    self._switch_to_conv(fresh)
                elif racer == "mid_turn_truncate":
                    if gate2 is not None:
                        gate2.entered.wait(timeout=1.0)
                    cur_msgs = self._client.get(
                        f"/api/conversations/{cid}/messages",
                        params={"session_id": self.owner, "worldline": wl},
                    ).json()
                    if cur_msgs:
                        tr_resp = self._client.post(
                            f"/api/conversations/{cid}/truncate",
                            params={"session_id": self.owner, "worldline": wl},
                            json={
                                "from_message_id": int(cur_msgs[0]["id"]),
                                "expected_last_message_id": int(cur_msgs[-1]["id"]),
                            },
                        )
                        if tr_resp.status_code >= 500:
                            self.violations.append(
                                InvariantViolation(
                                    "INV5_TRUNCATE_SERVER_ERROR",
                                    f"Truncate after cut-in returned HTTP {tr_resp.status_code}: {tr_resp.text[:200]}",
                                    {"conversation_id": cid, "status_code": tr_resp.status_code},
                                )
                            )
                        elif tr_resp.status_code == 200:
                            self.erased_conversations.add(cid)
                    if gate2 is not None:
                        gate2.release.set()
                    if cid in self.erased_conversations:
                        fresh = self._ensure_conversation(wl, ident)
                        self._switch_to_conv(fresh)
                elif racer == "regenerate":
                    if gate2 is not None:
                        gate2.release.set()
                    self._wait_backend_idle()
                    cur_msgs = self._client.get(
                        f"/api/conversations/{cid}/messages",
                        params={"session_id": self.owner, "worldline": wl},
                    ).json()
                    if len(cur_msgs) >= 2 and cur_msgs[-1].get("role") == "assistant":
                        reg_resp = self._client.post(
                            f"/api/conversations/{cid}/regenerate",
                            params={"session_id": self.owner, "worldline": wl},
                            json={"message_id": int(cur_msgs[-1]["id"])},
                        )
                        if reg_resp.status_code == 202:
                            self.regenerated_conversations.add(cid)
                        elif reg_resp.status_code >= 500 and reg_resp.status_code != 501:
                            self.violations.append(
                                InvariantViolation(
                                    "INV5_REGENERATE_SERVER_ERROR",
                                    f"Regenerate after cut-in returned HTTP {reg_resp.status_code}: {reg_resp.text[:200]}",
                                    {"conversation_id": cid, "status_code": reg_resp.status_code},
                                )
                            )
                elif racer == "switch_conversation":
                    target = self._create_conversation(wl, ident)
                    self._switch_to_conv(target)
                    if gate2 is not None:
                        gate2.release.set()
                elif racer == "switch_worldline":
                    target_wl = str(p.get("target_worldline", "beta"))
                    target_cid = self._ensure_conversation(target_wl, "okabe")
                    req = self._next_req("wl")
                    self.ws.send(
                        {
                            "type": "worldline.switch",
                            "target_worldline": target_wl,
                            "conversation_mode": "history",
                            "conversation_id": target_cid,
                            "request_id": req,
                        }
                    )
                    self.ws.wait_for(
                        lambda f: f.get("type") in ("worldline.switched", "worldline.switch_error")
                        and f.get("request_id") == req,
                        timeout=WAIT_TIMEOUT,
                    )
                    if gate2 is not None:
                        gate2.release.set()
                elif racer == "switch_identity":
                    target_ident = str(p.get("target_identity", "self"))
                    target_cid = self._ensure_conversation(wl, target_ident)
                    self._switch_to_conv(target_cid)
                    if gate2 is not None:
                        gate2.release.set()
                elif racer == "takeover_ws":
                    if gate2 is not None:
                        gate2.entered.wait(timeout=1.0)
                    self._perform_takeover_ws(
                        wl=wl,
                        cid=cid,
                        gate=gate2 if gate2 is not None else gate1,
                        reauth_mode=str(p.get("reauth_mode", "history")),
                        send_after=True,
                    )
                elif racer == "disconnect_reconnect":
                    self._close_ws()
                    if gate2 is not None:
                        gate2.release.set()
                    self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")
                else:
                    self._stop_server()
                    if gate2 is not None:
                        gate2.release.set()
                    self._start_server()
                    self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")

        elif op == "late_subtitle_race":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            self.suite.release_all()
            self._wait_backend_idle()

            racer = str(p.get("racer", "settle_and_reopen"))
            wait_until = str(p.get("wait_until", "turn.completed"))
            sid = self._next_send_id()
            tok1, gate1 = self._send_message(
                faults,
                explicit_conv=True,
                send_id=sid,
                cid_override=cid,
                worldline_override=wl,
            )
            tr_gate = self.suite.get_translation_gate(tok1) if faults.late_translation else None
            gate1.release.set()

            accepted = self.ws.wait_for(
                lambda f: (f.get("type") == "turn.accepted" and _accepted_turn_id(f) == sid)
                or f.get("type") == "error",
                timeout=WAIT_TIMEOUT,
            )
            target_tid = _accepted_turn_id(accepted) if (accepted and accepted.get("type") == "turn.accepted") else None

            if target_tid is None:
                if tr_gate is not None:
                    tr_gate.release.set()
            else:
                if self.supports_late_subtitles and faults.late_translation:
                    target_types = TERMINAL_FRAME_TYPES if wait_until == "turn.completed" else ("segment.ready", *TERMINAL_FRAME_TYPES)
                    self.ws.wait_for(
                        lambda f: f.get("turn_id") == target_tid and f.get("type") in target_types,
                        timeout=WAIT_TIMEOUT,
                    )
                    if tr_gate is not None:
                        tr_gate.entered.wait(timeout=1.5)
                elif faults.late_translation and tr_gate is not None:
                    tr_gate.entered.wait(timeout=1.5)
                else:
                    target_types = ("segment.ready", *TERMINAL_FRAME_TYPES)
                    self.ws.wait_for(
                        lambda f: f.get("turn_id") == target_tid and f.get("type") in target_types,
                        timeout=WAIT_TIMEOUT,
                    )

                said = p.get("said")
                heard = p.get("heard")

                if racer == "settle_and_reopen":
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self.ws.wait_for(
                        lambda f: f.get("turn_id") == target_tid and f.get("type") in TERMINAL_FRAME_TYPES,
                        timeout=WAIT_TIMEOUT,
                    )
                    self._wait_backend_idle()
                    if self.supports_late_subtitles and faults.translation != "error":
                        self.late_subtitle_reopen_checks.append(
                            {"turn_id": target_tid, "cid": cid, "wl": wl, "token": tok1}
                        )
                    self._stop_server()
                    self._start_server()
                    self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")

                elif racer == "cut_in_reply":
                    cut_payload = _build_cut_payload(target_tid, said=said, heard=heard)
                    explicit_conv = bool(p.get("explicit_conv", True))
                    cut_sid = self._next_send_id() if p.get("with_send_id", True) else None
                    tok2, gate2 = self._send_message(
                        FaultProfile(),
                        explicit_conv=explicit_conv,
                        send_id=cut_sid,
                        cid_override=cid,
                        worldline_override=wl,
                        cut=cut_payload,
                    )
                    acc2 = self.ws.wait_for(
                        lambda f: f.get("type") in ("turn.accepted", "error"),
                        timeout=WAIT_TIMEOUT,
                    )
                    if acc2 and acc2.get("type") == "turn.accepted":
                        cut_by_tid = _accepted_turn_id(acc2)
                        if cut_by_tid:
                            self._record_cut(
                                target_tid=target_tid,
                                cid=cid,
                                wl=wl,
                                said=said,
                                heard=heard,
                                cut_by_turn_id=cut_by_tid,
                            )
                            self.cut_in_accepted_tokens.append(
                                {"token": tok2, "turn_id": cut_by_tid, "cid": cid}
                            )
                    if tr_gate is not None:
                        tr_gate.release.set()
                    gate2.release.set()
                    self._wait_backend_idle()

                elif racer in ("cut_in_cancel", "stop"):
                    if racer == "cut_in_cancel":
                        cut_payload = _build_cut_payload(target_tid, said=said, heard=heard)
                        self.ws.send({"type": "turn.cancel", "cut": cut_payload})
                        self._record_cut(
                            target_tid=target_tid,
                            cid=cid,
                            wl=wl,
                            said=said,
                            heard=heard,
                            via_cancel=True,
                        )
                    else:
                        self.ws.send({"type": "turn.cancel"})
                    self.ws.wait_for(
                        lambda f: (f.get("type") == "status" and f.get("state") in ("cancelled", "idle"))
                        or (f.get("type") in TERMINAL_FRAME_TYPES and f.get("turn_id") == target_tid),
                        timeout=WAIT_TIMEOUT,
                    )
                    self.ws.drain_nowait()
                    watermark = len(self.ws.frames)
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._wait_backend_idle()
                    self._check_no_emit_after_cut_cancel(target_tid, watermark)

                elif racer == "voice_stop":
                    self.ws.send({"type": "voice.stop"})
                    self.ws.wait_for(
                        lambda f: f.get("type") == "status" and f.get("state") == "voice_stopped",
                        timeout=WAIT_TIMEOUT,
                    )
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._wait_backend_idle()

                elif racer == "delete_speaking_turn":
                    del_resp = self._client.delete(
                        f"/api/conversations/{cid}",
                        params={"session_id": self.owner, "worldline": wl, "forget_long_term": "true"},
                    )
                    if del_resp.status_code in (204, 409):
                        self.erased_conversations.add(cid)
                    self.ws.drain_nowait()
                    watermark = len(self.ws.frames)
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._wait_backend_idle()
                    if del_resp.status_code == 204:
                        self._check_no_emit_after_truncate(cid, watermark)
                    fresh = self._ensure_conversation(wl, ident)
                    self._switch_to_conv(fresh)

                elif racer == "mid_turn_truncate":
                    cur_msgs = self._client.get(
                        f"/api/conversations/{cid}/messages",
                        params={"session_id": self.owner, "worldline": wl},
                    ).json()
                    tr_status = 0
                    if cur_msgs:
                        tr_resp = self._client.post(
                            f"/api/conversations/{cid}/truncate",
                            params={"session_id": self.owner, "worldline": wl},
                            json={
                                "from_message_id": int(cur_msgs[0]["id"]),
                                "expected_last_message_id": int(cur_msgs[-1]["id"]),
                            },
                        )
                        tr_status = tr_resp.status_code
                        if tr_status >= 500:
                            self.violations.append(
                                InvariantViolation(
                                    "INV5_TRUNCATE_SERVER_ERROR",
                                    f"Truncate during late subtitle returned HTTP {tr_status}: {tr_resp.text[:200]}",
                                    {"conversation_id": cid, "status_code": tr_status},
                                )
                            )
                        elif tr_status == 200:
                            self.erased_conversations.add(cid)
                    self.ws.drain_nowait()
                    watermark = len(self.ws.frames)
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._wait_backend_idle()
                    if tr_status == 200:
                        self._check_no_emit_after_truncate(cid, watermark)
                    if cid in self.erased_conversations:
                        fresh = self._ensure_conversation(wl, ident)
                        self._switch_to_conv(fresh)

                elif racer == "regenerate":
                    cur_msgs = self._client.get(
                        f"/api/conversations/{cid}/messages",
                        params={"session_id": self.owner, "worldline": wl},
                    ).json()
                    if len(cur_msgs) >= 2 and cur_msgs[-1].get("role") == "assistant":
                        reg_resp = self._client.post(
                            f"/api/conversations/{cid}/regenerate",
                            params={"session_id": self.owner, "worldline": wl},
                            json={"message_id": int(cur_msgs[-1]["id"])},
                        )
                        if reg_resp.status_code == 202:
                            self.regenerated_conversations.add(cid)
                        elif reg_resp.status_code >= 500 and reg_resp.status_code != 501:
                            self.violations.append(
                                InvariantViolation(
                                    "INV5_REGENERATE_SERVER_ERROR",
                                    f"Regenerate during late subtitle returned HTTP {reg_resp.status_code}: {reg_resp.text[:200]}",
                                    {"conversation_id": cid, "status_code": reg_resp.status_code},
                                )
                            )
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._wait_backend_idle()

                elif racer == "takeover_ws":
                    self._perform_takeover_ws(
                        wl=wl,
                        cid=cid,
                        gate=tr_gate if tr_gate is not None else gate1,
                        reauth_mode=str(p.get("reauth_mode", "history")),
                        send_after=True,
                    )
                    self._wait_backend_idle()

                elif racer == "switch_conversation":
                    target = self._create_conversation(wl, ident)
                    self._switch_to_conv(target)
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._wait_backend_idle()

                elif racer == "switch_worldline":
                    target_wl = str(p.get("target_worldline", "beta"))
                    target_cid = self._ensure_conversation(target_wl, "okabe")
                    req = self._next_req("wl")
                    self.ws.send(
                        {
                            "type": "worldline.switch",
                            "target_worldline": target_wl,
                            "conversation_mode": "history",
                            "conversation_id": target_cid,
                            "request_id": req,
                        }
                    )
                    self.ws.wait_for(
                        lambda f: f.get("type") in ("worldline.switched", "worldline.switch_error")
                        and f.get("request_id") == req,
                        timeout=WAIT_TIMEOUT,
                    )
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._wait_backend_idle()

                elif racer == "switch_identity":
                    target_ident = str(p.get("target_identity", "self"))
                    target_cid = self._ensure_conversation(wl, target_ident)
                    self._switch_to_conv(target_cid)
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._wait_backend_idle()

                elif racer == "disconnect_reconnect":
                    self._close_ws()
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")
                    self._wait_backend_idle()

                else:
                    # close_and_reopen while late subtitles are still in flight (must cancel cleanly without hang/corruption)
                    self._stop_server()
                    if tr_gate is not None:
                        tr_gate.release.set()
                    self._start_server()
                    self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")

        elif op == "attachments":
            assert self._client is not None
            wl, ident, cid = self._current_scope()
            if cid is None or cid in self.erased_conversations:
                cid = self._ensure_conversation(wl, ident)
                self._switch_to_conv(cid)
            kind = str(p.get("kind", "text"))
            if kind == "image":
                resp = self._client.post(
                    f"/api/conversations/{cid}/attachments",
                    params={"session_id": self.owner, "worldline": wl, "name": "sample.png"},
                    content=TINY_PNG,
                    headers={**self._headers, "content-type": "image/png"},
                )
            else:
                resp = self._client.post(
                    f"/api/conversations/{cid}/attachments",
                    params={"session_id": self.owner, "worldline": wl, "name": "note.txt"},
                    content=b"attachment body for smash-one-second",
                    headers={**self._headers, "content-type": "text/plain"},
                )
            att_ids = [resp.json()["id"]] if resp.status_code == 201 else []
            reopen_after = str(p.get("close_and_reopen_after", "none"))
            if reopen_after == "before_send":
                self._stop_server()
                self._start_server()
                self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")
            _, gate = self._send_message(
                faults, explicit_conv=True, attachment_ids=att_ids, cid_override=cid, worldline_override=wl
            )
            gate.release.set()
            if reopen_after == "after_send":
                self._wait_backend_idle()
                self._stop_server()
                self._start_server()
                self._connect_and_auth(worldline=wl, conversation_id=cid, mode="history")

        elif op == "close_and_reopen":
            wl, ident, cid = self._current_scope()
            gate = None
            if p.get("mid_stream"):
                _, gate = self._send_message(faults, explicit_conv=True)
                gate.entered.wait(timeout=1.5)
            elif p.get("with_search_faults"):
                _, gate = self._send_message(faults, explicit_conv=True)
                gate.release.set()
                self._wait_backend_idle()
                gate = None
            self._stop_server()
            if gate is not None:
                gate.release.set()
            self._start_server()
            target_cid = cid if (cid and cid not in self.erased_conversations) else self._ensure_conversation(wl, ident)
            self._connect_and_auth(worldline=wl, conversation_id=target_cid, mode="history")

        else:
            raise ValueError(f"Unknown action op: {op!r}")

    def _check_invariants(self, data_dir: Path) -> None:
        # 1. Collect all WS frames
        if self.ws is not None:
            self.ws.drain_nowait()
            self.all_ws_frames.extend(self.ws.frames)
            self.ws.frames.clear()

        self._check_inv2_silence_and_inv4_stream()
        self._check_inv1_inv3_inv4_storage(data_dir)
        self._check_inv4_memory_isolation(data_dir)
        self._check_inv5_settle_and_integrity(data_dir)

    def _check_inv2_silence_and_inv4_stream(self) -> None:
        cancelled_turns: set[str] = set()
        cut_by_to_target: dict[str, str] = {
            str(info["cut_by_turn_id"]): target_tid
            for target_tid, info in self.cut_turns.items()
            if info.get("cut_by_turn_id")
        }
        cut_active_turns: set[str] = set()
        for frame in self.all_ws_frames:
            ftype = frame.get("type")
            tid = frame.get("turn_id")
            if ftype == "turn.accepted":
                acc_tid = _accepted_turn_id(frame)
                if acc_tid and acc_tid in cut_by_to_target:
                    cut_active_turns.add(cut_by_to_target[acc_tid])
            if ftype == "turn.cancelled" and isinstance(tid, str):
                cancelled_turns.add(tid)
                continue
            if ftype in ("segment.ready", "segment.text", "segment.translation", "segment.translated", "segment.audio"):
                if isinstance(tid, str) and tid in cancelled_turns:
                    self.violations.append(
                        InvariantViolation(
                            "INV2_SILENT_AFTER_CANCEL",
                            f"Turn {tid} emitted {ftype} after turn.cancelled",
                            {"turn_id": tid, "frame_type": ftype},
                        )
                    )
                if self.supports_cut_in and isinstance(tid, str) and tid in cut_active_turns:
                    if ftype == "segment.translated":
                        cut_info = self.cut_turns.get(tid) or {}
                        said = cut_info.get("said")
                        seg_id = frame.get("segment_id")
                        if said == 0:
                            self.violations.append(
                                InvariantViolation(
                                    "INV2_LATE_SUBTITLE_AFTER_CUT_IN",
                                    f"Cut turn {tid} (said=0) emitted segment.translated after cut-in was accepted",
                                    {"turn_id": tid, "segment_id": seg_id, "said": 0},
                                )
                            )
                        elif isinstance(said, int) and said > 0 and isinstance(seg_id, int) and seg_id >= said:
                            self.violations.append(
                                InvariantViolation(
                                    "INV2_LATE_SUBTITLE_UNSPOKEN_AFTER_CUT_IN",
                                    f"Cut turn {tid} (said={said}) emitted segment.translated for unspoken segment {seg_id}",
                                    {"turn_id": tid, "segment_id": seg_id, "said": said},
                                )
                            )
                    else:
                        self.violations.append(
                            InvariantViolation(
                                "INV2_EMIT_AFTER_CUT_IN",
                                f"Cut turn {tid} emitted {ftype} after cut-in was accepted",
                                {"turn_id": tid, "frame_type": ftype, "via": "chat.send"},
                            )
                        )
            if ftype in ("turn.started", "segment.ready", "segment.text", "segment.translation", "segment.translated", "turn.completed", "turn.sheets"):
                cid = frame.get("conversation_id")
                fg_cid = frame.get("_fg_cid")
                fg_gen = frame.get("_fg_gen")
                fgen = frame.get("generation")
                if (
                    isinstance(cid, str)
                    and isinstance(fg_cid, str)
                    and fg_cid
                    and cid != fg_cid
                    and isinstance(fgen, int)
                    and isinstance(fg_gen, int)
                    and fgen == fg_gen
                ):
                    self.violations.append(
                        InvariantViolation(
                            "INV4_STREAM_ISOLATION",
                            f"Frame {ftype} for conversation {cid} leaked onto foreground {fg_cid} at gen {fg_gen}",
                            {"frame_type": ftype, "conversation_id": cid, "fg_cid": fg_cid, "generation": fg_gen},
                        )
                    )

    def _check_inv1_inv3_inv4_storage(self, data_dir: Path) -> None:
        # Build emitted turn map from WS frames
        emitted_text: dict[str, dict[int, str]] = {}
        emitted_trans: dict[str, dict[int, str]] = {}
        repaired_trans: dict[str, str] = {}
        trans_errors: set[str] = set()
        completed_turns: dict[str, dict[str, Any]] = {}
        search_turns_by_token: set[str] = {
            _TOKEN_RE.search(q).group(0)
            for q in self.suite.search_calls
            if _TOKEN_RE.search(q) is not None
        }

        for frame in self.all_ws_frames:
            ftype = frame.get("type")
            tid = frame.get("turn_id")
            if not isinstance(tid, str):
                continue
            if ftype == "segment.ready":
                seg_id = int(frame["segment_id"])
                emitted_text.setdefault(tid, {})[seg_id] = str(frame.get("ja") or "")
                if "zh" in frame:
                    zh = str(frame.get("zh") or "")
                    if zh:
                        emitted_trans.setdefault(tid, {})[seg_id] = zh
                    else:
                        trans_errors.add(tid)
            elif ftype == "segment.translated":
                seg_id = int(frame["segment_id"])
                zh = str(frame.get("zh") or "")
                tr_err = frame.get("translation_error")
                if zh:
                    emitted_trans.setdefault(tid, {})[seg_id] = zh
                if tr_err or not zh:
                    trans_errors.add(tid)
                seg_ja = emitted_text.get(tid, {}).get(seg_id)
                if zh and seg_ja is not None and zh != f"译文:{seg_ja}":
                    self.violations.append(
                        InvariantViolation(
                            "INV3_LATE_SUBTITLE_MIXED",
                            f"segment.translated for ({tid}, seg={seg_id}) does not match emitted ja",
                            {"turn_id": tid, "segment_id": seg_id, "ja": seg_ja, "zh": zh},
                        )
                    )
            elif ftype == "segment.text":
                emitted_text.setdefault(tid, {})[int(frame["segment_id"])] = str(frame.get("text") or "")
            elif ftype == "segment.translation":
                emitted_trans.setdefault(tid, {})[int(frame["segment_id"])] = str(frame.get("text") or "")
            elif ftype == "segment.translation_error":
                trans_errors.add(tid)
            elif ftype == "turn.translation_repaired":
                repaired_trans[tid] = str(frame.get("content") or "")
            elif ftype == "turn.completed":
                completed_turns[tid] = frame

        # Inspect both worldlines' SQLite history DBs directly
        user_token_rows: dict[str, list[dict[str, Any]]] = {}
        assistant_by_turn: dict[str, list[dict[str, Any]]] = {}
        all_rows_by_conv: dict[tuple[str, str], list[dict[str, Any]]] = {}

        _wl_dir = {"steins_gate": "sg", "beta": "beta"}
        for wl in WORLDLINES:
            db_path = data_dir / "worldlines" / _wl_dir[wl] / "history.sqlite3"
            if not db_path.exists():
                continue
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                msg_cols = {
                    str(r[1]) for r in conn.execute("PRAGMA table_info(messages)").fetchall()
                }
                extra_cols = []
                if "ending" in msg_cols:
                    extra_cols.append("m.ending")
                if "cut" in msg_cols:
                    extra_cols.append("m.cut")
                extra_sql = (", " + ", ".join(extra_cols)) if extra_cols else ""
                rows = conn.execute(
                    f"""SELECT m.id, m.conversation_id, m.role, m.content, m.translation, m.turn_id,
                              c.identity_mode{extra_sql}
                       FROM messages m
                       JOIN conversations c ON c.id = m.conversation_id
                       ORDER BY m.id ASC"""
                ).fetchall()
                sheets_rows = conn.execute(
                    "SELECT message_id, kind, payload FROM message_sheets ORDER BY no ASC"
                ).fetchall()
                sheets_by_msg: dict[int, list[dict[str, Any]]] = {}
                for srow in sheets_rows:
                    sheets_by_msg.setdefault(int(srow["message_id"]), []).append(dict(srow))

                for row in rows:
                    item = dict(row)
                    item["worldline"] = wl
                    item["sheets"] = sheets_by_msg.get(int(row["id"]), [])
                    all_rows_by_conv.setdefault((wl, str(row["conversation_id"])), []).append(item)

                    if row["role"] == "user":
                        m = _TOKEN_RE.search(str(row["content"] or ""))
                        if m:
                            user_token_rows.setdefault(m.group(0), []).append(item)
                    elif row["role"] == "assistant" and row["turn_id"]:
                        assistant_by_turn.setdefault(str(row["turn_id"]), []).append(item)
            finally:
                conn.close()

        # INV1: Every user message stored at most once and answered at most once
        for tok, rows in user_token_rows.items():
            if len(rows) > 1:
                meta = self.sent_tokens.get(tok, {})
                self.violations.append(
                    InvariantViolation(
                        "INV1_DUPLICATE_USER_MESSAGE",
                        f"User token {tok} stored {len(rows)} times",
                        {
                            "token": tok,
                            "explicit_conv": meta.get("explicit_conv"),
                            "send_id": meta.get("send_id"),
                            "rows": [(r["worldline"], r["conversation_id"], r["id"]) for r in rows],
                        },
                    )
                )

        for tid, rows in assistant_by_turn.items():
            if len(rows) > 1:
                self.violations.append(
                    InvariantViolation(
                        "INV1_DUPLICATE_ASSISTANT_REPLY",
                        f"Turn {tid} stored {len(rows)} assistant rows",
                        {"turn_id": tid, "row_ids": [r["id"] for r in rows]},
                    )
                )

        for (wl, cid), rows in all_rows_by_conv.items():
            consecutive_asst = 0
            for r in rows:
                if r["role"] == "assistant":
                    consecutive_asst += 1
                    if consecutive_asst > 1:
                        self.violations.append(
                            InvariantViolation(
                                "INV1_MULTIPLE_REPLIES_PER_USER",
                                f"Conversation {cid} ({wl}) has consecutive assistant messages without intervening user message",
                                {"worldline": wl, "conversation_id": cid, "message_id": r["id"]},
                            )
                        )
                elif r["role"] == "user":
                    consecutive_asst = 0

        # INV4: Worldline and identity isolation in persisted history
        for tok, rows in user_token_rows.items():
            expected = self.sent_tokens.get(tok)
            if not expected:
                continue
            for r in rows:
                if r["worldline"] != expected["worldline"] or r["identity_mode"] != expected["identity"]:
                    self.violations.append(
                        InvariantViolation(
                            "INV4_STORAGE_ISOLATION",
                            f"Token {tok} expected in ({expected['worldline']}, {expected['identity']}) "
                            f"but stored in ({r['worldline']}, {r['identity_mode']})",
                            {"token": tok, "expected": (expected["worldline"], expected["identity"]),
                             "actual": (r["worldline"], r["identity_mode"])},
                        )
                    )

        # INV3: Stored == emitted & sources preserved
        for tid, comp in completed_turns.items():
            cid = str(comp.get("conversation_id") or "")
            if cid in self.erased_conversations or cid in self.regenerated_conversations:
                continue
            if self.supports_cut_in and tid in self.cut_turns:
                continue
            asst_rows = assistant_by_turn.get(tid, [])
            if not asst_rows:
                if cid in self.partially_truncated_conversations:
                    continue
                self.violations.append(
                    InvariantViolation(
                        "INV3_COMPLETED_TURN_MISSING_IN_DB",
                        f"turn.completed emitted for {tid} in {cid} but no assistant row in DB",
                        {"turn_id": tid, "conversation_id": cid},
                    )
                )
                continue
            stored = asst_rows[0]
            stored_text = EMO_PREFIX_RE.sub("", str(stored["content"] or ""))
            segs = emitted_text.get(tid, {})
            if segs:
                emitted_joined = "".join(segs[k] for k in sorted(segs))
                if stored_text != emitted_joined:
                    self.violations.append(
                        InvariantViolation(
                            "INV3_STORED_MISMATCH_EMITTED_TEXT",
                            f"Stored assistant text != emitted text for turn {tid}",
                            {"turn_id": tid, "stored": stored_text, "emitted": emitted_joined},
                        )
                    )

            # Translation check
            if tid in repaired_trans:
                if str(stored.get("translation") or "") != repaired_trans[tid]:
                    self.violations.append(
                        InvariantViolation(
                            "INV3_STORED_MISMATCH_REPAIRED_TRANSLATION",
                            f"Stored translation != repaired translation for turn {tid}",
                            {"turn_id": tid, "stored": stored.get("translation"), "emitted": repaired_trans[tid]},
                        )
                    )
            elif tid not in trans_errors and segs and tid in emitted_trans and len(emitted_trans[tid]) == len(segs):
                emitted_tr_joined = "".join(emitted_trans[tid][k] for k in sorted(emitted_trans[tid]))
                if str(stored.get("translation") or "") != emitted_tr_joined:
                    self.violations.append(
                        InvariantViolation(
                            "INV3_STORED_MISMATCH_EMITTED_TRANSLATION",
                            f"Stored translation != emitted translation for turn {tid}",
                            {"turn_id": tid, "stored": stored.get("translation"), "emitted": emitted_tr_joined},
                        )
                    )

            # Sources check: if turn.completed carried sources OR search succeeded for this token, DB must keep sources
            comp_sheets = comp.get("sheets") or []
            comp_has_sources = any(isinstance(s, dict) and s.get("kind") == "sources" for s in comp_sheets)
            stored_has_sources = any(s.get("kind") == "sources" for s in stored.get("sheets", []))
            tok_match = _TOKEN_RE.search(stored_text)
            tok = tok_match.group(0) if tok_match else None
            search_ok = (
                tok is not None
                and tok in search_turns_by_token
                and tok in self.sent_tokens
                and self.sent_tokens[tok]["faults"].search != "error"
            )
            if (comp_has_sources or search_ok) and stored_text.strip() and not stored_has_sources:
                self.violations.append(
                    InvariantViolation(
                        "INV3_SOURCES_LOST_IN_HISTORY",
                        f"Reply {tid} used web search / emitted sources but persisted history has no sources sheet",
                        {"turn_id": tid, "conversation_id": cid, "token": tok},
                    )
                )

        if self.supports_cut_in:
            self._check_cut_in_storage_and_history(
                emitted_text=emitted_text,
                emitted_trans=emitted_trans,
                assistant_by_turn=assistant_by_turn,
                user_token_rows=user_token_rows,
            )

        # Cross-turn translation mixing check & late-subtitle persistence across close_and_reopen
        for tid, rows in assistant_by_turn.items():
            for stored in rows:
                stored_text = EMO_PREFIX_RE.sub("", str(stored.get("content") or ""))
                stored_tr = str(stored.get("translation") or "")
                if not stored_text or not stored_tr:
                    continue
                content_tokens = set(_TOKEN_RE.findall(stored_text))
                trans_tokens = set(_TOKEN_RE.findall(stored_tr))
                if content_tokens and trans_tokens and not trans_tokens.issubset(content_tokens):
                    self.violations.append(
                        InvariantViolation(
                            "INV3_SUBTITLE_CROSS_TURN_MIXING",
                            f"Stored translation for turn {tid} contains foreign token(s)",
                            {
                                "turn_id": tid,
                                "content_tokens": sorted(content_tokens),
                                "translation_tokens": sorted(trans_tokens),
                            },
                        )
                    )

        if self.supports_late_subtitles:
            for check in self.late_subtitle_reopen_checks:
                cid = str(check["cid"])
                tid = str(check["turn_id"])
                if (
                    cid in self.erased_conversations
                    or cid in self.regenerated_conversations
                    or cid in self.partially_truncated_conversations
                    or tid in self.cut_turns
                    or tid in trans_errors
                ):
                    continue
                asst_rows = assistant_by_turn.get(tid, [])
                if not asst_rows:
                    continue
                stored_tr = str(asst_rows[0].get("translation") or "")
                segs = emitted_text.get(tid, {})
                expected_tr = "".join(emitted_trans.get(tid, {}).get(k, "") for k in sorted(segs))
                if segs and expected_tr and stored_tr != expected_tr:
                    self.violations.append(
                        InvariantViolation(
                            "INV3_LATE_SUBTITLE_LOST_AFTER_REOPEN",
                            f"Late subtitle for turn {tid} did not survive close_and_reopen intact",
                            {"turn_id": tid, "stored": stored_tr, "expected": expected_tr},
                        )
                    )

    def _check_cut_in_storage_and_history(
        self,
        *,
        emitted_text: dict[str, dict[int, str]],
        emitted_trans: dict[str, dict[int, str]],
        assistant_by_turn: dict[str, list[dict[str, Any]]],
        user_token_rows: dict[str, list[dict[str, Any]]],
    ) -> None:
        # Cut-in note must never leak into system prompts
        for call in self.suite.model_calls:
            if call.get("cut_note_in_system"):
                self.violations.append(
                    InvariantViolation(
                        "INV4_CUT_NOTE_IN_SYSTEM",
                        f"Cut-in note leaked into system prompt for token {call.get('token')}",
                        {"token": call.get("token")},
                    )
                )

        cancelled_turns = {
            str(f["turn_id"])
            for f in self.all_ws_frames
            if f.get("type") == "turn.cancelled" and isinstance(f.get("turn_id"), str)
        }
        for entry in self.cut_in_accepted_tokens:
            cid = str(entry["cid"])
            tid = str(entry["turn_id"])
            tok = str(entry["token"])
            if (
                cid in self.erased_conversations
                or cid in self.regenerated_conversations
                or cid in self.partially_truncated_conversations
                or tid in cancelled_turns
            ):
                continue
            if tok not in user_token_rows:
                # Only flag if the cutting turn actually settled with turn.completed / turn.history_saved
                settled_stored = any(
                    f.get("type") in ("turn.completed", "turn.history_saved") and f.get("turn_id") == tid
                    for f in self.all_ws_frames
                )
                if settled_stored:
                    self.violations.append(
                        InvariantViolation(
                            "INV1_CUT_IN_LOST_USER_MESSAGE",
                            f"Accepted cut-in user token {tok} (turn {tid}) missing from persisted history",
                            {"token": tok, "turn_id": tid, "conversation_id": cid},
                        )
                    )

        for tid, info in self.cut_turns.items():
            cid = str(info["cid"])
            if (
                cid in self.erased_conversations
                or cid in self.regenerated_conversations
                or cid in self.partially_truncated_conversations
            ):
                continue
            asst_rows = assistant_by_turn.get(tid, [])
            if not asst_rows:
                continue
            stored = asst_rows[0]
            stored_text = EMO_PREFIX_RE.sub("", str(stored["content"] or ""))
            stored_trans = str(stored.get("translation") or "")

            for col in ("ending", "cut"):
                raw_val = stored.get(col)
                if raw_val is not None:
                    try:
                        parsed = json.loads(str(raw_val))
                        if not isinstance(parsed, dict):
                            raise ValueError("not an object")
                    except Exception as exc:
                        self.violations.append(
                            InvariantViolation(
                                "INV3_CUT_IN_METADATA_CORRUPT",
                                f"Cut turn {tid} has corrupted {col} metadata: {exc}",
                                {"turn_id": tid, "column": col, "raw": raw_val},
                            )
                        )

            said = info.get("said")
            segs = emitted_text.get(tid, {})
            ordered_segs = [segs[k] for k in sorted(segs)]
            trans_segs = emitted_trans.get(tid, {})

            if said == 0:
                if stored_text != "":
                    self.violations.append(
                        InvariantViolation(
                            "INV3_CUT_IN_UNSPOKEN_TAIL",
                            f"Cut turn {tid} with said=0 persisted non-empty text: {stored_text!r}",
                            {"turn_id": tid, "said": 0, "stored": stored_text},
                        )
                    )
                if stored_trans != "":
                    self.violations.append(
                        InvariantViolation(
                            "INV3_CUT_IN_UNSPOKEN_TAIL",
                            f"Cut turn {tid} with said=0 persisted non-empty translation: {stored_trans!r}",
                            {"turn_id": tid, "said": 0, "stored_translation": stored_trans},
                        )
                    )
            elif isinstance(said, int) and said > 0:
                for tail_seg in ordered_segs[said:]:
                    if tail_seg and tail_seg in stored_text:
                        self.violations.append(
                            InvariantViolation(
                                "INV3_CUT_IN_UNSPOKEN_TAIL",
                                f"Cut turn {tid} (said={said}) persisted unspoken tail segment {tail_seg!r}",
                                {"turn_id": tid, "said": said, "stored": stored_text, "tail": tail_seg},
                            )
                        )
                if ordered_segs and not info.get("disconnected_before_cut"):
                    valid_prefixes = {
                        "".join(ordered_segs[:k])
                        for k in range(min(said, len(ordered_segs)) + 1)
                    }
                    if stored_text not in valid_prefixes:
                        self.violations.append(
                            InvariantViolation(
                                "INV3_CUT_IN_STORED_MISMATCH",
                                f"Cut turn {tid} (said={said}) stored text does not match spoken prefix",
                                {
                                    "turn_id": tid,
                                    "said": said,
                                    "stored": stored_text,
                                    "emitted": ordered_segs,
                                },
                            )
                        )
                for seg_idx, tr_text in sorted(trans_segs.items()):
                    if seg_idx >= said and tr_text and tr_text in stored_trans:
                        self.violations.append(
                            InvariantViolation(
                                "INV3_CUT_IN_UNSPOKEN_TAIL",
                                f"Cut turn {tid} (said={said}) persisted unspoken tail translation {tr_text!r}",
                                {"turn_id": tid, "said": said, "stored_translation": stored_trans, "tail": tr_text},
                            )
                        )

    def _check_inv4_memory_isolation(self, data_dir: Path) -> None:
        """Verify memory.sqlite3 and conversation tables do not leak tokens across identities or worldlines."""
        _wl_dir = {"steins_gate": "sg", "beta": "beta"}
        memory_text_tables = (
            ("memory_observations", ("display_text", "semantic_json", "topic_label_proposal")),
            ("stable_facts", ("canonical_text", "summary", "topic")),
            ("experiences", ("summary", "title", "detail")),
            ("memory_diaries", ("content", "title", "summary")),
            ("episodic_memories", ("content", "summary")),
            ("core_facts", ("content", "fact_key", "fact_value")),
        )
        for wl in WORLDLINES:
            # Check conversations table in history.sqlite3 for scope leaks
            hist_path = data_dir / "worldlines" / _wl_dir[wl] / "history.sqlite3"
            if hist_path.exists():
                hconn = sqlite3.connect(str(hist_path))
                hconn.row_factory = sqlite3.Row
                try:
                    crows = hconn.execute("SELECT id, identity_mode FROM conversations").fetchall()
                    for crow in crows:
                        cid = str(crow["id"])
                        expected_scope = self.conv_scope.get(cid)
                        if expected_scope and expected_scope != (wl, str(crow["identity_mode"])):
                            self.violations.append(
                                InvariantViolation(
                                    "INV4_CONVERSATION_SCOPE_LEAK",
                                    f"Conversation {cid} expected in {expected_scope} but found in ({wl}, {crow['identity_mode']})",
                                    {"conversation_id": cid, "expected": list(expected_scope), "actual": [wl, crow["identity_mode"]]},
                                )
                            )
                finally:
                    hconn.close()

            mem_path = data_dir / "worldlines" / _wl_dir[wl] / "memory.sqlite3"
            if not mem_path.exists():
                continue
            mconn = sqlite3.connect(str(mem_path))
            mconn.row_factory = sqlite3.Row
            try:
                existing_tables = {
                    str(r[0])
                    for r in mconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "memory_ingest_jobs" in existing_tables:
                    jrows = mconn.execute("SELECT conversation_id, identity_mode FROM memory_ingest_jobs").fetchall()
                    for jrow in jrows:
                        cid = str(jrow["conversation_id"])
                        expected_scope = self.conv_scope.get(cid)
                        if expected_scope and expected_scope != (wl, str(jrow["identity_mode"])):
                            self.violations.append(
                                InvariantViolation(
                                    "INV4_MEMORY_JOB_ISOLATION",
                                    f"memory_ingest_jobs for {cid} expected in {expected_scope} "
                                    f"but found in ({wl}, {jrow['identity_mode']})",
                                    {"conversation_id": cid, "expected": list(expected_scope), "actual": [wl, jrow["identity_mode"]]},
                                )
                            )

                for table, candidate_cols in memory_text_tables:
                    if table not in existing_tables:
                        continue
                    cols = {str(r[1]) for r in mconn.execute(f"PRAGMA table_info({table})").fetchall()}
                    select_cols = [c for c in candidate_cols if c in cols]
                    if not select_cols:
                        continue
                    has_ident = "identity_mode" in cols
                    col_sql = ", ".join((["identity_mode"] if has_ident else []) + select_cols)
                    for row in mconn.execute(f"SELECT {col_sql} FROM {table}").fetchall():
                        row_ident = str(row["identity_mode"]) if has_ident else None
                        blob = " ".join(str(row[c] or "") for c in select_cols)
                        for tok in set(_TOKEN_RE.findall(blob)):
                            expected = self.sent_tokens.get(tok)
                            if not expected:
                                continue
                            wl_bad = wl != expected["worldline"]
                            ident_bad = row_ident is not None and row_ident != expected["identity"]
                            if wl_bad or ident_bad:
                                self.violations.append(
                                    InvariantViolation(
                                        "INV4_MEMORY_ISOLATION",
                                        f"Token {tok} expected in ({expected['worldline']}, {expected['identity']}) "
                                        f"but found in {table} ({wl}, {row_ident})",
                                        {
                                            "table": table,
                                            "token": tok,
                                            "expected": [expected["worldline"], expected["identity"]],
                                            "actual": [wl, row_ident],
                                        },
                                    )
                                )
            finally:
                mconn.close()

    def _check_inv5_settle_and_integrity(self, data_dir: Path) -> None:
        from app.services.chat_sessions import sessions
        from app.services.conversation_slots import registry

        settled = self._wait_backend_idle(timeout=WAIT_TIMEOUT)
        session = sessions.get(self.owner)
        if not settled or (session is not None and session.turn_queue.has_work()):
            self.violations.append(
                InvariantViolation(
                    "INV5_STUCK_ACTIVE_TURN",
                    "Backend did not settle to idle; active or queued turn work remains",
                    {"settled": settled},
                )
            )

        stuck_slots = [
            key
            for key, slot in list(registry._slots.items())
            if slot.busy() or slot.sealed
        ]
        if stuck_slots:
            self.violations.append(
                InvariantViolation(
                    "INV5_STUCK_CONVERSATION_SLOT",
                    f"Conversation slots remained busy/sealed after settle: {stuck_slots}",
                    {"slots": [list(k) for k in stuck_slots]},
                )
            )

        # Close server cleanly before running PRAGMA integrity_check on every DB file
        self._stop_server()

        sqlite_files = sorted(data_dir.rglob("*.sqlite3"))
        if not sqlite_files:
            self.violations.append(
                InvariantViolation(
                    "INV5_NO_SQLITE_FILES",
                    "Expected SQLite database files in AMADEUS_DATA_DIR, found none",
                )
            )
        for db_file in sqlite_files:
            conn = sqlite3.connect(str(db_file))
            try:
                result = conn.execute("PRAGMA integrity_check").fetchall()
                if result != [("ok",)]:
                    self.violations.append(
                        InvariantViolation(
                            "INV5_SQLITE_INTEGRITY_FAILED",
                            f"PRAGMA integrity_check failed on {db_file.name}: {result}",
                            {"file": str(db_file.relative_to(data_dir)), "result": result},
                        )
                    )
            finally:
                conn.close()

    def run(self) -> RunResult:
        _verify_trial_which_live()
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="amadeus_smash1s_") as tmp:
            data_dir = Path(tmp)
            old_data_dir = os.environ.get("AMADEUS_DATA_DIR")
            old_db_path = os.environ.get("AMADEUS_DB_PATH")
            old_cred = os.environ.get("AMADEUS_CREDENTIAL_BACKEND")
            os.environ["AMADEUS_DATA_DIR"] = str(data_dir)
            os.environ.pop("AMADEUS_DB_PATH", None)
            os.environ["AMADEUS_CREDENTIAL_BACKEND"] = "memory"
            try:
                with self.suite.installed():
                    self._start_server()
                    initial_cid = self._create_conversation("steins_gate", "okabe")
                    ready = self._connect_and_auth(
                        worldline="steins_gate", conversation_id=initial_cid, mode="history"
                    )
                    if not ready or ready.get("type") != "session.ready":
                        self.violations.append(
                            InvariantViolation(
                                "INV5_INITIAL_AUTH_FAILED",
                                f"Initial WS auth did not yield session.ready: {ready}",
                            )
                        )
                    else:
                        for idx, action in enumerate(self.spec.actions):
                            self._execute_action(idx, action)
                        self.suite.release_all(permanent=True)
                        self._wait_backend_idle(timeout=WAIT_TIMEOUT)
                    self._check_invariants(data_dir)
            except Exception as exc:
                self.violations.append(
                    InvariantViolation(
                        "INV5_UNHANDLED_EXCEPTION",
                        f"Unhandled exception during fuzz run: {type(exc).__name__}: {exc}",
                    )
                )
            finally:
                self._stop_server()
                if old_data_dir is None:
                    os.environ.pop("AMADEUS_DATA_DIR", None)
                else:
                    os.environ["AMADEUS_DATA_DIR"] = old_data_dir
                if old_db_path is not None:
                    os.environ["AMADEUS_DB_PATH"] = old_db_path
                if old_cred is None:
                    os.environ.pop("AMADEUS_CREDENTIAL_BACKEND", None)
                else:
                    os.environ["AMADEUS_CREDENTIAL_BACKEND"] = old_cred

        return RunResult(
            seed=self.spec.seed,
            passed=len(self.violations) == 0,
            violations=self.violations,
            trace=self.trace,
            frames_seen=len(self.all_ws_frames),
            elapsed_seconds=round(time.monotonic() - t0, 3),
        )


def run_sequence(spec: SequenceSpec) -> RunResult:
    return FuzzSession(spec).run()
