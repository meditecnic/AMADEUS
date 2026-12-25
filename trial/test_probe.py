"""The rehearsal of trial/probe.py, each in a process of its own: it changes httpx and the environment."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parent


def run(tmp_path, played: str = "", answers: tuple[str, ...] = ()):
    code = f"""
import asyncio, sys
sys.path.insert(0, {str(HERE)!r})
import probe
answers = {list(answers)!r}
play = probe.played_openai
def played_openai():
    import chatgpt_server
    server = play()
{played or '    pass'}
probe.played_openai = played_openai
if answers:
    async def ask(question, _played):
        return answers.pop(0)
    probe.ask = ask
args = probe.begin(["--fake", "--notes", {str(tmp_path / 'notes.json')!r}])
sys.exit(asyncio.run(probe.main(args)))
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    text = (tmp_path / "notes.json").read_text(encoding="utf-8")
    return done, json.loads(text), text


def test_the_whole_way_stays_under_its_limit_and_tells_no_secret(tmp_path):
    done, notes, text = run(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    steps = notes["steps"]
    assert steps["工具：namespace"]["ok"] and not steps["工具：裸 function"]["ok"]
    assert steps["工具：裸 function"]["code"] == "subscription_sharing_unsupported_capability"
    assert steps["JSON 和字幕：收完整条再读"] == {"ok": True, "whole": 4, "of": 4}
    assert notes["sent_on_this_computer"]["sent"] == len(notes["requests"]) <= 15
    for secret in ("access-", "refresh-", "oaiapp_", "example.invalid", "chatgpt-"):
        assert secret not in text + done.stdout + done.stderr


@pytest.mark.parametrize(("answers", "sent"), [(("y", "还没"), 0), (("n", "还没"), 1), (("?",), 0)])
def test_before_the_cap_is_set_at_most_one_request_leaves(tmp_path, answers, sent):
    done, notes, _ = run(tmp_path, answers=answers)
    assert done.returncode == 1 and len(notes["requests"]) == sent

    again, notes, _ = run(tmp_path, answers=("n", "还没"))
    assert again.returncode == 1 and len(notes["requests"]) <= 1


def test_an_account_without_the_plan_ends_it_after_one_request(tmp_path):
    done, notes, _ = run(tmp_path, """    server.refusal = lambda _body: (403, {"error": {"code": "subscription_sharing_user_not_eligible", "message": "no"}})""")
    assert done.returncode == 1 and "subscription_sharing_user_not_eligible" in done.stdout
    assert len(notes["requests"]) == 1 and "not_eligible" in notes["requests"][0]["words"]


def test_without_tools_it_stops_there(tmp_path):
    done, notes, _ = run(tmp_path, """    server.refusal = lambda body: (400, {"error": {"code": "no_tools", "message": "no"}}) if body.get("tools") else None""")
    assert done.returncode == 1 and "两种工具写法都不成" in done.stdout
    assert list(notes["steps"])[-1] == "工具：裸 function" and len(notes["requests"]) == 3


def test_a_limit_is_no_answer_and_the_step_comes_again(tmp_path):
    done, notes, _ = run(tmp_path, """    server.refusal = lambda body: (429, {"error": {"code": chatgpt_server.LIMIT, "message": "no"}}) if body.get("text") else None""")
    assert done.returncode == 1 and "plan_limit" in notes["stopped"]
    done, notes, _ = run(tmp_path)
    assert done.returncode == 0 and notes["steps"]["JSON 和字幕：收完整条再读"]["ok"] and "stopped" not in notes
    assert [row["kind"] for row in notes["requests"]].count("工具：namespace") == 2  # Not asked twice.
