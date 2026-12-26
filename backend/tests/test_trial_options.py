"""Black-box: the switches of the complete trial copy, as the model and the person meet them."""

from __future__ import annotations

from uuid import uuid4

import pytest

from tests.test_memory_v11_jobs import isolated_store  # noqa: F401  (fixture)
from tests.test_old_chats import SG, _requests, _talk
from tests.test_one_page import COMIC, TODAY, _beside, _index, choose, encoded  # noqa: F401  (fixtures)

SWITCHES = "/api/trial/options"
RECOMMENDED = {"available": True, "persona": "grounded", "old_talk": True, "pacing": True}


@pytest.fixture
def trial_copy(monkeypatch, tmp_path):
    monkeypatch.setenv("AMADEUS_TRIAL", "whole")
    monkeypatch.setattr("app.services.trial_options.get_data_root", lambda: tmp_path)
    return tmp_path


async def _said_to_her(monkeypatch, identity, message="在吗"):
    from tests import test_memory_v11_resident_turn as turns

    ordinary = turns._processor_session

    async def as_this_person(owner, **model):
        session = await ordinary(owner, **model)
        chosen = await turns.create_selected(
            owner, "steins_gate", provider_id="deepseek", model_id="deepseek-v4-flash", identity_mode=identity)
        session.conversation_id, session.identity_mode = str(chosen["id"]), identity
        return session

    with monkeypatch.context() as patched:
        patched.setattr(turns, "_processor_session", as_this_person)
        return (await _requests(f"o-{uuid4()}", monkeypatch, message))[0]


def test_each_switch_is_on_its_own_and_stays_as_it_was_put(trial_copy, app_client):
    assert app_client.get(SWITCHES).json() == RECOMMENDED
    assert app_client.patch(SWITCHES, json={"old_talk": False}).json() == {**RECOMMENDED, "old_talk": False}
    assert app_client.patch(SWITCHES, json={"persona": "usual"}).json() == {
        **RECOMMENDED, "old_talk": False, "persona": "usual"}
    assert app_client.get(SWITCHES).json() == {**RECOMMENDED, "old_talk": False, "persona": "usual"}
    assert app_client.patch(SWITCHES, json={"persona": "someone"}).status_code == 422
    (trial_copy / "trial-options.json").write_text("{", encoding="utf-8")
    assert app_client.get(SWITCHES).json() == RECOMMENDED


@pytest.mark.parametrize(("copy", "whose"), [(True, "self"), (False, "okabe")])
def test_the_first_conversation_of_a_trial_copy_is_with_someone_who_is_themselves(copy, whose, app_client, monkeypatch):
    monkeypatch.setenv("AMADEUS_TRIAL", "whole") if copy else monkeypatch.delenv("AMADEUS_TRIAL", raising=False)
    listed = app_client.get("/api/conversations", params={"session_id": f"o-{uuid4()}", "worldline": SG}).json()
    assert [row["identity_mode"] for row in listed] == [whose]


def test_outside_a_trial_copy_there_is_nothing_to_switch(app_client, monkeypatch):
    monkeypatch.delenv("AMADEUS_TRIAL", raising=False)
    assert app_client.get(SWITCHES).json() == {"available": False, "persona": "usual", "old_talk": True, "pacing": True}
    assert app_client.patch(SWITCHES, json={"pacing": False}).status_code == 404


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_store")
async def test_the_character_of_the_trial_speaks_with_someone_who_is_themselves(trial_copy, monkeypatch):
    from app.services import trial_options

    her = await _said_to_her(monkeypatch, "self")
    rows = her["active_history"]
    assert "2010年の春、帰国を控えていた頃の記憶" in her["system_prompt"] and "【話し方の例】" not in her["system_prompt"]
    assert "です・ます" not in her["system_prompt"]
    assert [row["role"] for row in rows[-2:]] == ["system", "user"] and rows[-1]["content"] == "在吗"
    assert rows[-2]["content"].endswith("丸い机は口調の例だけ。") and "今の時刻" not in rows[-2]["content"]
    [look] = [tool["function"] for tool in her["tools"] if tool["function"]["name"] == "web_search"] or [None]
    assert look is None or "Today is 20" in look["description"]

    trial_options.change(persona="usual")
    usual = await _said_to_her(monkeypatch, "self")
    assert "マイスプーン" in usual["system_prompt"] and "今の時刻" in "".join(
        row["content"] for row in usual["active_history"] if row["role"] == "system")
    assert "丸い机" not in str(usual)


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_store")
async def test_she_is_who_she_was_for_okabe(trial_copy, monkeypatch):
    her = await _said_to_her(monkeypatch, "okabe")
    assert "マイスプーン" in her["system_prompt"] and "丸い机" not in str(her)


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_store")
async def test_asked_for_polite_speech_she_keeps_to_it(trial_copy, monkeypatch):
    her = await _said_to_her(monkeypatch, "self", "以后请跟我用敬语")
    assert "「です・ます」で話す" in her["system_prompt"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_store")
async def test_without_old_talk_nobody_looks_for_it(trial_copy, choose, monkeypatch):  # noqa: F811
    from app.services import trial_options

    owner = f"o-{uuid4()}"
    await _talk(owner, COMIC)
    await _index()
    chooser = choose("漫画")
    trial_options.change(old_talk=False)
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert "漫画" not in said and chooser.asked == []
    trial_options.change(old_talk=True)
    said, _ = _beside((await _requests(owner, monkeypatch, TODAY))[0])
    assert "漫画" in said
