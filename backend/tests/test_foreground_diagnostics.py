"""The diagnostics bundle counts refused sends, realignments and long-sealed conversations."""

from __future__ import annotations

import json
import sqlite3
from contextlib import ExitStack
from zipfile import ZipFile

from app.services import conversation_erasure, foreground
from app.services import diagnostics_bundle as bundle
from foreground_gates import WAIT, auth, env, send, switch  # noqa: F401  (env is a fixture)


def counts() -> dict:
    created = bundle.create_bundle({})
    with ZipFile(created["path"]) as archive:
        return json.loads(archive.read("summary.json"))["foreground"]


def test_refused_sends_are_counted_by_code(env):
    before = counts()["send_rejections"]
    with ExitStack() as stack:
        chat = env.chat(stack)
        assert send(chat, "認証前")["code"] == "send_not_ready"
        auth(chat, env.conv())
        assert send(chat, "x" * 8001)["code"] == "send_too_long"
    after = counts()["send_rejections"]
    assert after.get("send_not_ready", 0) - before.get("send_not_ready", 0) == 1
    assert after.get("send_too_long", 0) - before.get("send_too_long", 0) == 1


def test_an_unknown_commit_outcome_is_counted(env):
    a, c = env.conv(), env.conv()
    before = counts()["unaligned"]
    real = foreground.get_db

    class CommitThenRaise:
        def __init__(self, connection):
            self._connection = connection

        def __getattr__(self, name):
            return getattr(self._connection, name)

        async def commit(self):
            await self._connection.commit()
            raise sqlite3.OperationalError("disk I/O error after commit")

    state = {"armed": True}

    async def get_db(worldline="steins_gate", kind="history", **options):
        if kind == "control" and not state["armed"]:
            raise sqlite3.OperationalError("control read failed")
        connection = await real(worldline, kind, **options)
        if kind == "control":
            state["armed"] = False
            return CommitThenRaise(connection)
        return connection

    with ExitStack() as stack:
        chat = env.chat(stack)
        auth(chat, a)
        env.monkeypatch.setattr(foreground, "get_db", get_db)
        switch(chat, c)
        chat.expect("conversation.switch_error")
        env.monkeypatch.setattr(foreground, "get_db", real)
    assert counts()["unaligned"] == before + 1


def test_a_conversation_sealed_by_a_stuck_erasure_is_reported(env):
    a = env.conv()
    real = conversation_erasure.get_db
    calls = {"history": 0}

    async def failing(worldline="steins_gate", kind="history"):
        if kind == "history":
            calls["history"] += 1
            if calls["history"] > 1:
                raise sqlite3.OperationalError("database is locked")
        return await real(worldline, kind)

    env.monkeypatch.setattr(conversation_erasure, "get_db", failing)
    deleted = env.client.delete(f"/api/conversations/{a}", params=env.params())
    assert deleted.json()["detail"]["code"] == "conversation_erasure_pending"
    assert counts()["sealed_over_minute"] == 0
    env.monkeypatch.setattr(foreground, "_SEALED_REPORT_SECONDS", 0.0)
    assert counts()["sealed_over_minute"] >= 1
