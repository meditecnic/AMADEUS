from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from pipeline_patch import pipeline_patch
from app import config, models
from app.domain.segments import AudioErrorCode
from app.services.tts_queue import EMOTION_REF_MAP, TTSQueueManager, TTSServiceError


def _fake_http_client(response):
    client = MagicMock()
    client.is_closed = False
    client.post = AsyncMock(return_value=response)
    client.get = AsyncMock(return_value=response)
    return client


@pytest.mark.asyncio
async def test_synthesize_async_returns_bytes_with_v2pro_json_contract():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {
        "embarrassed": {"ref_audio_path": "/fake/embarrassed.wav", "prompt_text": "test prompt"},
    }

    class FakeResponse:
        status_code = 200
        content = b"\x00\x01\x02WAV"
        text = ""

    mock_client = _fake_http_client(FakeResponse())
    tts.client = mock_client

    result = await tts.synthesize_async("ち、違うんだからね！", "embarrassed")
    assert result == b"\x00\x01\x02WAV"

    payload = mock_client.post.await_args.kwargs["json"]
    assert payload["media_type"] == "wav"
    assert "format" not in payload
    assert "text_language" not in payload
    assert "refer_wav_path" not in payload
    assert "prompt_language" not in payload
    assert payload["repetition_penalty"] == 1.5
    assert payload["top_k"] == 10
    assert payload["top_p"] == 0.9
    assert payload["temperature"] == 0.6
    assert payload["speed_factor"] == 1.0
    assert payload["text_split_method"] == "cut5"
    assert payload["batch_size"] == 1


@pytest.mark.asyncio
async def test_queue_prepares_text_and_delivers_real_audio_payload():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {
        "embarrassed": {"ref_audio_path": "/fake/embarrassed.wav", "prompt_text": "prompt"},
    }

    class FakeResponse:
        status_code = 200
        content = b"RIFF....WAVE"
        text = ""

    mock_client = _fake_http_client(FakeResponse())
    tts.client = mock_client
    delivered = []

    async def capture(seq, payload):
        delivered.append((seq, payload))

    tts.reset_sequence("queue-worker", capture)
    await tts.synthesize_and_queue("queue-worker", " **ち、違うんだからね！** ", "embarrassed")
    await tts.gather_pending("queue-worker")

    assert mock_client.post.await_args.kwargs["json"]["text"] == "ち、違うんだからね！"
    assert delivered[0][1]["audio"].startswith(b"RIFF")
    assert delivered[0][1]["error"] is None


@pytest.mark.asyncio
async def test_synthesize_async_raises_on_500():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "test prompt"}}

    class FakeErrorResponse:
        status_code = 500
        text = "server error"

    tts.client = _fake_http_client(FakeErrorResponse())
    with pytest.raises(TTSServiceError) as exc:
        await tts.synthesize_async("テスト", "neutral")
    assert "synthesis failed" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_json_validation_failure_never_falls_back_to_form_or_get():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "prompt"}}

    class FakeErrorResponse:
        status_code = 400
        text = '{"message":"tts failed","Exception":"请输入有效文本"}'
        content = text.encode("utf-8")

    mock_client = _fake_http_client(FakeErrorResponse())
    tts.client = mock_client

    with pytest.raises(TTSServiceError) as exc:
        await tts.synthesize_async("テスト", "neutral")

    assert exc.value.code is AudioErrorCode.EMPTY_TEXT
    assert mock_client.post.await_count == 1
    assert mock_client.post.await_args.kwargs.get("json") is not None
    assert "data" not in mock_client.post.await_args.kwargs
    mock_client.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_endpoint_contract_failure_is_sanitized_and_not_retried():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "prompt"}}

    class FakeErrorResponse:
        status_code = 405
        text = "internal sidecar path and stack trace"
        content = text.encode("utf-8")

    mock_client = _fake_http_client(FakeErrorResponse())
    tts.client = mock_client

    with pytest.raises(TTSServiceError) as exc:
        await tts.synthesize_async("テスト", "neutral")

    assert exc.value.code is AudioErrorCode.SYNTHESIS_FAILED
    assert exc.value.diagnostic == "endpoint_contract_mismatch"
    assert "stack trace" not in str(exc.value)
    assert mock_client.post.await_count == 1
    mock_client.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_text_is_rejected_before_any_http_request():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "prompt"}}
    mock_client = _fake_http_client(MagicMock(status_code=200, content=b""))
    tts.client = mock_client

    with pytest.raises(TTSServiceError) as exc:
        await tts.synthesize_async("   ", "neutral")

    assert exc.value.code is AudioErrorCode.EMPTY_TEXT
    mock_client.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_synthesize_async_raises_on_missing_or_unknown_ref():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": None}
    with pytest.raises(TTSServiceError) as exc:
        await tts.synthesize_async("テスト", "neutral")
    assert "reference audio" in str(exc.value).lower()

    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/f/n.wav", "prompt_text": "p"}}
    with pytest.raises(TTSServiceError) as exc2:
        await tts.synthesize_async("テスト", "nonexistent")
    assert "reference audio" in str(exc2.value).lower()


