import asyncio
from datetime import datetime, timezone
from threading import Event
from unittest.mock import AsyncMock

import pytest

from pipeline_patch import patch_pipeline
from app import models
from app.routers import chat_ws
from app.services import chat_sessions
from app.services import prompt_compiler
from app.services.memory_v11 import diaries
from test_chat_ws_turn_queue import BETA, SG, auth, conv, history, receive, select, shift, submit
from test_chat_ws_turn_queue import chat as chat


@pytest.mark.timeout(20)
def test_background_history_trim_recompiles_its_own_diaries_and_leaves_foreground_prompt(
    chat, monkeypatch
):
    from app.services.memory_v11 import diary_generation

    client, owner, provider, *_ = chat
    a = conv(client, owner, identity_mode="self")
    b = conv(client, owner, BETA, identity_mode="okabe")
    b_prev = conv(client, owner, BETA, identity_mode="okabe")
    first_pass, proceed = Event(), Event()
    compile_scopes = []
    origin, foreground = provider.gate("観測の続きを教えて"), provider.gate("こちらの話を続けよう")

    async def seed():
        # Seed compact history rows so a small request budget trims older_ids[0..1] quickly.
        older_ids = [
            await models.save_message(
                owner,
                "user" if index % 2 == 0 else "assistant",
                "観測記録を確認してから実験する。" * 160,
                conversation_id=a,
            )
            for index in range(6)
        ]
        # Diary covering older_ids[0..1]: excluded before trim (overlaps sent history),
        # automatically included after trim drops older_ids[0..1].
        origin_diary = await diaries.register_diary_window(
            session_id=owner,
            worldline=SG,
            identity_mode="self",
            conversation_id=a,
            first_message_id=older_ids[0],
            last_message_id=older_ids[1],
            due_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
        )
        assert origin_diary
        assert await diaries.commit_diary(
            session_id=owner,
            worldline=SG,
            identity_mode="self",
            diary_id=origin_diary,
            body_ja="裁剪後にも残る赤い手記。",
            body_zh="裁剪后保留的红色手记。",
            verified_phrases=["赤い手記"],
        )

        # Separate beta/okabe diary covering an earlier beta conversation so it is selected
        # for foreground turn b and must remain untouched when origin recompiles.
        beta_old = await models.save_message(
            owner, "user", "以前のβ世界線の会話。", worldline=BETA, conversation_id=b_prev
        )
        fg_diary = await diaries.register_diary_window(
            session_id=owner,
            worldline=BETA,
            identity_mode="okabe",
            conversation_id=b_prev,
            first_message_id=beta_old,
            last_message_id=beta_old,
            due_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
        )
        assert fg_diary
        assert await diaries.commit_diary(
            session_id=owner,
            worldline=BETA,
            identity_mode="okabe",
            diary_id=fg_diary,
            body_ja="前台で使う青い手記。",
            body_zh="前台使用的蓝色手记。",
            verified_phrases=["青い手記"],
        )
        return older_ids

    older_ids = client.portal.call(seed)

    async def pause_after_compile(state, user_message, **kwargs):
        compiled = await prompt_compiler.compile_for_session(state, user_message, **kwargs)
        compile_scopes.append((state.worldline, state.identity_mode, state.conversation_id))
        if user_message == "観測の続きを教えて" and not first_pass.is_set():
            assert "裁剪後にも残る赤い手記。" not in compiled
            first_pass.set()
            while not proceed.is_set():
                await asyncio.sleep(0.005)
        return compiled

    recompiled = []
    original_recompile = prompt_compiler.recompile_session_diaries

    async def observe_recompile(state, sent_ids):
        recompiled.append(((state.worldline, state.identity_mode, state.conversation_id), set(sent_ids)))
        return await original_recompile(state, sent_ids)

    diary_sync = AsyncMock()
    patch_pipeline(monkeypatch, "compile_for_session", pause_after_compile)
    monkeypatch.setattr(prompt_compiler, "recompile_session_diaries", observe_recompile)
    # Budget large enough for system prompt + recent messages, tight enough to trim older_ids[0..1].
    patch_pipeline(monkeypatch, "effective_request_budget", lambda *_: (6800, 512))
    monkeypatch.setattr(diary_generation, "sync_conversation_diary_windows", diary_sync)

    with client.websocket_connect(f"/ws/chat?session_id={owner}") as socket:
        ws = auth(socket, a)
        submit(ws, "観測の続きを教えて")
        assert first_pass.wait(5)
        shift(ws, BETA)
        select(ws, b)
        submit(ws, "こちらの話を続けよう")
        assert foreground.started.wait(5)
        view = chat_sessions.sessions[owner]
        front_state = view.turn_queue.active().state
        front_prompt = (front_state.system_prompt, front_state.turn_compiled_prompt)
        proceed.set()
        assert origin.started.wait(5)
        assert compile_scopes == [(SG, "self", a), (BETA, "okabe", b)]
        assert len(recompiled) == 1
        assert recompiled[0][0] == (SG, "self", a)
        assert older_ids[0] not in recompiled[0][1]
        assert "裁剪後にも残る赤い手記。" in origin.system_prompt
        assert "前台で使う青い手記。" not in origin.system_prompt
        assert "前台で使う青い手記。" in foreground.system_prompt
        assert "裁剪後にも残る赤い手記。" not in foreground.system_prompt
        assert (front_state.system_prompt, front_state.turn_compiled_prompt) == front_prompt
        origin.finish.set()
        receive(ws, "turn.history_saved", conversation_id=a)
        saved_reply = history(client, owner, a)[-1]
        assert diary_sync.await_args.kwargs == {
            "session_id": owner,
            "worldline": SG,
            "identity_mode": "self",
            "conversation_id": a,
            "through_message_id": saved_reply["id"],
        }
        foreground.finish.set()
        receive(ws, "turn.completed", conversation_id=b)
