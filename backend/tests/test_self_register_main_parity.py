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
    "steins_gate/self/6/prompt": "2d413f438dc5974a585e4ef5ee0eaf254e64e909810e107572e7aff75b56f9a0",
    "steins_gate/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/6/prompt": "1b4ca84ba7d46e4bc94fcc62e2e0dcb541630e0649d2cd7924054d122b21d606",
    "steins_gate/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/1/prompt": "853e7944e9cd7fd06e982678a6a386da3c8c91c2fa6aabb48fc01256ff32b3a7",
    "steins_gate/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/self/legacy": "3cfe008bca79b302bd7d4e9f5a0c46228fe566e80b640f3a7ef9cfdb97b63563",
    "steins_gate/okabe/legacy": "8c78fdf8256bf6e564d20027bfd992ca8bafe43dcb17657eb4127a3cb6c9c1de",
    "beta/self/6/prompt": "b2d45ccb0f1a77253d5c3913ac1494cc2b26f169a64a26a3ec2bb3a1280a05e3",
    "beta/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/6/prompt": "b0975179693604ac64414bdd9fb5df8112054466b1915be0f6a655ca2f6a7728",
    "beta/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/1/prompt": "49aa9e6e83cf9eb600e2a89c61418564421a6a2ec229820c9fb42a2a53ac0d93",
    "beta/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/self/legacy": "bc00bd689c6584a0f8208c9027f14f7e765d7bb6c3c0108347fbc80534b1d82c",
    "beta/okabe/legacy": "eb3b90fc5ec68d28e1c947ab5f71a822f0f78880eca797bad56a7c7e015c36fd",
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
