import pytest

from app.services.conversation_erasure import request_erasure
from app.services.memory import memory_service
from app.services.memory_v11.contracts import MemoryValidationError
from test_memory_v11_api import (
    isolated_client, _seed_observation, _db_rows, _reconciler_apply, _s3d2_obs,
    _ApiDeterministicEmbedder,
)

SCOPE = {"session_id": "confirm", "worldline": "steins_gate", "identity_mode": "self"}


def confirm(client, oid, **scope):
    return client.post(f"/api/memory/observations/{oid}/confirm", params=SCOPE | scope)


def candidate():
    # A real candidate and source link, via the existing extraction write path.
    _reconciler_apply(session_id="confirm", observations=[_s3d2_obs(
        ref="o1", display_text="喜欢 Dr.pepper", source_message_id=9001, confidence=0.4,
    )], operations=[{"op": "CREATE", "observation_ref": "o1", "fact_text": "喜欢 Dr.pepper"}], source_message_id=9001)
    return _db_rows("SELECT observation_id FROM memory_observations WHERE session_id='confirm'")[0]["observation_id"]


def says_otherwise(fact, operation, version):
    _reconciler_apply(session_id="confirm", observations=[_s3d2_obs(
        ref="o2", display_text="不喜欢 Dr.pepper", source_message_id=9002,
    )], operations=[{"op": operation, "observation_ref": "o2", "target_fact_id": fact["fact_id"],
                     "expected_version": version, "fact_text": "不喜欢 Dr.pepper"}], source_message_id=9002,
        candidate_allowlist=(fact["fact_id"],))


def erase_source(client, source=9001, *, forget):
    async def erase():
        return await request_erasure(session_id="confirm", identity_mode="self", worldline="steins_gate",
                                     conversation_id=f"conv-s3d2-{source}", action="delete", forget_long_term=forget)
    client.portal.call(erase)


def test_confirmation_returns_ledger_card_and_keeps_provenance(isolated_client):
    oid = candidate()
    response = confirm(isolated_client, oid)
    assert response.status_code == 200, response.text
    fact = response.json()
    assert fact["display_text"] == "喜欢 Dr.pepper"
    assert fact["confidence"] == 1.0 and fact["source"] == "user_confirm"
    listed = isolated_client.get("/api/memory/facts", params=SCOPE).json()["facts"]
    assert listed == [fact]
    assert _db_rows("SELECT status FROM memory_observations WHERE observation_id=?", (oid,))[0]["status"] == "attached"
    assert len(_db_rows("SELECT * FROM stable_fact_version_embeddings WHERE fact_id=?", (fact["fact_id"],))) == 1
    details = isolated_client.get(f"/api/memory/facts/{fact['fact_id']}/details", params=SCOPE).json()
    assert details["provenance"][0]["observation_id"] == oid
    assert details["provenance"][0]["source_message_id"] == 9001
    assert confirm(isolated_client, oid).status_code == 409


@pytest.mark.parametrize("status", ["ignored", "attached", "rejected", "expired", "deleted"])
def test_only_candidate_can_be_confirmed(isolated_client, status):
    oid = _seed_observation(session_id="confirm", display_text="test", status=status)
    response = confirm(isolated_client, oid)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "observation_not_confirmable"
    assert not _db_rows("SELECT * FROM stable_facts WHERE session_id='confirm'")


@pytest.mark.parametrize("scope", [{"session_id": "other"}, {"worldline": "beta"}, {"identity_mode": "okabe"}])
def test_confirmation_scope_isolation(isolated_client, scope):
    oid = candidate()
    assert confirm(isolated_client, oid, **scope).status_code == 404


def test_embedding_unavailable_leaves_candidate_retryable(isolated_client, monkeypatch):
    oid = candidate()
    monkeypatch.setattr(memory_service, "embedder", _ApiDeterministicEmbedder(fail_always=True))
    response = confirm(isolated_client, oid)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "embedding_not_ready"
    assert _db_rows("SELECT status FROM memory_observations WHERE observation_id=?", (oid,))[0]["status"] == "candidate"
    assert not _db_rows("SELECT * FROM stable_facts WHERE session_id='confirm'")


@pytest.mark.parametrize("operation", ["REFINE", "SUPERSEDE"])
def test_what_they_say_later_changes_a_confirmed_fact(isolated_client, operation):
    fact = confirm(isolated_client, candidate()).json()
    says_otherwise(fact, operation, 1)
    row = isolated_client.get("/api/memory/facts", params=SCOPE).json()["facts"][0]
    assert row["display_text"] == "不喜欢 Dr.pepper" and row["active_version"] == 2
    # It still tells that it was once confirmed.
    details = isolated_client.get(f"/api/memory/facts/{fact['fact_id']}/details", params=SCOPE).json()
    assert [version["display_text"] for version in details["versions"]] == ["喜欢 Dr.pepper", "不喜欢 Dr.pepper"]


@pytest.mark.parametrize("operation", ["REFINE", "SUPERSEDE"])
def test_words_they_wrote_themselves_stay_as_written(isolated_client, operation):
    fact = confirm(isolated_client, candidate()).json()
    edited = isolated_client.patch(f"/api/memory/facts/{fact['fact_id']}", params=SCOPE,
                                   json={"expected_version": 1, "display_text": "只喝冰的 Dr.pepper"})
    assert edited.status_code == 200, edited.text
    with pytest.raises(MemoryValidationError) as error:
        says_otherwise(fact, operation, 2)
    assert error.value.code == "user_fact_protected"
    assert isolated_client.get("/api/memory/facts", params=SCOPE).json()["facts"][0]["display_text"] == "只喝冰的 Dr.pepper"


@pytest.mark.parametrize("confirmed_talk_first", [False, True])
def test_forgetting_the_talk_that_changed_it_brings_back_what_was_confirmed(isolated_client, confirmed_talk_first):
    fact = confirm(isolated_client, candidate()).json()
    if confirmed_talk_first:
        erase_source(isolated_client, forget=True)
    says_otherwise(fact, "SUPERSEDE", 1)
    erase_source(isolated_client, 9002, forget=True)
    [row] = isolated_client.get("/api/memory/facts", params=SCOPE).json()["facts"]
    assert row["display_text"] == "喜欢 Dr.pepper" and row["source"] == "user_confirm"


@pytest.mark.parametrize("forget", [False, True])
def test_erasure_preserves_confirmed_fact_and_removes_source(isolated_client, forget):
    fact = confirm(isolated_client, candidate()).json()
    erase_source(isolated_client, forget=forget)
    rows = isolated_client.get("/api/memory/facts", params=SCOPE).json()["facts"]
    assert [row["fact_id"] for row in rows] == [fact["fact_id"]]
    details = isolated_client.get(f"/api/memory/facts/{fact['fact_id']}/details", params=SCOPE).json()
    assert details["provenance"][0]["source_state"] == "deleted"
    assert details["provenance"][0]["excerpt"] is None


def test_confirm_rolls_back_fact_and_status_on_vector_insert_failure(isolated_client, monkeypatch):
    from app.services.memory_v11 import indexing
    from unittest.mock import AsyncMock
    oid = candidate()
    monkeypatch.setattr(indexing, "insert_version_embedding", AsyncMock(side_effect=RuntimeError("injected")))
    assert confirm(isolated_client, oid).status_code == 500
    assert not _db_rows("SELECT * FROM stable_facts WHERE session_id='confirm'")
    assert _db_rows("SELECT status FROM memory_observations WHERE observation_id=?", (oid,))[0]["status"] == "candidate"
