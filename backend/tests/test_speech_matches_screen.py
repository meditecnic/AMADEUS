"""What the UI shows is what TTS reads: shared Chinese gate, spoken surface, reply format."""

from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline, pipeline_patch
from app.domain.language_publication import has_foreign_wording
from app.domain.segments import AudioErrorCode, prepare_tts_text
from app.routers import chat_ws
from app.services import tts_queue
from app.services.turn_pipeline.session_state import SessionState
from app.services.turn_pipeline.generation import get_clean_text_stream

SIMPLIFIED_CHINESE_IN_JAPANESE = (
    "外卖が悪いとは言わないけれど、あんたの場合たぶん「注文し忘れて結局作る」か"
    "「頼んだのに届く頃には作ればよかったと思う」のどっちかよ。",
    "空白对照の合格判定は、その時間戳を確認したうえで記録する決まりになっていますし、"
    "最終読数の再測定はその二つが揃って初めて意味を持ちます。",
    "こちらは原始の读数をきちんと保管し、交接表にも再測定が必要だと明記しているので、"
    "痕跡も次の動作も残っています。",
)

EVIDENCE_SIMPLIFIED_IN_JAPANESE = (
    "独立した再実行が最低二回、一回につき独立サンプルを三份、その全サンプルの誤差が±0.2以内。",
    "書桌を磨けば目に見えて綺麗になりますから、達成感だけは手早く味わえるんですよ。",
    "最後の待复核も、誰がいつ何をどの基準で見るのかが書かれていないので、"
    "そのままだと引き継ぎ先で止まる可能性が高いです。",
    "四つ目、待复核が誰の担当でいつまでかが書かれてないから、このままだと宙に浮く。",
    "それから、待复核とだけ書いてありますが、誰がいつ何を確認するのか、"
    "両班の引き継ぎ時刻やケーブルを替えた時刻も書かれていません。",
    "最後に、待复核とだけ登記して観察員が離れているので、"
    "誰がいつまでに何を確認するのかが決まっていない状態ですね。",
)

JAPANESE_VARIANT_KANJI = (
    "森鷗外の作品です。",
    "カップ麵を食べた。",
    "頰が赤いよ。",
    "この容器に充塡してください。",
)

JAPANESE_NAME_AND_JIS_KANJI = (
    "步美さん、おはよう。",
    "山手線の巢鴨駅で降ります。",
    "俱楽部に入りました。",
    "部首は氵です。",
    "髙橋さんに会いました。",
    "德島に行きました。",
    "今日は晚ご飯を食べた。",
)

JAPANESE_WITH_SHARED_HAN = (
    "n=1が一回ずつじゃ、その差が実験条件のせいなのか、装置のドリフトやトリガーのゆらぎ、"
    "ケーブルの這わせ方、室温、はたまた作業者の手順の癖なのか、区別する材料が一切ないの。",
    "閾値処理で落とすのか、ICA（独立成分分析）を使うのか。",
    "順序効果を消すためにランダム化（ランダムアサイン）を入れる、と。",
)


class _ScriptedProvider:
    def __init__(self, outputs: list[str]):
        self.outputs = outputs
        self.calls: list[dict] = []

    async def get_chat_stream(self, **kwargs):
        self.calls.append(kwargs)
        yield {"content": self.outputs[min(len(self.calls), len(self.outputs)) - 1], "tool_calls": None}


async def _run_turn(outputs: list[str]) -> tuple[_ScriptedProvider, str, list[str]]:
    provider = _ScriptedProvider(outputs)
    session = SessionState("speech-matches-screen")
    session.api_key = "test-key"
    session.system_prompt = "あなたはAmadeusだ。"
    published: list[str] = []
    with pipeline_patch("deepseek_service", provider):
        text, _, _, _ = await get_clean_text_stream(
            active_history=[{"role": "user", "content": "どう思う？"}],
            memory_summary="",
            session=session,
            on_text_delta=lambda delta, _emotion: published.append(delta),
        )
    return provider, text, published


@pytest.mark.parametrize(
    "line",
    SIMPLIFIED_CHINESE_IN_JAPANESE
    + EVIDENCE_SIMPLIFIED_IN_JAPANESE
    + JAPANESE_WITH_SHARED_HAN
    + JAPANESE_VARIANT_KANJI
    + JAPANESE_NAME_AND_JIS_KANJI
    + ("ここで`设置`を選んでね。", "これは（ValueError）というエラーです。"),
)
def test_a_published_line_is_never_refused_by_tts_for_its_language(line):
    published = not has_foreign_wording(line)
    speakable = prepare_tts_text(line).error is not AudioErrorCode.INVALID_LANGUAGE
    assert published == speakable, (line, published, speakable)


