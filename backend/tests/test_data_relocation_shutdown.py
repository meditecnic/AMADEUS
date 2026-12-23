"""Cancellation must reach ASGI handlers; relocation waits for actual thread work."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from pipeline_patch import patch_pipeline
from app.services.provider_runtime import deepseek_service
from app import main, models
from app.routers import chat_ws
from app.services import chat_sessions
from app.services import data_relocation
from app.services.conversations import conversation_service
from app.services.memory_v11 import jobs


@pytest.fixture
def fake_providers(monkeypatch):
    async def fast_reply(**kwargs):
        yield {"content": "[EMO:neutral] 今日はいい天気ですね。", "tool_calls": None}

    monkeypatch.setattr(type(deepseek_service), "get_chat_stream", staticmethod(fast_reply))
    monkeypatch.setattr(
        type(deepseek_service), "translate_to_zh",
        AsyncMock(return_value="今天天气很好。"),
    )
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value="TEST"))
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", Mock())
    monkeypatch.setattr(jobs, "enqueue_memory_job", AsyncMock())


@pytest.mark.timeout(8)
async def test_lifespan_shutdown_cancels_open_chat_and_slow_turn(monkeypatch, fake_providers):
    monkeypatch.setattr(chat_sessions, 'sessions', {})
    before = asyncio.all_tasks()
    slow_started, stream_closed = asyncio.Event(), asyncio.Event()
    handler_cancelled, handler_finished = asyncio.Event(), asyncio.Event()
    handler_tasks = []
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    session_id = str(uuid4())
    connection = None

    async def slow_reply(**kwargs):
        try:
            slow_started.set()
            await asyncio.Event().wait()
            yield {}  # Keep this a streaming provider without producing a reply.
        finally:
            stream_closed.set()

    monkeypatch.setitem(vars(deepseek_service), 'get_chat_stream', slow_reply)

    async def handler(scope, receive, send):
        handler_tasks.append(asyncio.current_task())
        try:
            await chat_ws.router(scope, receive, send)
        except asyncio.CancelledError:
            handler_cancelled.set()
            raise
        finally:
            handler_finished.set()

    async def frame():
        while True:
            message = await asyncio.wait_for(outgoing.get(), 2)
            if message['type'] == 'websocket.send':
                return json.loads(message['text'])

    async def send_frame(payload):
        await incoming.put({'type': 'websocket.receive', 'text': json.dumps(payload)})

    scope = {'type': 'websocket', 'path': '/ws/chat', 'scheme': 'ws', 'root_path': '',
             'query_string': f'session_id={session_id}'.encode('ascii'),
             'headers': [(b'host', b'localhost'), (b'origin', b'http://localhost:1420')],
             'subprotocols': [], 'server': ('localhost', 80), 'client': ('127.0.0.1', 1), 'app': main.app}
    try:
        async with main.lifespan(main.app):
            await incoming.put({'type': 'websocket.connect'})
            connection = asyncio.create_task(data_relocation.RelocationMiddleware(handler)(
                scope, incoming.get, outgoing.put))
            assert (await asyncio.wait_for(outgoing.get(), 2))['type'] == 'websocket.accept'
            await send_frame({'type': 'auth', 'client': 'desktop',
                              'conversation_mode': 'draft', 'enable_tts': False})
            assert (await frame())['type'] == 'session.ready'
            await send_frame({'type': 'chat.send', 'content': 'hello'})
            await asyncio.wait_for(slow_started.wait(), 2)
            session = chat_sessions.sessions[session_id]
            turn = session.turn_queue.active()
            assert turn is not None and turn.state.is_busy
            # Server shutdown cancels the still-open connection before exiting lifespan.
            shutdown_started = asyncio.get_running_loop().time()
            connection.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(connection, 2)
        assert asyncio.get_running_loop().time() - shutdown_started < 3
        assert handler_cancelled.is_set() and handler_finished.is_set()
        assert handler_tasks == [connection]
        assert stream_closed.is_set()
        assert turn.task.done() and not turn.state.is_busy
        assert not turn.state.active_streams and turn.state.active_segment_pipeline is None
        assert not session.turn_queue.turns()
        await asyncio.wait_for(data_relocation.drain(asyncio.current_task()), 1)
        assert not (asyncio.all_tasks() - before), 'shutdown left background tasks alive'
        rows = await models.get_session_messages(
            session_id, worldline=session.worldline, conversation_id=session.conversation_id)
        assert rows[-1]['role'] == 'assistant' and rows[-1]['ending'] == {'reason': 'interrupted'}
    finally:
        # Also clean a deliberately reintroduced shielding bug during mutation checks.
        remaining = [task for task in {connection, *handler_tasks} if task is not None and not task.done()]
        for task in remaining:
            task.cancel()
        if remaining:
            await asyncio.gather(*remaining, return_exceptions=True)
