"""Black-box: the one page from before that is laid beside a new line, what is on it, and when there is none."""

from __future__ import annotations

import asyncio
import re
import zlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app import models
from app.db import get_db
from app.services import one_page
from app.services.conversations import conversation_service
from app.services.memory import memory_service
from app.services.memory_v11.material import material_start
from app.services.provider_runtime import deepseek_service
from app.services.reply_ending import ReplyEnding
from tests.test_memory_v11_jobs import isolated_store  # noqa: F401  (fixture)
from tests.test_old_chats import SG, _attach, _forget, _look, _observation, _remember, _requests, _talk, _write

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_store")]

COMIC = ("从车上看，每扇亮着的窗户都是一格漫画", "バスが逆向きに走ったら、結末まで変わるわね。", "车往反方向开的话，连结局都会变。")
CAT = ("楼下那只橘猫只有周二来", "ゴミの日でしょ。", "是收垃圾的日子吧。")
TODAY = "今天我坐的是反方向的车"


class Chooser:
    """Stands in for the model that points at old lines: it picks every exchange that has one of the wanted words.

    Asked again whether what was found is that very matter, it says `verdict`, for the lines `about` it or all of them.
    """

    def __init__(self, *wanted, wait=0.0, answer=None, verdict="same", about=None):
        self.wanted, self.wait, self.answer, self.verdict, self.about, self.asked = wanted, wait, answer, verdict, about, []

    async def __call__(self, messages, **_kwargs):
        question = messages[-1]["content"]
        self.asked.append(question)
        await asyncio.sleep(self.wait)
        records = question.split("Said just before:")[0].split("The person's line now:")[0]
        numbers = [int(number) for number, line in re.findall(r"\[(\d+)\] (.*?)(?=\[\d+\] |\Z)", records, re.DOTALL)
                   if not self.wanted or any(word in line for word in self.wanted)]
        if question.startswith("The old lines:"):
            old = len(re.findall(r"\[\d+\] ", records.split("Later lines:")[0]))
            return {"verdict": self.verdict, "lines": self.about or [number for number in numbers if number <= old],
                    "later": max((number for number in numbers if number > old), default=0)}
        return self.answer if self.answer is not None else {"exchanges": numbers if self.wanted else []}


@pytest.fixture
def encoded():
    """Every text the local model was asked about."""
    return []


@pytest.fixture
def choose(monkeypatch, encoded):
    async def encode(text):
        encoded.append(text)
        vector = [0.0] * 768
        for pair in zip(text, text[1:]):
            vector[zlib.crc32("".join(pair).encode()) % 768] += 1.0
        size = sum(value * value for value in vector) ** 0.5 or 1.0
        return [value / size for value in vector]

    for way in ("encode_passage", "encode_query"):
        monkeypatch.setattr(memory_service.embedder, way, encode)

    def use(*wanted, **options):
        chooser = Chooser(*wanted, **options)
        monkeypatch.setattr(type(deepseek_service), "complete_json", staticmethod(chooser))
        return chooser
    return use


async def _index(worldline=SG):
    while await one_page.index_some(worldline):
        pass


def _beside(request):
    """What stands in the person's turn, and what is told to her as system text."""
    rows = request["active_history"]
    return ("\n".join(str(row["content"]) for row in rows if row["role"] == "user"),
            "\n".join([request["system_prompt"], *(str(row["content"]) for row in rows if row["role"] == "system")]))


async def test_the_old_lines_a_new_one_goes_on_with_stand_beside_it_with_day_and_speaker(choose, monkeypatch):
    owner, old = f"o-{uuid4()}", datetime.now(timezone.utc) - timedelta(days=40)
    await _talk(owner, COMIC, at=old, title="末班")
    await _talk(owner, CAT, at=old + timedelta(days=1), title="猫")
    await _index()
    choose("漫画")
    said, system = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert f"{old.astimezone():%Y-%m-%d}（40日前）" in said
    assert "相手「从车上看，每扇亮着的窗户都是一格漫画」" in said
    assert "私「バスが逆向きに走ったら、結末まで変わるわね。」" in said
    assert "橘猫" not in said
    assert "漫画" not in system
    # The person's own words come last, after the record is closed.
    assert said.index(one_page.PAGE_END) < said.index(TODAY)


async def test_most_lines_have_no_page(choose, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, COMIC)
    await _index()
    chooser = choose()
    said, _ = _beside((await _requests(owner, monkeypatch, "我回来了"))[0])
    assert chooser.asked and one_page.PAGE_HEAD not in said