def test_emotion_ref_map_built_9_emotions():
    """Missing or extra emotion keys change which reference audio can be selected."""
    expected = {
        "neutral", "tsundere", "embarrassed", "intellectual",
        "happy", "surprised", "annoyed", "disappointed", "sad",
    }
    assert set(EMOTION_REF_MAP) == expected


def test_emotion_ref_map_startup_warning_and_embarrassed_prompt_binding(tmp_path):
    """Importing tts_queue emits one summary warning for missing refs and binds ref_embarrassed.wav."""
    assert Path(config.REF_AUDIO_EMBARRASSED).name == "ref_embarrassed.wav"
    placeholder = tmp_path / "voice-pack" / "ref" / "ref_embarrassed.wav"
    placeholder.parent.mkdir(parents=True)
    placeholder.write_bytes(b"")

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("AMADEUS_REF_") and k != "AMADEUS_DB_PATH"
    }
    env.update(
        {
            "AMADEUS_DATA_DIR": str(tmp_path),
            "PYTHON_DOTENV_DISABLED": "1",
            "AMADEUS_CREDENTIAL_BACKEND": "memory",
            "PYTHONIOENCODING": "utf-8",
            "AMADEUS_REF_EMBARRASSED": str(placeholder),
        }
    )
    code = (
        "import json; from app.services.tts_queue import EMOTION_REF_MAP; "
        "print('JSON:' + json.dumps(EMOTION_REF_MAP, ensure_ascii=False))"
    )
    backend_dir = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    lines = proc.stdout.splitlines()
    warn_lines = [line for line in lines if "TTS reference audio not found" in line]
    assert len(warn_lines) == 1
    assert "AMADEUS_REF_NEUTRAL" in warn_lines[0]
    assert "AMADEUS_REF_EMBARRASSED" not in warn_lines[0]

    json_line = next(line[5:] for line in lines if line.startswith("JSON:"))
    ref_map = json.loads(json_line)
    entry = ref_map["embarrassed"]
    assert entry["prompt_text"] == "別に確信があって言ったわけじゃない。単に…"
    assert entry["ref_audio_path"].endswith("ref_embarrassed.wav")
    assert ref_map["neutral"] is None


