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
from app import models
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
    assert payload["fragment_interval"] == 0.06
    assert payload["batch_size"] == 1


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
async def test_synthesize_async_names_a_missing_reference():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": None}
    with pytest.raises(TTSServiceError) as exc:
        await tts.synthesize_async("テスト", "neutral")
    assert exc.value.code is AudioErrorCode.NO_REFERENCE


def test_emotion_ref_map_built_9_emotions():
    """Missing or extra emotion keys change which reference audio can be selected."""
    expected = {
        "neutral", "tsundere", "embarrassed", "intellectual",
        "happy", "surprised", "annoyed", "disappointed", "sad",
    }
    assert set(EMOTION_REF_MAP) == expected


def test_emotion_ref_map_startup_warning_and_embarrassed_prompt_binding(tmp_path):
    """Importing tts_queue emits one summary warning for missing refs and binds ref_embarrassed.wav."""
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
    assert "neutral" in warn_lines[0]
    assert "embarrassed" not in warn_lines[0]

    json_line = next(line[5:] for line in lines if line.startswith("JSON:"))
    ref_map = json.loads(json_line)
    entry = ref_map["embarrassed"]
    assert entry["prompt_text"] == "別に確信があって言ったわけじゃない。単に…"
    assert entry["ref_audio_path"].endswith("ref_embarrassed.wav")
    assert ref_map["neutral"] is None


# ---------------------------------------------------------------------------
# TTS-CANONICAL-PRONUNCIATION-LEXICON-01: HTTP boundary conversion
# ---------------------------------------------------------------------------

LEXICON_SOURCE_SENTENCE = "牧瀬紅莉栖、鳳凰院凶真と岡部倫太郎。Amadeusと未来ガジェット研究所について話す。"
LEXICON_SPOKEN_TOKENS = ("まきせクリス", "ホウオウインキョウマ", "オカベリンタロウ", "アマデウス", "ミライガジェットケンキュウジョ")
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
        ("その「摆烂」って言い方、好きじゃないわ。", "今天好想摆烂", "その‖摆烂‖って言い方、好きじゃないわ。"),
        ("「将功补过」って、甘いわね。", "算不算将功补过", "将功补过‖って、甘いわね。"),
        ("そうね、「将功补过」って言うけど、まだ足りないわ。", "算不算将功补过", "そうね、将功补过‖って言うけど、まだ足りないわ。"),
        ("それってまさに「将功补过」。", "算不算将功补过", "それってまさに‖将功补过。"),
        ("「摸鱼する」のはほどほどにしなさいよ。", "下午摸鱼", "摸鱼‖するのはほどほどにしなさいよ。"),
        ("「全部が菜鸡互啄」って言い切るのは乱暴よ。", "会不会全是菜鸡互啄啊", "全部が‖菜鸡互啄‖って言い切るのは乱暴よ。"),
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
@pytest.mark.parametrize(
    ("line", "heard"),
    [
        ("変動率は 1.048596、誤差は 0.3% 以内ね。", "変動率は1点048596、誤差はれい点3パーセント以内ね。"),
        ("総額は1,200,000円、室温は25 ℃よ。", "総額は1200000円、室温は25度よ。"),
        ("選択肢は1,2,3の三つ。バージョンは2.0.1よ。", "選択肢は1,2,3の三つ。バージョンは2点0点1よ。"),
        ("CERN の LHC なら、説明がつくわ。", "セルンのエルエイチシーなら、説明がつくわ。"),
        ("私はAIよ。DNA と GPU の話ね。", "私はエーアイよ。ディーエヌエーとジーピーユーの話ね。"),
        ("NASAのPDFは、LAN経由で読めるわ。", "ナサのピーディーエフは、ラン経由で読めるわ。"),
        ("OpenAI API も Python も使うし、答えは NO よ。", "OpenAI APIもPythonも使うし、答えはNOよ。"),
        ("10.5度と 0.05、v2.0.1 ね。うん そうよ。", "10点5度とれい点05、v2点0点1ね。うん そうよ。"),
    ],
)
async def test_numbers_units_and_abbreviations_reach_the_voice_as_words(line, heard):
    """The voice paused at a decimal point, broke a line at a thousands comma and left %, ℃ unsaid."""
    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプト"}}
    tts.client = _fake_http_client(MagicMock(status_code=200, content=b"RIFF....WAVE"))

    await tts.synthesize_async(line, "neutral")

    assert tts.client.post.await_args.kwargs["json"]["text"] == heard


