"""Audit #11: history compression backs off after consecutive failures.

A failed compression used to be re-requested on every following turn. Now
each consecutive failure doubles the number of eligible turns skipped before
the next request (capped), a success resets the backoff, and while backing
off the cached prompt window is still bounded. The backoff belongs to the
conversation, so it is shared by every connection that writes to it.
"""

from __future__ import annotations

import asyncio
import logging
from uuid import uuid4

import pytest

from app import config, models
from app.db import init_db, reset_initialization_cache
from app.routers.chat_ws import SessionState
from app.services.conversation_slots import ContentCache, refresh_cache, registry
from app.services.conversations import conversation_service
from app.services.provider_registry import (
    ProviderCapabilities,
    ProviderSnapshot,
    ProviderTask,
)
from app.services.turn_pipeline.history_compression import (
    compress_and_update_history,
    schedule_history_compression,
)

SG = "steins_gate"
GOOD_SUMMARY = "比較中、候補Bの確認待ち"


@pytest.fixture
async def isolated_store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    registry.clear()
    await init_db()
    yield tmp_path
    registry.clear()
    reset_initialization_cache()


def _history(pairs: int) -> list[dict]:
    rows = []
    for index in range(pairs):
        rows.append({"role": "user", "content": f"質問{index}", "id": None})
        rows.append({"role": "assistant", "content": f"[EMO:neutral] 答え{index}よ。", "id": None})
    return rows


async def _new_conversation(prefix: str) -> tuple[str, str]:
    owner = f"{prefix}-{uuid4()}"
    selected = await conversation_service.create_and_select(
        owner, SG, provider_id="deepseek", model_id="deepseek-v4-flash", identity_mode="self",
    )
    return owner, str(selected["id"])


async def _cached(prefix: str, history: list[dict]):
    owner, conversation_id = await _new_conversation(prefix)
    slot = registry.slot(SG, owner, conversation_id)
    epoch = await models.get_conversation_content_epoch(owner, SG, conversation_id)
    cache = ContentCache(epoch, history, "")
    registry.use_cache(slot, cache)
    return slot, cache


def _snapshot(adapter) -> ProviderSnapshot:
    return ProviderSnapshot(
        provider_id="test",
        model_id="test-compression",
        capabilities=ProviderCapabilities(tasks=frozenset({ProviderTask.COMPRESSION})),
        adapter=adapter,
    )


