"""What the UI shows is what TTS reads: shared Chinese gate, spoken surface, reply format."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.domain.language_publication import is_ui_publishable_segment
from app.domain.segments import AudioErrorCode, prepare_tts_text
from app.routers.chat_ws import SessionState, get_clean_text_stream

SIMPLIFIED_CHINESE_IN_JAPANESE = (
    "外卖が悪いとは言わないけれど、あんたの場合たぶん「注文し忘れて結局作る」か"
    "「頼んだのに届く頃には作ればよかったと思う」のどっちかよ。",
    "空白对照の合格判定は、その時間戳を確認したうえで記録する決まりになっていますし、"
    "最終読数の再測定はその二つが揃って初めて意味を持ちます。",
    "こちらは原始の读数をきちんと保管し、交接表にも再測定が必要だと明記しているので、"
    "痕跡も次の動作も残っています。",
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
    with patch("app.routers.chat_ws.deepseek_service", provider):
        text, _, _, _ = await get_clean_text_stream(
            active_history=[{"role": "user", "content": "どう思う？"}],
            memory_summary="",
            session=session,
            on_text_delta=lambda delta, _emotion: published.append(delta),
        )
    return provider, text, published


@pytest.mark.parametrize("line", SIMPLIFIED_CHINESE_IN_JAPANESE + JAPANESE_WITH_SHARED_HAN)
def test_a_published_line_is_never_refused_by_tts_for_its_language(line):
    published = is_ui_publishable_segment(line)
    speakable = prepare_tts_text(line).error is not AudioErrorCode.INVALID_LANGUAGE
    assert published == speakable, (line, published, speakable)


@pytest.mark.parametrize("line", JAPANESE_WITH_SHARED_HAN)
def test_japanese_with_shared_han_is_published_and_spoken(line):
    assert is_ui_publishable_segment(line)
    assert prepare_tts_text(line).error is None


@pytest.mark.asyncio
@pytest.mark.parametrize("line", SIMPLIFIED_CHINESE_IN_JAPANESE)
async def test_one_simplified_character_routes_the_line_to_the_japanese_rewrite(line):
    rewrite = "その点は、別の言い方で日本語に直しておくわ。"
    provider, text, published = await _run_turn([f"[EMO:neutral] {line}", rewrite])

    assert len(provider.calls) == 2
    assert "JAPANESE SPEECH RENDERER" in provider.calls[1]["system_prompt"]
    assert text == "".join(published) == rewrite


@pytest.mark.parametrize(
    ("shown", "spoken"),
    [
        ("1. **ナイキストは128 Hz**。", "ナイキストは128 Hz。"),
        (
            "2. **アーティファクトの処理**：瞬目（まばたき）や筋電位をどう除外するか。",
            "アーティファクトの処理：瞬目（まばたき）や筋電位をどう除外するか。",
        ),
        (
            "1. **前処理のフィルタ設計**：低周波のドリフトを除くハイパス（例えば0.1 Hz〜0.5 Hz）と、"
            "高周波ノイズを落とすローパス（30 Hz〜40 Hz程度）。",
            "前処理のフィルタ設計：低周波のドリフトを除くハイパス（例えば0.1 Hz〜0.5 Hz）と、"
            "高周波ノイズを落とすローパス（30 Hz〜40 Hz程度）。",
        ),
        (
            "- BIPM（国際度量衡局）の公式文書『SI国際文書 第9版』がその公式な出典元であること。",
            "BIPM（国際度量衡局）の公式文書『SI国際文書 第9版』がその公式な出典元であること。",
        ),
        (
            "現在の国際単位系（SI）において定義値として固定されているプランク定数 $h$ の値は、以下の通りです。",
            "現在の国際単位系（SI）において定義値として固定されているプランク定数 h の値は、以下の通りです。",
        ),
        (
            "出典は国際度量衡局（BIPM）のSI基本単位のページで、「kilogram (kg)」の定義にこの値が明記されています。",
            "出典は国際度量衡局（BIPM）のSI基本単位のページで、「kilogram (kg)」の定義にこの値が明記されています。",
        ),
        ("### 結論", "結論"),
        ("* 生データを先に見ること。", "生データを先に見ること。"),
        ("これは*本当に*大事な点よ。", "これは本当に大事な点よ。"),
        ("`pandas` で読み込むのよ。", "pandas で読み込むのよ。"),
        ("（ため息）違うわよ。", "違うわよ。"),
        ("違うわよ。（目を逸らす）", "違うわよ。"),
    ],
)
def test_spoken_surface_drops_markup_and_stage_directions_but_keeps_annotations(shown, spoken):
    prepared = prepare_tts_text(shown)
    assert prepared.error is None
    assert prepared.text == spoken


@pytest.mark.parametrize(
    "shown",
    [
        "- プランク定数の固定値が $6.626\\,070\\,15 \\times 10^{-34} \\text{ J s}$ であること。",
        "かつて光速度 $c$ を $299\\,792\\,458 \\text{ m/s}$ という不確かさゼロの定義値にしたのとまったく同じプロセスです。",
        "$h = 6.626\\,070\\,15 \\times 10^{-34} \\text{ J s}$（または $\\text{kg}\\cdot\\text{m}^2\\cdot\\text{s}^{-1}$）",
    ],
)
def test_formula_symbols_are_never_read_aloud(shown):
    spoken = prepare_tts_text(shown).text
    assert not set(spoken) & set("$\\^_{}*#`"), spoken
    assert not spoken.startswith("-"), spoken


@pytest.mark.asyncio
async def test_reply_format_asks_for_plain_speech_without_markdown_or_latex():
    provider, _, _ = await _run_turn(["[EMO:neutral] そうね。"])
    tail = provider.calls[0]["active_history"][-1]
    assert tail["role"] == "system"
    assert "Markdown" in tail["content"] and "LaTeX" in tail["content"]
