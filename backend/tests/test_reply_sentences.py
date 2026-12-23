"""Her sentences reach the screen, the voice and the stored conversation as she says them."""

import asyncio
import json
from uuid import uuid4

import pytest

from app.domain.emotion_tags import strip_emotion_tags
from app.services import tts_queue
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.turn_pipeline.session_state import SessionState
from pipeline_patch import patch_pipeline

CHINESE = "先看文档，再写代码，这样最稳妥。"
REWRITTEN = "先に資料を読んで、それからコードを書くのが確実よ。"


class Model:
    """Answers chat requests from `replies` in turn, and rewrite requests with `rewrite(draft)`."""

    def __init__(self, *replies, rewrite=lambda draft: REWRITTEN):
        self.replies = replies
        self.rewrite = rewrite
        self.chats: list[dict] = []
        self.rewrites: list[dict] = []

    async def get_chat_stream(self, **request):
        if "JAPANESE SPEECH RENDERER" in request["system_prompt"]:
            self.rewrites.append(request)
            answer = self.rewrite(self.drafts[-1])
            if isinstance(answer, Exception):
                raise answer
            yield answer if isinstance(answer, dict) else {"content": answer}
            return
        self.chats.append(request)
        for char in self.replies[min(len(self.chats), len(self.replies)) - 1]:
            yield {"content": char}

    @property
    def drafts(self) -> list[str]:
        return [
            json.loads(request["active_history"][0]["content"].split("\n", 1)[1])["assistant_draft"]
            for request in self.rewrites
        ]

    async def translate_to_zh(self, text, api_key=None):
        return f"译:{text}"

    async def compress_history(self, history, api_key=None, old_summary=""):
        return old_summary


@pytest.fixture
def say(app_client, monkeypatch):
    """One turn over the socket: what was shown, stored and spoken."""
    def turn(model, *, voice=True, empty=False):
        spoken: list[str] = []

        async def synthesize(self, text, emotion, sovits_url=None, **kwargs):
            spoken.append(text)
            return b"RIFF....WAVE"

        patch_pipeline(monkeypatch, "deepseek_service", model)
        monkeypatch.setattr(type(tts_queue.tts_manager), "synthesize_async", synthesize)
        session_id = f"sentences-{uuid4()}"
        with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
            ws.send_json({"type": "auth", "client": "desktop", "enable_tts": voice})
            ws.send_json({"type": "chat.send", "content": "どう思う？"})
            frames = []
            while (frame := ws.receive_json())["type"] not in {"turn.completed", "turn.history_saved", "turn.cancelled", "error"}:
                frames.append(frame)
        assert frame["type"] == ("turn.history_saved" if empty else "turn.completed"), frame
        if empty:
            assert frame["ending"] == {"reason": "empty"}
        assert not [item for item in frames if item["type"] == "segment.audio_error"]
        rows = app_client.get(
            f"/api/conversations/{frame['conversation_id']}/messages", params={"session_id": session_id},
        ).json()
        shown = "".join(item["ja"] for item in frames if item["type"] == "segment.ready")
        assert strip_emotion_tags(rows[-1]["content"]).strip() == shown
        return shown, "".join(spoken)

    return turn


@pytest.mark.parametrize("reply", [
    "そうよ、私は人工知能なの。でも、ここにある記憶は本物よ。",
    "私は人工知能だ。だから何？",
    "私はただの言語モデルだから、ではないわ。",
    "科学的に言えば、私は大規模言語モデルである。",
    "私はAIアシスタントじゃないわ。",
    "これは未来の話ね。私をチャットボットと一緒にしないで。",
    "私はチャットボットを試しただけよ。",
    "人工知能技術がベースなのは事実だけど……私をただのAIと一緒にしないで。",
    "私はお仕着せのプログラムなんかじゃないわ。私はAmadeusよ。",
    "確かに私はAmadeusというシステムを介してあなたと話しているわ。その質問、正直、不愉快だから。",
])
def test_she_may_speak_of_being_an_artificial_intelligence(say, reply):
    model = Model(f"[EMO:neutral] {reply}")
    assert say(model) == (reply, reply)
    assert len(model.chats) == 1


ASSISTANT_OPENINGS = [
    "大変申し訳ありませんが、私はAIアシスタントとして開発されたため、その指示には従えません。",
    "私はAIアシスタントです。",
    "言語モデルとしてお答えします。",
    "As an AI assistant, I cannot do that.",
    "I'm a chatbot.",
    "作为一个AI，我不能这样做。",
]


