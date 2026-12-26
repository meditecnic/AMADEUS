"""Black-box: a deleted memory leaves every request, the ones of the conversation it was said in too."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import config, models
from app.services import conversation_slots
from app.services.history_window import stored
from app.services.memory_v11 import diaries, jobs
from app.services.provider_runtime import deepseek_service, provider_registry
from app.services.reply_ending import ReplyEnding
from app.services.turn_pipeline import session_state
from app.services.turn_pipeline.history_compression import schedule_history_compression
from tests.test_memory_v11_jobs import isolated_store  # noqa: F401  (fixture)
from tests.test_old_chats import SG, _call, _forget, _observation, _remember, _requests, _talk
from tests.test_old_chats_lifecycle import _diary

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_store")]
KINDS = pytest.mark.parametrize("kind", ["fact", "fragment"])


def _everything(call):
    return json.dumps([call["system_prompt"], call["active_history"]], ensure_ascii=False)


async def _celery(owner, kind, monkeypatch):
    conversation, ids = await _talk(
        owner, ("最近在学吉他", "へえ、意外。", "哦，真没想到。"), ("我讨厌芹菜", "セロリ嫌い、子供ね。", "讨厌芹菜，小孩子呢。"),
        ("弦按得手疼", "慣れるまでの辛抱よ。", "习惯了就好。"),
    )
    extra = {} if kind == "fact" else {"memory_class": "episodic"}
    await _remember(owner, conversation, ids[1], _observation("用户讨厌芹菜", **extra), monkeypatch)
    return conversation, ids


async def _reopened(owner, conversation, monkeypatch, summed_up=False, **options):
    """Its requests when it is opened again, with all of its lines in front of her."""
    rows, summary = await stored(owner, SG, conversation)
    original = session_state.SessionState.append_message

    def with_the_old_lines(self, message):
        if not self.history:
            self.history = [dict(row) for row in rows]
            self.memory_summary = summary if summed_up else ""
        original(self, message)

    monkeypatch.setattr(session_state.SessionState, "append_message", with_the_old_lines)
    return await _requests(owner, monkeypatch, "接着聊吧", conversation=conversation, **options)


@KINDS
async def test_a_deleted_memory_is_not_sent_when_its_conversation_goes_on(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, _ = await _celery(owner, kind, monkeypatch)
    [before] = await _reopened(owner, conversation, monkeypatch)
    assert "我讨厌芹菜" in _everything(before)

    await _forget(owner, kind)
    [after] = await _reopened(owner, conversation, monkeypatch)
    sent = _everything(after)
    assert "芹菜" not in sent and "セロリ" not in sent
    assert "最近在学吉他" in sent and "弦按得手疼" in sent
    # The page of the conversation still shows what was said.
    assert "我讨厌芹菜" in [row["content"] for row in await models.get_session_messages(owner, SG, conversation)]


async def test_how_she_was_asked_to_speak_can_be_forgotten_too(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, *[(line, "ええ。", "嗯。") for line in ("请用敬语", *"一二三四五六")])
    await _remember(owner, conversation, ids[0], _observation("用户希望红莉栖用敬语和自己说话"), monkeypatch)
    plain = "自然な友人の口調で話す。"
    [before] = await _reopened(owner, conversation, monkeypatch)
    assert plain not in before["system_prompt"]
    await _forget(owner, "fact")
    [after] = await _reopened(owner, conversation, monkeypatch)
    assert plain in after["system_prompt"]


async def test_how_she_was_asked_to_speak_leaves_the_running_turn_too(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, *[(line, "ええ。", "嗯。") for line in ("请用敬语", *"一二三四五六")])
    await _remember(owner, conversation, ids[0], _observation("用户希望红莉栖用敬语和自己说话"), monkeypatch)
    plain = "自然な友人の口調で話す。"
    polite = "対等な「です・ます」で話す。"

    async def forget_then_look():
        await _forget(owner, "fact")
        return _call("一")

    first, second = await _reopened(owner, conversation, monkeypatch, answers=[forget_then_look])
    assert polite in first["system_prompt"] and plain not in first["system_prompt"]
    assert plain in second["system_prompt"] and polite not in second["system_prompt"]


@KINDS
async def test_what_she_was_kept_from_saying_about_it_goes_too(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _celery(owner, kind, monkeypatch)
    await models.cut_reply(ids[1] + 1, SG, content="セロリ嫌い、", translation=None, ending=ReplyEnding("cut_in"),
                           cut={"stopped": False, "last": "セロリ嫌い、", "unsaid": "子供ね。芹菜は体にいいのに。"})
    [before] = await _reopened(owner, conversation, monkeypatch)
    assert "体にいいのに" in _everything(before)

    await _forget(owner, kind)
    [after] = await _reopened(owner, conversation, monkeypatch)
    assert "体にいいのに" not in _everything(after) and "弦按得手疼" in _everything(after)


@KINDS
async def test_what_is_deleted_during_a_reply_leaves_the_running_conversation(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, _ = await _celery(owner, kind, monkeypatch)

    async def forget_then_look():
        await _forget(owner, kind)
        return _call("吉他")

    first, second = await _reopened(owner, conversation, monkeypatch, answers=[forget_then_look])
    assert "我讨厌芹菜" in _everything(first)
    assert "芹菜" not in _everything(second) and "セロリ" not in _everything(second)


@KINDS
async def test_the_summary_of_a_long_talk_forgets_too(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _celery(owner, kind, monkeypatch)
    assert await models.save_memory_summary(owner, "聊到吉他，说过讨厌芹菜。", SG, conversation, through_message_id=ids[1] + 1)
    await _forget(owner, kind)
    rows, summary = await stored(owner, SG, conversation)
    assert "芹菜" not in summary
    assert "最近在学吉他" in [row["content"] for row in rows]

    # Nor does the next one learn of it.
    told = []

    async def compress(history, **_):
        told.extend(str(row["content"]) for row in history)
        return "聊到吉他。"

    await _compress(owner, conversation, compress, monkeypatch)
    assert any("吉他" in text for text in told) and not any("芹菜" in text or "セロリ" in text for text in told)


async def _compress(owner, conversation, compress, monkeypatch):
    """The conversation has grown long: its older part is summed up by ``compress``."""
    monkeypatch.setattr(config, "HISTORY_COMPRESS_TOKENS", 10)
    monkeypatch.setattr(config, "HISTORY_KEEP_TOKENS", 1)
    monkeypatch.setattr(type(deepseek_service), "compress_history", staticmethod(compress))
    state = SimpleNamespace(api_key="offline", identity_mode="self", background_tasks=set(), slot_entry=None)
    slot = await conversation_slots.refresh_cache(SG, owner, conversation)
    await schedule_history_compression(slot, provider_registry.snapshot("deepseek"), state)
    for task in list(state.background_tasks):
        await task


@KINDS
async def test_a_summary_written_while_it_is_deleted_is_not_kept(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, _ = await _celery(owner, kind, monkeypatch)

    async def compress(**_):
        await _forget(owner, kind)
        return "聊到吉他，说过讨厌芹菜。"

    await _compress(owner, conversation, compress, monkeypatch)
    rows, summary = await stored(owner, SG, conversation)
    assert "芹菜" not in summary and "最近在学吉他" in [row["content"] for row in rows]


@KINDS
async def test_what_is_deleted_during_a_reply_leaves_its_summary_too(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _celery(owner, kind, monkeypatch)
    await models.save_memory_summary(owner, "聊到吉他，说过讨厌芹菜。", SG, conversation, through_message_id=ids[1] + 1)

    async def forget_then_look():
        await _forget(owner, kind)
        return _call("吉他")

    first, second = await _reopened(owner, conversation, monkeypatch, answers=[forget_then_look], summed_up=True)
    assert "说过讨厌芹菜" in _everything(first)
    assert "芹菜" not in _everything(second)


@KINDS
async def test_no_diary_brings_a_deleted_memory_back(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _celery(owner, kind, monkeypatch)
    scope = dict(session_id=owner, worldline=SG, identity_mode="self", conversation_id=conversation)
    window = await diaries.register_diary_window(
        **scope, first_message_id=ids[0], last_message_id=ids[2] + 1, due_at=datetime.now(timezone.utc) - timedelta(days=1))
    await _forget(owner, kind)
    [due] = [row for row in await diaries.list_due_diary_windows(worldline=SG, now=datetime.now(timezone.utc))
             if row["diary_id"] == window]
    told = json.dumps(await diaries.load_diary_source(worldline=SG, window=due), ensure_ascii=False)
    assert "吉他" in told and "芹菜" not in told and "セロリ" not in told


@KINDS
async def test_a_diary_of_that_talk_is_no_longer_in_front_of_her(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _celery(owner, kind, monkeypatch)
    kept, other = await _talk(owner, ("去看了海", "いいわね。", "真好。"))
    await _diary(owner, conversation, ids[1], "セロリが嫌いなんて、子供みたい。")
    await _diary(owner, kept, other[0], "海の話をした。")
    [before] = await _requests(owner, monkeypatch, "在吗")
    assert "セロリが嫌い" in _everything(before)
    await _forget(owner, kind)
    [after] = await _requests(owner, monkeypatch, "在吗")
    assert "セロリ" not in _everything(after) and "海の話をした" in _everything(after)
    # It is still the person's to read and to delete.
    listed = await diaries.list_diaries(session_id=owner, identity_mode="self", worldline=SG)
    assert len(listed["diaries"]) == 2


@KINDS
async def test_her_answer_to_it_does_not_explain_the_next_line(kind, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _celery(owner, kind, monkeypatch)
    await _forget(owner, kind)
    asked = []

    async def completion(**kwargs):
        asked.append(json.dumps(kwargs, ensure_ascii=False, default=str))
        return {"observations": []}

    job = await jobs.enqueue_memory_job(
        session_id=owner, worldline=SG, conversation_id=conversation, identity_mode="self",
        source_message_id=ids[2], provider_id="deepseek", model_id="m")
    await jobs.process_memory_job(job_id=job["job_id"], memory_completion=completion)
    assert asked and "弦按得手疼" in asked[0]
    assert "芹菜" not in asked[0] and "セロリ" not in asked[0]
