"""[503]/[508] The self-initial register wording stays out of every other prompt.

U signed the new self narration for the self conversation prompt while the
familiarity tier is still "initial". Every other prompt that renders the
narration (self from the familiar tier on, okabe, and the legacy session
prompt) must stay byte-identical to main 19464f1. The digests below were
captured on main 19464f1 by running this module with the same inputs; the
tail digests were recaptured in [565], whose reply format adds one sentence.
"""
from __future__ import annotations

import hashlib
from datetime import datetime

import pytest

from app.services.turn_pipeline.generation import turn_tail_message
from app.db import init_db, reset_initialization_cache
from app.routers import chat_ws
from app.security.prompt import SYSTEM_PROMPT_BASE, get_rendered_system_prompt
from app.services.prompt_compiler import compile_for_session

WORLDLINES = ("steins_gate", "beta")
NOW = datetime.fromisoformat("2026-11-17T21:40:00+09:00")
CURRENT = "最近の実験の進め方、どう思いますか？"
SIGNED_SELF_INITIAL = "自分の判断だけで常体へ崩しません"

MAIN_19464F1 = {
    "steins_gate/self/6/prompt": "8b0f6d7de01c10c87ede4e27722391a360b0bf9ee90ddfcce94ea9031b47df72",
    "steins_gate/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/6/prompt": "9b33291f544c3f0d318c106070d12d7d082505d82c3e0c128b80c24115ef20af",
    "steins_gate/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/1/prompt": "ee74feaf90352597ba40e345edb5ea890c1788529568977e26c82e65e159dac6",
    "steins_gate/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/self/legacy": "fd6cf3f8e0c9eb3af4e1275ecc5a10ba19ab01b6c4f3dcd69908f951d4cb96cc",
    "steins_gate/okabe/legacy": "6d05a3d218627187ae873d72a7db92babef9e89329cf02e742b9be8524633f3b",
    "beta/self/6/prompt": "b432ee53f8de4434ef263896646f81c93812e93c03ebd851a491708d75b93888",
    "beta/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/6/prompt": "18632d541a15b1b3440b6d74419b444031e55188e5e6a623b7d79eeb2170ad53",
    "beta/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/1/prompt": "27b5b1c03af629e667595431ac45f8be3d66d6a8f29f430a1a36e6b76b190485",
    "beta/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/self/legacy": "c5eeb04415774f7559b10ac36b62db6397857d01373d308cdd13ca448ba509e2",
    "beta/okabe/legacy": "7b9a813cedc4b8b89660df558b9d4e2b757fc8d47a982f05e927710049ca830b",
}


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


def _session(worldline: str, identity_mode: str, user_turns: int) -> chat_ws.SessionState:
    session = chat_ws.SessionState(f"parity-{worldline}-{identity_mode}-{user_turns}")
    session.worldline = worldline
    session.identity_mode = identity_mode
    session.self_name = "ミナ"
    session.client_type = "desktop"
    session.turn_now_local = NOW
    history = []
    for turn in range(1, user_turns):
        history += [
            {"role": "user", "content": f"前の質問{turn}です。"},
            {"role": "assistant", "content": f"[EMO:neutral] 前の返事{turn}です。"},
        ]
    session.history = [*history, {"role": "user", "content": CURRENT}]
    return session


async def _turn_prompts(worldline: str, identity_mode: str, user_turns: int) -> dict[str, str]:
    session = _session(worldline, identity_mode, user_turns)
    prompt = await compile_for_session(session, CURRENT)
    tail = turn_tail_message(session, session.history)["content"]
    return {"prompt": prompt, "tail": tail}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize("worldline", WORLDLINES)
async def test_self_familiar_okabe_and_legacy_prompts_match_main(isolated_store, worldline):
    rendered = {}
    # Six user turns move self to the familiar tier; okabe has a single register.
    for mode, user_turns in (("self", 6), ("okabe", 6), ("okabe", 1)):
        for part, text in (await _turn_prompts(worldline, mode, user_turns)).items():
            rendered[f"{worldline}/{mode}/{user_turns}/{part}"] = text
    for mode in ("self", "okabe"):
        rendered[f"{worldline}/{mode}/legacy"] = get_rendered_system_prompt(
            SYSTEM_PROMPT_BASE, worldline, "desktop", identity_mode=mode,
        )

    assert "自然な友人の口調で話す。" in rendered[f"{worldline}/self/6/prompt"]
    assert {name: _digest(text) for name, text in rendered.items()} == {
        name: digest for name, digest in MAIN_19464F1.items() if name.startswith(f"{worldline}/")
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("worldline", WORLDLINES)
async def test_signed_self_wording_reaches_only_the_initial_self_prompt(isolated_store, worldline):
    initial = await _turn_prompts(worldline, "self", 1)
    familiar = await _turn_prompts(worldline, "self", 6)
    assert "対等な「です・ます」で話す。" in initial["prompt"]
    assert SIGNED_SELF_INITIAL in initial["prompt"]
    assert SIGNED_SELF_INITIAL not in familiar["prompt"]
    assert "【口調維持】" in initial["tail"]
    assert "【口調維持】" not in familiar["tail"]