@pytest.mark.parametrize(
    "line", JAPANESE_WITH_SHARED_HAN + JAPANESE_VARIANT_KANJI + JAPANESE_NAME_AND_JIS_KANJI
)
def test_japanese_with_shared_han_is_published_and_spoken(line):
    assert not has_foreign_wording(line)
    assert prepare_tts_text(line).error is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "line", SIMPLIFIED_CHINESE_IN_JAPANESE + EVIDENCE_SIMPLIFIED_IN_JAPANESE + ("そうだよ啰。",)
)
async def test_one_simplified_character_routes_the_line_to_the_japanese_rewrite(line):
    rewrite = "その点は、別の言い方で日本語に直しておくわ。"
    provider, text, published = await _run_turn([f"[EMO:neutral] {line}", rewrite])

    assert len(provider.calls) == 2
    assert "JAPANESE SPEECH RENDERER" in provider.calls[1]["system_prompt"]
    assert text == "".join(published) == rewrite


SPOKEN_SURFACES = [
    ("1. **ナイキストは128 Hz**。", "1. ナイキストは128 Hz。"),
    (
        "2. **アーティファクトの処理**：瞬目（まばたき）や筋電位をどう除外するか。",
        "2. アーティファクトの処理：瞬目（まばたき）や筋電位をどう除外するか。",
    ),
    (
        "- BIPM（国際度量衡局）の公式文書『SI国際文書 第9版』がその公式な出典元であること。",
        "BIPM（国際度量衡局）の公式文書『SI国際文書 第9版』がその公式な出典元であること。",
    ),
    (
        "現在の国際単位系（SI）において定義値として固定されているプランク定数 $h$ の値は、以下の通りです。",
        "現在の国際単位系（SI）において定義値として固定されているプランク定数 $h$ の値は、以下の通りです。",
    ),
    ("### 結論", "結論"),
    ("* 生データを先に見ること。", "生データを先に見ること。"),
    ("これは*本当に*大事な点よ。", "これは本当に大事な点よ。"),
    ("`pandas` で読み込むのよ。", "`pandas` で読み込むのよ。"),
    ("（ため息）違うわよ。", "違うわよ。"),
    ("違うわよ。（目を逸らす）", "違うわよ。（目を逸らす）"),
    ("答えは $$x = 2$$ です。", "答えは x = 2 です。"),
    ("答えは \\(x^2\\) です。", "答えは です。"),
    ("答えは2**3+4**5です。", "答えは2**3+4**5です。"),
    ("__重要__なのは温度です。", "重要なのは温度です。"),
    ("ここで`设置`を選んでね。", "ここで`设置`を選んでね。"),
    ("正解は1. 理由は二つあるわ。", "正解は1. 理由は二つあるわ。"),
]


@pytest.mark.parametrize(("shown", "spoken"), SPOKEN_SURFACES)
def test_speech_drops_only_marks_listed_stage_directions_and_complex_formulas(shown, spoken):
    prepared = prepare_tts_text(shown)
    assert prepared.error is None
    assert prepared.text == spoken


@pytest.mark.parametrize(("shown", "spoken"), SPOKEN_SURFACES)
def test_speech_text_passes_the_same_preflight_again(shown, spoken):
    again = prepare_tts_text(prepare_tts_text(shown).text)
    assert again.error is None
    assert again.text == spoken


@pytest.mark.asyncio
async def test_reply_format_asks_for_plain_speech_without_markdown_or_latex():
    provider, _, _ = await _run_turn(["[EMO:neutral] そうね。"])
    tail = provider.calls[0]["active_history"][-1]
    assert tail["role"] == "system"
    assert "Markdown" in tail["content"] and "LaTeX" in tail["content"]


class _CharStreamProvider:
    def __init__(self, outputs: list[str]):
        self.outputs = outputs
        self.calls: list[dict] = []

    async def get_chat_stream(self, **kwargs):
        self.calls.append(kwargs)
        for char in self.outputs[min(len(self.calls), len(self.outputs)) - 1]:
            yield {"content": char, "tool_calls": None}

    async def translate_to_zh(self, text: str, api_key=None):
        return f"译:{text}"

    async def compress_history(self, history, api_key=None, old_summary=""):
        return old_summary


def _ws_turn(app_client, monkeypatch, outputs: list[str]):
    provider = _CharStreamProvider(outputs)
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    spoken: list[str] = []

    async def fake_synthesize(self, text: str, emotion_tag: str, sovits_url=None, **kwargs) -> bytes:
        spoken.append(text)
        return b"RIFF....WAVE"

    monkeypatch.setattr(type(tts_queue.tts_manager), "synthesize_async", fake_synthesize)
    session_id = f"speech-screen-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        ws.send_json({"type": "auth", "client": "desktop", "enable_tts": True})
        while (frame := ws.receive_json())["type"] != "session.ready":
            assert frame["type"] != "error", frame
        ws.send_json({"type": "chat.send", "content": "教えて。"})
        events: list[dict] = []
        ends = {"turn.completed", "turn.history_saved", "turn.cancelled", "error"}
        while (frame := ws.receive_json())["type"] not in ends:
            events.append(frame)
        assert frame["type"] in {"turn.completed", "turn.history_saved"}, frame
    stored = app_client.get(
        f"/api/conversations/{frame['conversation_id']}/messages", params={"session_id": session_id},
    ).json()
    screen = "".join(event["ja"] for event in events if event["type"] == "segment.ready")
    reply = [row["content"] for row in stored if row["role"] == "assistant"][-1]
    errors = [event["reason"] for event in events if event["type"] == "segment.audio_error"]
    return provider, screen, reply.split("] ", 1)[-1], "".join(spoken), errors


