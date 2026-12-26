"""Black-box: what recall_memory brings back from earlier conversations, what it never does, and asking once after a plan."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import models
from app.agent_tools import FOLLOW_UP_RULE
from app.db import get_db
from app.services.conversations import conversation_service
from app.services.memory_v11 import facts, jobs, retrieval
from app.services.memory_v11.experiences import delete_experience
from app.services.turn_tool_orchestrator import (
    TurnExecutionRecord,
    execute_recall,
    recheck_recall,
    snapshot_from_session,
)
from tests.test_memory_v11_jobs import isolated_store  # noqa: F401  (fixture)

SG = "steins_gate"
PROVIDER = SimpleNamespace(provider_id="deepseek", model_id="m")
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_store")]


async def _write(sql: str, values=(), *, store="history", worldline=SG):
    db = await get_db(worldline, store)
    try:
        await db.execute(sql, values)
        await db.commit()
    finally:
        await db.close()


async def _talk(owner, *lines, at=None, title=None, mode="self", worldline=SG, conversation=None):
    """Save (user, her Japanese, its Chinese) exchanges; returns the conversation and the user lines' ids."""
    if conversation is None:
        created = await conversation_service.create(owner, worldline, identity_mode=mode, title=title)
        conversation = str(created["id"])
    start = at or datetime.now(timezone.utc) - timedelta(days=3)
    ids = []
    for index, (said, ja, zh) in enumerate(lines):
        turn = str(uuid4())
        user = await models.save_message(owner, "user", said, worldline=worldline, turn_id=turn, conversation_id=conversation)
        reply = await models.save_message(owner, "assistant", ja, worldline=worldline, turn_id=turn, conversation_id=conversation)
        await _write("UPDATE messages SET translation=? WHERE id=?", (zh, reply), worldline=worldline)
        stamp = (start + timedelta(minutes=index)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        await _write("UPDATE messages SET created_at=? WHERE id IN (?,?)", (stamp, user, reply), worldline=worldline)
        ids.append(user)
    return conversation, ids


def _turn(owner, *, conversation="now", mode="self", worldline=SG, in_view_from=None):
    session = SimpleNamespace(
        session_id=owner, worldline=worldline, conversation_id=conversation, identity_mode=mode, revision=1,
        content_epoch=1, provider_id="deepseek", model="m", erasure_pending=False,
    )
    record = TurnExecutionRecord(
        snapshot=snapshot_from_session(session, PROVIDER), facts_complete=True, in_view_from=in_view_from,
    )
    return session, record


async def _look(owner, *words, turn=None, **days):
    session, record = turn or _turn(owner)
    result = await execute_recall(record, session, PROVIDER, {"needs": ["何の話だったか"], "words": list(words), **days})
    record.recalls.append(result)
    return result.text


CLOCKS = ("周末去看了钟表展，齿轮好漂亮", "歯車の話になると急に早口になるのね。", "一说到齿轮你语速就变快了呢。")


@pytest.mark.parametrize("word", ["齿轮", "歯車", "语速"])
async def test_a_word_from_either_side_or_its_translation_finds_the_exchange(word):
    owner = f"o-{uuid4()}"
    await _talk(owner, ("早上好", "おはよう。", "早。"), CLOCKS, ("被你发现了", "顔に書いてあるわよ。", "都写在脸上了。"),
                at=datetime(2026, 10, 18, 4, 0, tzinfo=timezone.utc))
    text = await _look(owner, word)
    local = datetime(2026, 10, 18, 4, 0, tzinfo=timezone.utc).astimezone()
    assert f"{local:%Y-%m-%d}" in text
    assert "them: 周末去看了钟表展，齿轮好漂亮" in text
    assert "you: 歯車の話になると急に早口になるのね。" in text
    assert "them: 被你发现了" in text  # what followed comes along


async def test_nothing_comes_from_another_person_identity_or_worldline():
    owner = f"o-{uuid4()}"
    await _talk(f"other-{owner}", CLOCKS)
    await _talk(owner, CLOCKS, mode="okabe")
    await _talk(owner, CLOCKS, worldline="beta")
    assert "齿轮" not in await _look(owner, "齿轮", "歯車")


async def test_this_conversation_gives_only_what_is_no_longer_in_front_of_her():
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, ("我把伞落在图书馆了", "また？", "又？"), ("伞找到了", "よかったわね。", "太好了。"))
    everything = _turn(owner, conversation=conversation, in_view_from=ids[0])
    assert "图书馆" not in await _look(owner, "伞", turn=everything)
    summarised = _turn(owner, conversation=conversation, in_view_from=ids[1])
    text = await _look(owner, "伞", turn=summarised)
    assert "图书馆" in text and "伞找到了" not in text


