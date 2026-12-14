"""In-flight generated summaries must not cross conversation erasure."""
import asyncio
from uuid import uuid4

import pytest

from app import models
from app.services.turn_pipeline.session_state import SessionState
from app.services.conversation_slots import ContentCache, registry
from app.services.turn_pipeline.history_compression import compress_and_update_history
from app.services.conversations import conversation_service
from test_working_summary import isolated_store, _HISTORY, _compress_snapshot, _raw_summary_rows
from foreground_gates import create_selected


@pytest.mark.asyncio
async def test_processor_rejected_during_erasure_releases_busy_state(isolated_store):
    from app.services.turn_pipeline.processor import processor_loop
    session = SessionState('erasing-turn')
    session.erasure_pending = True
    session.is_busy = True
    queue = asyncio.Queue()
    await processor_loop(session, 'rejected input', queue, 0, 0)
    assert session.is_busy is False
    assert session.history == []
    _, event = await queue.get()
    assert event['type'] == 'error'


@pytest.mark.asyncio
async def test_paused_summary_cannot_repopulate_forgotten_conversation(isolated_store):
    owner = f"summary-epoch-{uuid4()}"
    conv = await create_selected(owner, "steins_gate", title="epoch")
    cid = str(conv["id"])
    started, release = asyncio.Event(), asyncio.Event()

    class Adapter:
        async def compress_history(self, **kwargs):
            started.set()
            await release.wait()
            return "候補の確認待ち"

    slot = registry.slot("steins_gate", owner, cid)
    cache = ContentCache(await models.get_conversation_content_epoch(owner, conversation_id=cid), _HISTORY * 7, "")
    registry.use_cache(slot, cache)
    adapter = Adapter()
    task = asyncio.create_task(compress_and_update_history(
        slot, cache, _compress_snapshot(adapter), api_key=None, identity_mode="okabe",
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        await conversation_service.forget(cid, owner, "steins_gate", forget_long_term=False)
        release.set()
        await asyncio.wait_for(task, 5)
        assert await _raw_summary_rows(owner) == []
        assert cache.memory_summary == ""
        assert cache.history == _HISTORY * 7
        # New-generation work remains usable after forgetting.
        epoch = await models.get_conversation_content_epoch(owner, conversation_id=cid)
        assert await models.save_memory_summary(owner, "新しい確認待ち", conversation_id=cid, expected_epoch=epoch)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        registry.clear()
