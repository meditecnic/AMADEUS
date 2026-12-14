"""Q87 Slice A: deterministic Chinese-subtitle rewrites and WS/repair integration."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
import uuid
from unittest.mock import patch

import pytest

from pipeline_patch import pipeline_patch
from app import models
from app.db import init_db, reset_initialization_cache
from app.domain import subtitle_glossary_rewrite as rewrite_mod
from app.domain.segments import Segment, SegmentPipeline, TurnIdentity
from app.domain.subtitle_glossary_rewrite import apply_subtitle_glossary_rewrites
from app.routers.chat_ws import sessions
from app.services.turn_pipeline.session_state import SessionState
from app.services.turn_pipeline.translation import repair_turn_translation
from app.services.turn_pipeline.translation import translate_with_provider
from app.services.conversations import conversation_service
from app.services.provider_registry import (
    ProviderCapabilities,
    ProviderSnapshot,
    ProviderTask,
)

_R07_JA_WITH_TERM = "このアトラクタフィールドは収束するわ。"
_R07_JA_VENUE = "会場の外に観光客が集まっているわ。"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # R01: full 5-char token only
        ("克里斯缇娜来了。", "克里斯蒂娜来了。"),
        ("缇娜", "缇娜"),
        ("克里斯", "克里斯"),
        ("克里斯蒂娜", "克里斯蒂娜"),
        # R02: full phrase only
        ("未来装置研究所的门口。", "未来道具研究所的门口。"),
        ("装置研究", "装置研究"),
        # R03: standalone Latin/fullwidth identifier token only
        ("labmen", "Labmem"),
        ("LabMen", "Labmem"),
        ("LABMEN", "Labmem"),
        ("我们是\uff4c\uff41\uff42\uff4d\uff45\uff4e。", "我们是Labmem。"),
        ("\uff2c\uff41\uff42\uff2d\uff45\uff4e", "Labmem"),
        ("我们labmen来了", "我们Labmem来了"),
        ("lab member", "lab member"),
        ("laboratory", "laboratory"),
        ("labmen123", "labmen123"),
        ("123labmen", "123labmen"),
        ("labmen_id", "labmen_id"),
        ("_labmen", "_labmen"),
        ("labmen\uff11", "labmen\uff11"),
        ("\uff11labmen", "\uff11labmen"),
        ("labmen\uff3fid", "labmen\uff3fid"),
        ("\uff3flabmen", "\uff3flabmen"),
        # R05: IBN5100 whole identifier boundaries
        ("用IBN5100启动", "用IBN 5100启动"),
        ("IBN 5100", "IBN 5100"),
        ("XIBN5100", "XIBN5100"),
        ("IBN5100X", "IBN5100X"),
        ("IBN5100_foo", "IBN5100_foo"),
        ("1IBN5100", "1IBN5100"),
        ("\uff29IBN5100", "\uff29IBN5100"),
        ("IBN5100\uff11", "IBN5100\uff11"),
        ("IBN5100\uff3fbar", "IBN5100\uff3fbar"),
        # R06: D-Mail literal forms + strict left/right boundaries
        ("D邮件", "D-Mail"),
        ("Dメール", "D-Mail"),
        ("D 邮件", "D-Mail"),
        ("D メール", "D-Mail"),
        ("Ｄ邮件", "D-Mail"),
        ("D\u3000邮件", "D-Mail"),
        ("用D邮件发送", "用D-Mail发送"),
        ("D  邮件", "D  邮件"),
        ("D的邮件", "D的邮件"),
        ("DX邮件", "DX邮件"),
        ("XD邮件", "XD邮件"),
        ("ID邮件", "ID邮件"),
        ("1D邮件", "1D邮件"),
        ("_D邮件", "_D邮件"),
        ("D邮件X", "D邮件X"),
        ("\uff38D邮件", "\uff38D邮件"),
        ("Ｄ邮件\uff21", "Ｄ邮件\uff21"),
        ("D邮件\uff11", "D邮件\uff11"),
        # Multi-rule + fullwidth punctuation preserved + empty/passthrough
        (
            "克里斯缇娜在未来装置研究所，labmen 用IBN5100发D邮件。",
            "克里斯蒂娜在未来道具研究所，Labmem 用IBN 5100发D-Mail。",
        ),
        ("克里斯缇娜来了\uff01实验\u3001继续\u3002", "克里斯蒂娜来了\uff01实验\u3001继续\u3002"),
        ("", ""),
        ("普通字幕没有专名。", "普通字幕没有专名。"),
    ],
)
def test_deterministic_first_batch_rewrites_and_idempotence(raw, expected):
    once = apply_subtitle_glossary_rewrites(raw)
    assert once == expected
    assert apply_subtitle_glossary_rewrites(once) == expected


def test_r07_attractor_field_requires_verified_japanese_source():
    assert apply_subtitle_glossary_rewrites("这个吸引场会收敛。", source=_R07_JA_WITH_TERM) == "这个世界线收束范围会收敛。"
    assert apply_subtitle_glossary_rewrites("吸引域收敛了。", source=_R07_JA_WITH_TERM) == "世界线收束范围收敛了。"
    assert (
        apply_subtitle_glossary_rewrites("吸引场稳定了。", source="アトラクターフィールドが安定したわ。")
        == "世界线收束范围稳定了。"
    )
    # Compatible with R01–R06 and idempotent
    raw = "克里斯缇娜说这个吸引场和 labmen 用IBN5100发D邮件。"
    expected = "克里斯蒂娜说这个世界线收束范围和 Labmem 用IBN 5100发D-Mail。"
    ja = "クリスティーナはアトラクタフィールドとラボメンについて話したわ。"
    assert apply_subtitle_glossary_rewrites(raw, source=ja) == expected
    assert apply_subtitle_glossary_rewrites(expected, source=ja) == expected

    # Fails closed without source or with ordinary venue Japanese
    ordinary_zh = "吸引场景、吸引场所、场内观众、场外游客、场馆合作方、吸引域名、这个吸引场会。"
    for src in (None, "", _R07_JA_VENUE, "その会場は観光客で賑わっているわ。"):
        assert apply_subtitle_glossary_rewrites(ordinary_zh, source=src) == ordinary_zh
        assert apply_subtitle_glossary_rewrites("这个吸引场会很热闹。", source=src) == "这个吸引场会很热闹。"


def test_rewrite_exception_returns_raw_without_logging_body(monkeypatch, capsys):
    def boom(*_args, **_kwargs):
        raise RuntimeError("synthetic")

    # Replace the module's unicodedata reference (without mutating global stdlib) to trigger fail-open.
    monkeypatch.setattr(rewrite_mod, "unicodedata", SimpleNamespace(normalize=boom))
    raw = "克里斯缇娜秘密内容 labmen 不应出现在日志"
    assert apply_subtitle_glossary_rewrites(raw) == raw
    assert apply_subtitle_glossary_rewrites(raw, source="アトラクタフィールド") == raw
    captured = capsys.readouterr().out + capsys.readouterr().err
    assert "克里斯缇娜" not in captured
    assert "秘密内容" not in captured
    assert "SubtitleGlossaryRewrite" in captured


def _translation_snapshot(adapter) -> ProviderSnapshot:
    return ProviderSnapshot(
        provider_id="mock-translation",
        model_id="mock-model",
        capabilities=ProviderCapabilities(tasks=frozenset({ProviderTask.TRANSLATION})),
        adapter=adapter,
        credential_required=False,
    )


@pytest.mark.asyncio
async def test_translate_with_provider_applies_rewrites_and_r07_source_gate():
    class Adapter:
        async def translate_to_zh(self, text, api_key=None, model=None):
            if not text:
                return ""
            return "克里斯缇娜和 labmen 在未来装置研究所说这个吸引场，用IBN5100发D邮件。"

    snap = _translation_snapshot(Adapter())
    with_term = await translate_with_provider(snap, _R07_JA_WITH_TERM, api_key="k")
    assert with_term == "克里斯蒂娜和 Labmem 在未来道具研究所说这个世界线收束范围，用IBN 5100发D-Mail。"

    venue = await translate_with_provider(snap, _R07_JA_VENUE, api_key="k")
    assert venue == "克里斯蒂娜和 Labmem 在未来道具研究所说这个吸引场，用IBN 5100发D-Mail。"

    class EmptyAdapter:
        async def translate_to_zh(self, text, api_key=None, model=None):
            return ""

    assert await translate_with_provider(_translation_snapshot(EmptyAdapter()), "ja", api_key=None) == ""


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


@pytest.mark.asyncio
async def test_component_pipeline_and_repair_path_normalize_subtitles(isolated_store):
    class Adapter:
        async def translate_to_zh(self, text, api_key=None, model=None):
            return "克里斯缇娜在未来装置研究所，labmen用IBN5100发D邮件。"

    snapshot = _translation_snapshot(Adapter())
    events: list[dict] = []

    async def translate(text: str) -> str:
        return await translate_with_provider(snapshot, text, "k")

    async def synthesize(text: str, emotion: str) -> bytes:
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conv-q87", "turn-q87", 1),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
        tts_retries=0,
        translation_retries=0,
    )
    await pipeline.run([Segment(0, "クリスティーナは研究所へ行った。", "neutral")])

    ready = [e for e in events if e.get("type") == "segment.ready"]
    expected = "克里斯蒂娜在未来道具研究所，Labmem用IBN 5100发D-Mail。"
    assert len(ready) == 1 and ready[0]["zh"] == expected
    assert ready[0]["ja"] == "クリスティーナは研究所へ行った。"
    assert pipeline.translation_text == expected

    # Repair path also normalizes subtitles before persisting and emitting turn.translation_repaired.
    conversation = await conversation_service.create("q87-repair", "steins_gate", title="Repair")
    message_id = await models.save_message(
        "q87-repair",
        "assistant",
        "[EMO:neutral] 本文。",
        conversation_id=conversation["id"],
        translation="旧异形克里斯缇娜",
    )
    session = SessionState("q87-repair")
    session.conversation_id = conversation["id"]
    session.current_epoch = 3
    queue: asyncio.Queue = asyncio.Queue()

    repaired = await repair_turn_translation(
        session,
        text="本文。",
        message_id=message_id,
        conversation_id=conversation["id"],
        worldline="steins_gate",
        turn_id="turn-r",
        generation=3,
        send_queue=queue,
        translate=translate,
        timeout=1.0,
    )
    assert repaired == expected
    rows = await models.get_session_messages("q87-repair", "steins_gate", conversation["id"])
    assert rows[0]["translation"] == expected
    event = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert event[1]["type"] == "turn.translation_repaired"
    assert event[1]["content"] == expected


def test_ws_v2_and_v1_normalize_subtitles_including_r07(app_client):
    """True v2 and v1 WS paths normalize subtitles and pass JA source for R07."""

    class _MockProvider:
        async def get_chat_stream(self, **_kwargs):
            yield {"content": "[EMO:neutral] クリスティーナはアトラクタフィールドを調べたわ。", "tool_calls": None}

        async def translate_to_zh(self, text, api_key=None, model=None):
            return "克里斯缇娜调查了这个吸引场，labmen用IBN5100发D邮件。"

        async def compress_history(self, history, api_key=None, old_summary=""):
            return old_summary

    class _SilentTTS:
        async def synthesize_async(self, text, emotion_tag, sovits_url=None):
            return b""

        def reset_sequence(self, session_id, send_callback):
            return None

        def cancel_pending(self, session_id):
            return None

        async def gather_pending(self, session_id):
            return None

    expected_zh = "克里斯蒂娜调查了这个世界线收束范围，Labmem用IBN 5100发D-Mail。"
    with pipeline_patch("deepseek_service", _MockProvider()):
        # 1. Protocol v2 WS
        with pipeline_patch("tts_manager", _SilentTTS()):
            v2_session_id = f"q87-ws-v2-{uuid.uuid4().hex[:10]}"
            with app_client.websocket_connect(f"/ws/chat?session_id={v2_session_id}") as ws:
                ws.send_json({
                    "type": "auth", "api_key": "test-key", "client": "desktop",
                    "protocol_version": 2, "enable_tts": False,
                })
                ws.send_json({"type": "chat.send", "content": "研究所はどう？"})
                responses = []
                while True:
                    frame = ws.receive_json()
                    responses.append(frame)
                    if frame.get("type") in {"turn.completed", "error", "turn.cancelled"}:
                        break
            assert responses[-1]["type"] == "turn.completed"
            ready = [r for r in responses if r.get("type") == "segment.ready"]
            assert ready and ready[0]["zh"] == expected_zh

            conv_id = sessions[v2_session_id].conversation_id
            msgs = app_client.get(
                f"/api/conversations/{conv_id}/messages",
                params={"session_id": v2_session_id, "worldline": "steins_gate"},
            )
            assert msgs.status_code == 200
            assistant_rows = [m for m in msgs.json() if m.get("role") == "assistant"]
            assert assistant_rows and assistant_rows[-1]["translation"] == expected_zh

        # 2. Protocol v1 WS whole-turn translation (uses real tts_manager.queue_silent when enable_tts=False)
        v1_session_id = f"q87-ws-v1-{uuid.uuid4().hex[:10]}"
        with app_client.websocket_connect(f"/ws/chat?session_id={v1_session_id}") as ws:
            ws.send_json({
                "type": "auth", "api_key": "test-key", "client": "desktop",
                "protocol_version": 1, "enable_tts": False,
            })
            ws.send_json({"type": "chat", "content": "研究所はどう？"})
            v1_frames = []
            while True:
                frame = ws.receive_json()
                v1_frames.append(frame)
                assert frame.get("type") != "error", frame
                if frame.get("type") == "status" and frame.get("state") == "done":
                    break
        translations = [f["content"] for f in v1_frames if f.get("type") == "translation"]
        assert translations == [expected_zh]
