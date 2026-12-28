"""Black-box: looking back while things are deleted, trimmed, refused or asked for all at once."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pipeline_patch import patch_pipeline

from app.agent_tools import FOLLOW_UP_RULE
from app.security.guard import exposes_prompt
from app.services import old_chats
from app.services.conversation_slots import seal
from app.services.conversations import conversation_service
from app.services.memory import RetrievedMemory
from app.services.memory_v11 import diaries, facts, jobs
from app.services.prompt_compiler import PARTIAL_PROFILE_TOOL_SENTENCE, PromptCompiler, PromptDiary, PromptInputs, ResidentProfile
from app.services.soul_engine import soul_engine
from app.services.turn_pipeline.requests import TurnRequests
from app.services.turn_tool_orchestrator import execute_recall, recheck_recall, web_result_text
from tests.test_memory_v11_jobs import isolated_store  # noqa: F401  (fixture)
from tests.test_memory_v11_resident_profile import LOW_TEXTS, SUPPLEMENT_QUERY, seed_forty
from tests.test_old_chats import (
    PROVIDER,
    SG,
    _attach,
    _call,
    _first_request,
    _forget,
    _look,
    _observation,
    _plan,
    _remember,
    _requests,
    _talk,
    _turn,
    _write,
    asks_how_it_went,  # noqa: F401  (fixture)
)

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_store")]


async def _retitle(conversation, title, source="auto"):
    await _write("UPDATE conversations SET title=?, title_source=? WHERE id=?", (title, source, conversation))


@pytest.mark.parametrize("source", ["auto", "manual"])
@pytest.mark.parametrize("kind", ["fact", "fragment"])
async def test_the_title_goes_with_a_deleted_memory(kind, source, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(
        owner, ("我最近在吃安眠药", "無理しないでね。", "别勉强。"), ("今天天气不错", "そうね。", "是啊。"))
    await _retitle(conversation, "吃安眠药", source)
    extra = {} if kind == "fact" else {"memory_class": "episodic"}
    await _remember(owner, conversation, ids[0], _observation("用户最近在吃安眠药", **extra), monkeypatch)
    await _forget(owner, kind)
    prompt, _ = await _first_request(owner, monkeypatch)
    assert "安眠药" not in prompt
    assert "今天天气不错" in prompt  # the conversation is still known, by what was not deleted


async def test_an_automatic_title_is_not_listed_once_a_file_came_up_later(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(
        owner, ("你好呀", "こんにちは。", "你好。"), ("帮我看看这份合同", "番号はQH-9910ね。", "编号是QH-9910。"))
    await _attach(owner, conversation, ids[1])
    await _retitle(conversation, "QH-9910合同")
    prompt, _ = await _first_request(owner, monkeypatch)
    assert "QH-9910" not in prompt and "帮我看看这份合同" in prompt
    await _retitle(conversation, "租房的事", "manual")  # the person's own words
    prompt, _ = await _first_request(owner, monkeypatch)
    assert "租房的事" in prompt


async def test_her_words_after_a_page_kept_inside_an_old_line_are_marked(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, _ = await _talk(
        owner, ("最近想换电脑", "いいわね。", "不错。"),
        ("查查这个型号\n" + web_result_text("型号", "型号是 ZX-7741"), "ZX-7741ね、確認したわ。", "是ZX-7741。"))
    await _retitle(conversation, "ZX-7741电脑")
    text = await _look(owner, "ZX-7741")
    assert "you (borrowed): ZX-7741ね、確認したわ。" in text and "型号是 ZX-7741" not in text
    assert "いいわね。" in await _look(owner, "电脑")
    prompt, _ = await _first_request(owner, monkeypatch)
    assert "ZX-7741" not in prompt


async def test_a_conversation_is_closed_from_the_moment_its_deletion_starts(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, _ = await _talk(owner, ("天文台的事先别告诉别人", "内緒ね。", "保密。"), title="天文台")
    turn = _turn(owner)
    found = await execute_recall(turn[1], turn[0], PROVIDER, {"needs": ["x"], "words": ["天文台"]})
    assert "先别告诉别人" in found.text
    slot = await seal(SG, owner, conversation, "checking:test")  # waiting for a running reply, nothing stored yet
    try:
        assert "天文台" not in await _look(owner, "天文台")
        assert "天文台" not in (await recheck_recall(turn[1], turn[0], PROVIDER, found)).text
        prompt, _ = await _first_request(owner, monkeypatch)
        assert "天文台" not in prompt
    finally:
        slot.seals.discard("checking:test")
    assert "先别告诉别人" in await _look(owner, "天文台")


async def _diary(owner, conversation, message, words):
    scope = dict(session_id=owner, worldline=SG, identity_mode="self")
    diary = await diaries.register_diary_window(
        **scope, conversation_id=conversation, first_message_id=message, last_message_id=message,
        due_at=datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert await diaries.commit_diary(**scope, diary_id=diary, body_ja=words, body_zh=words, verified_phrases=[])
    return diary


@pytest.mark.parametrize("before_the_next", [_call("蜥蜴"), {"content": "", "tool_calls": None}], ids=["look", "retry"])
@pytest.mark.parametrize("deleted", ["fact", "fragment", "diary", "conversation"])
async def test_what_is_deleted_during_a_reply_is_in_no_request_after_that(deleted, before_the_next, monkeypatch):
    owner = f"o-{uuid4()}"
    said = "帮邻居喂蜥蜴" if deleted == "diary" else "我家那只蜥蜴叫阿璞"
    conversation, ids = await _talk(owner, (said, "かわいいね。", "可爱。"), title=said)
    if deleted == "diary":
        diary = await _diary(owner, conversation, ids[0], "阿璞という名前が気に入った。")
    else:
        extra = {"memory_class": "episodic"} if deleted == "fragment" else {}
        await _remember(owner, conversation, ids[0], _observation("用户养的蜥蜴叫阿璞", **extra), monkeypatch)
    await _talk(owner, ("明天要早起", "寝なさい。", "快睡。"), title="早起", at=datetime.now(timezone.utc) - timedelta(days=9))

    async def delete():
        if deleted == "conversation":
            await conversation_service.delete(conversation, owner, SG, forget_long_term=True)
        elif deleted == "diary":
            await diaries.delete_diary(session_id=owner, identity_mode="self", worldline=SG, diary_id=diary)
        else:
            await _forget(owner, deleted)
        return before_the_next

    first, second, *_ = await _requests(owner, monkeypatch, "我养过什么来着？", answers=[delete])
    assert "阿璞" in first["system_prompt"]
    assert "阿璞" not in json.dumps([second["system_prompt"], second["active_history"]], ensure_ascii=False)
    assert "早起" in second["system_prompt"]  # what was not deleted is still there


async def test_a_fact_offered_for_this_message_goes_when_it_is_deleted(monkeypatch):
    owner = f"o-{uuid4()}"
    ids = await seed_forty(owner)
    gone, stays = LOW_TEXTS[:2]

    async def delete():
        await facts.delete_fact(
            session_id=owner, worldline=SG, identity_mode="self", fact_id=ids[gone], expected_version=1)
        return {"content": "", "tool_calls": None}

    sent = [json.dumps([call["system_prompt"], call["active_history"]], ensure_ascii=False)
            for call in await _requests(owner, monkeypatch, SUPPLEMENT_QUERY, answers=[delete])]
    assert gone in sent[0] and stays in sent[0]
    assert gone not in sent[1] and stays in sent[1]


async def test_an_unchanged_prompt_stays_the_same_for_the_whole_reply(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, ("我家那只蜥蜴叫阿璞", "かわいいね。", "可爱。"), title="阿璞")
    await _remember(owner, conversation, ids[0], _observation("用户养的蜥蜴叫阿璞"), monkeypatch)
    first, second = await _requests(owner, monkeypatch, "我养过什么来着？", answers=[_call("蜥蜴")])
    assert first["system_prompt"] == second["system_prompt"]


@pytest.mark.parametrize("old_conversation", [False, True])
async def test_the_question_itself_is_never_an_old_line(old_conversation, monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, _ = await _talk(owner, ("昨晚没睡好", "寝なさいよ。", "快去睡。"))
    calls = await _requests(owner, monkeypatch, "我提过雾铜七号吗？", conversation=conversation if old_conversation else None,
                            answers=[_call("雾铜七号")])
    results = [row["content"] for row in calls[1]["active_history"] if row["role"] == "tool"]
    assert results and "雾铜七号" not in results[0] and "Nothing found" in results[0]


async def test_what_this_conversation_no_longer_carries_is_found_but_not_the_question(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, _ = await _talk(owner, ("雾铜七号放在阁楼了", "了解。", "知道了。"),
                                  *((f"第{index}天" + "日常琐事" * 300, "うん。", "嗯。") for index in range(6)))
    patch_pipeline(monkeypatch, "effective_request_budget", lambda *_: (9000, "test"))
    calls = await _requests(owner, monkeypatch, "雾铜七号在哪来着？", conversation=conversation, answers=[_call("雾铜七号")])
    said = [str(row["content"]) for row in calls[0]["active_history"] if row["role"] == "user"]
    assert not any("阁楼" in text for text in said) and said[-1].endswith("雾铜七号在哪来着？")
    results = [row["content"] for row in calls[1]["active_history"] if row["role"] == "tool"]
    assert "雾铜七号放在阁楼了" in results[0] and "在哪来着" not in results[0]


async def test_looks_asked_for_together_count_one_by_one():
    owner = f"o-{uuid4()}"
    for index in range(14):
        await _talk(owner, (f"第{index}次聊到拉面", "また？", "又来？"))
    session, record = _turn(owner)
    requests = TurnRequests(
        SimpleNamespace(turn_provider=PROVIDER, active_history=[], send_queue=asyncio.Queue(), epoch=1, session=session,
                        boards=[], delivery=SimpleNamespace(segment_pipeline=None)),
        execute_tool_call=None, get_clean_text_stream=None, search_service=None,
    )
    requests.turn_record = record
    answers = await requests.run_calls([
        {"id": f"call-{index}", "type": "function", "function": {
            "name": "recall_memory", "arguments": json.dumps({"needs": ["x"], "words": ["拉面"]})}}
        for index in range(5)
    ])
    said = [[index for index in range(14) if f"第{index}次" in answer["content"].split("(perhaps, ")[0]] for answer in answers]
    assert all(said[:3]) and not any(said[3:])
    shown = sum(said, [])
    assert len(shown) == len(set(shown))


@pytest.mark.parametrize("trouble", ["error", "stuck"])
async def test_old_lines_that_cannot_be_checked_again_are_left_out_and_the_reply_goes_on(trouble, monkeypatch):
    owner = f"o-{uuid4()}"
    await _talk(owner, ("昨天聊到望远镜", "望遠鏡ね。", "望远镜啊。"))
    session, record = _turn(owner)
    result = await execute_recall(record, session, PROVIDER, {"needs": ["x"], "words": ["望远镜"]})
    assert "昨天聊到望远镜" in result.text

    async def no_answer(*_, **__):
        if trouble == "stuck":
            await asyncio.sleep(60)
        raise RuntimeError("database is locked")

    monkeypatch.setattr("app.services.turn_tool_orchestrator.LOOK_BACK_TIMEOUT_SECONDS", 0.05)
    with monkeypatch.context() as broken:
        broken.setattr(old_chats, "render", no_answer)
        checked = await recheck_recall(record, session, PROVIDER, result)
    assert "望远镜" not in checked.text and "cannot be read" in checked.text
    assert "昨天聊到望远镜" in (await recheck_recall(record, session, PROVIDER, checked)).text


async def test_a_secret_cannot_be_found_by_guessing_it():
    owner = f"o-{uuid4()}"
    await _talk(owner, ("我的密码是 TopSecret9981，明天记得改", "言わないわよ。", "不会说的。"))
    assert "them:" not in await _look(owner, "TopSecret9981")
    assert "明天记得改" in await _look(owner, "明天")


async def test_a_long_line_is_cut_around_a_word_written_in_wide_letters():
    owner = f"o-{uuid4()}"
    await _talk(owner, ("㌔" * 300 + "型号是ＡＢＣ１２３，别忘了" + "还有别的" * 100, "はい。", "好。"))
    assert "ＡＢＣ１２３，别忘了" in await _look(owner, "abc123")


async def test_what_no_longer_fits_the_request_can_be_looked_up(monkeypatch):
    from app.services.provider_registry import ProviderSnapshot
    from app.services.provider_runtime import deepseek_service
    from app.services.turn_pipeline.model_request import fit_request

    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(
        owner, ("暗号是青色望远镜。" + "长文背景" * 500, "了解。" + "回答" * 500, "知道了。"), ("那先这样", "ええ。", "嗯。"))
    history = [{"id": ids[0], "role": "user", "content": "暗号是青色望远镜。" + "长文背景" * 500},
               {"id": ids[0] + 1, "role": "assistant", "content": "了解。" + "回答" * 500},
               {"id": ids[1], "role": "user", "content": "那先这样"}, {"id": ids[1] + 1, "role": "assistant", "content": "ええ。"},
               {"id": None, "role": "user", "content": "暗号是什么来着"}]
    session, record = _turn(owner, conversation=conversation, in_view_from=ids[0])
    session.system_prompt, session.history, session.turn_execution = "You are Amadeus.", history, record
    _, sent = await fit_request(
        session, history, "", None, 0, provider=deepseek_service,
        snapshot=ProviderSnapshot(
            provider_id="deepseek", model_id="m", capabilities=frozenset(), adapter=deepseek_service,
            credential_required=False, context_window=3072, max_output_tokens=512,
        ),
    )
    assert not any("青色望远镜" in str(row.get("content")) for row in sent)
    assert "青色望远镜" in await _look(owner, "暗号", turn=(session, record))


async def test_when_the_tools_are_refused_the_prompt_no_longer_tells_her_to_look(monkeypatch):
    owner = f"o-{uuid4()}"
    conversation, ids = await _talk(owner, ("我喜欢喝美式咖啡", "ブラック派なのね。", "黑咖啡派啊。"), title="咖啡的事")
    await _remember(owner, conversation, ids[0], _observation("用户喜欢喝美式咖啡"), monkeypatch)
    offered, refused = await _requests(owner, monkeypatch, "还记得我吗", refuses_tools=True)
    assert PARTIAL_PROFILE_TOOL_SENTENCE in offered["system_prompt"] and "咖啡的事" in offered["system_prompt"]
    assert not refused["tools"]
    assert PARTIAL_PROFILE_TOOL_SENTENCE not in refused["system_prompt"] and "咖啡的事" not in refused["system_prompt"]
    assert "用户喜欢喝美式咖啡" in refused["system_prompt"]


def _long_talk(*, listed):
    return PromptInputs(
        worldline=SG, base_identity="You are Amadeus Kurisu.",
        emotion=soul_engine.profile(SG).baselines.model_copy(deep=True), episodic=[], web_evidence=[],
        working_summary="正在商量数据库迁移。" * 30, recent_history=[], current_user_message="继续", identity_mode="self",
        resident_profile=ResidentProfile(facts=[], candidate_count=0, tool_capable=True),
        diaries=[PromptDiary(diary_id="d1", body_ja="今日は大切な話をした。" * 10, relative_time="昨日")],
        earlier_talks=[
            RetrievedMemory(id=-index, kind="episodic", content=f"2026-04-{index:02d} 10:00「第{index}次闲聊」", score=0.0)
            for index in range(1, 14)
        ] if listed else [],
    )


async def test_the_list_of_conversations_gives_way_before_anything_else():
    roomy = PromptCompiler(input_budget=50_000)
    size = roomy.token_counter(roomy.compile_with_report(_long_talk(listed=False)).text)
    tight = PromptCompiler(input_budget=size + 60)
    compiled = tight.compile_with_report(_long_talk(listed=True))
    assert "正在商量数据库迁移" in compiled.text and compiled.diary_ids == ("d1",)
    assert "第13次闲聊" not in compiled.text
    assert compiled.can_look_back
    assert "第13次闲聊" in roomy.compile_with_report(_long_talk(listed=True)).text


async def _job(owner, conversation, message, settle):
    """Run the background job for one message; returns the plans it was shown."""
    shown = []

    async def completion(**kwargs):
        shown.extend(kwargs.get("open_plans") or [])
        return {"observations": [], "settled_plans": settle(shown)}

    job = await jobs.enqueue_memory_job(
        session_id=owner, worldline=SG, conversation_id=conversation, identity_mode="self",
        source_message_id=message, provider_id="deepseek", model_id="m",
    )
    assert (await jobs.process_memory_job(job_id=job["job_id"], memory_completion=completion))["state"] == "completed"
    return shown


async def test_a_plan_called_off_before_its_day_is_never_brought_up(monkeypatch):
    owner = f"o-{uuid4()}"
    dentist = await _plan(owner, -2, "拔牙")
    await _plan(owner, -5, "搬家")
    prompt, _ = await _first_request(owner, monkeypatch, "今天好冷")
    assert dentist in prompt
    conversation, ids = await _talk(owner, ("后天的拔牙取消了", "そう。", "这样。"), at=datetime.now(timezone.utc))
    shown = await _job(owner, conversation, ids[0], lambda plans: [
        plan["plan_index"] for plan in plans if plan["text"] == dentist])
    assert [plan["upcoming"] for plan in shown] == [True, True]
    prompt, _ = await _first_request(owner, monkeypatch, "今天好冷")
    assert dentist not in prompt and "搬家" in prompt


@pytest.mark.usefixtures("asks_how_it_went")
async def test_she_is_not_asked_to_follow_up_where_her_question_would_go_unnoticed(monkeypatch):
    """Past a file, what she says never reaches the job that closes a plan: she would ask again for a week."""
    owner = f"o-{uuid4()}"
    plan = await _plan(owner, 1)
    conversation, ids = await _talk(owner, ("看看这份PDF", "見たわ。", "看过了。"), at=datetime.now(timezone.utc))
    prompt, _ = await _first_request(owner, monkeypatch, "今天好累", conversation=conversation)
    assert plan in prompt and FOLLOW_UP_RULE in prompt
    await _attach(owner, conversation, ids[0])
    prompt, _ = await _first_request(owner, monkeypatch, "今天好累", conversation=conversation)
    assert plan not in prompt and FOLLOW_UP_RULE not in prompt
    prompt, _ = await _first_request(owner, monkeypatch, "今天好累")  # another conversation still asks
    assert plan in prompt


@pytest.mark.usefixtures("asks_how_it_went")
async def test_two_plans_of_one_day_are_not_asked_about_together(monkeypatch):
    owner = f"o-{uuid4()}"
    checkup, repair = await _plan(owner, 1, "医院体检"), await _plan(owner, 1, "修自行车")
    prompt, _ = await _first_request(owner, monkeypatch, "医院体检报告还没出")
    assert checkup in prompt and repair not in prompt


async def test_her_gate_text_is_never_said_aloud():
    assert exposes_prompt(FOLLOW_UP_RULE)


@pytest.mark.usefixtures("asks_how_it_went")
@pytest.mark.parametrize("turn", ["with a file", "again"])
async def test_a_reply_with_a_file_or_asked_for_again_brings_up_no_plan(turn):
    from app.services.prompt_compiler import compile_for_session
    from tests.test_memory_v11_resident_turn import _processor_session

    owner = f"o-{uuid4()}"
    plan = await _plan(owner, 1)
    session = await _processor_session(owner, provider_id="deepseek", model="deepseek-v4-flash")
    await compile_for_session(session, "晚上好")
    assert plan in session.turn_compiled_prompt.fresh_text
    if turn == "again":
        session.turn = SimpleNamespace(replacement=SimpleNamespace(reply_id=1, user_id=1))
        prompt = await compile_for_session(session, "晚上好")
    else:
        prompt = await compile_for_session(session, "晚上好", with_files=True)
    assert plan not in prompt + session.turn_compiled_prompt.fresh_text