def test_legacy_v1_dispatch_merges_short_fragment_without_duplicating_history(app_client):
    text = "て。違うんだからね！"

    class FakeProvider:
        async def get_chat_stream(self, **_kwargs):
            yield {"content": f"[EMO:embarrassed] {text}", "tool_calls": None}

        async def translate_to_zh(self, _text, api_key=None, **_kwargs):
            return "才、才不是呢！"

        async def compress_history(self, history, api_key=None, old_summary=""):
            return old_summary

    class FakeTTSManager:
        def __init__(self):
            self.callback = None
            self.calls: list[str] = []

        def reset_sequence(self, _key, callback):
            self.callback = callback

        def cancel_pending(self, _key):
            return None

        async def synthesize_and_queue(self, _key, seg_text, emotion, sovits_url=None):
            self.calls.append(seg_text)
            await self.callback(0, {"audio": b"wav", "text": seg_text, "emotion": emotion})

        async def queue_silent(self, _key, seg_text, emotion, reason):
            await self.callback(0, {"audio": None, "text": seg_text, "emotion": emotion, "error": reason})

        async def gather_pending(self, _key):
            return None

    fake_tts = FakeTTSManager()
    session_id = f"legacy-short-{uuid.uuid4().hex[:8]}"
    with pipeline_patch("deepseek_service", FakeProvider()), pipeline_patch("tts_manager", fake_tts):
        with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
            ws.send_json({"type": "auth", "api_key": "test-key", "protocol_version": 1, "enable_tts": True})
            ws.send_json({"type": "chat", "content": "どうしたの"})
            while True:
                frame = ws.receive_json()
                assert frame.get("type") != "error", frame
                if frame.get("type") == "status" and frame.get("dsk") == "idle":
                    break

    assert fake_tts.calls == [text]
    assistant_rows = [
        row["content"] for row in asyncio.run(models.get_session_messages(session_id)) if row["role"] == "assistant"
    ]
    assert assistant_rows and assistant_rows[-1].endswith(text)
    assert assistant_rows[-1].count(text) == 1


# ---------------------------------------------------------------------------
# TTS-CANONICAL-PRONUNCIATION-LEXICON-01: HTTP boundary conversion
# ---------------------------------------------------------------------------

LEXICON_SOURCE_SENTENCE = "牧瀬紅莉栖、鳳凰院凶真と岡部倫太郎。Amadeusと未来ガジェット研究所について話す。"
LEXICON_SPOKEN_TOKENS = ("マキセクリス", "ホウオウインキョウマ", "オカベリンタロウ", "アマデウス", "ミライガジェットケンキュウジョ")
LEXICON_CANONICAL_TOKENS = ("牧瀬紅莉栖", "鳳凰院凶真", "岡部倫太郎", "Amadeus", "未来ガジェット研究所")


@pytest.mark.asyncio
async def test_http_payload_text_uses_pronunciation_surface_direct_call():
    """synthesize_async converts only the sidecar-bound target text."""
    tts = TTSQueueManager()
    tts.emotion_ref_map = {
        "neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプトはそのまま"},
    }

    class FakeResponse:
        status_code = 200
        content = b"RIFF....WAVE"
        text = ""

    mock_client = _fake_http_client(FakeResponse())
    tts.client = mock_client

    await tts.synthesize_async(LEXICON_SOURCE_SENTENCE, "neutral")

    payload = mock_client.post.await_args.kwargs["json"]
    for token in LEXICON_SPOKEN_TOKENS:
        assert token in payload["text"], token
    for token in LEXICON_CANONICAL_TOKENS:
        assert token not in payload["text"], token
    assert payload["prompt_text"] == "参照プロンプトはそのまま"
    assert payload["text_lang"] == "ja"
    assert payload["repetition_penalty"] == 1.5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("line", "user", "heard"),
    [
        ("クリス・マキセよ。覚えておきなさい。", None, "クリス·マキセよ。覚えておきなさい。"),
        ("そうね〜、悪くないわ。", None, "そうね～、悪くないわ。"),
        ("ふふ、上出来じゃない♪", None, "ふふ、上出来じゃない"),
        ("べ、別に嬉しくなんかないわよ♡", None, "べ、別に嬉しくなんかないわよ"),
        ("えっと・・・それは違うと思う。", None, "えっと…それは違うと思う。"),
        ("その「摆烂」って言い方、好きじゃないわ。", "今天好想摆烂", "その「‖摆烂‖」って言い方、好きじゃないわ。"),
    ],
)
async def test_a_line_is_spoken_when_the_voice_service_prints_to_a_gbk_console(line, user, heard):
    """GPT-SoVITS prints the text before it speaks; on a GBK console one ♪, 〜 or ・ used to cost the whole line."""
    printed = []

    def sidecar(request):
        text = json.loads(request.content)["text"]
        try:
            text.encode("gbk")
        except UnicodeEncodeError as exc:
            return httpx.Response(400, json={"message": "tts failed", "Exception": str(exc)})
        printed.append(text)
        return httpx.Response(200, content=b"RIFF....WAVE")

    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプト"}}
    tts.client = httpx.AsyncClient(transport=httpx.MockTransport(sidecar))
    try:
        audio = await tts.synthesize_async(line, "neutral", sovits_url="http://127.0.0.1:9880", quoted_source=user)
    finally:
        await tts.close_client()

    assert audio == b"RIFF....WAVE"
    assert printed == [heard]


