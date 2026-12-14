"""A changed provider or key gets a compression attempt at once; the same one keeps backing off."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from app import config, models
from app.db import init_db, reset_initialization_cache
from app.services.conversation_slots import refresh_cache, registry
from app.services.conversations import conversation_service
from app.services.provider_registry import ProviderCapabilities, ProviderSnapshot, ProviderTask
from app.services.turn_pipeline.history_compression import schedule_history_compression
from app.services.turn_pipeline.session_state import SessionState

SG = "steins_gate"


@pytest.fixture
async def store(tmp_path, monkeypatch):
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "HISTORY_COMPRESS_THRESHOLD", 3)
    monkeypatch.setattr(config, "HISTORY_RAW_KEEP_MESSAGES", 4)
    reset_initialization_cache()
    registry.clear()
    await init_db()
    yield
    registry.clear()
    reset_initialization_cache()


class _FailingCompressor:
    def __init__(self):
        self.calls = 0

    async def compress_history(self, history, old_summary="", **kwargs):
        self.calls += 1
        return ""


def _provider(provider_id: str, adapter) -> ProviderSnapshot:
    return ProviderSnapshot(
        provider_id=provider_id,
        model_id="test-compression",
        capabilities=ProviderCapabilities(tasks=frozenset({ProviderTask.COMPRESSION})),
        adapter=adapter,
    )


async def _turn(owner: str, conversation_id: str, state: SessionState, provider: ProviderSnapshot, index: int):
    await models.save_message(owner, "user", f"質問{index}", SG, conversation_id=conversation_id)
    await models.save_message(owner, "assistant", f"[EMO:neutral] 答え{index}。", SG, conversation_id=conversation_id)
    slot = registry.slot(SG, owner, conversation_id)
    await schedule_history_compression(slot, provider, state)
    if state.background_tasks:
        await asyncio.wait_for(asyncio.gather(*list(state.background_tasks)), 5)


@pytest.mark.parametrize("change", ["provider", "key", "unchanged"])
async def test_changed_credential_retries_compression_at_once(store, change):
    owner = f"credential-backoff-{uuid4()}"
    conversation_id = str((await conversation_service.create(owner, SG))["id"])
    await refresh_cache(SG, owner, conversation_id)
    for index in range(4):
        await models.save_message(owner, "user", f"前置き{index}", SG, conversation_id=conversation_id)
        await models.save_message(owner, "assistant", f"[EMO:neutral] 前置き{index}。", SG,
                                  conversation_id=conversation_id)
    compressor = _FailingCompressor()
    state = SessionState(owner)
    state.api_key = "test-provider-credential"
    await _turn(owner, conversation_id, state, _provider("test", compressor), 1)
    assert compressor.calls == 1

    provider = _provider("other" if change == "provider" else "test", compressor)
    if change == "key":
        state.api_key = "changed-test-credential"
    await _turn(owner, conversation_id, state, provider, 2)
    assert compressor.calls == (1 if change == "unchanged" else 2)
