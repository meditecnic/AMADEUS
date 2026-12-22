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

from app.services.turn_pipeline.model_request import turn_tail_message
from app.db import init_db, reset_initialization_cache
from app.security.prompt import SYSTEM_PROMPT_BASE, get_rendered_system_prompt
from app.services.prompt_compiler import compile_for_session
from app.services.turn_pipeline.session_state import SessionState

WORLDLINES = ("steins_gate", "beta")
NOW = datetime.fromisoformat("2026-11-17T21:40:00+09:00")
CURRENT = "最近の実験の進め方、どう思いますか？"
SIGNED_SELF_INITIAL = "自分の判断だけで常体へ崩しません"

MAIN_19464F1 = {
    "steins_gate/self/6/prompt": "523e56415252a1b0bb2bff2749afface36b0e3b1e7d30dcb53080892556f8aba",
    "steins_gate/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/6/prompt": "4f77aa78feee3113b835fa9aeb71e9c84de2b8b10dda1bf730bfeace15de9cba",
    "steins_gate/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/okabe/1/prompt": "af87cb0d6547e6ebe592f7ba2c08cb527c414f469e31f3a5d0e02da75b08f440",
    "steins_gate/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "steins_gate/self/legacy": "66c82a1eeaf12781eb4a2f40daea619fce39042a1d1bb41dbe0dcf5203550a3f",
    "steins_gate/okabe/legacy": "6496b40747821c35f761fc9a27554ff005ac8575b56f458c5f1ea70e7fbd979e",
    "beta/self/6/prompt": "fa6f8337f18eeccdd058b8c9a19e9208179397cb8a2b1350c801b435b9c0fd73",
    "beta/self/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/6/prompt": "20025534b2e86f73a9921a7471cdad54fec3f6881996074d5bc7a78aeb1e89ea",
    "beta/okabe/6/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/okabe/1/prompt": "2f0068e2c83c2bd899db6cc867570f6b142c266f4fff5e99e4271807c93f3ec1",
    "beta/okabe/1/tail": "1cbb5834c7c15b99a5ce26b8b04e42a9552b4af0676156ec078a0ba646aa0fa5",
    "beta/self/legacy": "d420891e278bd422e19c631ebca8a4eb9fc027e121d84f5714b0dbb54078d01a",
    "beta/okabe/legacy": "55543ddcef93ab244f7e8fca2435c358a20407107284b54bcf3c8b802c7fc6d2",
}


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    await init_db()
    return tmp_path


def _session(worldline: str, identity_mode: str, user_turns: int) -> SessionState:
    session = SessionState(f"parity-{worldline}-{identity_mode}-{user_turns}")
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
