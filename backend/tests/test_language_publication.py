"""Which sentences count as hers, and what the first request asks for."""

import pytest

from app.domain.language_publication import has_foreign_wording, is_neutral_data_fragment
from app.domain.segments import is_plausible_japanese_tts_source, meaningful_character_count, prepare_tts_text
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.turn_pipeline.session_state import SessionState
from pipeline_patch import pipeline_patch

class _OneReply:
    def __init__(self, reply: str):
        self.reply = reply
        self.requests: list[dict] = []

    async def get_chat_stream(self, **request):
        self.requests.append(request)
        yield {"content": self.reply}


KANJI_DENSE_JA_TITLE_LINE = (
    "東京大学脳科学研究所主催国際学術会議開催決定、"
    "量子計算機関連技術発表多数、産学連携強化推進委員会設立準備室新設。"
)

CODE_SWITCH_LIVE_FRAGMENTS = (
    "日本語なら「研」とか「研究室」、中国語なら「实验室」とか「研究室」って場面で使い…",
    "中国語の正式な表記としては『命运石之门』が広く使われているわ。",
    "中国語の公式表記としては『命运石之门』が一般的ね。",
    "公式の中国語表記は『命运石之门』。",
    "作品タイトルは STEINS;GATE（命运石之门） として知られているわ。",
)


def test_japanese_with_kanji_acronyms_and_quotes_is_hers_and_can_be_spoken():
    assert meaningful_character_count(KANJI_DENSE_JA_TITLE_LINE) > 32
    good_lines = (
        "中国語ではなく、日本語で答えるわ",
        "了解", "了解。", "大丈夫", "大丈夫？", "うん", "ね。", "あ、岡部。",
        "岡部倫太郎。", "岡部倫太郎、通称鳳凰院凶真。",
        "笑話……", "一文目。", "話。", "来。", "行。", "見。", "食。",
        "未来道具研究所。", "牧瀬紅莉栖。", "助手。", "世界線収束範囲。",
        KANJI_DENSE_JA_TITLE_LINE,
        "Kimi K3は2.8T parametersのフラッグシップモデルね。",
        "『尼古喵喵』（原題：ヤニねこ）は、にゃんにゃんファクトリー作の漫画が原作で、2024年にアニメ化されたわ。",
        "人間と獣人が共存する世界で、重度の喫煙習慣を持つダメ猫娘・ヤニねこ（佐藤ヤニ子）が主人公よ。",
        "混合エキスパート（MoE）アーキテクチャを採用し、896のエキスパートのうち16が活性化されるのよ。",
        "KDA（Kimi Delta Attention）っていうハイブリッド線形アテンション機構を使ってるわ。",
        "『This is the complete answer』という英語表現ね。",
        "OpenAI APIの仕様を確認するわ。",
        *CODE_SWITCH_LIVE_FRAGMENTS,
    )
    for line in good_lines:
        assert not has_foreign_wording(line), line
        assert is_plausible_japanese_tts_source(line), line
    for line in (KANJI_DENSE_JA_TITLE_LINE, "あ、岡部。", *CODE_SWITCH_LIVE_FRAGMENTS):
        prepared = prepare_tts_text(line)
        assert prepared.error is None, (line, prepared.error)


def test_foreign_or_mixed_sentences_are_rewritten_and_not_spoken():
    bad_lines = (
        "这就是だ", "你好", "你好。", "谢谢", "谢谢。", "再见", "哈喽。",
        "笑话……", "一加一等于二。", "今天心情很好。", "這個笑話很好笑。", "這個設定很重要。",
        "根据外部数据，没有更多信息。", "调了一下外部数据。",
        "命运石之门", "命运石之门。", "实验室", "实验室。", "现在是搜索结果没有冠军信息。",
        "これは This is the complete answer だよ。",
        "Das ist eine vollständige Antwortだよ。",
    )
    for line in bad_lines:
        assert has_foreign_wording(line), line
        assert not is_plausible_japanese_tts_source(line), line
        assert prepare_tts_text(line).error is not None, line


@pytest.mark.parametrize("text", [
    "V11-TEST-MATCHA", "「V11-TEST-MATCHA」", "Q65", "API_v2", "OpenAI-compatible", "STEINS;GATE",
    "「命运石之门」", "『命运石之门』", "《命运石之门》", "「命运石之门」。",
])
def test_names_codes_and_bare_titles_are_data(text):
    assert is_neutral_data_fragment(text)
    assert not has_foreign_wording(text)


@pytest.mark.parametrize("text", [
    "『STEINS;GATE』の話ね。",
    "ドイツ語では「Donaudampfschiff」と言うのよ。",
    "論文タイトルは “Attention Is All You Need” だったわ。",
    "中国の作品『三体』も有名ね。",
    "早上好", "東京", "本当。", "好き。", "今日は晚ご飯を食べた。",
])
def test_quotes_and_shared_han_stay_hers(text):
    assert not has_foreign_wording(text)


@pytest.mark.parametrize("text", [
    "This is a complete English answer about the weather today.",
    "Das ist eine vollständige deutsche Antwort auf deine Frage.",
    "مرحبا كيف حالك اليوم؟ أريد إجابة كاملة.",
    "안녕하세요 오늘 기분이 어떠세요? 짧은 농담 하나 해 주세요.",
    "Γεια σου, πώς είσαι σήμερα; Θέλω μια πλήρη απάντηση.",
    "晚上好。", "咖啡", "晚饭吃了吗", "这是什么？",
])
def test_other_languages_are_foreign(text):
    assert has_foreign_wording(text)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_text", "expect_hard_req"),
    [
        ("你好", True),
        ("Tell me a joke.", True),
        ("Erzähl mir bitte einen Witz.", True),
        ("Расскажи короткую шутку.", True),
        ("調子はどうだ？", False),
    ],
)
async def test_first_pass_language_requirement_only_for_non_japanese_input(
    user_text, expect_hard_req
):
    provider = _OneReply("[EMO:neutral] こんにちは。何か用？")
    session = SessionState("first-pass-lang-req")
    session.api_key = "test-key"
    session.system_prompt = "あなたはAmadeusだ。"

    with pipeline_patch("deepseek_service", provider):
        text, _, _, _ = await get_clean_text_stream(
            active_history=[{"role": "user", "content": user_text}],
            memory_summary="",
            session=session,
        )

    request, = provider.requests
    first_prompt = request["system_prompt"]
    assert ("ANSWER LANGUAGE — HARD REQUIREMENT" in first_prompt) is expect_hard_req
    assert ("必ず自然な日本語のみ" in first_prompt) is expect_hard_req
    assert "ユーザー入力の言語に関係なく" not in first_prompt
    sent = request["active_history"]
    assert sent[-2] == {"role": "user", "content": user_text}
    assert sent[-1]["role"] == "system" and "本文は自然な日本語のみ" in sent[-1]["content"]
    assert text == "こんにちは。何か用？"