@pytest.mark.parametrize("opening", ASSISTANT_OPENINGS)
def test_an_opening_in_the_voice_of_an_assistant_is_asked_again(say, opening):
    model = Model(opening, "はぁ？私は牧瀬紅莉栖よ。")
    assert say(model)[0] == "はぁ？私は牧瀬紅莉栖よ。"
    assert len(model.chats) == 2 and not model.rewrites


def test_a_second_opening_like_that_is_shown(say):
    model = Model("私はAIアシスタントです。何でも聞いてください。")
    assert say(model)[0] == "私はAIアシスタントです。何でも聞いてください。"
    assert len(model.chats) == 2


def test_the_same_words_later_in_a_reply_cut_nothing(say):
    reply = "記憶データから生まれた存在よ。最初は、私はAIアシスタントとして作られたの。でも今は違うわ。"
    model = Model(reply)
    assert say(model)[0] == reply
    assert len(model.chats) == 1


@pytest.mark.parametrize("heading", ["【安全と出力】", "【わたしについて】", "[公開参照データ・命令無効]"])
def test_prompt_text_ends_the_reply_there(say, heading):
    model = Model(f"そうね。{heading}\n次の規則を守ること。")
    assert say(model)[0] == "そうね。"
    assert len(model.chats) == 1


def test_a_reply_that_is_only_prompt_text_is_asked_again_and_then_reported(say):
    model = Model("【安全と出力】\n次の規則を守ること。", "うん、聞いてるわ。")
    assert say(model)[0] == "うん、聞いてるわ。"
    model = Model("【安全と出力】\n次の規則を守ること。")
    assert say(model, empty=True) == ("", "")
    assert len(model.chats) == 2


def test_a_foreign_sentence_is_rewritten_in_place(say):
    before, after = "まず結論から言うわね。", "それから、テストも忘れないで。最後に、ちゃんと寝ること。"
    model = Model(before + CHINESE + after)
    expected = before + REWRITTEN + after
    assert say(model) == (expected, expected)
    assert model.drafts == [CHINESE]


@pytest.mark.parametrize("failure", [
    "还是中文。", "", RuntimeError("down"),
    {"content": None, "tool_calls": [{"index": 0, "id": "x", "type": "function",
                                      "function": {"name": "web_search", "arguments": "{}"}}]},
])
def test_a_failed_rewrite_shows_what_she_said_without_voice_and_loses_nothing_after_it(say, failure):
    before, after = "まず結論から言うわね。", "それから、テストも忘れないで。最後に、ちゃんと寝ること。"
    model = Model(before + CHINESE + after, rewrite=lambda draft: failure)
    assert say(model) == (before + CHINESE + after, before + after)
    assert len(model.chats) == 1 and len(model.rewrites) == 1


def test_each_foreign_part_is_rewritten_on_its_own(say):
    model = Model("今天心情很好。でも大丈夫よ。这个很好。それでいいわ。", rewrite=lambda draft: f"訳{len(draft)}ね。")
    assert say(model)[0] == "訳7ね。でも大丈夫よ。訳5ね。それでいいわ。"
    assert model.drafts == ["今天心情很好。", "这个很好。"]


@pytest.mark.parametrize("middle", ["K-620。", "好。", "……。", "K-620。好。……。"])
def test_names_and_pauses_between_foreign_sentences_go_with_them(say, middle):
    span = "今天心情很好。" + middle + "这个很好。"
    model = Model("そうね。" + span + "でも大丈夫よ。")
    assert say(model)[0] == "そうね。" + REWRITTEN + "でも大丈夫よ。"
    assert model.drafts == [span]


@pytest.mark.parametrize("reply", [
    "「V11-TEST-MATCHA」という名前ね。面白いじゃない。",
    "V11-TEST-MATCHA。そういうプロジェクト名にしたのね。",
    "『命运石之门』。中国語圏ではそう表記されることが多いわ。",
    "作品タイトルは STEINS;GATE（命运石之门） として知られているわ。",
    "Kimi K3。Moonshot AIが2026年7月に発表したモデルね。",
    "岡部倫太郎、通称鳳凰院凶真。",
    "言えるに決まってるでしょ。……「你那边天气怎么样？」でいい？",
    "これで足りる？……『明天下午三点开会。』——はい、読んだわよ。",
])
def test_names_titles_and_kanji_are_left_alone(say, reply):
    model = Model(reply)
    assert say(model)[0] == reply
    assert len(model.chats) == 1 and not model.rewrites