async def test_nobody_is_asked_when_there_is_nothing_from_before(choose, monkeypatch):
    chooser = choose("漫画")
    await _requests(f"o-{uuid4()}", monkeypatch, TODAY)
    assert not chooser.asked


@pytest.mark.parametrize("answer", [{}, {"exchanges": "1"}, {"exchanges": [99, "x", None, True]}, []])
async def test_an_answer_that_makes_no_sense_is_no_page(answer, choose, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, COMIC)
    await _index()
    choose(answer=answer)
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert one_page.PAGE_HEAD not in said


@pytest.mark.parametrize(("sure", "shown"), [(3, False), (9, True), (None, True)])
async def test_a_page_the_model_doubts_is_left_out(sure, shown, choose, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, COMIC)
    await _index()
    choose(answer={"exchanges": [1], "sure": sure})
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert (one_page.PAGE_HEAD in said) is shown


@pytest.mark.parametrize(("verdict", "shown"), [("same", True), ("maybe", False), ("other", False), (None, False)])
async def test_what_was_found_is_doubted_once_more(verdict, shown, choose, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, COMIC)
    await _index()
    choose("漫画", verdict=verdict)
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert (one_page.PAGE_HEAD in said) is shown


async def test_she_looks_back_two_months_and_no_further(choose, encoded, monkeypatch):
    owner, now = f"o-{uuid4()}", datetime.now(timezone.utc)
    await _talk(owner, ("去年也画过一格漫画", "下手だったわね。", "画得真差。"), at=now - timedelta(days=70))
    await _talk(owner, COMIC, at=now - timedelta(days=55))
    await _index()
    assert not any("去年" in text for text in encoded)
    chooser = choose("漫画")
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert "漫画" in said and "去年" not in said and not any("去年" in question for question in chooser.asked)


async def test_a_line_about_something_else_leaves_the_page(choose, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, COMIC, at=datetime.now(timezone.utc) - timedelta(days=4))
    await _talk(owner, CAT, at=datetime.now(timezone.utc) - timedelta(days=3))
    await _index()
    choose("漫画", "橘猫", about=[1])
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert "漫画" in said and "橘猫" not in said


async def test_the_local_model_is_loaded_before_the_first_line_after_a_start(choose, monkeypatch):
    loaded = []

    async def encode(text):
        loaded.append(text)
        return [0.0] * 768

    choose()
    await _talk(f"o-{uuid4()}", COMIC)
    await _index()
    monkeypatch.setattr(memory_service.embedder, "encode_query", encode)
    indexer = one_page.Indexer()
    await indexer.step()
    await indexer.step()
    assert len(loaded) == 1


async def test_she_does_not_wait_long_for_a_page(choose, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, COMIC)
    await _index()
    choose("漫画", wait=30)
    monkeypatch.setattr(one_page, "PATIENCE_SECONDS", 0.05)
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert TODAY in said and one_page.PAGE_HEAD not in said


async def test_the_page_goes_with_its_one_line(choose, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, COMIC)
    await _index()
    choose("漫画")
    await _requests(owner, monkeypatch, TODAY)
    choose()
    now = str((await conversation_service.get_selected(owner, SG))["id"])
    later = (await _requests(owner, monkeypatch, "晚饭吃面", conversation=now))[0]
    assert one_page.PAGE_HEAD not in _beside(later)[0]
    history = await get_db(SG, "history")
    try:
        kept = await (await history.execute("SELECT content FROM messages WHERE session_id=?", (owner,))).fetchall()
    finally:
        await history.close()
    assert not any(one_page.PAGE_HEAD in row["content"] for row in kept)


@pytest.mark.parametrize("other", [{"mode": "okabe"}, {"worldline": "beta"}, {"owner": "someone-else"}])
async def test_nothing_comes_from_another_person_identity_or_worldline(other, choose, monkeypatch):
    owner = f"o-{uuid4()}"
    who = other.pop("owner", owner)
    await _talk(who, COMIC, **other)
    await _talk(owner, CAT)
    await _index()
    await _index("beta")
    chooser = choose("漫画")
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert "漫画" not in said and not any("漫画" in question for question in chooser.asked)


