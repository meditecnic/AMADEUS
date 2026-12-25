"""Configurable deterministic fake providers for smash-one-second fuzzing.

Covers model, translation, TTS, and web search/fetch with per-action fault
modes: ok, slow (event/gate-controlled), error, stall (until cancelled or
released), and reorder (out-of-order chunks or concurrent callbacks).
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import importlib
import io
import json
import re
import threading
from typing import Any, Literal
from unittest.mock import patch
import wave

FaultMode = Literal["ok", "slow", "error", "stall", "reorder"]
FAULT_MODES: tuple[FaultMode, ...] = ("ok", "slow", "error", "stall", "reorder")

_PIPELINE_MODULES = (
    "app.routers.chat_ws",
    "app.services.foreground_flows",
    "app.services.chat_turn_queue",
    "app.services.provider_runtime",
    "app.services.conversations",
    "app.services.turn_pipeline.session_state",
    "app.services.turn_pipeline.japanese_rewrite",
    "app.services.turn_pipeline.translation",
    "app.services.turn_pipeline.routing",
    "app.services.turn_pipeline.background_tasks",
    "app.services.turn_pipeline.history_compression",
    "app.services.turn_pipeline.generation",
    "app.services.turn_pipeline.model_request",
    "app.services.turn_pipeline.sentence_gate",
    "app.services.turn_pipeline.processor",
    "app.services.turn_pipeline.lifecycle",
    "app.services.turn_pipeline.requests",
    "app.services.turn_pipeline.session_runtime",
)

_TOKEN_RE = re.compile(r"TOK-[A-Za-z0-9_-]+")
_TIME_PREFIX_RE = re.compile(r"^\[\d{4}-\d\d-\d\d \(.\) \d\d:\d\d\] ")


def make_silent_wav(duration_ms: int = 53, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * int(sample_rate * duration_ms / 1000))
    return buf.getvalue()


SILENT_WAV = make_silent_wav()


def _extract_user_text(active_history: list[dict[str, Any]]) -> str:
    for msg in reversed(active_history):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, list):
                text = " ".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            else:
                text = str(content or "")
            return _TIME_PREFIX_RE.sub("", text).strip()
    return ""


def _extract_token(text: str) -> str:
    matches = _TOKEN_RE.findall(text)
    return matches[-1] if matches else "TOK-0"


def _has_tool_result(active_history: list[dict[str, Any]]) -> bool:
    for msg in reversed(active_history):
        role = msg.get("role")
        if role == "user":
            return False
        if role == "tool":
            return True
    return False


@dataclass(frozen=True)
class FaultProfile:
    model: FaultMode = "ok"
    translation: FaultMode = "ok"
    tts: FaultMode = "ok"
    search: FaultMode = "ok"
    use_search: bool = False
    error_mid_stream: bool = False
    sentences: int = 2
    late_translation: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "model": self.model,
            "translation": self.translation,
            "tts": self.tts,
            "search": self.search,
            "use_search": self.use_search,
            "error_mid_stream": self.error_mid_stream,
        }
        if self.sentences != 2:
            data["sentences"] = self.sentences
        if self.late_translation:
            data["late_translation"] = True
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> FaultProfile:
        if not data:
            return cls()
        return cls(
            model=data.get("model", "ok"),
            translation=data.get("translation", "ok"),
            tts=data.get("tts", "ok"),
            search=data.get("search", "ok"),
            use_search=bool(data.get("use_search", False)),
            error_mid_stream=bool(data.get("error_mid_stream", False)),
            sentences=max(1, int(data.get("sentences", 2))),
            late_translation=bool(data.get("late_translation", False)),
        )


@dataclass
class GateHandle:
    entered: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)

    async def wait_for_release(self) -> None:
        self.entered.set()
        loop = asyncio.get_running_loop()
        try:
            while not self.release.is_set():
                await loop.run_in_executor(None, self.release.wait, 0.02)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class _ReorderCoordinator:
    """Forces concurrent async calls to complete out of order without fixed sleeps."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: dict[str, threading.Event] = {}

    async def yield_for_reorder(self, key: str, is_first: bool) -> None:
        with self._lock:
            ev = self._waiting.setdefault(key, threading.Event())
        if is_first:
            loop = asyncio.get_running_loop()
            # Wait briefly for a second concurrent call to arrive and set the event;
            # bounded so a single-segment turn never deadlocks.
            await loop.run_in_executor(None, ev.wait, 0.15)
        else:
            ev.set()

    def release_all(self) -> None:
        with self._lock:
            for ev in self._waiting.values():
                ev.set()
            self._waiting.clear()


