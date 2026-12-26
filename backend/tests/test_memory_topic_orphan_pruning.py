from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
from test_memory_v11_api import _create_conversation, _facts_scope, _seed_fact_via_reconciler
from test_secure_erasure import _files_holding, _idle_connections, _running_app, _save


def _topic_marker() -> str:
    return f"topicmarker{uuid4().hex}"


def _topic_rows(root: Path, topic_id: str | None = None) -> list[tuple]:
    with sqlite3.connect(root / "worldlines" / "sg" / "memory.sqlite3") as conn:
        if topic_id is None:
            return conn.execute(
                "SELECT topic_id, display_label, user_retained FROM memory_topics"
            ).fetchall()
        return conn.execute(
            "SELECT topic_id, display_label, user_retained FROM memory_topics WHERE topic_id=?",
            (topic_id,),
        ).fetchall()


def _alias_rows(root: Path, topic_id: str) -> list[tuple]:
    with sqlite3.connect(root / "worldlines" / "sg" / "memory.sqlite3") as conn:
        return conn.execute(
            "SELECT topic_id, normalized_alias FROM memory_topic_aliases WHERE topic_id=?",
            (topic_id,),
        ).fetchall()


def _trigger_erasure(client, action: str, owner: str, conversation: str, fact_id: str):
    if action == "delete_fact":
        return client.delete(
            f"/api/memory/facts/{fact_id}",
            params={**_facts_scope(owner), "expected_version": 1},
        )
    params = {"session_id": owner, "worldline": "steins_gate"}
    if action == "forget":
        return client.post(
            f"/api/conversations/{conversation}/forget",
            params=params,
            json={"forget_long_term": True},
        )
    return client.delete(
        f"/api/conversations/{conversation}",
        params={**params, "forget_long_term": True},
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    with _running_app(tmp_path, monkeypatch) as running:
        yield running


@pytest.mark.parametrize("action", ["delete_fact", "forget", "conversation_delete"])
def test_erasure_prunes_orphaned_auto_created_topic_and_bytes(client, tmp_path, action):
    owner = f"orphan-topic-{action}"
    topic_label = _topic_marker()
    with _idle_connections(tmp_path):
        conversation = _create_conversation(client, owner, "neutral title")
        message = _save(owner, conversation, "I collect fountain pens")
        fact_id, _ = _seed_fact_via_reconciler(
            session_id=owner,
            display_text="Collects fountain pens",
            source_message_id=message,
            conversation_id=conversation,
            topic_label=topic_label,
        )
        before = _topic_rows(tmp_path)
        assert len(before) == 1
        topic_id, _, retained = before[0]
        assert retained == 0
        assert _files_holding(tmp_path, topic_label)

        response = _trigger_erasure(client, action, owner, conversation, fact_id)
        assert response.status_code in (200, 204), response.text
        assert _topic_rows(tmp_path, topic_id) == []
        assert _files_holding(tmp_path, topic_label) == []

        backup = client.post("/api/data/backups")
        assert backup.status_code == 200, backup.text
        assert _files_holding(tmp_path, topic_label) == []


def test_renamed_auto_created_topic_and_alias_pruned_on_delete_fact(client, tmp_path):
    owner = "orphan-renamed-topic"
    original_label = _topic_marker()
    renamed_label = _topic_marker()
    scope = _facts_scope(owner)
    with _idle_connections(tmp_path):
        conversation = _create_conversation(client, owner, "neutral title")
        message = _save(owner, conversation, "I brew pour-over coffee")
        fact_id, _ = _seed_fact_via_reconciler(
            session_id=owner,
            display_text="Brews pour-over coffee",
            source_message_id=message,
            conversation_id=conversation,
            topic_label=original_label,
        )
        topic_id = _topic_rows(tmp_path)[0][0]
        renamed = client.patch(
            f"/api/memory/topics/{topic_id}",
            params=scope,
            json={"display_label": renamed_label},
        )
        assert renamed.status_code == 200, renamed.text
        assert len(_alias_rows(tmp_path, topic_id)) == 1

        deleted = client.delete(
            f"/api/memory/facts/{fact_id}",
            params={**scope, "expected_version": 1},
        )
        assert deleted.status_code == 200, deleted.text
        assert _topic_rows(tmp_path, topic_id) == []
        assert _alias_rows(tmp_path, topic_id) == []
        assert _files_holding(tmp_path, original_label) == []
        assert _files_holding(tmp_path, renamed_label) == []


@pytest.mark.parametrize("action", ["delete_fact", "forget", "conversation_delete"])
def test_user_retained_topic_preserved_on_erasure(client, tmp_path, action):
    owner = f"retained-topic-{action}"
    topic_label = _topic_marker()
    scope = _facts_scope(owner)
    with _idle_connections(tmp_path):
        created = client.post("/api/memory/topics", params=scope, json={"display_label": topic_label})
        assert created.status_code == 200, created.text
        topic_id = created.json()["topic_id"]

        conversation = _create_conversation(client, owner, "neutral title")
        message = _save(owner, conversation, "I read hard sci-fi")
        fact_id, _ = _seed_fact_via_reconciler(
            session_id=owner,
            display_text="Reads hard sci-fi",
            source_message_id=message,
            conversation_id=conversation,
            topic_label=topic_label,
        )

        response = _trigger_erasure(client, action, owner, conversation, fact_id)
        assert response.status_code in (200, 204), response.text
        rows = _topic_rows(tmp_path, topic_id)
        assert len(rows) == 1
        assert rows[0][2] == 1

        listed = client.get("/api/memory/topics", params=scope)
        assert listed.status_code == 200, listed.text
        assert listed.json()["topics"] == [
            {"topic_id": topic_id, "display_label": topic_label, "fact_count": 0}
        ]


def test_shared_auto_created_topic_preserved_until_last_fact_deleted(client, tmp_path):
    owner = "shared-auto-topic"
    topic_label = _topic_marker()
    scope = _facts_scope(owner)
    with _idle_connections(tmp_path):
        conversation = _create_conversation(client, owner, "neutral title")
        msg_a = _save(owner, conversation, "I play acoustic guitar")
        msg_b = _save(owner, conversation, "I also play piano")
        fact_a, _ = _seed_fact_via_reconciler(
            session_id=owner,
            display_text="Plays acoustic guitar",
            source_message_id=msg_a,
            conversation_id=conversation,
            topic_label=topic_label,
        )
        fact_b, _ = _seed_fact_via_reconciler(
            session_id=owner,
            display_text="Plays piano",
            source_message_id=msg_b,
            conversation_id=conversation,
            topic_label=topic_label,
        )
        topic_id = _topic_rows(tmp_path)[0][0]

        first = client.delete(f"/api/memory/facts/{fact_a}", params={**scope, "expected_version": 1})
        assert first.status_code == 200, first.text
        assert len(_topic_rows(tmp_path, topic_id)) == 1
        listed = client.get("/api/memory/topics", params=scope)
        assert listed.json()["topics"] == [
            {"topic_id": topic_id, "display_label": topic_label, "fact_count": 1}
        ]

        second = client.delete(f"/api/memory/facts/{fact_b}", params={**scope, "expected_version": 1})
        assert second.status_code == 200, second.text
        assert _topic_rows(tmp_path, topic_id) == []
        assert _files_holding(tmp_path, topic_label) == []


def test_service_delete_prunes_orphaned_auto_created_topic(client, tmp_path):
    from app.services.conversations import conversation_service

    owner = "service-delete-orphan"
    topic_label = _topic_marker()
    with _idle_connections(tmp_path):
        conversation = _create_conversation(client, owner, "neutral title")
        message = _save(owner, conversation, "I hike every Sunday")
        _seed_fact_via_reconciler(
            session_id=owner,
            display_text="Hikes every Sunday",
            source_message_id=message,
            conversation_id=conversation,
            topic_label=topic_label,
        )
        topic_id = _topic_rows(tmp_path)[0][0]
        asyncio.run(
            conversation_service.delete(
                conversation, owner, "steins_gate", forget_long_term=True
            )
        )
        assert _topic_rows(tmp_path, topic_id) == []
        assert _files_holding(tmp_path, topic_label) == []
