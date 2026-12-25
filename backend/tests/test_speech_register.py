"""How she speaks to the person: what they asked for comes before how long they have talked."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app import models
from app.services.conversations import conversation_service
from app.services.memory_v11.repository import create_stable_fact
from app.services.prompt_compiler import compile_for_session
from app.services.turn_pipeline.session_state import SessionState
from tests.test_memory_v11_jobs import isolated_store  # noqa: F401  (fixture)

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_store")]
SG = "steins_gate"
CHAT = [f"第{n}句闲聊" for n in range(1, 9)]


async def _speaks(lines, *, facts=(), before=()):
    """"polite" or "plain": how the prompt of the last line tells her to speak.

    ``before`` was said in an earlier conversation, ``facts`` is what she remembers, oldest first.
    """
    owner = f"o-{uuid4()}"
    for text in facts:
        await create_stable_fact(
            session_id=owner, worldline=SG, identity_mode="self", display_text=text, confidence=0.95,
            semantic_json={"subject": "user", "predicate": "prefers", "object": text},
        )
    session = SessionState(owner)
    session.worldline, session.identity_mode = SG, "self"
    for said in (before, lines[:-1]):
        session.conversation_id = (await conversation_service.create(owner, SG, identity_mode="self"))["id"]
        for text in said:
            await models.save_message(owner, "user", text, worldline=SG, conversation_id=session.conversation_id)
            await models.save_message(owner, "assistant", "ええ。", worldline=SG, conversation_id=session.conversation_id)
    await session.reload_history()
    session.append_message({"role": "user", "content": lines[-1]})
    prompt = await compile_for_session(session, lines[-1])
    plain, polite = "自然な友人の口調で話す。" in prompt, "対等な「です・ます」で話す。" in prompt
    assert plain != polite
    return "polite" if polite else "plain"


async def test_without_a_request_it_loosens_as_they_talk():
    assert await _speaks(CHAT[:2]) == "polite"
    assert await _speaks(CHAT) == "plain"


@pytest.mark.parametrize("request_", [
    "请用敬语跟我说话", "以后还是用敬语吧", "你能对我用敬语吗？", "希望你说敬语", "别这么随便，请用敬语。", "我更喜欢你用敬语",
    "敬語で話してください", "これからは敬語でお願い", "敬語を使ってほしい", "敬語に戻して", "です・ますで話して", "丁寧語で話してくれる？",
])
async def test_asked_to_be_polite_she_stays_polite(request_):
    assert await _speaks([*CHAT, request_]) == "polite"
    assert await _speaks([*CHAT, request_, *CHAT]) == "polite"


@pytest.mark.parametrize("fact", [
    "用户希望红莉栖用敬语和自己说话", "用户要求以后都用敬语交流", "用户喜欢对方对自己用敬语", "ユーザーは敬語で話してほしい",
])
async def test_what_they_asked_for_is_kept_in_the_next_conversation(fact):
    assert await _speaks(["在吗"], before=CHAT, facts=[fact]) == "polite"


async def test_the_newest_request_counts():
    assert await _speaks([*CHAT, "请用敬语", "谢谢", "算了，不用敬语了"]) == "plain"
    assert await _speaks([*CHAT, "不用敬语", "嗯", "还是请用敬语吧"]) == "polite"
    assert await _speaks(["请用敬语"], facts=["用户说不用敬语"]) == "polite"
    assert await _speaks(["不用敬语"], facts=["用户希望红莉栖用敬语和自己说话"]) == "plain"
    assert await _speaks(["在吗"], facts=["用户说不用敬语", "用户希望红莉栖用敬语和自己说话"]) == "polite"
    assert await _speaks(["在吗"], facts=["用户希望红莉栖用敬语和自己说话", "用户说不用敬语"]) == "plain"


async def test_a_name_to_be_called_by_does_not_end_it():
    asked = "用户希望红莉栖用敬语和自己说话"
    assert await _speaks(["在吗"], before=CHAT, facts=[asked, "用户说叫我阿哲就行"]) == "polite"
    assert await _speaks([*CHAT, "请用敬语", "叫我阿哲就行"]) == "polite"


@pytest.mark.parametrize("line", [
    "日语里跟老板说话要用敬语吗", "我在学怎么用敬语", "老师说“请用敬语”", "不要用敬语", "没必要对我用敬语", "你不用对我说敬语", "敬语好难",
    "给客户写邮件要用敬语", "我跟上司说话都用敬语", "敬語で話さなくていい", "敬語で話すのは苦手", "上司には敬語で話している", "先生に「敬語で話して」と言われた",
])
async def test_talk_about_polite_speech_is_no_request(line):
    assert await _speaks([*CHAT, line, "嗯"]) == "plain"