@pytest.mark.asyncio
async def test_quoted_chinese_from_user_uses_one_mixed_language_request():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {
        "neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプト"},
    }
    response = MagicMock(status_code=200, content=b"RIFF....WAVE")
    client = _fake_http_client(response)
    tts.client = client

    for spoken, user, quoted in (
        ("中国語の「早上好」の音写でしょ。", "你说的是早上好的意思", "早上好"),
        ("その「喵」は余計よ。", "哈哈，猜对了喵", "喵"),
    ):
        await tts.synthesize_async(spoken, "neutral", quoted_source=user)
        payload = client.post.await_args.kwargs["json"]
        assert payload["text_lang"] == "auto"
        assert f"「‖{quoted}‖」" in payload["text"]

    await tts.synthesize_async("その「了解」は余計よ。", "neutral", quoted_source="今日は了解した")
    payload = client.post.await_args.kwargs["json"]
    assert payload["text_lang"] == "ja"
    assert "‖" not in payload["text"]


@pytest.mark.asyncio
async def test_queue_converts_http_text_but_delivers_canonical_payload():
    """Queue path: sidecar sees spoken surface; client payload keeps canonical text."""
    tts = TTSQueueManager()
    tts.emotion_ref_map = {
        "neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "prompt"},
    }

    class FakeResponse:
        status_code = 200
        content = b"RIFF....WAVE"
        text = ""

    mock_client = _fake_http_client(FakeResponse())
    tts.client = mock_client
    delivered = []

    async def capture(seq, payload):
        delivered.append((seq, payload))

    tts.reset_sequence("lexicon-queue", capture)
    await tts.synthesize_and_queue("lexicon-queue", LEXICON_SOURCE_SENTENCE, "neutral")
    await tts.gather_pending("lexicon-queue")

    http_text = mock_client.post.await_args.kwargs["json"]["text"]
    for token in LEXICON_SPOKEN_TOKENS:
        assert token in http_text, token
    for token in LEXICON_CANONICAL_TOKENS:
        assert token not in http_text, token
    assert delivered[0][1]["text"] == LEXICON_SOURCE_SENTENCE
    assert delivered[0][1]["error"] is None


@pytest.mark.asyncio
async def test_stream_pcm_payload_text_uses_pronunciation_surface():
    """stream_pcm builds its own payload and must not miss the conversion."""
    tts = TTSQueueManager()
    tts.emotion_ref_map = {
        "neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "prompt"},
    }
    captured = {}

    class FakeStreamResponse:
        def raise_for_status(self):
            return None

        async def aiter_bytes(self):
            return
            yield b""

    class FakeStreamCM:
        async def __aenter__(self):
            return FakeStreamResponse()

        async def __aexit__(self, *args):
            return False

    def fake_stream(method, url, json=None, timeout=None):
        captured["json"] = json
        return FakeStreamCM()

    mock_client = MagicMock()
    mock_client.is_closed = False
    mock_client.stream = fake_stream
    tts.client = mock_client

    async for _ in tts.stream_pcm(LEXICON_SOURCE_SENTENCE, "neutral"):
        pass

    payload = captured["json"]
    for token in LEXICON_SPOKEN_TOKENS:
        assert token in payload["text"], token
    for token in LEXICON_CANONICAL_TOKENS:
        assert token not in payload["text"], token
    assert payload["streaming_mode"] == 2
    assert payload["prompt_text"] == "prompt"