class FakeProviderSuite:
    """Holds deterministic fake model, translation, TTS, and search providers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._profiles_by_token: dict[str, FaultProfile] = {}
        self._default_profile = FaultProfile()
        self._active_token_profile: FaultProfile = FaultProfile()
        self._gates: list[GateHandle] = []
        self._gates_by_token: dict[str, GateHandle] = {}
        self._translation_gates_by_token: dict[str, GateHandle] = {}
        self._released_all: bool = False
        self._translate_reorder = _ReorderCoordinator()
        self._tts_reorder = _ReorderCoordinator()
        self._search_reorder = _ReorderCoordinator()
        self.model_calls: list[dict[str, Any]] = []
        self.translation_calls: list[str] = []
        self.tts_calls: list[str] = []
        self.search_calls: list[str] = []
        self.fetch_calls: list[str] = []
        self._search_count_by_token: dict[str, int] = {}
        self._tts_count_by_turn: dict[str, int] = {}
        self._trans_count_by_turn: dict[str, int] = {}

    def register_token(self, token: str, profile: FaultProfile) -> GateHandle:
        with self._lock:
            self._profiles_by_token[token] = profile
            gate = GateHandle()
            if self._released_all:
                gate.release.set()
            self._gates_by_token[token] = gate
            self._gates.append(gate)
            if profile.late_translation:
                tr_gate = GateHandle()
                if self._released_all:
                    tr_gate.release.set()
                self._translation_gates_by_token[token] = tr_gate
                self._gates.append(tr_gate)
            return gate

    def get_translation_gate(self, token: str) -> GateHandle:
        with self._lock:
            gate = self._translation_gates_by_token.get(token)
            if gate is None:
                gate = GateHandle()
                if self._released_all:
                    gate.release.set()
                self._translation_gates_by_token[token] = gate
                self._gates.append(gate)
            return gate

    def get_profile(self, token: str) -> FaultProfile:
        with self._lock:
            return self._profiles_by_token.get(token, self._default_profile)

    def get_gate(self, token: str) -> GateHandle:
        with self._lock:
            gate = self._gates_by_token.get(token)
            if gate is None:
                gate = GateHandle()
                if self._released_all:
                    gate.release.set()
                self._gates_by_token[token] = gate
                self._gates.append(gate)
            return gate

    def new_gate(self) -> GateHandle:
        with self._lock:
            gate = GateHandle()
            if self._released_all:
                gate.release.set()
            self._gates.append(gate)
            return gate

    def release_all(self, *, permanent: bool = False) -> None:
        with self._lock:
            if permanent:
                self._released_all = True
            for gate in self._gates:
                gate.release.set()
        self._translate_reorder.release_all()
        self._tts_reorder.release_all()
        self._search_reorder.release_all()

    def build_model_adapter(self) -> FakeModelAdapter:
        return FakeModelAdapter(self)

    def build_search_service(self) -> FakeSearchService:
        return FakeSearchService(self)

    def build_tts_synthesize(self):
        async def fake_synthesize(
            text: str,
            emotion: str = "neutral",
            *,
            sovits_url: str | None = None,
            **kwargs: Any,
        ) -> bytes:
            from app.domain.segments import AudioErrorCode
            from app.services.tts_queue import TTSServiceError

            with self._lock:
                self.tts_calls.append(text)
                profile = self._active_token_profile
                tok = _extract_token(text)
                if tok in self._profiles_by_token:
                    profile = self._profiles_by_token[tok]
                idx = self._tts_count_by_turn.get(tok, 0)
                self._tts_count_by_turn[tok] = idx + 1

            if profile.tts == "error":
                raise TTSServiceError(AudioErrorCode.SYNTHESIS_FAILED, "fake tts failure")
            if profile.tts == "slow":
                gate = self.get_gate(tok) if tok in self._gates_by_token else self.new_gate()
                await gate.wait_for_release()
            elif profile.tts == "stall":
                gate = self.get_gate(tok) if tok in self._gates_by_token else self.new_gate()
                await gate.wait_for_release()
            elif profile.tts == "reorder":
                await self._tts_reorder.yield_for_reorder(f"tts:{tok}", is_first=(idx == 0))
            return SILENT_WAV

        return fake_synthesize

    @contextmanager
    def installed(self):
        from app.services.provider_runtime import provider_registry
        from app.services.tts_queue import tts_manager

        fake_model = self.build_model_adapter()
        fake_search = self.build_search_service()
        fake_tts = self.build_tts_synthesize()

        orig_defn, orig_deepseek_adapter = provider_registry.entry("deepseek")
        with ExitStack() as stack:
            for module_name in _PIPELINE_MODULES:
                try:
                    mod = importlib.import_module(module_name)
                except ModuleNotFoundError:
                    continue
                if hasattr(mod, "deepseek_service"):
                    stack.enter_context(patch.object(mod, "deepseek_service", fake_model))
                if hasattr(mod, "search_service"):
                    stack.enter_context(patch.object(mod, "search_service", fake_search))
            stack.enter_context(patch.object(tts_manager, "synthesize_async", fake_tts))
            try:
                from app.services.tts_sidecar import sidecar_supervisor

                stack.enter_context(
                    patch.object(
                        sidecar_supervisor,
                        "start_background_warmup",
                        lambda on_ready=None: asyncio.create_task(asyncio.sleep(0)),
                    )
                )
            except Exception:
                pass

            provider_registry.replace(orig_defn, fake_model)
            try:
                yield self
            finally:
                self.release_all()
                provider_registry.replace(orig_defn, orig_deepseek_adapter)


class FakeModelAdapter:
    """Fake LLM + translation adapter matching DeepSeekService interface."""

    model = "deepseek-chat"
    api_key = "fake-offline-token"
    base_url = "https://api.deepseek.invalid"

    def __init__(self, suite: FakeProviderSuite) -> None:
        from app.services.deepseek import DeepSeekService

        self.suite = suite
        self._helper = DeepSeekService()

    def build_persona_messages(self, *args: Any, **kwargs: Any):
        return self._helper.build_persona_messages(*args, **kwargs)

    def get_anchored_system_prompt(self, *args: Any, **kwargs: Any):
        return self._helper.get_anchored_system_prompt(*args, **kwargs)

    async def list_models(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.model}]

    async def get_chat_stream(
        self,
        active_history: list[dict[str, Any]],
        model: str | None = None,
        api_key: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        **kwargs: Any,
    ):
        from app.services.provider_adapters import ProviderRequestError

        user_text = _extract_user_text(active_history)
        token = _extract_token(user_text)
        profile = self.suite.get_profile(token)
        cut_note_in_system = any(
            isinstance(msg, dict)
            and msg.get("role") == "system"
            and "[Note from the app, not the person's words]" in str(msg.get("content") or "")
            for msg in active_history
        )
        with self.suite._lock:
            self.suite._active_token_profile = profile
            self.suite.model_calls.append(
                {
                    "token": token,
                    "user_text": user_text,
                    "model": model,
                    "has_tools": bool(tools),
                    "profile": profile.to_dict(),
                    "cut_note_in_system": cut_note_in_system,
                }
            )

        already_searched = _has_tool_result(active_history)

        if profile.use_search and tools and not already_searched and tool_choice != "none":
            call_id = f"call_{token}"
            args_str = json.dumps({"query": f"query {token}"}, ensure_ascii=False)
            if profile.model == "reorder":
                mid = max(1, len(args_str) // 2)
                yield {
                    "content": "",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": call_id,
                            "type": "function",
                            "function": {"name": "web_search", "arguments": args_str[:mid]},
                        }
                    ],
                }
                yield {
                    "content": "",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": args_str[mid:]},
                        }
                    ],
                }
            else:
                yield {
                    "content": "",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": call_id,
                            "type": "function",
                            "function": {"name": "web_search", "arguments": args_str},
                        }
                    ],
                }
            return

        sents = [
            f"応答{token}の一文目よ。",
            f"二文目{token}も確認したわ。",
        ]
        if profile.sentences >= 3:
            sents.append(f"三文目{token}まで続けるわ。")
        sents = sents[: max(1, profile.sentences)]

        if profile.model == "error" and not profile.error_mid_stream:
            raise ProviderRequestError("deepseek", 503, "fake provider error")

        if profile.model == "stall":
            gate = self.suite.get_gate(token)
            await gate.wait_for_release()

        if profile.model == "slow":
            gate = self.suite.get_gate(token)
            yield {"content": f"[EMO:neutral] {sents[0]}", "tool_calls": None}
            await gate.wait_for_release()
            for sent in sents[1:]:
                yield {"content": sent, "tool_calls": None}
            return

        if profile.model == "error" and profile.error_mid_stream:
            yield {"content": f"[EMO:neutral] {sents[0]}", "tool_calls": None}
            raise ProviderRequestError("deepseek", 502, "fake mid-stream error")

        if profile.model == "reorder":
            full = f"[EMO:intellectual] {''.join(sents)}"
            # Emit micro-chunks across emotion tag and sentence boundaries.
            for idx in range(0, len(full), 3):
                yield {"content": full[idx : idx + 3], "tool_calls": None}
                await asyncio.sleep(0)
            return

        yield {"content": f"[EMO:neutral] {sents[0]}", "tool_calls": None}
        for sent in sents[1:]:
            yield {"content": sent, "tool_calls": None}

    async def translate_to_zh(
        self,
        text: str,
        api_key: str | None = None,
        model: str | None = None,
        context: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> str:
        with self.suite._lock:
            self.suite.translation_calls.append(text)
            tok = _extract_token(text)
            profile = self.suite._profiles_by_token.get(tok, self.suite._active_token_profile)
            idx = self.suite._trans_count_by_turn.get(tok, 0)
            self.suite._trans_count_by_turn[tok] = idx + 1

        if profile.translation == "error":
            raise RuntimeError("fake translation error")
        if profile.translation in ("slow", "stall"):
            if profile.late_translation:
                gate = self.suite.get_translation_gate(tok)
            else:
                gate = self.suite.get_gate(tok) if tok in self.suite._gates_by_token else self.suite.new_gate()
            await gate.wait_for_release()
        elif profile.translation == "reorder":
            await self.suite._translate_reorder.yield_for_reorder(f"tr:{tok}", is_first=(idx == 0))
        return f"译文:{text}"

    async def complete_json(
        self,
        messages: list[dict[str, Any]],
        api_key: str | None = None,
        model: str | None = None,
        temperature: float = 0.1,
        *,
        reasoning_effort: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        combined = " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
        tok_match = _TOKEN_RE.search(combined)
        observations: list[dict[str, Any]] = []
        if tok_match:
            tok = tok_match.group(0)
            observations.append(
                {
                    "display_text": f"用户提到了 {tok}",
                    "memory_class": "episodic",
                    "evidence_kind": "direct_user",
                    "confidence": 0.9,
                    "topic_label_proposal": f"topic-{tok}",
                    "semantic_json": {"token": tok},
                }
            )
        return {"observations": observations, "operations": [], "title": "测试会话"}

    async def compress_history(self, history: list[dict[str, Any]], old_summary: str = "", **kwargs: Any) -> str:
        return "要約: 進行中の会話"

    async def generate_title(self, *_args: Any, **_kwargs: Any) -> str:
        return "测试会话"

    async def aclose(self) -> None:
        return None


class FakeSearchService:
    """Fake web search and fetch service matching SearchService interface."""

    def __init__(self, suite: FakeProviderSuite) -> None:
        self.suite = suite

    def is_enabled(self) -> bool:
        return True

    async def search(self, query: str) -> Any:
        from app.services.search import SearchResponse, source_item

        token = _extract_token(query)
        profile = self.suite.get_profile(token)
        with self.suite._lock:
            self.suite.search_calls.append(query)
            idx = self.suite._search_count_by_token.get(token, 0)
            self.suite._search_count_by_token[token] = idx + 1

        if profile.search == "error":
            return SearchResponse(query=query, source="none", evidence="", degraded_reason="unavailable")
        if profile.search == "slow":
            gate = self.suite.get_gate(token)
            await gate.wait_for_release()
        elif profile.search == "stall":
            gate = self.suite.get_gate(token) if token in self.suite._gates_by_token else self.suite.new_gate()
            await gate.wait_for_release()
        elif profile.search == "reorder":
            await self.suite._search_reorder.yield_for_reorder(f"search:{token}", is_first=(idx == 0))

        url = f"https://example.invalid/{token}"
        item = source_item(
            title=f"Source {token}",
            url=url,
            excerpt=f"Verified excerpt for {token}.",
            site="example.invalid",
        )
        return SearchResponse(
            query=query,
            source="tavily",
            evidence=f"Title: {item['title']}\nURL: {item['url']}\nContent: {item['excerpt']}",
            items=[item],
        )

    async def fetch(self, url: str) -> Any:
        from app.services.search import SearchResponse, source_item

        token = _extract_token(url)
        profile = self.suite.get_profile(token)
        with self.suite._lock:
            self.suite.fetch_calls.append(url)
        if profile.search == "error":
            return SearchResponse(query=url, source="none", evidence="", degraded_reason="unavailable")
        item = source_item(title=f"Fetched {token}", url=url, excerpt=f"Page body for {token}.", site="example.invalid")
        return SearchResponse(query=url, source="tavily", evidence=f"Title: {item['title']}\nURL: {url}\nContent: {item['excerpt']}", items=[item])

    async def close(self) -> None:
        return None