PLANCK = (
    "$h = 6.626\\,070\\,15 \\times 10^{-34} \\text{ J s}$"
    "（または $\\text{kg}\\cdot\\text{m}^2\\cdot\\text{s}^{-1}$）"
)


def _turn(reply: str, *, screen: str | None = None, spoken: str | None = None, errors=()):
    screen = reply.replace("\n", "") if screen is None else screen
    return pytest.param(reply, screen, screen if spoken is None else spoken, list(errors), id=reply[:24])


REVIEWED_REPLIES = [
    _turn("答えはこちら。\n$x^2$", spoken="答えはこちら。"),
    _turn(PLANCK, spoken=""),
    _turn(f"答えです。{PLANCK}", spoken="答えです。"),
    _turn("答えは次の通りです。\n```\n東京駅\n```\nここで降りてね。", spoken="答えは次の通りです。東京駅ここで降りてね。"),
    _turn("```\nABC123\n```\nこれが合言葉です。", spoken="ABC123これが合言葉です。"),
    _turn("ここで`设置`を選んでね。"),
    _turn("これは`ValueError`というエラーです。", spoken=""),
    _turn("ここで「设置」を選んでね。"),
    _turn("森鷗外の作品です。"),
    _turn("カップ麵を食べた。"),
    _turn("頰が赤いよ。"),
    _turn("この容器に充塡してください。"),
    _turn("步美さん、おはよう。"),
    _turn("山手線の巢鴨駅で降ります。"),
    _turn("俱楽部に入りました。"),
    _turn("部首は氵です。"),
    _turn("髙橋さんに会いました。"),
    _turn("德島に行きました。"),
    _turn("听力を確認します。"),
    _turn("大人は$10、子供は$5です。"),
    _turn("予算は$10〜$20です。"),
    _turn("価格は$10、A_Bは$5です。"),
    _turn("正解は$2$、不正解は$4$です。"),
    _turn("- 5 °C と + 5 °C の差は10度です。"),
    _turn("サイズは2*3*4センチです。"),
    _turn("答えは2**3+4**5です。"),
    _turn("2. [設定]を選びます。"),
    _turn("*保存しないで*ください。", spoken="保存しないでください。"),
    _turn("これは「危険！（火気厳禁）」です。"),
    _turn("ご案内します。*保存しないで*。次へ進もう。", spoken="ご案内します。保存しないで。次へ進もう。"),
    _turn("（明日までに）提出してね。"),
    _turn("ここで止めて。（保存しないで！）次に進んで。"),
    _turn("（今日は休みです。）"),
    _turn("（ため息）違うわよ。（目を逸らす）", spoken="違うわよ。（目を逸らす）"),
    _turn("（ため息）", screen=""),
    _turn("答えは \\(x^2\\) です。", spoken="答えは です。"),
    _turn("答えは \\[\\frac{1}{2}\\] です。", spoken="答えは です。"),
    _turn("1. 牛乳\n2. 卵\n3. 砂糖"),
    _turn("- 1. **会議**\n- 2. **買い物**", spoken="- 1. 会議- 2. 買い物"),
    _turn("__重要__なのは温度です。", spoken="重要なのは温度です。"),
    _turn("正解は1. 理由は二つあるわ。"),
    _turn("これは（ValueError）というエラーです。"),
    _turn("これは（PowerShell）で実行します。"),
    _turn("瞬目（まばたき）や筋電位を除きます。"),
    _turn("ケーブルの這わせ方を見直します。"),
    _turn("今日は晚ご飯を食べた。"),
]


@pytest.mark.parametrize(("reply", "screen", "spoken", "errors"), REVIEWED_REPLIES)
def test_reviewed_replies_keep_the_main_screen_and_speak_their_words(
    app_client, monkeypatch, reply, screen, spoken, errors
):
    provider, shown, history, tts, audio_errors = _ws_turn(
        app_client, monkeypatch, [f"[EMO:neutral] {reply}", f"[EMO:neutral] {reply}"]
    )

    assert len(provider.calls) == 1
    assert (shown, history) == (screen, screen)
    assert tts == spoken
    assert audio_errors == errors


@pytest.mark.parametrize("reply", ["そうだよ啰。", "彼が天才と呼ばれる所以です。"])
def test_reviewed_replies_the_gate_rewrites_show_only_the_rewrite(app_client, monkeypatch, reply):
    rewrite = "日本語で言い直すわ。"
    provider, shown, history, tts, audio_errors = _ws_turn(
        app_client, monkeypatch, [f"[EMO:neutral] {reply}", rewrite]
    )

    assert len(provider.calls) == 2
    assert (shown, history, tts, audio_errors) == (rewrite, rewrite, rewrite, [])
