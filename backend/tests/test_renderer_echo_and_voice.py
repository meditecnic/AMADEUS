"""[320] Offline regression tests for renderer anti-echo, voice register, and quoted Chinese TTS."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline
from app.domain.japanese_response_renderer import JAPANESE_RENDERER_SYSTEM_PROMPT
from app.routers import chat_ws
from app.services import tts_queue
from app.services.turn_pipeline.session_state import SessionState
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.prompt_compiler import CompiledPrompt, PromptInputs
from app.services.soul_engine import EmotionVector
from app.services.tts_queue import TTSQueueManager, tts_speech_surface
from foreground_gates import create_selected


class _FakeProvider:
    def __init__(self, draft: str, rendered: str):
        self.draft = draft
        self.rendered = rendered
        self.calls: list[dict] = []

    async def get_chat_stream(self, **kwargs):
        self.calls.append(kwargs)
        output = self.draft if len(self.calls) == 1 else self.rendered
        for char in output:
            yield {"content": char, "tool_calls": None}

    async def translate_to_zh(self, text: str, api_key=None):
        return f"译:{text}"

    async def compress_history(self, history, api_key=None, old_summary=""):
        return old_summary


def _auth(ws, *, enable_tts: bool = True):
    ws.send_json({
        "type": "auth",
        "client": "desktop",
        "enable_tts": enable_tts,
    })
    while True:
        frame = ws.receive_json()
        assert frame["type"] != "error", frame
        if frame["type"] == "session.ready":
            return


def _complete(ws) -> list[dict]:
    events: list[dict] = []
    while True:
        frame = ws.receive_json()
        events.append(frame)
        if frame["type"] in {"turn.completed", "turn.cancelled", "error"}:
            assert frame["type"] == "turn.completed", frame
            return events


def _latest_history_body(app_client, session_id: str, events: list[dict]) -> str:
    stored = app_client.get(
        f"/api/conversations/{events[-1]['conversation_id']}/messages", params={"session_id": session_id},
    ).json()
    content = [row["content"] for row in stored if row["role"] == "assistant"][-1]
    return content.split("] ", 1)[-1]


def _run_ws_turn(app_client, monkeypatch, *, user_msg: str, draft: str, rendered: str):
    provider = _FakeProvider(draft, rendered)
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    tts_calls: list[tuple[str, str, dict]] = []

    async def fake_synthesize(self, text: str, emotion_tag: str, sovits_url=None, **kwargs) -> bytes:
        tts_calls.append((text, emotion_tag, kwargs))
        return b"RIFF....WAVE"

    monkeypatch.setattr(type(tts_queue.tts_manager), "synthesize_async", fake_synthesize)
    session_id = f"test-320-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        _auth(ws, enable_tts=True)
        ws.send_json({"type": "chat.send", "content": user_msg})
        events = _complete(ws)
    ready = [event["ja"] for event in events if event["type"] == "segment.ready"]
    history_body = _latest_history_body(app_client, session_id, events)
    return provider, ready, history_body, tts_calls


PARTIAL_CONTROL_NOTE = (
    "これは応答の一部だけの断片なので、元の末尾記号（……・、・。）を保ち、"
    "この断片の意味だけを簡潔な日本語に直すこと。"
    "余計な文や補完、単語だけの断片への無理な述語化や語尾追加はしないこと。"
)


def test_320_ws_renderer_anti_echo_splicing_and_kurisu_voice_guard(app_client, monkeypatch):
    """Leading fragments isolate user request and splice before JA; full draft enforces Kurisu voice."""
    # Case 1: H09 T8 leading Chinese fragment '摸鱼……'
    tail_h09 = (
        "要するに暇つぶしね。うーん、そういうのを正面から聞かれると、言葉に詰まるわね。"
        "気になる論文を拾い読みするとか、その辺の話題を眺めるとか、そういう地味なことよ。"
        "べつに大したことしてないんだから、それ以上掘らないでくれる？"
    )
    provider, ready, history_body, tts_calls = _run_ws_turn(
        app_client,
        monkeypatch,
        user_msg="也是，一个人下没意思。那你平时摸鱼都干嘛",
        draft=f"[EMO:tsundere] 摸鱼……{tail_h09}",
        rendered="サボり、ね……",
    )
    assert len(provider.calls) == 2
    renderer_call = provider.calls[1]
    assert renderer_call["system_prompt"] == JAPANESE_RENDERER_SYSTEM_PROMPT
    assert renderer_call["reasoning_effort"] == "low"
    assert json.loads(renderer_call["active_history"][0]["content"].split("\n", 1)[1]) == {
        "assistant_draft": "摸鱼……",
    }
    assert "original_user_request" not in renderer_call["active_history"][0]["content"]
    assert "一个人下没意思" not in str(renderer_call["active_history"])
    assert PARTIAL_CONTROL_NOTE in renderer_call["active_history"][1]["content"]
    assert "常体" in renderer_call["active_history"][1]["content"]
    expected = "サボり、ね……" + tail_h09
    assert "".join(ready) == expected == history_body
    assert [text for text, _, _ in tts_calls][0] == "サボり、ね……"
    assert "".join(text for text, _, _ in tts_calls) == expected

    # Case 2: H14 T6 leading Chinese fragment '泡面啊……'
    tail_h14 = (
        "まあ、何も食べないよりはましね。でもあれだけじゃ足りないわよ、せめて卵でも落としなさい。"
        "私も人のこと言えた立場じゃないけど。こっちは昼を少し過ぎたところ。"
        "あんたのとこも同じくらいの時間でしょう、たぶん。"
    )
    provider, ready, history_body, tts_calls = _run_ws_turn(
        app_client,
        monkeypatch,
        user_msg="……泡面。行了吧，别念了。话说回来，你那边现在几点了？",
        draft=f"[EMO:neutral] 泡面啊……{tail_h14}",
        rendered="カップ麺ね……",
    )
    assert len(provider.calls) == 2
    assert json.loads(provider.calls[1]["active_history"][0]["content"].split("\n", 1)[1]) == {
        "assistant_draft": "泡面啊……",
    }
    assert "别念了" not in str(provider.calls[1]["active_history"])
    assert PARTIAL_CONTROL_NOTE in provider.calls[1]["active_history"][1]["content"]
    expected_h14 = "カップ麺ね……" + tail_h14
    assert "".join(ready) == expected_h14 == history_body
    assert "".join(text for text, _, _ in tts_calls) == expected_h14

    # Case 3: S02 T1 full Chinese draft gets Kurisu voice guard, low reasoning, and clean TTS.
    chinese_body = "这个点才回来啊。先别急着细说，喝口热的、坐一会儿再说。今天到底是哪一块最难受？"
    rendered_full = (
        "こんな時間に帰ってきたのね。先に細かい話はいいから、温かいものでも飲んで少し座りなさい。"
        "今日は一体どこが一番つらかったの？"
    )
    provider, ready, history_body, tts_calls = _run_ws_turn(
        app_client,
        monkeypatch,
        user_msg="唉……今天真够呛",
        draft=f"[EMO:neutral] {chinese_body}",
        rendered=rendered_full,
    )
    assert len(provider.calls) == 2
    renderer_call = provider.calls[1]
    assert renderer_call["system_prompt"] == JAPANESE_RENDERER_SYSTEM_PROMPT
    assert renderer_call["reasoning_effort"] == "low"
    assert "今天真够呛" not in str(renderer_call["active_history"])
    control = renderer_call["active_history"][1]["content"]
    assert "断片" not in control and "牧瀬紅莉栖の自然な常体" in control
    for forbidden in ("「〜だよ」", "「〜だね」", "「〜だろ」"):
        assert forbidden in JAPANESE_RENDERER_SYSTEM_PROMPT
    assert "「〜しよう」" not in JAPANESE_RENDERER_SYSTEM_PROMPT
    assert "".join(ready) == rendered_full == history_body
    assert "".join(text for text, _, _ in tts_calls) == rendered_full


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("identity_mode", "familiarity", "expected_marker"),
    [
        ("okabe", "initial", "牧瀬紅莉栖の自然な常体"),
        ("self", "familiar", "牧瀬紅莉栖の自然な常体"),
        ("self", "initial", "さっぱりと対等な敬体（です・ます。過剰な敬語は不可）"),
    ],
)
async def test_320_renderer_follows_turn_register_plain_vs_polite(
    monkeypatch, identity_mode, familiarity, expected_marker
):
    provider = _FakeProvider("[EMO:neutral] 你今天辛苦了吧。", "今日はお疲れさま。")
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    session = SessionState(f"reg-{uuid4()}")
    session.api_key = "test-key"
    session.identity_mode = identity_mode
    session.turn_compiled_prompt = CompiledPrompt(
        text="prompt",
        inputs=PromptInputs(
            worldline="steins_gate",
            base_identity="",
            emotion=EmotionVector(
                trust=0.5,
                attachment=0.5,
                irritation=0.1,
                anxiety=0.1,
                jealousy=0.1,
                volatility=0.1,
            ),
            episodic=[],
            web_evidence=[],
            working_summary="",
            recent_history=[],
            current_user_message="累了",
            identity_mode=identity_mode,
            familiarity=familiarity,
        ),
    )

    await get_clean_text_stream([{"role": "user", "content": "累了"}], "", session)

    assert len(provider.calls) == 2
    assert expected_marker in provider.calls[1]["active_history"][1]["content"]


@pytest.mark.asyncio
async def test_320_quoted_chinese_tts_boundary_handles_stage2_cases_and_keeps_ui_text(
    app_client, monkeypatch
):
    """Quoted simplified Chinese uses speech-only auto boundaries without altering UI text."""
    tts = TTSQueueManager()
    ref = {"ref_audio_path": "/fake/neutral.wav", "prompt_text": "参照プロンプト"}
    tts.emotion_ref_map = {"neutral": ref}
    response = MagicMock(status_code=200, content=b"RIFF....WAVE")
    client = MagicMock()
    client.is_closed = False
    client.post = AsyncMock(return_value=response)
    client.aclose = AsyncMock()
    tts.client = client

    # H06 T12: user message itself quoted Japanese 「会話が切れれば止まる」, yet 「没发生过」 must still switch to auto.
    h06_user = (
        "过程……行，这个我记下了。不过你刚才那句「会話が切れれば止まる」让我有点在意"
        "——那在你停下来的那段时间里，对你来说算不算「没发生过」？"
    )
    await tts.synthesize_async("正確に言うと、「没发生过」とは少し違うの。", "neutral", quoted_source=h06_user)
    payload = client.post.await_args.kwargs["json"]
    assert payload["text_lang"] == "auto"
    assert payload["text"] == "正確に言うと、没发生过‖とは少し違うの。"

    # H12 T7 without quoted_source (v1 queue / voice / prior-turn reference): still auto-bounded.
    h12_spoken = "マグカップを洗ったくらいで「将功补过」って、あんたの物差しはだいぶ甘いわね。"
    await tts.synthesize_async(h12_spoken, "neutral", quoted_source=None)
    payload = client.post.await_args.kwargs["json"]
    assert payload["text_lang"] == "auto"
    assert "‖将功补过‖" in payload["text"]
    assert "「" not in payload["text"] and "」" not in payload["text"]

    # H14 T8: user used Chinese comma 「，」, reply used Japanese comma 「、」.
    await tts.synthesize_async(
        "ちょっと、今の「算了、不说了」で話を畳まないで。",
        "neutral",
        quoted_source="我这边……算了，不说了。",
    )
    payload = client.post.await_args.kwargs["json"]
    assert payload["text_lang"] == "auto"
    assert "‖算了、不说了‖" in payload["text"]

    # S05 T8: mixed Japanese kana + simplified Chinese inside one quote isolates only the Chinese Han run.
    await tts.synthesize_async(
        "「全部が菜鸡互啄」って言い切るのは乱暴よ。",
        "neutral",
        quoted_source="会不会全是菜鸡互啄啊",
    )
    payload = client.post.await_args.kwargs["json"]
    assert payload["text_lang"] == "auto"
    assert payload["text"] == "全部が‖菜鸡互啄‖って言い切るのは乱暴よ。"

    # Pure Japanese quote stays strictly text_lang="ja" with zero boundaries.
    surf, lang = tts_speech_surface("その「了解」は余計よ。", "今日は了解した")
    assert lang == "ja"
    assert surf == "その「了解」は余計よ。"
    assert "‖" not in surf

    # End-to-end v2 WS check: UI segment.ready and history keep canonical text without ‖,
    # while GPT-SoVITS HTTP boundary gets ‖ + text_lang="auto".
    provider = _FakeProvider(f"[EMO:tsundere] {h12_spoken}", "")
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    monkeypatch.setitem(tts_queue.tts_manager.emotion_ref_map, "tsundere", ref)
    monkeypatch.setattr(tts_queue.tts_manager, "client", client)
    client.post.reset_mock()

    session_id = f"tts-quote-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        _auth(ws, enable_tts=True)
        ws.send_json({"type": "chat.send", "content": "我把杯子洗了，算不算将功补过"})
        events = _complete(ws)

    ready = [event["ja"] for event in events if event["type"] == "segment.ready"]
    assert ready == [h12_spoken]
    assert "‖" not in ready[0]
    assert _latest_history_body(app_client, session_id, events) == h12_spoken
    ws_payload = client.post.await_args.kwargs["json"]
    assert ws_payload["text_lang"] == "auto"
    assert "‖将功补过‖" in ws_payload["text"]
    assert "「" not in ws_payload["text"] and "」" not in ws_payload["text"]


@pytest.mark.parametrize(
    "japanese_line",
    [
        "それが「所以」よ。",
        "先に「充塡して」おきなさい。",
        "研究に「没頭」していただけよ。",
        "来週の「発表」に備えるわ。",
    ],
)
def test_320_quoted_japanese_stays_ja_without_false_auto_switch(japanese_line):
    """[321] P2-1: Japanese kanji quotes (incl. non-CP932 JIS X 0213 and 所以) stay ja."""
    surf, lang = tts_speech_surface(japanese_line)
    assert lang == "ja"
    assert surf == japanese_line
    assert "‖" not in surf


def test_320_mixed_adjacent_kanji_marks_only_chinese_subspan():
    """[321] P2-1: adjacent Japanese kanji like 職場 must stay outside the Chinese marker."""
    surf_no_src, lang_no_src = tts_speech_surface("「職場摸鱼」ってこと？")
    assert lang_no_src == "auto"
    assert surf_no_src == "職場‖摸鱼‖ってこと？"

    surf_narrow, lang_narrow = tts_speech_surface("「会社摸鱼」ってこと？", "平时摸鱼")
    assert lang_narrow == "auto"
    assert surf_narrow == "会社‖摸鱼‖ってこと？"


def test_320_quoted_chinese_preserves_baseline_source_matching_and_stage2_turns():
    """[321] P2-2: preserve baseline pure-Chinese source matching and ambiguous-word ja guard."""
    surf_boss, lang_boss = tts_speech_surface("その「老板」はやめなさい。", "「老板」")
    assert lang_boss == "auto"
    assert surf_boss == "その‖老板‖はやめなさい。"

    surf_ambig, lang_ambig = tts_speech_surface(
        "その「了解」は余計よ。", "我刚才说『了解』，不是『いいよ』"
    )
    assert lang_ambig == "ja"
    assert surf_ambig == "その「了解」は余計よ。"
    assert "‖" not in surf_ambig

    stage2_pairs = [
        ("助手“酱”じゃないの。", "嘿嘿，助手酱~", "‖酱‖"),
        ("「嘿嘿」だけ送ってくるあたり。", "嘿嘿，助手酱~", "嘿嘿‖"),
        ("「反正你也没别的事」って、よく言うわね。", "反正你也没别的事", "反正你也没别的事‖"),
        ("誰が「会过日子」よ。", "你倒是会过日子。", "‖会过日子‖"),
        ("「正经的」な話をしたいなら。", "多跟你说点正经的？", "正经的‖"),
        (
            "正確に言うと、「没发生过」とは少し違うの。",
            "你刚才那句「会話が切れれば止まる」……算不算「没发生过」？",
            "、没发生过‖",
        ),
        ("「机关的阴谋」なんて力説するから。", "这一切都是机关的阴谋！", "机关的阴谋‖"),
        ("それを「鸡关」に聞こえたのは。", "鸡关！就是鸡关！", "‖鸡关‖"),
        ("……今の「瘫着」したい気分は分かりますが。", "我现在只想瘫着。", "‖瘫着‖"),
        ("「将功补过」って、甘いわね。", "算不算将功补过", "将功补过‖"),
        ("今の「算了、不说了」で畳まないで。", "我这边……算了，不说了。", "‖算了、不说了‖"),
        ("「全部が菜鸡互啄」って言い切るのは乱暴よ。", "会不会全是菜鸡互啄啊", "全部が‖菜鸡互啄‖"),
    ]
    for spoken, user_text, expected_fragment in stage2_pairs:
        surf, lang = tts_speech_surface(spoken, user_text)
        assert lang == "auto", spoken
        assert expected_fragment in surf, (spoken, surf)


@pytest.mark.parametrize(
    ("spoken", "sent"),
    [
        ("「将功补过」って、甘いわね。", "将功补过‖って、甘いわね。"),
        ("そうね、「将功补过」って言うけど。", "そうね、将功补过‖って言うけど。"),
        ("♪「摆烂」ね。", "摆烂‖ね。"),
        ("「摸鱼する」の？", "摸鱼‖するの？"),
        ("その「摆烂」はやめて。", "その‖摆烂‖はやめて。"),
        ("【「将功补过」】ってこと？", "将功补过‖ってこと？"),
        ("それってまさに「将功补过」。", "それってまさに‖将功补过。"),
    ],
)
def test_a_piece_never_opens_with_marks_shut_off_by_a_language_boundary(spoken, sent):
    """Silent quotes/brackets around ‖ become wordless zh segments in GPT-SoVITS and crash with HTTP 400."""
    assert tts_speech_surface(spoken) == (sent, "auto")


@pytest.mark.asyncio
async def test_320_self_initial_compile_to_renderer_uses_polite_register(tmp_path, monkeypatch):
    """[321] suggestion: real prompt compilation for self-initial flows into polite renderer."""
    from app.db import init_db, reset_initialization_cache
    from app.services.prompt_compiler import compile_for_session

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()

    session = SessionState(f"self-init-{uuid4()}")
    session.api_key = "test-key"
    session.identity_mode = "self"
    conv = await create_selected(
        session.session_id,
        session.worldline,
        provider_id="deepseek",
        model_id="deepseek-flash",
        identity_mode="self",
    )
    session.conversation_id = str(conv["id"])
    session.system_prompt = await compile_for_session(session, "初次见面，请多指教")

    provider = _FakeProvider("[EMO:neutral] 你好，初次见面。", "はじめまして。よろしくお願いします。")
    patch_pipeline(monkeypatch, "deepseek_service", provider)

    await get_clean_text_stream([{"role": "user", "content": "初次见面，请多指教"}], "", session)

    assert len(provider.calls) == 2
    assert (
        "口調はさっぱりと対等な敬体（です・ます。過剰な敬語は不可）。"
        in provider.calls[1]["active_history"][1]["content"]
    )