async def _attach(owner, conversation, message, kind="file"):
    await _write(
        """INSERT INTO attachments(id,session_id,conversation_id,message_id,kind,name,mime,size,file_path)
           VALUES(?,?,?,?,?,'a.txt','text/plain',1,?)""", (str(uuid4()), owner, conversation, message, kind, str(uuid4())))


async def test_what_she_said_past_a_file_is_found_and_marked():
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(
        owner, ("我想换个会员", "いいんじゃない。", "挺好。"),
        ("看看这份说明", "番号はQH-7720、名義は林さんね。", "编号是QH-7720，持卡人姓林。"),
        ("那我周五去办会员", "忘れないでよ。", "别忘了。"),
    )
    await _attach(owner, conversation, ids[1])
    text = await _look(owner, "QH-7720", "林さん")
    # Her own words before the file are hers. Those after it may be the file's, and say so.
    assert "you: いいんじゃない。" in text
    assert "them (with a file): 看看这份说明" in text
    assert "you (borrowed): 番号はQH-7720、名義は林さんね。" in text
    assert "you (borrowed): 忘れないでよ。" in text
    assert "them: 那我周五去办会员" in text
    assert "borrowed" not in await _look(owner, "不相干的事")


async def test_a_picture_is_found_by_being_a_picture():
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, ("给我挑一张洗出来", "左下は切るわね。", "左下角我会裁掉。"))
    assert "左下は切るわね" not in await _look(owner, "照片", "写真")
    await _attach(owner, conversation, ids[0], kind="image")
    text = await _look(owner, "照片", "写真")
    assert "them (with a picture): 给我挑一张洗出来" in text and "左下は切るわね。" in text


async def test_page_text_kept_behind_an_old_line_is_cut_off():
    from app.services.turn_tool_orchestrator import web_result_text

    owner = f"o-{uuid4()}"
    await _talk(owner, ("查查展览\n" + web_result_text("展览", "门票三百元"), "ふうん。", "哦。"))
    assert "门票" not in await _look(owner, "门票")
    text = await _look(owner, "展览")
    assert "查查展览" in text and "门票" not in text


async def _remember(owner, conversation, message, observation, monkeypatch):
    job = await jobs.enqueue_memory_job(
        session_id=owner, worldline=SG, conversation_id=conversation, identity_mode="self",
        source_message_id=message, provider_id="deepseek", model_id="m",
    )

    async def completion(**_):
        return {"observations": [observation]}

    done = await jobs.process_memory_job(job_id=job["job_id"], memory_completion=completion)
    assert done["state"] == "completed"


def _observation(text, **extra):
    return {
        "observation_ref": "o1", "display_text": text, "fact_text": text, "evidence_kind": "direct_user",
        "semantic": {"subject": "user", "predicate": "says", "object": {"text": text}, "polarity": "positive", "qualifiers": {}},
        "memory_class": "stable_candidate", "confidence": 0.95, "topic_label": "生活", "expires_at": None,
        "relation": "new", "candidate_index": None, **extra,
    }


