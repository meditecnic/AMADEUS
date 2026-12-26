from __future__ import annotations

from dataclasses import replace
from uuid import uuid4


def _session(prefix: str) -> str:
    return f"{prefix}-{uuid4()}"


def test_search_returns_one_excerpt_of_visible_dialogue(app_client):
    import asyncio

    from app.models import save_message

    sid = _session("search")
    params = {"session_id": sid, "worldline": "steins_gate"}
    cid = app_client.post("/api/conversations", json={**params, "title": "机票"}).json()["id"]
    for role, text in [("user", "旧的 50%_off"), ("assistant", "前" * 100 + "新票 50%_OFF" + "后" * 100),
                       ("system", "秘密 50%_off"), ("tool", "秘密工具")]:
        asyncio.run(save_message(sid, role, text, conversation_id=cid))

    def search(query, **scope):
        return app_client.get("/api/conversations", params={**params, **scope, "query": query}).json()

    hits = search(" 50%_off ")
    assert [row["id"] for row in hits] == [cid]
    assert "新票 50%_OFF" in hits[0]["match_snippet"]
    assert len(hits[0]["match_snippet"]) < 90
    assert search("秘密") == search("50%o") == []
    assert not search("新票", worldline="beta") and not search("新票", session_id=_session("other"))
    assert "match_snippet" not in search("机票")[0]
    asyncio.run(save_message(sid, "assistant", "[EMO:neutral] 明日は晴れ", conversation_id=cid, translation="明天晴天"))
    assert search("晴れ")[0]["match_snippet"] == "明日は晴れ"
    assert search("晴天")[0]["match_snippet"] == "明天晴天"
    assert search("neutral") == []
    assert "match_snippet" not in search("")[0]


def test_search_hides_conversations_while_clearing(app_client):
    from app.services.conversation_slots import registry

    sid = _session("clearing")
    cid = app_client.post("/api/conversations", json={"session_id": sid, "title": "隐藏"}).json()["id"]
    slot = registry.slot("steins_gate", sid, cid)
    for reason in ("erasure:forget:test", "erasure:delete:test"):
        slot.seals.add(reason)
        try:
            assert app_client.get("/api/conversations", params={"session_id": sid, "query": "隐藏"}).json() == []
        finally:
            slot.seals.discard(reason)


def test_reuse_without_an_explicit_model_follows_the_recent_model(app_client):
    options = {"session_id": _session("reuse-recent"), "reuse_empty": True}
    chosen = app_client.post("/api/conversations", json={
        **options, "provider_id": "openai", "model_id": "gpt-5.6-luna",
    })
    recent = app_client.post("/api/conversations", json=options)
    assert chosen.status_code == recent.status_code == 201
    assert recent.json()["id"] == chosen.json()["id"]


def test_new_button_reuses_only_an_idle_empty_conversation(app_client):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from app.models import save_message
    from app.services.conversation_slots import registry

    sid = _session("reuse")

    def create(**options):
        response = app_client.post("/api/conversations", json={
            "session_id": sid, "reuse_empty": True, "provider_id": "deepseek", "model_id": "deepseek-v4-flash",
            **options,
        })
        assert response.status_code == 201
        return response.json()["id"]

    with ThreadPoolExecutor(3) as pool:
        ids = list(pool.map(lambda _: create(), range(3)))
    assert len(set(ids)) == 1
    first = ids[0]
    assert create(worldline="beta") != first
    assert create(identity_mode="self") != first
    assert create(title="New Conversation") != first
    assert create() == first
    asyncio.run(save_message(sid, "user", "已经聊过", conversation_id=first))
    empty = create()
    assert empty != first
    slot = registry.slot("steins_gate", sid, empty)
    slot.seals.add("erasure:forget:test")
    try:
        another = create()
        assert another != empty
        assert create(reuse_empty=False) != another
    finally:
        slot.seals.discard("erasure:forget:test")