@pytest.mark.parametrize("deleted", ["fact", "conversation"])
async def test_what_is_deleted_is_in_no_page_after_that_not_even_in_the_running_reply(deleted, choose, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, COMIC)
    await _remember(owner, conversation, ids[0], _observation("用户把亮着的窗户当漫画"), monkeypatch)
    await _index()
    choose("漫画")

    async def delete():
        if deleted == "conversation":
            await conversation_service.delete(conversation, owner, SG, forget_long_term=True)
        else:
            await _forget(owner, deleted)
        return {"content": "", "tool_calls": None}

    first, second, *_ = await _requests(owner, monkeypatch, TODAY, answers=[delete])
    assert "漫画" in _beside(first)[0]
    assert "漫画" not in "".join(_beside(second)) and TODAY in _beside(second)[0]
    again = await _requests(owner, monkeypatch, TODAY)
    assert "漫画" not in "".join(_beside(again[0]))


async def test_the_index_goes_with_the_line_and_with_the_reply(choose):
    owner = f"o-{uuid4()}"

    async def indexed():
        history = await get_db(SG, "history")
        try:
            return {row["message_id"]: row["reply_id"] for row in await (await history.execute(
                "SELECT message_id, reply_id FROM exchange_vectors")).fetchall()}
        finally:
            await history.close()

    choose()
    _, ids = await _talk(owner, COMIC, CAT)
    await _index()
    assert set(ids) <= set(await indexed())
    await _write("DELETE FROM messages WHERE id=?", (ids[0] + 1,))
    assert ids[0] not in await indexed()
    await _index()  # The next line is no answer to it, but it can still be found by itself.
    assert ids[0] in await indexed()
    await _write("DELETE FROM messages WHERE id=?", (ids[1],))
    assert ids[1] not in await indexed()


async def test_what_she_said_past_a_picture_says_so_and_so_does_the_reply(choose, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, ("给我挑一张洗出来", "左下は切るわね。", "左下角我会裁掉。"))
    await _attach(owner, conversation, ids[0], kind="image")
    await _index()
    choose("洗出来")
    said, system = _beside((await _requests(owner, monkeypatch, "乙洗出来了"))[0])
    assert "相手（写真を見せて）「给我挑一张洗出来」" in said and "私（資料を見て）「左下は切るわね。」" in said
    assert one_page.PAGE_BORROWED in said and "左下は切る" not in system
    history = await get_db(SG, "history")
    try:
        marks = await (await history.execute(
            """SELECT s.kind FROM message_sheets s JOIN messages m ON m.id=s.message_id
                WHERE m.session_id=? AND m.conversation_id!=?""", (owner, conversation))).fetchall()
    finally:
        await history.close()
    assert [row["kind"] for row in marks] == ["recalled"]


async def test_what_she_says_with_borrowed_lines_at_hand_is_not_hers_either(choose, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, ("看看这份说明", "番号はQH-7720ね。", "编号是QH-7720。"))
    await _attach(owner, conversation, ids[0])
    await _index()
    choose("说明")
    await _requests(owner, monkeypatch, "那份说明我弄丢了", answers=[{"content": "[EMO:neutral] QH-7720だったわ。", "tool_calls": None}])
    history = await get_db(SG, "history")
    try:
        reply = await (await history.execute(
            "SELECT id, conversation_id, content FROM messages WHERE session_id=? AND role='assistant' ORDER BY id DESC", (owner,))).fetchone()
        assert reply["conversation_id"] != conversation and "QH-7720" in reply["content"]
        assert await material_start(history, reply["conversation_id"]) == reply["id"]
    finally:
        await history.close()
    found = await _look(owner, "QH-7720", "弄丢")
    assert "QH-7720だったわ" in found
    assert found.count("QH-7720") == found.count("you (borrowed): QH-7720") + found.count("you (borrowed): 番号はQH-7720")


async def test_words_she_was_kept_from_saying_are_in_no_page_and_bring_none(choose, encoded, monkeypatch):
    owner = f"o-{uuid4()}"
    _, ids = await _talk(owner, ("那幅漫画我画完了", "見せて。次は海を描きなさい。", "给我看看。下次画海。"))
    await _index()
    assert any("画海" in text for text in encoded)
    # The person broke in after her first sentence.
    await models.cut_reply(ids[0] + 1, SG, content="[EMO:neutral] 見せて。", translation="给我看看。", ending=ReplyEnding("cut_in"),
                           cut={"stopped": False, "last": "見せて。", "unsaid": "次は海を描きなさい。"})
    encoded.clear()
    await _index()
    assert encoded == ["那幅漫画我画完了 / 给我看看。"]
    chooser = choose("漫画")
    said, system = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert "見せて。" in said
    assert not any(word in text for text in (said, system, *chooser.asked) for word in ("海を描き", "画海"))


