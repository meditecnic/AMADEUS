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
    "steins_gate/self/6/prompt": "1fedbe97dbd82fd9631329e9df8216337c223be923115122ce06116be22c7695",
    "steins_gate/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/6/prompt": "50a02cee79722a5f685fad6857e8f9fad8de9f3c887f8f9e1f2f866703c9f27c",
    "steins_gate/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/1/prompt": "14b9bb8d9ba918a5c91885473589948fa045d03862b2585dac8cd28b62f426b1",
    "steins_gate/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/self/legacy": "9a75c5dd77a90855a6a3b5aa2adfd378e48cb1014bad7b28eb3054473a27893a",
    "steins_gate/okabe/legacy": "86a4463771385061ee88fcef9bf452733133a90dcea754d37e1ea10a3424f4e1",
    "beta/self/6/prompt": "ca00981a301e9160229794f4fe599d2a6dc07d8093a51df21c3433cc316f837e",
    "beta/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/6/prompt": "50ce6b7711e7b4df240fbd1e819a8d6dc5c1099ca768db965d93e2232c36d900",
    "beta/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/1/prompt": "d60ff80fff4d0f02aedc585120e4f8c53bcf98c500b88df321e63f874cd539cb",
    "beta/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/self/legacy": "96e3c9a4c33d0fbb3553c1dfb60c3a8e143199440a113a8951347ee5582ed10a",
    "beta/okabe/legacy": "dc25a3d2611c56a02cbe44e5d7ac54f419ebd5d6a9cdfdd72bddaa86f58ed20d",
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