def test_a_reused_empty_conversation_comes_back_to_the_top(app_client):
    sid = _session("reuse-top")

    def create(**options):
        return app_client.post("/api/conversations", json={"session_id": sid, "provider_id": "deepseek", **options}).json()

    def listed():
        rows = app_client.get("/api/conversations", params={"session_id": sid}).json()
        return [row["id"] for row in rows if not row["is_default"]]

    blank, talked, pinned = (create(**options)["id"] for options in ({}, {"title": "聊过的"}, {"title": "置顶的"}))
    app_client.patch(f"/api/conversations/{pinned}", params={"session_id": sid}, json={"is_pinned": True})
    assert listed() == [pinned, talked, blank]

    reused = create(reuse_empty=True, provider_id="openai", model_id="gpt-5.6-luna")
    assert (reused["id"], reused["provider_id"], reused["model_id"]) == (blank, "openai", "gpt-5.6-luna")
    assert listed() == [pinned, blank, talked]


def test_conversation_crud_search_pin_and_model_selection(app_client):
    session_id = _session("conversation-crud")
    created = app_client.post(
        "/api/conversations",
        json={
            "session_id": session_id,
            "worldline": "steins_gate",
            "title": "PhoneWave analysis",
            "provider_id": "openai",
            "model_id": "gpt-5.6-luna",
        },
    )

    assert created.status_code == 201
    conversation = created.json()
    assert conversation["title"] == "PhoneWave analysis"
    assert conversation["title_source"] == "manual"
    assert conversation["provider_id"] == "openai"
    assert conversation["identity_mode"] == "okabe"

    patched = app_client.patch(
        f"/api/conversations/{conversation['id']}",
        params={"session_id": session_id, "worldline": "steins_gate"},
        json={
            "title": "Pinned experiment",
            "is_pinned": True,
            "provider_id": "gemini",
            "model_id": "gemini-3.5-flash",
        },
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Pinned experiment"
    assert patched.json()["title_source"] == "manual"
    assert patched.json()["is_pinned"] is True
    assert patched.json()["provider_id"] == "gemini"
    assert patched.json()["identity_mode"] == "okabe"

    listed = app_client.get(
        "/api/conversations",
        params={
            "session_id": session_id,
            "worldline": "steins_gate",
            "query": "pinned",
        },
    )
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [conversation["id"]]
    assert listed.json()[0]["identity_mode"] == "okabe"

    messages = app_client.get(
        f"/api/conversations/{conversation['id']}/messages",
        params={"session_id": session_id, "worldline": "steins_gate"},
    )
    assert messages.status_code == 200
    assert messages.json() == []

    deleted = app_client.delete(
        f"/api/conversations/{conversation['id']}",
        params={"session_id": session_id, "worldline": "steins_gate"},
    )
    assert deleted.status_code == 204
    missing = app_client.get(
        f"/api/conversations/{conversation['id']}",
        params={"session_id": session_id, "worldline": "steins_gate"},
    )
    assert missing.status_code == 404


def test_conversation_uses_explicit_model_when_provider_default_is_unavailable(app_client, monkeypatch):
    from app.routers import providers
    from app.services.model_catalog import model_catalog
    from app.services.provider_registry import ProviderRegistry

    definition = next(row for row in providers.provider_registry.list_definitions() if row.id == "deepseek")
    adapter = providers.provider_registry.snapshot("deepseek", "deepseek-flash").adapter
    registry = ProviderRegistry(model_catalog=model_catalog)
    registry.register(replace(definition, default_model="missing-default-model"), adapter)
    monkeypatch.setattr(providers, "provider_registry", registry)
    monkeypatch.setattr("app.services.model_discovery.provider_registry", registry)

    async def discover(*, api_key):
        return ["deepseek-flash"]

    monkeypatch.setattr(adapter, "list_models", discover)
    model_catalog.clear_discovery("deepseek")

    session_id = _session("selected-model")
    created = app_client.post(
        "/api/conversations",
        json={"session_id": session_id, "provider_id": "deepseek", "model_id": "deepseek-flash"},
    )
    assert created.status_code == 201
    assert created.json()["model_id"] == "deepseek-flash"

    patched = app_client.patch(
        f"/api/conversations/{created.json()['id']}",
        params={"session_id": session_id},
        json={"model_id": "deepseek-flash"},
    )
    assert patched.status_code == 200
    assert patched.json()["model_id"] == "deepseek-flash"

    unavailable = app_client.post(
        "/api/conversations",
        json={"session_id": session_id, "provider_id": "deepseek", "model_id": "not-in-catalog"},
    )
    assert unavailable.status_code == 422
    assert unavailable.json()["detail"]["code"] == "model_unavailable"
    model_catalog.clear_discovery("deepseek")


def test_conversation_identity_mode_default_explicit_and_immutable(app_client):
    session_id = _session("identity-mode")
    defaulted = app_client.post(
        "/api/conversations",
        json={"session_id": session_id, "worldline": "steins_gate", "title": "Default mode"},
    )
    assert defaulted.status_code == 201
    assert defaulted.json()["identity_mode"] == "okabe"

    self_mode = app_client.post(
        "/api/conversations",
        json={
            "session_id": session_id,
            "worldline": "steins_gate",
            "title": "Self mode",
            "identity_mode": "self",
        },
    )
    assert self_mode.status_code == 201
    assert self_mode.json()["identity_mode"] == "self"

    illegal = app_client.post(
        "/api/conversations",
        json={
            "session_id": session_id,
            "worldline": "steins_gate",
            "identity_mode": "admin",
        },
    )
    assert illegal.status_code == 422
    assert illegal.json()["detail"]["code"] == "invalid_identity_mode"

    cid = defaulted.json()["id"]
    patched = app_client.patch(
        f"/api/conversations/{cid}",
        params={"session_id": session_id, "worldline": "steins_gate"},
        json={"identity_mode": "self"},
    )
    assert patched.status_code == 422
    assert patched.json()["detail"]["code"] == "identity_mode_immutable"

    fetched = app_client.get(
        f"/api/conversations/{cid}",
        params={"session_id": session_id, "worldline": "steins_gate"},
    )
    assert fetched.status_code == 200
    assert fetched.json()["identity_mode"] == "okabe"

    listed = app_client.get(
        "/api/conversations",
        params={"session_id": session_id, "worldline": "steins_gate"},
    )
    assert listed.status_code == 200
    modes = {row["id"]: row["identity_mode"] for row in listed.json()}
    assert modes[cid] == "okabe"
    assert modes[self_mode.json()["id"]] == "self"


def test_conversation_api_enforces_owner_worldline_and_provider(app_client):
    owner = _session("owner")
    created = app_client.post(
        "/api/conversations",
        json={"session_id": owner, "worldline": "beta", "title": "Beta only"},
    ).json()

    wrong_owner = app_client.get(
        f"/api/conversations/{created['id']}",
        params={"session_id": _session("intruder"), "worldline": "beta"},
    )
    wrong_worldline = app_client.get(
        f"/api/conversations/{created['id']}",
        params={"session_id": owner, "worldline": "steins_gate"},
    )
    unknown_provider = app_client.post(
        "/api/conversations",
        json={
            "session_id": owner,
            "worldline": "beta",
            "provider_id": "missing-provider",
            "model_id": "anything",
        },
    )

    assert wrong_owner.status_code == 404
    assert wrong_worldline.status_code == 404
    assert unknown_provider.status_code == 422


def test_a_blank_page_stays_out_of_the_list_and_the_last_conversation_deleted_leaves_it_empty(app_client):
    session_id = _session("last-delete")
    scope = {"session_id": session_id, "worldline": "steins_gate"}
    assert app_client.get("/api/conversations", params=scope).json() == []
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as socket:
        socket.send_json({"type": "auth", "worldline": "steins_gate", "conversation_mode": "draft"})
        assert socket.receive_json()["type"] == "session.ready"
        # Another blank page, for the other identity: still nothing to list.
        for mode in ("self", "okabe"):
            socket.send_json({"type": "config_update", "default_identity_mode": mode, "reasoning_effort": None})
            assert socket.receive_json()["type"] == "config_applied", mode
    assert app_client.get("/api/conversations", params=scope).json() == []

    created = app_client.post("/api/conversations", json=scope).json()
    listed = app_client.get("/api/conversations", params=scope).json()
    assert [row["id"] for row in listed] == [created["id"]]

    response = app_client.delete(
        f"/api/conversations/{created['id']}",
        params={"session_id": session_id, "worldline": "steins_gate"},
    )

    assert response.status_code == 204
    assert app_client.get(
        "/api/conversations",
        params={"session_id": session_id, "worldline": "steins_gate"},
    ).json() == []

    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as socket:
        auth = {"type": "auth", "worldline": "steins_gate"}
        socket.send_json(auth)
        socket.send_json(auth)
        assert socket.receive_json()["type"] == "session.ready"
        assert "已完成认证" in socket.receive_json()["message"]

    assert app_client.get(
        "/api/conversations",
        params={"session_id": session_id, "worldline": "steins_gate"},
    ).json() == []


def test_conversation_forget_defaults_to_messages_only(app_client):
    session_id = _session("forget-api")
    conversation = app_client.post(
        "/api/conversations",
        json={"session_id": session_id, "title": "Forgettable"},
    ).json()

    response = app_client.post(
        f"/api/conversations/{conversation['id']}/forget",
        params={"session_id": session_id, "worldline": "steins_gate"},
        json={"forget_long_term": False},
    )

    assert response.status_code == 200
    assert response.json() == {
        "messages_deleted": 0,
        "summaries_deleted": 0,
        "episodic_deleted": 0,
        "core_facts_deleted": 0,
    }


def test_forgetting_a_conversation_takes_back_the_title_made_from_it(app_client):
    from app.services.conversations import conversation_service

    sid = _session("forget-title")
    scope = {"session_id": sid, "worldline": "steins_gate"}
    blank, made, named = (app_client.post("/api/conversations", json={**scope, "title": title}).json()
                          for title in (None, None, "自己起的"))
    app_client.portal.call(lambda: conversation_service.set_auto_title(
        made["id"], sid, "steins_gate", "体检结果", expected_erasure=0))

    def titles():
        rows = app_client.get("/api/conversations", params=scope).json()
        return [next(row["title"] for row in rows if row["id"] == item["id"]) for item in (made, named)]

    assert titles() == ["体检结果", "自己起的"]
    for item in (made, named):
        assert app_client.post(f"/api/conversations/{item['id']}/forget", params=scope, json={}).status_code == 200
    assert titles() == [blank["title"], "自己起的"]


def test_the_conversations_of_a_removed_connection_move_to_the_chosen_model_on_both_worldlines(app_client):
    session_id = _session("move-runtime")

    def create(worldline, provider_id, model_id):
        return app_client.post("/api/conversations", json={
            "session_id": session_id, "worldline": worldline, "provider_id": provider_id, "model_id": model_id,
        }).json()["id"]

    def runtimes(worldline):
        rows = app_client.get("/api/conversations", params={"session_id": session_id, "worldline": worldline}).json()
        return {row["id"]: (row["provider_id"], row["model_id"]) for row in rows}

    def runtime_of(conversation_id):
        row = app_client.get(f"/api/conversations/{conversation_id}", params={"session_id": session_id}).json()
        return row["provider_id"], row["model_id"]

    old_sg = create("steins_gate", "openai", "gpt-5.6-luna")
    old_beta = create("beta", "openai", "gpt-5.6-luna")
    other = create("steins_gate", "deepseek", "deepseek-v4-flash")
    body = {"session_id": session_id, "from_provider_id": "openai", "provider_id": "gemini", "model_id": "gemini-3.5-flash"}

    refused = app_client.post("/api/conversations/move-runtime", json={**body, "provider_id": "no-such-provider"})
    assert refused.status_code == 422
    assert runtimes("beta")[old_beta] == ("openai", "gpt-5.6-luna")

    for _ in range(200):  # more than the list shows
        create("steins_gate", "openai", "gpt-5.6-luna")
    count = app_client.get("/api/conversations/count", params={"session_id": session_id, "provider_id": "openai"})
    assert count.json() == {"count": 202}
    moved = app_client.post("/api/conversations/move-runtime", json=body)
    assert moved.json() == {"moved": 202}
    assert runtime_of(old_sg) == ("gemini", "gemini-3.5-flash")
    assert runtime_of(other) == ("deepseek", "deepseek-v4-flash")
    assert runtimes("beta")[old_beta] == ("gemini", "gemini-3.5-flash")