@pytest.mark.asyncio
async def test_only_the_neutral_clip_is_spoken_at_the_steadier_temperature():
    tts = TTSQueueManager()
    tts.emotion_ref_map = {
        "neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプト"},
        "happy": {"ref_audio_path": "/fake/happy.wav", "prompt_text": "参照プロンプト"},
    }
    tts.client = _fake_http_client(MagicMock(status_code=200, content=b"RIFF....WAVE"))
    sent = {}
    for emotion in ("neutral", "happy", "sad"):  # no sad clip: spoken with the neutral one
        await tts.synthesize_async("ええ、そうね。", emotion)
        sent[emotion] = tts.client.post.await_args.kwargs["json"]["temperature"]

    assert sent == {"neutral": 0.3, "happy": 0.6, "sad": 0.3}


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
        assert f"‖{quoted}‖" in payload["text"]
        assert "「" not in payload["text"] and "」" not in payload["text"]

    await tts.synthesize_async("その「了解」は余計よ。", "neutral", quoted_source="今日は了解した")
    payload = client.post.await_args.kwargs["json"]
    assert payload["text_lang"] == "ja"
    assert payload["text"] == "その「了解」は余計よ。"
    assert "‖" not in payload["text"]


@pytest.mark.asyncio
async def test_http_400_retries_once_with_plain_japanese_fallback():
    """If GPT-SoVITS still answers 400, retry once with markers/quotes stripped and text_lang='ja'."""
    seen: list[dict] = []

    def sidecar(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append({"text": body["text"], "text_lang": body["text_lang"]})
        if len(seen) == 1:
            return httpx.Response(
                400,
                json={"message": "tts failed", "Exception": "torch.cat(): expected a non-empty list of Tensors"},
            )
        return httpx.Response(200, content=b"RIFF....FALLBACK")

    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプト"}}
    tts.client = httpx.AsyncClient(transport=httpx.MockTransport(sidecar))
    try:
        audio = await tts.synthesize_async(
            "「将功补过」って、甘いわね。",
            "neutral",
            sovits_url="http://127.0.0.1:9880",
            quoted_source="算不算将功补过",
        )
    finally:
        await tts.close_client()

    assert audio == b"RIFF....FALLBACK"
    assert seen == [
        {"text": "将功补过‖って、甘いわね。", "text_lang": "auto"},
        {"text": "将功补过って、甘いわね。", "text_lang": "ja"},
    ]


@pytest.mark.asyncio
async def test_http_400_fallback_retries_at_most_once_when_both_fail():
    seen: list[dict] = []

    def sidecar(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append({"text": body["text"], "text_lang": body["text_lang"]})
        return httpx.Response(400, json={"message": "tts failed", "Exception": "bad input"})

    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプト"}}
    tts.client = httpx.AsyncClient(transport=httpx.MockTransport(sidecar))
    try:
        with pytest.raises(TTSServiceError) as exc:
            await tts.synthesize_async(
                "その「摆烂」はやめて。",
                "neutral",
                sovits_url="http://127.0.0.1:9880",
                quoted_source="今天好想摆烂",
            )
    finally:
        await tts.close_client()

    assert exc.value.code is AudioErrorCode.SYNTHESIS_FAILED
    assert len(seen) == 2
    assert seen[0]["text_lang"] == "auto"
    assert seen[1] == {"text": "その摆烂はやめて。", "text_lang": "ja"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (httpx.ConnectError("service down"), AudioErrorCode.SERVICE_UNAVAILABLE),
        (httpx.ReadTimeout("timed out"), AudioErrorCode.TIMEOUT),
        (httpx.Response(500, text="server error"), AudioErrorCode.SERVICE_UNAVAILABLE),
    ],
)
async def test_non_400_failures_do_not_trigger_conservative_retry(failure, expected_code):
    calls = 0

    def sidecar(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if isinstance(failure, Exception):
            raise failure
        return failure

    tts = TTSQueueManager()
    tts.emotion_ref_map = {"neutral": {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプト"}}
    tts.client = httpx.AsyncClient(transport=httpx.MockTransport(sidecar))
    try:
        with pytest.raises(TTSServiceError) as exc:
            await tts.synthesize_async(
                "「将功补过」って、甘いわね。",
                "neutral",
                sovits_url="http://127.0.0.1:9880",
                quoted_source="算不算将功补过",
            )
    finally:
        await tts.close_client()

    assert exc.value.code is expected_code
    assert calls == 1
