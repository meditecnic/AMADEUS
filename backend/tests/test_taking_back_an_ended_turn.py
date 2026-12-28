"""[757] Once the client has heard that a turn is over, its line can be taken back, whatever the turn still writes."""

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest

from app.services import erasure_runs
from app.services.memory_v11 import jobs
from app.services.memory_v11.jobs import enqueue_memory_job
from foreground_gates import WAIT, auth, env, send, switch  # noqa: F401  (env is a fixture)

pytestmark = pytest.mark.timeout(30)
LINE = "取り消す質問"


@pytest.fixture
def noting(env):  # noqa: F811
    """Holds the line's way into the memory queue, the last thing a turn writes."""
    env.client.portal.call(jobs.stop_background_worker)
    env.monkeypatch.setattr(jobs, "enqueue_memory_job", enqueue_memory_job)
    return env.gate(jobs, "enqueue_memory_job")


def take_back(env, cid):  # noqa: F811
    """The last line and everything after it, asked for once."""
    rows = env.client.get(f"/api/conversations/{cid}/messages", params=env.params()).json()
    line = [row["id"] for row in rows if row["role"] == "user"][-1]
    return env.client.post(f"/api/conversations/{cid}/truncate", params=env.params(),
                           json={"from_message_id": line, "expected_last_message_id": rows[-1]["id"]})


def queued_for_memory(env) -> int:  # noqa: F811
    return sum(env.client.get("/api/memory/status", params={**env.params(), "identity_mode": mode}).json()["pending_count"]
               for mode in ("self", "okabe"))


@pytest.mark.parametrize("over", ["answered", "left", "stopped"])
def test_a_line_can_be_taken_back_as_soon_as_its_turn_is_over(env, noting, over):  # noqa: F811
    a, b = env.conv(), env.conv()
    held = env.provider.hold(LINE)
    with ExitStack() as stack, ThreadPoolExecutor() as pool:
        chat = env.chat(stack)
        auth(chat, a)
        turn = send(chat, LINE)["task_id"]
        assert held.started.wait(WAIT)
        if over == "stopped":
            chat.send({"type": "turn.cancel"})
        else:
            if over == "left":
                switch(chat, b)
                chat.expect("conversation.switched", conversation_id=b)
            held.finish.set()
        chat.expect("turn.completed" if over == "answered" else "turn.history_saved", turn_id=turn)
        noting.wait()
        asked = pool.submit(take_back, env, a)
        with pytest.raises(TimeoutError):
            asked.result(0.3)  # Neither refused nor done before the line is noted.
        noting.open()
        answer = asked.result(WAIT)
        assert answer.status_code == 200, answer.text
        assert env.history(a) == [] and queued_for_memory(env) == 0
        assert [f["type"] for f in chat.drain() if f.get("turn_id") == turn] == []
        if over == "left":
            switch(chat, a)
            chat.expect("conversation.switched", conversation_id=a)
        chat.expect("turn.completed", turn_id=send(chat, "言い直した質問")["task_id"])
    assert [row[1] for row in env.history(a) if row[0] == "user"] == ["言い直した質問"]


def test_a_cut_that_waited_leaves_the_turn_that_came_meanwhile_alone(env, noting):  # noqa: F811
    a = env.conv()
    after = env.provider.hold("その次の質問")
    with ExitStack() as stack, ThreadPoolExecutor() as pool:
        chat = env.chat(stack)
        auth(chat, a)
        chat.expect("turn.completed", turn_id=send(chat, LINE)["task_id"])
        noting.wait()
        late = pool.submit(take_back, env, a)
        time.sleep(0.1)
        turn = send(chat, "その次の質問")["task_id"]
        assert after.started.wait(WAIT)
        noting.open()
        assert late.result(WAIT).json() == {"detail": {"code": "conversation_busy"}}
        assert [text for role, text in env.history(a) if role == "user"] == [LINE, "その次の質問"]
        after.finish.set()
        chat.expect("turn.completed", turn_id=turn)
    assert len(env.history(a)) == 4


def test_a_line_can_be_taken_back_while_the_older_ones_are_being_summed_up(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr("app.config.HISTORY_COMPRESS_TOKENS", 60)
    monkeypatch.setattr("app.config.HISTORY_KEEP_TOKENS", 30)
    a = env.conv()
    subtitle = env.gate(env.provider, "translate_to_zh", skip=2)
    summing_up = env.gate(env.provider, "compress_history")
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        chat.expect("turn.completed", turn_id=send(chat, "前の話。" * 10)["task_id"])
        chat.expect("turn.completed", turn_id=send(chat, LINE)["task_id"])
        subtitle.wait()  # Her last sentence has no Chinese yet, as it mostly is.
        summing_up.wait()
        subtitle.open()
        answer = take_back(env, a)
        assert answer.status_code == 200, answer.text
        assert [text for role, text in env.history(a) if role == "user"] == ["前の話。" * 10]
        chat.expect("turn.completed", turn_id=send(chat, "続きの話。" * 10)["task_id"])
        deadline = time.monotonic() + WAIT
        while not env.provider.summaries:  # What was dropped is made again, without the line.
            assert time.monotonic() < deadline, "the older lines were never summed up"
            time.sleep(0.02)
    assert LINE not in str(env.provider.summaries)


def test_a_wait_that_takes_too_long_is_a_refusal_and_deletes_nothing(env, noting, monkeypatch):  # noqa: F811
    monkeypatch.setattr(erasure_runs, "_ERASURE_WAIT_SECONDS", 0.2)
    a = env.conv()
    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        chat.expect("turn.completed", turn_id=send(chat, LINE)["task_id"])
        noting.wait()
        assert take_back(env, a).json() == {"detail": {"code": "conversation_busy"}}
        assert len(env.history(a)) == 2
        noting.open()
        assert take_back(env, a).status_code == 200
    assert env.history(a) == [] and queued_for_memory(env) == 0