async def _forget(owner, kind):
    """The person deletes the one fact or fragment she keeps about them."""
    table, key = ("stable_facts", "fact_id") if kind == "fact" else ("experiences", "experience_id")
    db = await get_db(SG, "memory")
    try:
        row = await (await db.execute(f"SELECT {key} FROM {table} WHERE session_id=?", (owner,))).fetchone()
    finally:
        await db.close()
    scope = dict(session_id=owner, worldline=SG, identity_mode="self")
    if kind == "fact":
        await facts.delete_fact(**scope, fact_id=row[0], expected_version=1)
    else:
        await delete_experience(**scope, experience_id=row[0])


@pytest.mark.parametrize("kind", ["fact", "fragment"])
async def test_a_deleted_memory_closes_the_lines_it_came_from(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(
        owner, ("最近在学吉他", "へえ、意外。", "哦，真没想到。"), ("我讨厌芹菜", "セロリ嫌い、子供ね。", "讨厌芹菜，小孩子呢。"),
        ("才不是", "はいはい。", "好好好。"),
    )
    extra = {} if kind == "fact" else {"memory_class": "episodic"}
    await _remember(owner, conversation, ids[1], _observation("用户讨厌芹菜", **extra), monkeypatch)
    assert "我讨厌芹菜" in await _look(owner, "芹菜")

    await _forget(owner, kind)
    assert "芹菜" not in await _look(owner, "芹菜", "セロリ")
    beside = await _look(owner, "吉他", "才不是")
    assert "吉他" in beside and "芹菜" not in beside and "セロリ" not in beside


async def test_lines_erased_after_they_were_found_are_not_sent():
    owner = f"o-{uuid4()}"
    conversation, _ = await _talk(owner, CLOCKS)
    session, record = _turn(owner)
    result = await execute_recall(record, session, PROVIDER, {"needs": ["x"], "words": ["齿轮"]})
    assert "齿轮" in result.text
    await conversation_service.delete(conversation, owner, SG)
    assert "齿轮" not in (await recheck_recall(record, session, PROVIDER, result)).text


async def test_every_day_in_a_passage_has_its_own_date():
    owner = f"o-{uuid4()}"
    first = datetime.now().astimezone().replace(hour=10, minute=0) - timedelta(days=10)
    then = first + timedelta(days=5)
    conversation, _ = await _talk(owner, ("我刚提了车", "おめでとう。", "恭喜。"), at=first.astimezone(timezone.utc))
    await _talk(owner, ("我把车漆成粉色了", "派手ね。", "真花哨。"), at=then.astimezone(timezone.utc), conversation=conversation)
    text = await _look(owner, "粉色")
    bought, painted = text.index("我刚提了车"), text.index("我把车漆成粉色了")
    assert text.index(f"{first:%Y-%m-%d}") < bought < text.index(f"{then:%Y-%m-%d}") < painted


async def test_what_did_not_fit_can_still_be_found_with_the_next_look():
    owner = f"o-{uuid4()}"
    for index in range(4):
        await _talk(owner, ("开" * 215, "え" * 215, "哦"), (f"暗号{index}" + "茶叶" * 125, "い" * 215, "嗯"),
                    ("收" * 210, "あ" * 215, "好"), at=datetime.now(timezone.utc) - timedelta(minutes=10 - index))
    turn = _turn(owner)
    first = await _look(owner, "暗号", turn=turn)
    missing = [index for index in range(4) if f"暗号{index}" not in first]
    assert 0 < len(missing) < 4
    assert f"暗号{missing[0]}" in await _look(owner, f"暗号{missing[0]}", turn=turn)


async def test_a_long_message_is_cut_around_the_word_and_secrets_are_masked():
    owner = f"o-{uuid4()}"
    await _talk(owner, ("流水账" * 400 + "最后把钥匙放在鞋柜上" + "还有别的" * 400, "長い。", "好长。"),
                ("我的密码是 hunter2abc，别告诉别人", "言わないわよ。", "不会说的。"))
    text = await _look(owner, "鞋柜")
    assert "最后把钥匙放在鞋柜上" in text and len(text) < 2000
    assert "hunter2abc" not in await _look(owner, "密码")


async def test_a_day_alone_shows_what_was_talked_about_that_day():
    owner = f"o-{uuid4()}"
    noon = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    day = noon - timedelta(days=9)
    await _talk(owner, CLOCKS, at=day.astimezone(timezone.utc))
    await _talk(owner, ("今天做了咖喱", "甘口？", "甜口的？"), at=(day + timedelta(days=1)).astimezone(timezone.utc))
    wanted = f"{day:%Y-%m-%d}"
    text = await _look(owner, **{"from": wanted, "to": wanted})
    assert "钟表展" in text and "咖喱" not in text
    # The right day with words nobody used: the day still answers.
    text = await _look(owner, "职业", **{"from": wanted, "to": wanted})
    assert "钟表展" in text and "咖喱" not in text
    # Not so for a long stretch of time.
    assert "钟表展" not in await _look(owner, "职业", **{"from": f"{day - timedelta(days=60):%Y-%m-%d}", "to": wanted})


async def test_a_later_talk_she_only_got_a_glimpse_of_can_be_read_with_its_day():
    owner = f"o-{uuid4()}"
    noon = datetime.now().astimezone().replace(hour=12, minute=0) - timedelta(days=9)
    for index in range(3):
        await _talk(owner, (f"第{index}天，天气不错", "そうね。", "是啊。"), at=(noon - timedelta(days=30 + index)).astimezone(timezone.utc))
    await _talk(owner, ("想去看灯塔", "遠いわよ。", "很远哦。"), at=(noon - timedelta(days=5)).astimezone(timezone.utc))
    await _talk(owner, ("船票退了，塔没看成", "そう。残念ね。", "这样，可惜了。"), ("那天风好大", "海辺だもの。", "海边嘛。"),
                at=noon.astimezone(timezone.utc))
    turn = _turn(owner)
    first = await _look(owner, "灯塔", turn=turn)
    assert f"[{noon:%Y-%m-%d}] them: 船票退了，塔没看成 / you: そう。残念ね。" in first and "那天风好大" not in first
    second = await _look(owner, turn=turn, **{"from": f"{noon:%Y-%m-%d}", "to": f"{noon:%Y-%m-%d}"})
    assert "them: 船票退了" in second and "you: そう。残念ね。" in second and "them: 那天风好大" in second


async def test_what_became_of_a_thing_comes_along_although_nobody_names_it_again():
    owner = f"o-{uuid4()}"
    start = datetime.now(timezone.utc) - timedelta(days=50)
    await _talk(owner, ("阳台那盆迷迭香全黄了，扔了吧", "待って。根を見てから。", "等等，先看看根。"), at=start)
    for index in range(30):
        await _talk(owner, (f"今天第{index}次路过书店", "寄ればいいのに。", "进去看看嘛。"), at=start + timedelta(days=1 + index))
    await _talk(owner, ("那盆冒新芽了", "……ほらね。", "……看吧。"), at=start + timedelta(days=40))
    text = await _look(owner, "迷迭香")
    began, went_on = text.index("扔了吧"), text.index("冒新芽了")
    assert began < text.index("(perhaps, ") < went_on
    assert "you: ……ほらね。" in text


async def test_talk_that_has_nothing_to_do_with_it_stays_out_of_the_way():
    """A real model was handed five other talks and sixty beginnings, and missed the line that mattered among them."""
    owner = f"o-{uuid4()}"
    start = datetime.now(timezone.utc) - timedelta(days=50)
    await _talk(owner, ("阳台那盆迷迭香全黄了，扔了吧", "待って。根を見てから。", "等等，先看看根。"), at=start)
    small = ["地铁上有人踩了我一脚", "打印机又卡纸了", "想换个手机", "学会了骑独轮车", "报税好麻烦", "公园里有人在放风筝", "晚饭想吃火锅",
             "生日收到一条围巾", "在图书馆睡着了", "楼下新开了家理发店"] * 4
    for index, line in enumerate(small):
        await _talk(owner, (line, "そう。", "这样。"), at=start + timedelta(hours=20 * (1 + index)))
    await _talk(owner, ("那盆冒新芽了", "……ほらね。", "……看吧。"), at=start + timedelta(days=40))
    text = await _look(owner, "迷迭香")
    assert "冒新芽了" in text and not [line for line in small if line in text]


async def test_a_talk_with_the_common_word_only_does_not_push_in_front():
    owner = f"o-{uuid4()}"
    for index in range(20):
        await _talk(owner, (f"第{index}次路过书店，买了书", "また？", "又买？"), ("没忍住", "知ってた。", "猜到了。"))
    await _talk(owner, ("把蜘蛛画进书里当书签了", "正気？", "认真的？"), ("它挺好看", "……否定はしない。", "……不否认。"))
    text = await _look(owner, "书", "蜘蛛")
    assert "它挺好看" in text and "没忍住" not in text


async def test_a_talk_that_took_a_turn_is_shown_to_its_turn():
    owner = f"o-{uuid4()}"
    await _talk(owner, ("那部老片子闷死我了", "名作よ。三回見なさい。", "是名作，看三遍。"), ("你看过几遍", "……一回。", "……一遍。"),
                ("一遍还是半遍", "……途中で寝たわ。", "……中途睡着了。"), ("那咱俩谁也别装", "分かったわよ。退屈だった。", "知道了，是很闷。"))
    text = await _look(owner, "老片子")
    assert text.index("三回見なさい") < text.index("退屈だった")


async def test_words_nobody_used_bring_the_closest_lines_and_say_so():
    owner = f"o-{uuid4()}"
    for index in range(30):
        await _talk(owner, (f"今天第{index}次路过书店", "寄ればいいのに。", "进去看看嘛。"))
    await _talk(owner, ("企鹅手短，洗澡只洗得到肚子", "……くだらない。", "……无聊。"))
    text = await _look(owner, "企鹅的笑话")
    assert "Nothing has these very words" in text and "只洗得到肚子" in text
    assert "them:" not in await _look(owner, "鲸鱼")


async def test_a_second_look_brings_other_lines_and_a_fourth_is_turned_down():
    owner = f"o-{uuid4()}"
    for index in range(12):
        await _talk(owner, (f"第{index}次聊到咖啡", "また？", "又来？"))
    turn = _turn(owner)
    looks = [await _look(owner, "咖啡", turn=turn) for _ in range(4)]
    said = [{index for index in range(12) if f"第{index}次" in text.split("(perhaps, ")[0]} for text in looks]
    assert said[0] and said[1] and not said[0] & said[1]
    assert not said[3]
    # What there was a glimpse of can come in full, but not as a glimpse again.
    glimpsed = [set(re.findall(r"第\d+次", text.partition("(perhaps, ")[2])) for text in looks]
    assert glimpsed[0] and not glimpsed[0] & glimpsed[1]


@pytest.mark.parametrize("arguments", [
    {"needs": ["x"], "words": "齿轮"}, {"needs": ["x"], "words": [["齿轮"]]},
    {"needs": ["x"], "words": [], "from": "上周"}, {"needs": ["x"], "words": ["a"], "session_id": "someone"},
])
async def test_a_call_that_cannot_be_read_brings_nothing(arguments):
    owner = f"o-{uuid4()}"
    await _talk(owner, CLOCKS)
    session, record = _turn(owner)
    result = await execute_recall(record, session, PROVIDER, arguments)
    assert result.status == "invalid" and "齿轮" not in result.text


async def test_asking_for_more_than_allowed_still_looks():
    """A real model gave twelve words and four questions; the whole look was turned down."""
    owner = f"o-{uuid4()}"
    await _talk(owner, CLOCKS)
    session, record = _turn(owner)
    result = await execute_recall(record, session, PROVIDER, {
        "needs": list("abcd"), "words": ["齿轮", *(f"别的词{index}" for index in range(30))]})
    assert "周末去看了钟表展" in result.text


def _call(*words):
    """The model asks to look back with these words."""
    return {"content": None, "tool_calls": [{"index": 0, "id": f"call-{uuid4()}", "type": "function", "function": {
        "name": "recall_memory", "arguments": json.dumps({"needs": ["x"], "words": list(words)})}}]}


async def _requests(owner, monkeypatch, message="在吗", *, conversation=None, refuses_tools=False, answers=()):
    """Every request of one turn, in a new conversation or in ``conversation``, as the provider gets it.

    ``answers`` come first: each is what the model sends back, or a function that is awaited for it.
    """
    from app.services.provider_adapters import ProviderRequestError
    from app.services.provider_runtime import deepseek_service
    from app.services.turn_pipeline.processor import processor_loop
    from tests.test_memory_v11_resident_turn import _patch_turn_side_effects, _processor_session

    calls = []

    async def stream(**kwargs):
        calls.append(kwargs)
        if refuses_tools and kwargs["tools"]:
            raise ProviderRequestError("no tools here", status_code=400)
        if len(calls) <= len(answers):
            answer = answers[len(calls) - 1]
            yield await answer() if callable(answer) else answer
            return
        yield {"content": "[EMO:neutral] いるわよ。", "tool_calls": None}

    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", staticmethod(stream))
    _patch_turn_side_effects(monkeypatch, [deepseek_service])
    session = await _processor_session(owner, provider_id="deepseek", model="deepseek-v4-flash")
    if conversation:
        session.conversation_id = conversation
    session.append_message({"role": "user", "content": message, "id": None})
    await processor_loop(session, message, asyncio.Queue(), session.current_epoch)
    return calls


async def _first_request(owner, monkeypatch, message="在吗", **turn):
    """What the model is sent first: (everything it is told, offered tools)."""
    first = (await _requests(owner, monkeypatch, message, **turn))[0]
    notes = [row["content"] for row in first["active_history"] if row["role"] == "system"]
    return "\n".join([first["system_prompt"], *notes]), [tool["function"]["name"] for tool in first["tools"]]


async def test_someone_new_is_offered_no_look_back(monkeypatch):
    prompt, tools = await _first_request(f"o-{uuid4()}", monkeypatch)
    assert "recall_memory" not in tools and "recall_memory" not in prompt


async def test_with_an_earlier_conversation_she_can_look_back_and_knows_what_there_is(monkeypatch):
    owner = f"o-{uuid4()}"
    old = datetime.now(timezone.utc) - timedelta(days=5)
    await _talk(owner, CLOCKS, title="钟表展", at=old)
    await _talk(owner, ("明天要早起", "寝なさい。", "快睡。"), title="早起", at=old + timedelta(days=4))
    await _talk(owner, CLOCKS, title="别人的事", mode="okabe")
    prompt, tools = await _first_request(owner, monkeypatch)
    assert "recall_memory" in tools
    assert f"{old.astimezone():%Y-%m-%d}" in prompt and "钟表展" in prompt
    assert "明天要早起" in prompt  # how the newest one ended
    assert "别人的事" not in prompt


async def test_the_very_first_conversation_is_always_listed(monkeypatch):
    owner = f"o-{uuid4()}"
    start = datetime.now(timezone.utc) - timedelta(days=60)
    for index in range(20):
        await _talk(owner, ("嗯", "うん。", "嗯。"), title=f"话题{index:02d}", at=start + timedelta(days=index))
    prompt, _ = await _first_request(owner, monkeypatch)
    listed = [index for index in range(20) if f"话题{index:02d}" in prompt]
    assert listed[0] == 0 and listed[-1] == 19 and 1 not in listed


async def test_a_title_written_from_a_file_is_not_listed(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, ("帮我看看这个", "QH-7720の件ね。", "是QH-7720那件事。"))
    await _attach(owner, conversation, ids[0])
    await _write("UPDATE conversations SET title='QH-7720会员卡' WHERE id=?", (conversation,))
    prompt, _ = await _first_request(owner, monkeypatch)
    assert "QH-7720" not in prompt and "帮我看看这个" in prompt


async def _plan(owner, days_ago, event="面试"):
    day = (datetime.now().astimezone() - timedelta(days=days_ago)).date()
    conversation, ids = await _talk(owner, (f"那天下午{event}，有点慌", "大丈夫よ。", "没事的。"))
    text = f"用户计划在{day.year}年{day.month}月{day.day}日下午{event}"
    semantic = {"subject": "user", "predicate": "plans", "object": {"event": event}, "polarity": "positive",
                "qualifiers": {"scheduled_date": day.isoformat()}}
    await _remember(owner, conversation, ids[0], _observation(text, memory_class="episodic", semantic=semantic), None)
    return text


@pytest.fixture
def asks_how_it_went(monkeypatch):
    """Switched off in the product."""
    monkeypatch.setattr(retrieval, "FOLLOW_UP_DAYS", 7)


@pytest.mark.parametrize(("days_ago", "still_there"), [(-3, True), (0, True), (1, False), (2, False)])
async def test_a_plan_is_not_brought_up_after_its_day(days_ago, still_there, monkeypatch):
    owner = f"o-{uuid4()}"
    text = await _plan(owner, days_ago)
    for message in ("今天好冷", "面试"):
        prompt, _ = await _first_request(owner, monkeypatch, message)
        assert (text in prompt) is still_there
        assert FOLLOW_UP_RULE not in prompt


@pytest.mark.usefixtures("asks_how_it_went")
@pytest.mark.parametrize(("days_ago", "still_there"), [(0, True), (2, True), (7, True), (9, False)])
async def test_a_plan_stays_in_front_of_her_for_a_week_after_its_day(days_ago, still_there, monkeypatch):
    owner = f"o-{uuid4()}"
    text = await _plan(owner, days_ago)
    prompt, _ = await _first_request(owner, monkeypatch, "今天好冷")
    assert (text in prompt) is still_there
    # How and when to ask is only spelled out while there is something to ask about.
    assert (FOLLOW_UP_RULE in prompt) is (still_there and days_ago > 0)


@pytest.mark.usefixtures("asks_how_it_went")
async def test_once_the_outcome_came_up_she_is_not_reminded_again(monkeypatch):
    owner = f"o-{uuid4()}"
    text = await _plan(owner, 1)
    conversation, ids = await _talk(owner, ("晚上好", "面接、どうだったの？", "面试怎么样？"), at=datetime.now(timezone.utc))
    asked = []

    async def completion(**kwargs):
        asked.append(kwargs.get("open_plans"))
        return {"observations": [], "settled_plans": [1]}

    job = await jobs.enqueue_memory_job(
        session_id=owner, worldline=SG, conversation_id=conversation, identity_mode="self",
        source_message_id=ids[0], provider_id="deepseek", model_id="m",
    )
    assert (await jobs.process_memory_job(job_id=job["job_id"], memory_completion=completion))["state"] == "completed"
    assert asked == [[{"plan_index": 1, "text": text, "upcoming": False}]]
    prompt, _ = await _first_request(owner, monkeypatch, "今天好冷")
    assert text not in prompt


@pytest.mark.usefixtures("asks_how_it_went")
@pytest.mark.parametrize("answer", [None, [], [7], "1", [{"plan_index": 1}], [True]])
async def test_an_answer_that_closes_no_plan_leaves_it_open(answer, monkeypatch):
    owner = f"o-{uuid4()}"
    text = await _plan(owner, 1)
    conversation, ids = await _talk(owner, ("晚上好", "こんばんは。", "晚上好。"), at=datetime.now(timezone.utc))
    job = await jobs.enqueue_memory_job(
        session_id=owner, worldline=SG, conversation_id=conversation, identity_mode="self",
        source_message_id=ids[0], provider_id="deepseek", model_id="m",
    )

    async def completion(**_):
        return json.loads(json.dumps({"observations": [], "settled_plans": answer}))

    assert (await jobs.process_memory_job(job_id=job["job_id"], memory_completion=completion))["state"] == "completed"
    prompt, _ = await _first_request(owner, monkeypatch, "今天好冷")
    assert text in prompt