class _ScriptedCompressor:
    """compress_history that plays back results: str returns it, Exception raises."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    async def compress_history(self, history, old_summary="", **kwargs):
        self.calls += 1
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, BaseException):
            raise result
        return result


async def _compress_once(slot, cache, adapter) -> None:
    cache.compressing = True
    await compress_and_update_history(
        slot, cache, _snapshot(adapter), api_key="test-provider-credential", identity_mode="self",
    )


# ---------------------------------------------------------------------------
# compress_and_update_history feeds exponential backoff (doubling & capped)
# ---------------------------------------------------------------------------


async def test_failures_grow_backoff_to_cap_and_success_resets_it(isolated_store, caplog):
    slot, cache = await _cached("backoff-direct", _history(25))
    adapter = _ScriptedCompressor(
        "",
        RuntimeError("provider down"),
        "",
        "",
        "",
        "",
        GOOD_SUMMARY,
    )

    with caplog.at_level(logging.WARNING):
        expected_schedule = [(1, 1), (2, 2), (3, 4), (4, 8), (5, 16), (6, 16)]
        for expected in expected_schedule:
            await _compress_once(slot, cache, adapter)
            assert (cache.compression_failures, cache.compression_skip_turns) == expected
        assert len(cache.history) == 50, "failed compression never trims"

    warnings = [r.getMessage() for r in caplog.records if "consecutive failure" in r.getMessage()]
    assert len(warnings) == 6
    assert all("provider down" not in message for message in warnings)

    await _compress_once(slot, cache, adapter)  # success
    assert (cache.compression_failures, cache.compression_skip_turns) == (0, 0)
    assert cache.memory_summary == GOOD_SUMMARY
    assert cache.compressing is False
    assert adapter.calls == 7
    assert cache.history == _history(25)[-36:]


async def test_replaced_cache_skips_the_request_and_leaves_backoff(isolated_store):
    slot, cache = await _cached("backoff-stale", _history(25))
    cache.compression_failures, cache.compression_skip_turns = 2, 0
    adapter = _ScriptedCompressor(GOOD_SUMMARY)
    slot.cache = None  # erased or reloaded before the request
    await _compress_once(slot, cache, adapter)
    assert adapter.calls == 0
    assert (cache.compression_failures, cache.compression_skip_turns) == (2, 0)


# ---------------------------------------------------------------------------
# Turns: requests are spaced out, the cache is capped, success resets
# ---------------------------------------------------------------------------


async def test_turns_back_off_after_failures_cap_history_and_resume_after_success(
    isolated_store, monkeypatch, caplog
):
    monkeypatch.setattr(config, "HISTORY_COMPRESS_THRESHOLD", 3)  # trigger = 8 rows
    monkeypatch.setattr(config, "HISTORY_RAW_KEEP_MESSAGES", 6)

    outcomes = {"result": ""}  # "" = provider gave no working context (failure)
    requested_on: list[int] = []
    current_turn = {"n": 0}

    class Compressor:
        async def compress_history(self, history, old_summary="", **kwargs):
            requested_on.append(current_turn["n"])
            return outcomes["result"]

    owner, conversation_id = await _new_conversation("backoff-turns")
    for row in _history(3):
        await models.save_message(owner, row["role"], row["content"], SG, conversation_id=conversation_id)
    slot = await refresh_cache(SG, owner, conversation_id)
    state = SessionState(owner)
    state.api_key = "test-provider-credential"
    state.identity_mode = "self"
    provider = _snapshot(Compressor())
    lengths = []
    with caplog.at_level(logging.WARNING):
        for turn in range(1, 13):
            current_turn["n"] = turn
            if turn == 7:
                outcomes["result"] = GOOD_SUMMARY  # provider recovers
            await models.save_message(owner, "user", f"質問です{turn}", SG, conversation_id=conversation_id)
            await models.save_message(
                owner, "assistant", f"[EMO:neutral] 答えです{turn}。", SG, conversation_id=conversation_id,
            )
            await schedule_history_compression(slot, provider, state)
            if state.background_tasks:
                await asyncio.wait_for(asyncio.gather(*list(state.background_tasks)), 5)
            lengths.append(len(slot.cache.history))

    # Failures on turns 1, 3, 6 back off 1, 2, then 4 eligible turns; the
    # recovered provider is retried on turn 11 and, with the backoff reset,
    # the very next eligible turn (12) compresses again.
    assert requested_on == [1, 3, 6, 11, 12]
    assert (slot.cache.compression_failures, slot.cache.compression_skip_turns) == (0, 0)
    assert slot.cache.memory_summary == GOOD_SUMMARY
    assert await models.get_latest_summary(owner, worldline=SG, conversation_id=conversation_id) == GOOD_SUMMARY
    # Turn 7 exceeded 2 * trigger (20 > 16) while backing off -> trimmed to 8.
    assert lengths[6] == 8
    assert max(lengths) <= 18
    assert any("dropped" in r.getMessage() and "oldest" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# Conversation content changed while the request was in flight
# ---------------------------------------------------------------------------


def _drop_cache(slot) -> None:
    slot.cache = None


def _advance_content_epoch(slot) -> None:
    registry.set_content_epoch(*slot.key, (slot.content_epoch or 0) + 1)


def _seal(slot) -> None:
    slot.seals.add("checking:late-outcome")


class _ChangesConversationMidRequest:
    """compress_history that changes the conversation before its result arrives."""

    def __init__(self, slot, change, outcome: str):
        self.slot = slot
        self.change = change
        self.outcome = outcome
        self.calls = 0

    async def compress_history(self, history, old_summary="", **kwargs):
        self.calls += 1
        await asyncio.sleep(0)
        self.change(self.slot)
        if self.outcome == "error":
            raise RuntimeError("late provider failure")
        return GOOD_SUMMARY if self.outcome == "success" else ""


async def test_late_outcome_after_conversation_changed_leaves_backoff(isolated_store):
    for change in (_drop_cache, _advance_content_epoch, _seal):
        for outcome in ("empty", "error", "success"):
            slot, cache = await _cached("backoff-late", _history(25))
            cache.compression_failures, cache.compression_skip_turns = 2, 0
            adapter = _ChangesConversationMidRequest(slot, change, outcome)

            await _compress_once(slot, cache, adapter)

            assert adapter.calls == 1, "the request was issued against a valid snapshot"
            # A late failure must not count, a late (rejected) success must not reset.
            assert (cache.compression_failures, cache.compression_skip_turns) == (2, 0)
            assert cache.compressing is False
            assert len(cache.history) == 50, "a late result never trims"
            assert cache.memory_summary != GOOD_SUMMARY


# ---------------------------------------------------------------------------
# Compression errors are logged by type only (PR #10 review, item 3)
# ---------------------------------------------------------------------------

PRIVATE_TEXT = "ユーザーの秘密メモ-7f3a"


async def test_compression_error_is_logged_without_its_message(isolated_store, caplog, capsys):
    slot, cache = await _cached("backoff-redact", _history(25))
    adapter = _ScriptedCompressor(RuntimeError(f"upstream echoed: {PRIVATE_TEXT}"))

    with caplog.at_level(logging.DEBUG):
        await _compress_once(slot, cache, adapter)

    assert adapter.calls == 1
    assert (cache.compression_failures, cache.compression_skip_turns) == (1, 1)
    assert any(
        r.getMessage().endswith("compression failed (RuntimeError)") for r in caplog.records
    )
    assert PRIVATE_TEXT not in caplog.text
    captured = capsys.readouterr()
    assert PRIVATE_TEXT not in captured.out
    assert PRIVATE_TEXT not in captured.err
