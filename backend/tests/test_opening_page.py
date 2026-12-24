"""Black-box: what one request to the model shares with the request before it, and what stands where."""

import re
from datetime import datetime, timedelta, timezone

import pytest

from pipeline_patch import patch_pipeline
from app import models
from app.db import get_db
from app.services import prompt_compiler
from app.services.memory_v11 import facts
from foreground_gates import said
from test_chat_ws_turn_queue import SG, auth, conv, receive, select, submit
from test_chat_ws_turn_queue import chat as chat
from tests.test_memory_v11_prompt import _seed_prompt_experience
from tests.test_memory_v11_resident_profile import seed_fact

pytestmark = pytest.mark.timeout(20)


@pytest.fixture
def talk(chat, monkeypatch):
    """Say something in a conversation and see what the model was sent: (system prompt, messages)."""
    client, owner, provider, *_ = chat
    provider.reads_notes_in_place = True
    patch_pipeline(monkeypatch, "compile_for_session", prompt_compiler.compile_for_session)
    cid = conv(client, owner, identity_mode="self")
    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, cid)

        def say(text):
            provider.gate(text).finish.set()
            submit(ws, text)
            receive(ws, "turn.completed", conversation_id=cid)
            return sent(text)

        def sent(text):
            gate = provider.gate(text)
            return gate.system_prompt, [(row["role"], row["content"]) for row in gate.history]

        say.ws, say.client, say.owner, say.cid, say.sent = ws, client, owner, cid, sent
        yield say


def _do(talk, make, *args, **kwargs):
    async def run():
        return await make(*args, **kwargs)

    return talk.client.portal.call(run)


async def _at(message_id, at):
    db = await get_db(SG, "history")
    try:
        await db.execute("UPDATE messages SET created_at=? WHERE id=?",
                         (at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"), message_id))
        await db.commit()
    finally:
        await db.close()


def test_each_request_only_adds_to_the_one_before(talk):
    _do(talk, seed_fact, session_id=talk.owner, text="用户养了一只猫")
    _do(talk, _seed_prompt_experience, session_id=talk.owner, display_text="去年和用户聊过京都的红叶")
    _do(talk, _seed_prompt_experience, session_id=talk.owner, display_text="用户说钢琴考级没过")
    first_prompt, first = talk("京都的红叶好看吗")
    _do(talk, seed_fact, session_id=talk.owner, text="用户对花生过敏")
    second_prompt, second = talk("钢琴考级好难")

    assert "用户养了一只猫" in first_prompt
    assert second_prompt == first_prompt
    # Everything before the notes of this moment is there again, word for word.
    assert [role for role, _ in first] == ["system", "user"]
    assert [role for role, _ in second] == ["user", "assistant", "system", "user"]
    assert second[0] == first[1]
    # What came to mind and what was learned meanwhile stand in the notes, and the user's words come last.
    assert "京都的红叶" in first[0][1] and "京都的红叶" not in first_prompt
    assert "钢琴考级没过" in second[2][1] and "用户对花生过敏" in second[2][1]
    assert said(second[-1][1]) == "钢琴考级好难"


@pytest.mark.parametrize("learned", ["before", "meanwhile"])
def test_a_deleted_fact_is_gone_from_the_next_request(talk, learned):
    if learned == "meanwhile":
        talk("晚上好")
    fact = _do(talk, seed_fact, session_id=talk.owner, text="用户对花生过敏")
    prompt, messages = talk("在忙什么")
    assert "用户对花生过敏" in prompt + str(messages)
    _do(talk, facts.delete_fact, session_id=talk.owner, worldline=SG, identity_mode="self",
        fact_id=fact, expected_version=1)
    prompt, messages = talk("外面下雨了")
    assert "用户对花生过敏" not in prompt + str(messages)


def test_a_message_says_when_it_was_sent_once_a_day_and_after_a_silence(talk):
    noon = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=9)
    sent = [("路过钟表店", noon), ("又想起来了", noon + timedelta(minutes=5)),
            ("刚吃完饭", noon + timedelta(hours=2)), ("早", noon + timedelta(hours=20))]
    for text, at in sent:
        message = _do(talk, models.save_message, talk.owner, "user", text, conversation_id=talk.cid)
        _do(talk, _at, message, at)
        _do(talk, models.save_message, talk.owner, "assistant", "そう。", conversation_id=talk.cid)

    _, messages = talk("我哪天路过的钟表店")
    asked = [content for role, content in messages if role == "user"]
    dated = [bool(re.match(rf"\[{at:%Y-%m-%d} \(.\) {at:%H:%M}\] ", content)) for content, (_, at) in zip(asked, sent)]
    assert dated == [True, False, True, True]
    assert asked[1] == "又想起来了"
    assert asked[-1].startswith(f"[{datetime.now().astimezone():%Y-%m-%d}")
    assert [row["content"] for row in talk.client.get(
        f"/api/conversations/{talk.cid}/messages", params={"session_id": talk.owner, "worldline": SG},
    ).json() if row["role"] == "user"] == [*(text for text, _ in sent), "我哪天路过的钟表店"]


def test_another_conversation_opens_with_its_own_page(talk):
    talk("晚上好")
    _do(talk, seed_fact, session_id=talk.owner, text="用户对花生过敏")
    other = conv(talk.client, talk.owner, identity_mode="self")
    select(talk.ws, other)
    talk.ws.send_json({"type": "chat.send", "content": "晚上好", "conversation_id": other})
    receive(talk.ws, "turn.completed", conversation_id=other)
    prompt, messages = talk.sent("晚上好")
    assert "用户对花生过敏" in prompt and "用户对花生过敏" not in str(messages)