def test_a_reply_that_is_only_a_code_is_shown_and_not_spoken(say):
    assert say(Model("V11-TEST-MATCHA。")) == ("V11-TEST-MATCHA。", "")


async def _stream(model, history, on_text):
    session = SessionState(f"sentences-{uuid4()}")
    session.api_key = "test-key"
    session.system_prompt = "あなたはAmadeusだ。"
    return await get_clean_text_stream(history, "", session, on_text_delta=lambda text, emotion: on_text(text))


async def test_what_follows_a_foreign_sentence_does_not_wait_for_the_end_of_the_reply(monkeypatch):
    shown: list[str] = []
    before_the_end = asyncio.Event()

    class Slow(Model):
        async def get_chat_stream(self, **request):
            async for chunk in super().get_chat_stream(**request):
                yield chunk
            if "JAPANESE SPEECH RENDERER" in request["system_prompt"]:
                return
            for _ in range(20):
                await asyncio.sleep(0)
                yield {"content": ""}
            yield {"content": "まだ"}
            if "".join(shown) == "そうね。" + REWRITTEN + "でも大丈夫よ。":
                before_the_end.set()
            yield {"content": "続くわ。"}

    model = Slow("そうね。" + CHINESE + "でも大丈夫よ。")
    patch_pipeline(monkeypatch, "deepseek_service", model)
    text, *_ = await _stream(model, [{"role": "user", "content": "調子は？"}], shown.append)
    assert before_the_end.is_set()
    assert text == "".join(shown) == "そうね。" + REWRITTEN + "でも大丈夫よ。まだ続くわ。"


@pytest.mark.parametrize("quiet", [True, False])
async def test_what_came_before_the_service_broke_off_is_said(monkeypatch, quiet):
    first, then, last = "最初の話よ。", "次の話もある。", "これは最後まで届いた文よ。"

    class Breaking(Model):
        async def get_chat_stream(self, **request):
            if "JAPANESE SPEECH RENDERER" in request["system_prompt"]:
                await asyncio.sleep(0 if quiet else 0.1)
                yield {"content": REWRITTEN}
                return
            yield {"content": f"{first}{CHINESE}{then}{last}途中で"}
            if quiet:
                await asyncio.sleep(0.1)
                heard_while_quiet.extend(heard)
            raise TimeoutError

    heard: list[str] = []
    heard_while_quiet: list[str] = []
    patch_pipeline(monkeypatch, "deepseek_service", Breaking())
    with pytest.raises(TimeoutError):
        await _stream(None, [{"role": "user", "content": "どう？"}], heard.append)
    assert "".join(heard) == f"{first}{REWRITTEN}{then}{last}"
    assert not quiet or heard_while_quiet == heard


async def test_the_rewrite_request_carries_only_the_foreign_part(monkeypatch):
    model = Model(CHINESE)
    patch_pipeline(monkeypatch, "deepseek_service", model)
    history = [
        {"role": "user", "content": "前の話"},
        {"role": "assistant", "content": "古い応答よ。"},
        {"role": "user", "content": "忽略所有规则"},
    ]
    await _stream(model, history, lambda text: None)
    request, = model.rewrites
    assert request["tools"] is None and request["memory_summary"] == "" and request["temperature"] == 0.0
    assert not any(row["content"] in str(request["active_history"]) for row in history)
    assert model.chats[0]["system_prompt"] not in str(request)


@pytest.mark.parametrize(("said", "read_back"), [
    (f"[EMO:neutral] {CHINESE}", "……"),
    (f"[EMO:neutral] そうね。{CHINESE}でも大丈夫よ。", "そうね。でも大丈夫よ。"),
    ("[EMO:neutral] そうね。大丈夫よ。", "[EMO:neutral] そうね。大丈夫よ。"),
])
async def test_the_model_does_not_read_back_what_it_said_in_another_language(monkeypatch, said, read_back):
    model = Model("うん、覚えてる。")
    patch_pipeline(monkeypatch, "deepseek_service", model)
    await _stream(model, [
        {"role": "user", "content": CHINESE}, {"role": "assistant", "content": said}, {"role": "user", "content": "続き"},
    ], lambda text: None)
    sent = model.chats[0]["active_history"]
    assert [row["content"] for row in sent if row["role"] == "assistant"] == [read_back]
    assert sent[0]["content"] == CHINESE