async def test_a_reply_broken_into_before_her_first_word_leaves_only_their_line(choose, monkeypatch):
    owner = f"o-{uuid4()}"
    _, ids = await _talk(owner, ("那幅漫画我画完了", "見せて。", "给我看看。"))
    await models.cut_reply(ids[0] + 1, SG, content="", translation=None, ending=ReplyEnding("cut_in"),
                           cut={"stopped": False, "last": "", "unsaid": "見せて。"})
    await _index()
    choose("漫画")
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert "相手「那幅漫画我画完了」" in said and "私「" not in said


async def test_a_subtitle_that_comes_later_is_what_the_exchange_is_found_by(choose, encoded):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, ("画完了", "見せて。", None))
    await _index()
    encoded.clear()
    await models.update_message_translation(ids[0] + 1, owner, conversation, "给我看看。", SG)
    await _index()
    assert encoded == ["画完了 / 给我看看。"]


async def test_the_later_word_on_it_is_offered_too_though_it_names_nothing(choose, monkeypatch):
    owner, start = f"o-{uuid4()}", datetime.now(timezone.utc) - timedelta(days=60)
    await _talk(owner, ("照片乙伸进来半只手", "左下は切るわね。", "左下角那只手我会裁掉。"), at=start)
    for day in range(1, 40):
        await _talk(owner, (f"照片{day}号洗好了没有", "まだよ。", "还没。"), at=start + timedelta(days=day))
    await _talk(owner, ("裁掉那只手？那是我爸", "切っちゃだめ。", "那只手不能裁掉。"), at=start + timedelta(days=41))
    await _index()
    chooser = choose("左下角那只手", "不能裁掉")
    said, _ = _beside((await _requests(owner, monkeypatch, "乙那半只手洗出来了"))[0])
    assert "那是我爸" in chooser.asked[0]
    assert said.index("左下は切るわね") < said.index("切っちゃだめ")


async def test_what_she_took_back_later_comes_along_though_only_the_beginning_was_found(choose, monkeypatch):
    owner, start = f"o-{uuid4()}", datetime.now(timezone.utc) - timedelta(days=60)
    await _talk(owner, ("铁碗摇蒜能去皮", "嘘よ。", "假的吧。"), at=start)
    await _talk(owner, CAT, at=start + timedelta(days=2))
    await _talk(owner, ("摇完了，真的全掉了", "謝るわ。", "我道歉。"), at=start + timedelta(days=6))
    await _index()
    monkeypatch.setattr(one_page, "PASSAGES", 1)
    monkeypatch.setattr(one_page, "FOLLOWED", 0)
    chooser = choose("铁碗", "真的全掉了")
    said, _ = _beside((await _requests(owner, monkeypatch, "铁碗去皮蒜"))[0])
    assert "真的全掉了" not in chooser.asked[0]
    assert said.index("嘘よ。") < said.index("謝るわ。") and "橘猫" not in said


async def test_a_secret_said_once_reaches_neither_the_index_nor_a_page(choose, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, ("我的密码是 hunter2-ZX81-supersecret，漫画网站的", "消しなさい。", "快删掉。"))
    await _index()
    chooser = choose("漫画")
    said, _ = _beside((await _requests(owner, monkeypatch, "漫画网站登不上"))[0])
    assert "supersecret" not in said and not any("supersecret" in question for question in chooser.asked)


async def test_just_before_is_what_was_said_without_the_line_itself():
    rows = [{"role": "user", "content": "一"}, {"role": "assistant", "content": "ichi"},
            {"role": "user", "content": "二"}, {"role": "assistant", "content": "ni"},
            {"role": "user", "content": "三"}, {"role": "assistant", "content": "san"}, {"role": "user", "content": "四"}]
    assert [row["content"] for row in one_page.just_before(rows)] == ["二", "ni", "三", "san"]


async def test_the_background_index_catches_up_and_rests_when_the_local_model_is_missing(choose, monkeypatch):
    choose()
    owner = f"o-{uuid4()}"
    await _talk(owner, *[(f"第{number}件事", "そう。", "是吗。") for number in range(40)])
    indexer = one_page.Indexer()
    assert await indexer.step() and not await indexer.step()
    looked = []

    async def missing(text):
        looked.append(text)
        raise FileNotFoundError

    monkeypatch.setattr(memory_service.embedder, "encode_passage", missing)
    assert not await indexer.step() and not looked  # nothing new was said
    await _talk(owner, COMIC)
    assert not await indexer.step() and not await indexer.step()
    assert len(looked) == 1
