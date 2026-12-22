import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app import main, models
from app.routers import chat_ws
from app.services import chat_sessions
from app.services.chat_turn_queue import Box, ChatTurn
from app.services.conversation_slots import registry
from app.services.conversations import conversation_service
from app.services.memory import memory_service
import app.services.memory_v11.jobs as jobs
from foreground_gates import create_selected
from app import config
from app.services.turn_pipeline.session_state import ChatSession, SessionState


def _attach_background_task(session: ChatSession, coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    session.background_tasks.add(task)
    task.add_done_callback(session.background_tasks.discard)
    return task


def _attach_turn(session: ChatSession, coro, conversation_id: str) -> ChatTurn:
    turn = ChatTurn(str(uuid4()), "owner", session.worldline, "okabe", conversation_id, "", asyncio.Queue(), queued=False)
    turn.state = SessionState(session.session_id)
    turn.entry = registry.register(turn.worldline, session.session_id, conversation_id, "turn", turn.owner)
    turn.task = asyncio.create_task(coro)
    turn.entry.attach(turn.task)
    session.turn_queue.lanes[Box(turn.worldline, turn.identity_mode)] = [turn]
    return turn


def _install_fast_shutdown_clock(monkeypatch):
    """Compress close_chat_sessions' 1s wall-clock grace while recording requested timeouts."""
    loop = asyncio.get_running_loop()
    real_time = loop.time
    real_wait = asyncio.wait
    state = {"offset": 0.0, "timeouts": []}

    monkeypatch.setattr(loop, "time", lambda: real_time() + state["offset"])

    async def fast_wait(fs, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        state["timeouts"].append(timeout)
        if timeout is None or timeout <= 0.03:
            return await real_wait(fs, timeout=timeout, return_when=return_when)
        done, pending = await real_wait(fs, timeout=0.02, return_when=return_when)
        if pending:
            # Leave a tiny real margin (20ms) for the subsequent cancellation/stream drain wait.
            state["offset"] += max(0.0, timeout - 0.02)
        return done, pending

    monkeypatch.setattr(asyncio, "wait", fast_wait)
    return state


async def test_lifespan_drains_all_sessions_before_closing_services(monkeypatch):
    monkeypatch.setattr(chat_sessions, "sessions", {})
    stopped = []
    original_stop = jobs.stop_background_worker

    async def stop_worker():
        stopped.append("worker")
        await original_stop()

    monkeypatch.setattr(jobs, "stop_background_worker", stop_worker)
    for service in (conversation_service, memory_service):
        original = type(service).close

        async def close(self, _original=original):
            stopped.append(type(self).__name__)
            await _original(self)

        monkeypatch.setattr(type(service), "close", close)
    tasks = []
    sessions = []
    try:
        async with main.lifespan(main.app):
            for _ in range(2):
                session = ChatSession(str(uuid4()))
                selected = await create_selected(
                    session.session_id,
                    session.worldline,
                    provider_id="deepseek",
                    model_id=config.DEEPSEEK_MODEL,
                )
                sessions.append((session, selected["id"]))
                chat_sessions.sessions[session.session_id] = session

                async def save_after_cancel(current=session, conversation_id=selected["id"]):
                    try:
                        await asyncio.Event().wait()
                    finally:
                        async def persist():
                            await asyncio.sleep(0.01)
                            assert stopped == [], "services stopped before the pending DB write"
                            await models.save_message(
                                current.session_id,
                                "assistant",
                                "途中で止まった",
                                worldline=current.worldline,
                                conversation_id=conversation_id,
                            )

                        tasks.append(_attach_background_task(current, persist()))

                tasks.append(_attach_turn(session, save_after_cancel(), selected["id"]).task)
                await asyncio.sleep(0)
        assert all(task.done() for task in tasks)
        for session, conversation_id in sessions:
            rows = await models.get_recent_messages(
                session.session_id,
                worldline=session.worldline,
                conversation_id=conversation_id,
            )
            assert [row["content"] for row in rows] == ["途中で止まった"]
        assert stopped[0] == "worker"
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("active_cleanup_delay", [0.0, 0.2])
async def test_shutdown_has_one_global_grace_and_cancels_timed_out_tasks(
    monkeypatch, active_cleanup_delay
):
    monkeypatch.setattr(chat_sessions, "sessions", {})
    clock = _install_fast_shutdown_clock(monkeypatch)
    tasks = []
    streams = []
    cancelled = []

    async def blocked(index):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(index)

    async def active_turn():
        try:
            await asyncio.Event().wait()
        finally:
            clock["offset"] += active_cleanup_delay
            await asyncio.sleep(0)

    async def finished_turn():
        return None

    turns = []
    for index in range(3):
        session = ChatSession(str(uuid4()))
        chat_sessions.sessions[session.session_id] = session
        tasks.append(_attach_background_task(session, blocked(index)))
        stream = AsyncMock()
        turns.append(_attach_turn(session, active_turn() if index == 2 else finished_turn(), str(uuid4())))
        turns[-1].state.active_streams.add(stream)
        streams.append(stream)

    tasks.append(turns[-1].task)
    await asyncio.sleep(0)
    try:
        await asyncio.wait_for(chat_sessions.close_chat_sessions(), 5.0)
        # Active wait + single shared background grace across all 3 sessions (never 3x 1.0s).
        bg_wait = clock["timeouts"][1]
        assert bg_wait <= 1.01 - active_cleanup_delay + 0.05
        assert sorted(cancelled) == [0, 1, 2]
        assert all(task.cancelled() for task in tasks)
        for stream in streams:
            stream.aclose.assert_awaited_once()
        assert all(not turn.state.active_streams for turn in turns)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.timeout(3)
async def test_shutdown_does_not_wait_forever_for_cancellation_cleanup(monkeypatch):
    session = ChatSession(str(uuid4()))
    monkeypatch.setattr(chat_sessions, "sessions", {session.session_id: session})
    _install_fast_shutdown_clock(monkeypatch)
    release = asyncio.Event()

    async def slow_cancel():
        try:
            await asyncio.Event().wait()
        finally:
            await release.wait()

    task = _attach_background_task(session, slow_cancel())
    await asyncio.sleep(0)
    try:
        await asyncio.wait_for(chat_sessions.close_chat_sessions(), 5.0)
        assert task.cancelling()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
