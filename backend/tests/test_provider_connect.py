import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, get_ident
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import config, db
from app.routers import providers
from app.services.credentials import InMemoryCredentialStore
from app.services.model_catalog import model_catalog
from app.services.provider_adapters import OpenAICompatibleAdapter, ProviderRequestError


class TrackingCredentialStore(InMemoryCredentialStore):
    def __init__(self) -> None:
        super().__init__()
        self.keys: set[str] = set()

    def set(self, provider_id: str, secret: str) -> None:
        super().set(provider_id, secret)
        self.keys.add(provider_id)

    def delete(self, provider_id: str) -> None:
        super().delete(provider_id)
        self.keys.discard(provider_id)


def disable_custom_discovery(monkeypatch) -> None:
    original_snapshot = providers.provider_registry.snapshot

    def snapshot(provider_id, model_id=None, *, allow_unavailable=False):
        snap = original_snapshot(provider_id, model_id, allow_unavailable=allow_unavailable)
        if provider_id.startswith("custom:"):
            return replace(snap, capabilities=replace(snap.capabilities, model_discovery=False))
        return snap

    monkeypatch.setattr(providers.provider_registry, "snapshot", snapshot)


@pytest.fixture
def connect(app_client, monkeypatch):
    store = TrackingCredentialStore()
    monkeypatch.setattr(providers, "credential_store", store)
    monkeypatch.setattr("app.services.model_discovery.credential_store", store)
    monkeypatch.setattr(OpenAICompatibleAdapter, "list_models", AsyncMock(return_value=["chosen", "other"]))

    async def stream(*args, **kwargs):
        yield {"content": "OK"}

    monkeypatch.setattr(OpenAICompatibleAdapter, "get_chat_stream", stream)
    yield app_client, store
    model_catalog.clear_discovery()


def submit(client, **kwargs):
    if "provider_id" not in kwargs:
        kwargs.setdefault("base_url", "https://connect.invalid/v1")
    return client.post("/api/providers/connect", json=kwargs)


def test_different_names_share_an_address_without_sharing_keys(connect):
    client, store = connect
    a = submit(client, display_name="甲", api_key="first").json()["provider_id"]
    b = submit(client, display_name="乙", api_key="second").json()["provider_id"]
    assert a != b
    assert store.get(a) == "first" and store.get(b) == "second"
    duplicate = submit(client, display_name=" 甲 ", api_key="third")
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "connection_exists"
    assert store.get(a) == "first"
    assert client.post("/api/providers/connect", json={"provider_id": a, "api_key": "third"}).is_success
    assert store.get(a) == "third" and store.get(b) == "second"


@pytest.mark.parametrize("failure", [ProviderRequestError("custom", 429), TimeoutError()])
def test_temporary_chat_check_failure_keeps_a_pending_connection(connect, monkeypatch, failure):
    client, store = connect

    async def unavailable(*args, **kwargs):
        raise failure
        yield

    monkeypatch.setattr(OpenAICompatibleAdapter, "get_chat_stream", unavailable)
    response = submit(client, display_name="备用", api_key="first", model_id="chosen")
    assert response.status_code == 200
    result = response.json()
    assert result["check"] == {"ok": False, "code": "check_pending"}
    assert store.get(result["provider_id"]) == "first"
    row = client.portal.call(db.get_provider_configuration, result["provider_id"])
    assert (row["display_name"], row["default_model"], row["selector_admission"]) == ("备用", "chosen", "pending")


def test_two_phase_connect_reuses_key_and_admits_only_after_check(connect):
    client, store = connect
    first = submit(client, api_key="fake", catalog_id="plan")
    assert first.status_code == 200
    pending = first.json()
    assert pending["model_id"] is None and pending["check"]["ok"] is False
    profile_id = pending["provider_id"]
    assert client.portal.call(db.get_provider_configuration, profile_id)["selector_admission"] == "pending"
    second = submit(client, model_id="chosen", catalog_id="plan")
    assert second.status_code == 200
    assert second.json()["provider_id"] == profile_id
    assert store.get(profile_id) == "fake"
    row = client.portal.call(db.get_provider_configuration, profile_id)
    assert row["selector_admission"] == "admitted" and row["default_model"] == "chosen"
    other = submit(client, api_key="other-fake", catalog_id="other-plan")
    assert other.json()["provider_id"] != profile_id
    no_label = submit(client)
    assert submit(client).json()["provider_id"] == no_label.json()["provider_id"]


def test_connect_accepts_full_chat_completion_address(connect):
    client, _ = connect
    for prefix in ("", "/v1"):
        base = f"https://connect.invalid{prefix}"
        response = submit(client, base_url=f" {base}/CHAT/Completions/ ")
        assert response.status_code == 200, response.text
        row = client.portal.call(db.get_provider_configuration, response.json()["provider_id"])
        assert row["base_url"] == base


@pytest.fixture
def mock_upstream(monkeypatch):
    client = httpx.AsyncClient

    def install(respond):
        transport = httpx.MockTransport(respond)

        def create_client(*args, **kwargs):
            return client(*args, **{**kwargs, "transport": transport})

        monkeypatch.setattr(httpx, "AsyncClient", create_client)

    return install


@pytest.mark.parametrize(("base_url", "model_id", "mode", "default"), [
    ("https://api.moonshot.cn/v1", "kimi-k3", "openai_reasoning_effort", "max"),
    ("https://api.kimi.ai/coding/v1", "k3.1-pro", "openai_reasoning_effort", "high"),
    ("https://api.kimi.ai/coding/v1", "kimi-k3", "openai_reasoning_effort", "max"),
    ("https://api.kimi.ai/coding/v1", "kimi-k3.1", "openai_reasoning_effort", "max"),
    ("https://api.minimax.cn/v1", "MiniMax-M3", "thinking_and_effort", "enabled"),
    ("https://api.minimax.io/v1", "MiniMax-M4", "openai_reasoning_effort", "max"),
    ("https://api.minimax.io/v1", "MiniMax-M3.1-Flash", "openai_reasoning_effort", "max"),
    ("https://api.z.ai/api/paas/v4", "glm-5.3", "thinking_and_effort", "max"),
    ("https://api.x.ai/v1", "grok-4.7", "openai_reasoning_effort", "high"),
    ("https://api.openai.com/v1", "gpt-6.2-astra", "openai_reasoning_effort", "medium"),
    ("https://api.openai.com/v1", "gpt-6.2-sol", "openai_reasoning_effort", "medium"),
    ("https://api.deepseek.com/v1", "deepseek-flash", "thinking_and_effort", "high"),
    ("https://compatible.invalid/v1", "gpt-6.2-sol", None, None),
])
def test_custom_connection_metadata_for_discovered_model(app_client, mock_upstream, base_url, model_id, mode, default):
    requests = []

    def respond(request):
        requests.append((request.method, str(request.url), request.headers.get("Authorization")))
        return httpx.Response(200, json={"data": [{"id": model_id}]})

    mock_upstream(respond)
    response = submit(app_client, base_url=base_url, api_key="fake")
    assert response.status_code == 200, response.text
    assert requests == [("GET", f"{base_url}/models", "Bearer fake")]
    profile_id = response.json()["provider_id"]

    listed = app_client.get(f"/api/providers/{profile_id}/models")
    assert listed.status_code == 200, listed.text
    row, = listed.json()["catalog"]
    assert row["id"] == model_id
    assert row["lifecycle"] == "unverified" and row["persona_certification"] == "not_evaluated"
    assert row["callable"] is True
    if mode is None:
        assert row["thinking_control"] is None
    else:
        control = row["thinking_control"]
        assert control["request_mode"] == mode and control["default"] == default
        assert row["thinking_base_url"] == base_url
        options = [option["value"] for option in control["options"]]
        if model_id == "MiniMax-M3":
            assert options == ["disabled", "enabled"]
        elif model_id.startswith("MiniMax-"):
            assert options == ["low", "medium", "high", "xhigh", "max"]
        if model_id.startswith("gpt-6.2-"):
            assert [option["value"] for option in control["options"]] == ["low", "medium", "high", "xhigh", "max"]
            assert control["aliases"]["none"] == control["aliases"]["minimal"] == "low"


def test_meta_connection_lists_chat_models_and_exposes_documented_efforts(app_client, mock_upstream):
    model = "muse-ember-1.1"

    def respond(request):
        assert request.headers["authorization"] == "Bearer fake"
        if request.method == "POST":
            assert str(request.url) == "https://api.meta.ai/v1/chat/completions"
            payload = json.loads(request.content)
            assert payload["model"] == model
            assert payload["reasoning_effort"] == "minimal"
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n')
        assert request.method == "GET"
        assert str(request.url) == "https://api.meta.ai/v1/models"
        return httpx.Response(200, json={
            "object": "list",
            "data": [
                {"id": model, "object": "model", "created": 1796700000, "owned_by": "meta"},
                *({"id": other} for other in ("muse-image-1.0", "muse-voice-transcribe-1.0", "sam-3-1")),
            ],
        })

    mock_upstream(respond)
    result = submit(app_client, base_url="https://api.meta.ai/v1", api_key="fake", catalog_id="meta")
    assert result.status_code == 200
    assert result.json()["models"] == [model]
    provider_id = result.json()["provider_id"]
    models = app_client.get(f"/api/providers/{provider_id}/models")
    assert models.status_code == 200
    row, = models.json()["catalog"]
    assert row["id"] == model and row["callable"]
    control = row["thinking_control"]
    assert control["request_mode"] == "openai_reasoning_effort"
    assert control["default"] == "max"
    assert [option["value"] for option in control["options"]] == ["minimal", "low", "medium", "high", "xhigh", "max"]

    checked = submit(app_client, base_url="https://api.meta.ai/v1", catalog_id="meta", model_id=model)
    assert checked.status_code == 200
    assert checked.json()["provider_id"] == provider_id
    assert checked.json()["check"] == {"ok": True, "code": "ok"}


def catalog_fixture():
    with gzip.open(config.CHARACTERS_DIR / "models-dev-v2.json.gz", "rb") as stream:
        catalog = json.load(stream)["providers"]
    return {key: catalog[key] for key in (
        "minimax", "minimax-coding-plan", "deepseek", "google", "openai", "zhipuai",
    )}


@pytest.mark.parametrize("failure", ["invalid-root", "connected-effort", "connected-missing-field", "connected-builtin"])
def test_public_catalog_refresh_changes_capabilities_only_on_request(
    app_client, mock_upstream, tmp_path, caplog, failure,
):
    client = app_client
    downloads = []
    fixture = catalog_fixture()
    model = fixture["minimax"]["models"]["MiniMax-M4"]
    model["capabilities"]["reasoning"]["effort"] = ["low", "high"]
    fixture["302ai"] = {"models": {
        "bad-effort": {
            **model,
            "id": "bad-effort",
            "api": {"chat-completions": {"base_url": "https://api.302.ai/v1"}},
            "capabilities": {"reasoning": {"effort": ["ultra"]}},
        },
        "missing-modalities": {**model, "id": "missing-modalities", "api": {}},
    }}
    del fixture["302ai"]["models"]["missing-modalities"]["modalities"]
    del next(iter(fixture["zhipuai"]["models"].values()))["modalities"]
    pending = [json.dumps(fixture).encode()]
    if failure == "invalid-root":
        pending.append(b'{"error": "incomplete"}')
    else:
        if failure == "connected-effort":
            model["capabilities"]["reasoning"]["effort"] = ["ultra"]
        elif failure == "connected-missing-field":
            del model["modalities"]
            del model["api"]
        else:
            del next(iter(fixture["deepseek"]["models"].values()))["modalities"]
        pending.append(json.dumps(fixture).encode())

    def respond(request):
        if request.url.host == "models.dev":
            downloads.append(request)
            assert request.method == "GET"
            assert str(request.url) == "https://models.dev/experimental/v2.0/api.json"
            assert not request.content
            assert not {"authorization", "cookie", "referer", "x-amadeus-token"} & request.headers.keys()
            return httpx.Response(200, stream=httpx.ByteStream(pending.pop(0)))
        assert str(request.url) == "https://api.minimax.io/v1/models"
        assert request.headers["Authorization"] == "Bearer fake"
        return httpx.Response(200, json={"data": [{"id": "MiniMax-M4"}, {"id": "new-chat"}]})

    mock_upstream(respond)
    profile = submit(client, base_url="https://api.minimax.io/v1", api_key="fake")
    assert profile.status_code == 200
    provider_id = profile.json()["provider_id"]

    def capabilities():
        response = client.get(f"/api/providers/{provider_id}/models")
        response.raise_for_status()
        rows = {row["id"]: row for row in response.json()["catalog"]}
        assert rows["new-chat"]["callable"] and rows["new-chat"]["thinking_control"] is None
        return [item["value"] for item in rows["MiniMax-M4"]["thinking_control"]["options"]]

    assert capabilities() == ["low", "medium", "high", "xhigh", "max"]
    assert not downloads
    response = client.post("/api/providers/model-catalog/refresh")
    assert response.status_code == 200
    assert capabilities() == ["low", "high"]
    assert "Skipped 3 invalid models.dev catalog rows" in caplog.text
    cache = tmp_path / "models-dev-v2.json.gz"
    cached = cache.read_bytes()
    failed = client.post("/api/providers/model-catalog/refresh")
    assert failed.status_code == 502
    assert failed.json()["detail"]["code"] == "model_catalog_refresh_failed"
    assert capabilities() == ["low", "high"]
    assert cache.read_bytes() == cached
    assert len(downloads) == 2


def test_catalog_refresh_uses_https_proxy_without_origin_credentials(app_client, monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:8888")
    payload = json.dumps(catalog_fixture()).encode()

    initialize_transport = httpx.AsyncHTTPTransport.__init__
    proxy_hosts = {}

    def initialize(self, **kwargs):
        initialize_transport(self, **kwargs)
        if proxy := kwargs.get("proxy"):
            proxy_hosts[self] = proxy.url.host

    async def respond(self, request):
        if proxy_hosts.get(self) != "proxy.invalid":
            return httpx.Response(503)
        assert request.url.host == "models.dev"
        assert not {"authorization", "proxy-authorization", "cookie", "referer", "x-amadeus-token"} & request.headers.keys()
        return httpx.Response(200, stream=httpx.ByteStream(payload))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "__init__", initialize)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    assert app_client.post("/api/providers/model-catalog/refresh").status_code == 200


def test_catalog_refresh_keeps_event_loop_responsive(app_client, mock_upstream, monkeypatch, tmp_path):
    payload = json.dumps(catalog_fixture()).encode()
    mock_upstream(lambda request: httpx.Response(200, stream=httpx.ByteStream(payload)))
    writing = Event()
    resume = Event()
    open_gzip = gzip.open
    cache_reads = []

    def blocked_write(path, mode):
        if mode == "rb" and path == tmp_path / "models-dev-v2.json.gz":
            cache_reads.append(path)
        if mode == "wb":
            writing.set()
            assert resume.wait(timeout=10)
        return open_gzip(path, mode)

    monkeypatch.setattr(gzip, "open", blocked_write)
    with ThreadPoolExecutor(max_workers=2) as pool:
        refresh = pool.submit(app_client.post, "/api/providers/model-catalog/refresh")
        try:
            assert writing.wait(timeout=10)
            health = pool.submit(app_client.get, "/health")
            assert health.result(timeout=2).status_code == 200
        finally:
            resume.set()
        assert refresh.result(timeout=10).status_code == 200
    assert app_client.get("/api/providers").status_code == 200
    assert not cache_reads


def test_startup_reads_catalog_before_serving_requests(request, monkeypatch, tmp_path):
    cached = tmp_path / "models-dev-v2.json.gz"
    with gzip.open(cached, "wt", encoding="utf-8") as stream:
        json.dump({"schema": 2, "verified_at": "2099-01-01T00:00:00+00:00", "providers": catalog_fixture()}, stream)

    reads = []
    open_gzip = gzip.open

    def record_open(path, mode):
        if path == cached:
            reads.append(get_ident())
        return open_gzip(path, mode)

    monkeypatch.setattr(gzip, "open", record_open)
    client = request.getfixturevalue("app_client")
    loop_thread = client.portal.call(get_ident)
    assert reads and loop_thread not in reads
    reads.clear()
    assert client.get("/api/providers").status_code == 200
    assert not reads


@pytest.mark.parametrize("reuse", [False, True])
def test_each_connect_failure_restores_durable_runtime_and_key(connect, monkeypatch, reuse):
    client, store = connect
    if reuse:
        profile_id = submit(client, api_key="original").json()["provider_id"]
        before = client.portal.call(db.get_provider_configuration, profile_id)
        old_adapter = providers.provider_registry.snapshot(profile_id, allow_unavailable=True).adapter
    else:
        before_ids = {row["provider_id"] for row in client.portal.call(db.list_provider_configurations)}

    for step in ("save", "list", "check"):
        with monkeypatch.context() as m:
            if step == "save":
                original = store.set

                def fail_after_write(provider, value):
                    original(provider, value)
                    if value == "replacement":
                        raise RuntimeError("private detail")

                m.setattr(store, "set", fail_after_write)
            elif step == "list":
                m.setattr(
                    OpenAICompatibleAdapter,
                    "list_models",
                    AsyncMock(side_effect=ProviderRequestError("custom", 429)),
                )
            else:
                async def fail(*args, **kwargs):
                    raise ProviderRequestError("custom", 402)
                    yield

                m.setattr(OpenAICompatibleAdapter, "get_chat_stream", fail)
            response = submit(client, api_key="replacement", model_id="chosen", **({"provider_id": profile_id} if reuse else {}))
        assert response.json()["detail"]["step"] == step
        assert response.status_code == {"save": 502, "list": 429, "check": 402}[step]
        assert "private detail" not in response.text
        if reuse:
            assert client.portal.call(db.get_provider_configuration, profile_id) == before
            assert store.get(profile_id) == "original"
            assert providers.provider_registry.snapshot(profile_id, allow_unavailable=True).adapter is old_adapter
        else:
            assert {row["provider_id"] for row in client.portal.call(db.list_provider_configurations)} == before_ids
            assert not store.keys


def test_second_check_failure_keeps_pending_profile_and_key(connect, monkeypatch):
    client, store = connect
    profile_id = submit(client, api_key="original").json()["provider_id"]
    before = client.portal.call(db.get_provider_configuration, profile_id)
    monkeypatch.setattr(
        providers,
        "check_selected_model_chat",
        AsyncMock(side_effect=providers.HTTPException(401, detail={"code": "credential_rejected"})),
    )
    response = submit(client, model_id="chosen")
    assert response.status_code == 401
    assert response.json()["detail"]["step"] == "check"
    assert client.portal.call(db.get_provider_configuration, profile_id) == before
    assert store.get(profile_id) == "original"


def test_first_builtin_connect_uses_the_default_model(connect, monkeypatch):
    client, _ = connect
    provider_id = "deepseek"
    model = "deepseek-flash"
    assert client.portal.call(db.get_provider_configuration, provider_id) is None
    adapter_class = type(providers.provider_registry.snapshot(provider_id).adapter)
    monkeypatch.setattr(adapter_class, "list_models", AsyncMock(return_value=[model]))

    async def stream(self, **kwargs):
        assert kwargs["api_key"] == "fake"
        assert kwargs["model"] == model
        yield {"content": "OK"}

    monkeypatch.setattr(adapter_class, "get_chat_stream", stream)
    response = client.post("/api/providers/connect", json={"provider_id": provider_id, "api_key": "fake"})
    assert response.status_code == 200, response.text

    check = client.post(f"/api/providers/{provider_id}/chat-check", json={"model_id": model})
    assert check.status_code == 200, check.text
    assert check.json() == {"provider_id": provider_id, "model_id": model, "ok": True}
    assert response.json()["model_id"] == model
    assert response.json()["check"] == {"ok": True, "code": "ok"}
    row = client.portal.call(db.get_provider_configuration, provider_id)
    assert row["default_model"] == model and row["selector_admission"] == "admitted"
    assert providers.provider_registry.snapshot(provider_id).model_id == model
    conversation = client.post("/api/conversations", json={"session_id": "first-connect", "provider_id": provider_id})
    assert conversation.status_code == 201, conversation.text
    assert conversation.json()["model_id"] == model


def test_builtin_connect_uses_same_steps(connect, monkeypatch):
    client, _ = connect
    for provider_id in ("deepseek", "glm", "openai", "gemini"):
        adapter = providers.provider_registry.snapshot(provider_id, allow_unavailable=True).adapter
        model = next(d.default_model for d in providers.provider_registry.list_definitions() if d.id == provider_id)
        with monkeypatch.context() as m:
            m.setattr(type(adapter), "list_models", AsyncMock(return_value=[model]))

            async def stream(*args, **kwargs):
                yield {"content": "OK"}

            m.setattr(type(adapter), "get_chat_stream", stream)
            response = client.post(
                "/api/providers/connect",
                json={"provider_id": provider_id, "model_id": model, "api_key": "fake"},
            )
        assert response.status_code == 200
        assert response.json()["provider_id"] == provider_id
        assert response.json()["check"]["ok"] is True


@pytest.mark.parametrize("provider_id", ["deepseek", "glm", "openai", "gemini"])
def test_builtin_key_can_discover_and_use_an_uncatalogued_model_without_default_access(app_client, mock_upstream, provider_id):
    client = app_client
    provider = next(row for row in client.get("/api/providers").json() if row["id"] == provider_id)
    model_id = f"{provider_id}-new-model"
    list_requests = []
    list_status = 200

    def respond(request):
        if provider_id == "gemini":
            assert request.headers["x-goog-api-key"] == "fake"
        else:
            assert request.headers["Authorization"] == "Bearer fake"
        if request.method == "GET":
            assert request.url.path.endswith("/models")
            list_requests.append(request)
            if list_status != 200:
                return httpx.Response(list_status)
            if provider_id == "gemini":
                return httpx.Response(200, json={"models": [{
                    "name": f"models/{model_id}", "displayName": "New Model",
                    "supportedGenerationMethods": ["generateContent"],
                }]})
            return httpx.Response(200, json={"data": [{"id": model_id, "display_name": "New Model"}]})

        assert request.method == "POST"
        if provider_id == "gemini":
            assert request.url.path.endswith(f"/models/{model_id}:streamGenerateContent")
            event = {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}
        else:
            assert json.loads(request.content)["model"] == model_id
            if provider_id == "openai":
                assert request.url.path.endswith("/responses")
                event = {"type": "response.output_text.delta", "delta": "OK"}
            else:
                assert request.url.path.endswith("/chat/completions")
                event = {"choices": [{"delta": {"content": "OK"}}]}
        return httpx.Response(200, text=f"data: {json.dumps(event)}\n\n", headers={"Content-Type": "text/event-stream"})

    mock_upstream(respond)
    response = client.post("/api/providers/connect", json={"provider_id": provider_id, "api_key": "fake"})
    assert response.status_code == 200, response.text
    assert response.json()["models"] == [model_id]
    assert response.json()["model_id"] is None
    assert response.json()["check"] == {"ok": False, "code": "model_selection_required"}
    listed = client.get(f"/api/providers/{provider_id}/models").json()
    row = next(row for row in listed["catalog"] if row["id"] == model_id)
    assert row["display_name"] == "New Model"
    assert row["lifecycle"] == "unverified" and row["persona_certification"] == "not_evaluated"
    assert row["callable"] is True and row["thinking_control"] is None
    assert listed["preferred_model_id"] == provider["default_model"]
    check = client.post(f"/api/providers/{provider_id}/chat-check", json={"model_id": model_id})
    assert check.status_code == 200, check.text

    # Drive discovery invalidation through the public credential endpoint.
    saved = client.post(f"/api/providers/{provider_id}/credentials", json={"api_key": "fake"})
    assert saved.status_code == 200, saved.text
    response = client.post("/api/conversations", json={
        "session_id": "new-model", "provider_id": provider_id, "model_id": model_id,
    })
    assert response.status_code == 201, response.text
    assert response.json()["model_id"] == model_id
    assert len(list_requests) == 2

    list_status = 429
    cached = client.get(f"/api/providers/{provider_id}/models?refresh=true").json()
    assert cached["discovery_status"] == "failed_using_cache" and cached["models"] == [model_id]


def test_missing_catalog_does_not_take_over_a_labelled_profile(connect):
    client, _ = connect
    labeled = submit(client, catalog_id="paid-plan").json()
    plain = submit(client).json()
    assert plain["provider_id"] != labeled["provider_id"]
    assert submit(client).json()["provider_id"] == plain["provider_id"]


@pytest.mark.parametrize("reuse", [False, True])
def test_save_failure_after_partial_configuration_is_compensated(connect, monkeypatch, reuse):
    client, store = connect
    if reuse:
        provider_id = submit(client, api_key="original").json()["provider_id"]
        before = client.portal.call(db.get_provider_configuration, provider_id)
    else:
        before = client.portal.call(db.list_provider_configurations)

    for failure in ("durable_write", "registration"):
        with monkeypatch.context() as m:
            if failure == "durable_write":
                save = providers.save_provider_configuration

                async def partial(*args, **kwargs):
                    await save(*args, **kwargs)
                    raise RuntimeError("after commit")

                m.setattr(providers, "save_provider_configuration", partial)
            else:
                m.setattr(
                    providers,
                    "configure_custom_provider",
                    Mock(side_effect=RuntimeError("register failed")),
                )
            response = submit(client, model_id="chosen", api_key="replacement", **({"provider_id": provider_id} if reuse else {}))
        assert response.status_code == 502 and response.json()["detail"]["step"] == "save"
        if reuse:
            assert client.portal.call(db.get_provider_configuration, provider_id) == before
            assert store.get(provider_id) == "original"
        else:
            assert client.portal.call(db.list_provider_configurations) == before
            assert not store.keys


@pytest.fixture(params=["deepseek", "custom"])
def connected_target(connect, monkeypatch, request):
    client, store = connect
    target = request.param
    model = "chosen" if target == "custom" else providers.provider_registry.snapshot(target).model_id
    adapter_class = type(providers.provider_registry.snapshot(target).adapter)
    monkeypatch.setattr(adapter_class, "list_models", AsyncMock(return_value=[model]))
    chat_keys = []

    async def stream(self, **kwargs):
        chat_keys.append(kwargs["api_key"])
        yield {"content": "OK"}

    monkeypatch.setattr(adapter_class, "get_chat_stream", stream)
    address = {"base_url": "https://connect.invalid/v1"} if target == "custom" else {"provider_id": target}
    first = client.post("/api/providers/connect", json={**address, "model_id": model, "api_key": "original"})
    assert first.status_code == 200, first.text
    profile_id = first.json()["provider_id"]
    chat_keys.clear()
    return client, store, {"provider_id": profile_id}, profile_id, model, adapter_class, chat_keys


def test_reconnect_and_rejected_reconnect_preserve_state(connected_target, monkeypatch):
    client, store, address, profile_id, model, adapter_class, chat_keys = connected_target

    # Rejected reconnect restores the working key and keeps conversations callable.
    before = client.portal.call(db.get_provider_configuration, profile_id)

    async def reject_list_models(self, *, api_key):
        if api_key == "rejected":
            raise ProviderRequestError(profile_id, 401)
        return [model]

    with monkeypatch.context() as m:
        m.setattr(adapter_class, "list_models", reject_list_models)
        response = client.post("/api/providers/connect", json={**address, "api_key": "rejected"})
    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "credential_rejected", "step": "list"}}
    assert client.portal.call(db.get_provider_configuration, profile_id) == before
    assert store.get(profile_id) == "original"
    assert client.post("/api/conversations", json={
        "session_id": "reconnect", "provider_id": profile_id,
    }).status_code == 201
    assert client.post(f"/api/providers/{profile_id}/chat-check", json={"model_id": model}).status_code == 200
    assert chat_keys == ["original"]

    # Key-only reconnect without a model preserves selection and every admission state.
    chat_check = AsyncMock(side_effect=AssertionError("key-only reconnect must only list models"))
    monkeypatch.setattr(providers, "check_selected_model_chat", chat_check)
    for admission in ("admitted", "manual", "pending"):
        before = client.portal.call(db.get_provider_configuration, profile_id)
        client.portal.call(db.update_provider_selector_admission, profile_id, admission, before["configuration_version"])
        response = client.post("/api/providers/connect", json={**address, "api_key": f"replacement-{admission}"})
        assert response.status_code == 200, response.text
        assert response.json()["model_id"] == model
        assert response.json()["check"] == {"ok": False, "code": "not_checked"}
        after = client.portal.call(db.get_provider_configuration, profile_id)
        assert after["default_model"] == model and after["selector_admission"] == admission
        assert store.get(profile_id) == f"replacement-{admission}"
        chat_check.assert_not_called()
        assert client.post("/api/conversations", json={
            "session_id": f"reconnect-{admission}", "provider_id": profile_id,
        }).status_code == 201


def test_connect_rejects_blank_display_name_before_saving(connect, monkeypatch):
    client, store = connect
    before = client.portal.call(db.list_provider_configurations)
    cache_get = AsyncMock(side_effect=AssertionError("blank name must not reach discovery"))
    monkeypatch.setattr(providers.provider_model_cache, "get", cache_get)
    for target in ("deepseek", "custom"):
        address = {"provider_id": target} if target == "deepseek" else {"base_url": "https://connect.invalid/v1"}
        for name in ("", "   ", "\t\n"):
            response = client.post("/api/providers/connect", json={**address, "display_name": name, "api_key": "fake"})
            assert response.status_code == 422
            assert response.json() == {"detail": {"code": "invalid_provider_configuration", "step": "save"}}
            assert client.portal.call(db.list_provider_configurations) == before
            assert not store.keys
            cache_get.assert_not_called()


@pytest.mark.parametrize("missing", ["http_404", "unsupported"])
def test_service_without_a_model_list_still_connects(connect, monkeypatch, missing):
    client, store = connect
    if missing == "http_404":
        monkeypatch.setattr(
            OpenAICompatibleAdapter,
            "list_models",
            AsyncMock(side_effect=ProviderRequestError("custom", 404)),
        )
    else:
        disable_custom_discovery(monkeypatch)
    first = submit(client, api_key="fake")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["models"] == [] and body["models_listed"] is False
    assert body["model_id"] is None and body["check"] == {"ok": False, "code": "model_selection_required"}
    profile_id = body["provider_id"]
    assert store.get(profile_id) == "fake"
    second = submit(client, model_id="typed-by-hand")
    assert second.status_code == 200, second.text
    assert second.json()["provider_id"] == profile_id
    assert second.json()["check"] == {"ok": True, "code": "ok"} and second.json()["models_listed"] is False
    row = client.portal.call(db.get_provider_configuration, profile_id)
    assert row["selector_admission"] == "admitted" and row["default_model"] == "typed-by-hand"


def test_an_unreachable_address_still_fails_the_listing_step(connect, monkeypatch):
    client, _ = connect
    monkeypatch.setattr(OpenAICompatibleAdapter, "list_models", AsyncMock(side_effect=httpx.ConnectError("x")))
    response = submit(client, api_key="fake")
    assert response.status_code == 502
    assert response.json() == {"detail": {"code": "address_unreachable", "step": "list"}}


def test_labels_decide_which_profile_a_connect_reuses(connect):
    client, store = connect
    plain = submit(client, api_key="plain-key").json()["provider_id"]
    # A label adopts the unlabelled profile at the address (made before labels existed) ...
    adopted = submit(client, provider_id=plain, api_key="plan-key", catalog_id="plan")
    assert adopted.json()["provider_id"] == plain
    assert client.portal.call(db.get_provider_configuration, plain)["catalog_id"] == "plan"
    # ... and no label never takes over a labelled one.
    other = submit(client, api_key="relay-key")
    assert other.json()["provider_id"] != plain
    assert store.get(plain) == "plan-key"
    assert client.portal.call(db.get_provider_configuration, plain)["catalog_id"] == "plan"


@pytest.fixture(params=["http_404", "unsupported"])
def listless(connect, monkeypatch, request):
    """A service without a model list, already connected with a key that works."""
    client, store = connect
    if request.param == "http_404":
        monkeypatch.setattr(
            OpenAICompatibleAdapter,
            "list_models",
            AsyncMock(side_effect=ProviderRequestError("custom", 404)),
        )
    else:
        disable_custom_discovery(monkeypatch)
    response = submit(client, api_key="original", model_id="chosen")
    assert response.status_code == 200, response.text
    return client, store, response.json()["provider_id"]


def test_no_list_reconnect_preserves_key_admission_and_checks_when_needed(listless, monkeypatch):
    client, store, profile_id = listless

    # 1. Reconnect with a kept model and no new key does not run chat check.
    with monkeypatch.context() as m:
        chat_check = AsyncMock(side_effect=AssertionError("no key was written"))
        m.setattr(providers, "check_selected_model_chat", chat_check)
        response = submit(client)
        assert response.status_code == 200, response.text
        assert response.json()["check"] == {"ok": False, "code": "not_checked"}
        assert store.get(profile_id) == "original"
        chat_check.assert_not_called()

    # 2. Refused new key keeps the old key and durable configuration intact.
    before = client.portal.call(db.get_provider_configuration, profile_id)
    with monkeypatch.context() as m:
        m.setattr(
            providers,
            "check_selected_model_chat",
            AsyncMock(side_effect=providers.HTTPException(401, detail={"code": "credential_rejected"})),
        )
        rejected = submit(client, provider_id=profile_id, api_key="rejected")
    assert rejected.status_code == 401
    assert rejected.json() == {"detail": {"code": "credential_rejected", "step": "check"}}
    assert store.get(profile_id) == "original"
    assert client.portal.call(db.get_provider_configuration, profile_id) == before

    # 3. Accepted new key verifies against the kept model and preserves admission.
    chat_keys = []

    async def stream(self, **kwargs):
        chat_keys.append((kwargs["api_key"], kwargs["model"]))
        yield {"content": "OK"}

    monkeypatch.setattr(OpenAICompatibleAdapter, "get_chat_stream", stream)
    for admission in ("admitted", "manual", "pending"):
        chat_keys.clear()
        row = client.portal.call(db.get_provider_configuration, profile_id)
        client.portal.call(db.update_provider_selector_admission, profile_id, admission, row["configuration_version"])
        response = submit(client, provider_id=profile_id, api_key=f"replacement-{admission}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["model_id"] == "chosen" and body["models_listed"] is False
        assert body["check"] == {"ok": True, "code": "ok"}
        assert chat_keys == [(f"replacement-{admission}", "chosen")]
        assert store.get(profile_id) == f"replacement-{admission}"
        after = client.portal.call(db.get_provider_configuration, profile_id)
        assert after["default_model"] == "chosen" and after["selector_admission"] == admission


def test_no_list_reconnect_without_a_key_or_a_kept_model_says_nothing(connect, monkeypatch):
    client, store = connect
    monkeypatch.setattr(
        OpenAICompatibleAdapter,
        "list_models",
        AsyncMock(side_effect=ProviderRequestError("custom", 404)),
    )
    chat_check = AsyncMock(side_effect=AssertionError("nothing to check"))
    monkeypatch.setattr(providers, "check_selected_model_chat", chat_check)
    # No model was ever chosen: a new key is kept and the model is still to be typed.
    profile_id = submit(client, api_key="first").json()["provider_id"]
    waiting = submit(client, provider_id=profile_id, api_key="second")
    assert waiting.json()["check"] == {"ok": False, "code": "model_selection_required"}
    assert store.get(profile_id) == "second"
    chat_check.assert_not_called()


def test_a_failed_connect_gives_an_adopted_profile_its_blank_label_back(connect, monkeypatch):
    client, store = connect
    profile_id = submit(client, api_key="original", model_id="chosen").json()["provider_id"]
    before = client.portal.call(db.get_provider_configuration, profile_id)
    assert before["catalog_id"] is None
    monkeypatch.setattr(
        OpenAICompatibleAdapter,
        "list_models",
        AsyncMock(side_effect=ProviderRequestError("custom", 401)),
    )
    response = submit(client, provider_id=profile_id, api_key="rejected", catalog_id="plan")
    assert response.status_code == 401 and response.json()["detail"]["step"] == "list"
    assert client.portal.call(db.get_provider_configuration, profile_id) == before
    assert store.get(profile_id) == "original"


def test_a_label_adopts_the_oldest_of_two_unlabelled_profiles(connect):
    client, store = connect
    made = [
        client.post(
            "/api/providers/custom-profiles",
            json={"display_name": name, "base_url": "https://connect.invalid/v1"},
        ).json()["provider_id"]
        for name in ("a", "b")
    ]
    rows = {row["provider_id"]: row for row in client.portal.call(db.list_provider_configurations)}
    oldest = min(made, key=lambda provider_id: (rows[provider_id]["created_at_utc"], provider_id))
    other = next(provider_id for provider_id in made if provider_id != oldest)
    untouched = rows[other]
    assert submit(client, api_key="plan-key", catalog_id="plan").json()["provider_id"] == oldest
    assert client.portal.call(db.get_provider_configuration, oldest)["catalog_id"] == "plan"
    assert client.portal.call(db.get_provider_configuration, other) == untouched
    assert store.get(other) is None


def test_connect_by_custom_provider_id_rekeys_and_rolls_back_only_target(connect, monkeypatch):
    client, store = connect
    alpha_id = client.post("/api/providers/custom-profiles", json={
        "display_name": "Alpha", "base_url": "https://connect.invalid/v1", "default_model": "chosen",
    }).json()["provider_id"]
    beta_id = client.post("/api/providers/custom-profiles", json={
        "display_name": "Beta", "base_url": "https://connect.invalid/v1", "default_model": "chosen",
    }).json()["provider_id"]
    gamma_id = client.post("/api/providers/custom-profiles", json={
        "display_name": "Gamma", "base_url": "https://connect.invalid/v1", "default_model": "chosen",
        "catalog_id": "plan",
    }).json()["provider_id"]
    store.set(alpha_id, "key-alpha")
    store.set(beta_id, "key-beta")

    # Rekeying Beta via provider_id updates only beta_id and preserves its display_name.
    ok = client.post("/api/providers/connect", json={"provider_id": beta_id, "api_key": "key-beta-2"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["provider_id"] == beta_id
    assert store.get(beta_id) == "key-beta-2"
    assert store.get(alpha_id) == "key-alpha"
    assert client.portal.call(db.get_provider_configuration, beta_id)["display_name"] == "Beta"
    assert client.portal.call(db.get_provider_configuration, alpha_id)["display_name"] == "Alpha"

    # Rekeying Gamma preserves its existing catalog_id when omitted from connect payload.
    gamma_ok = client.post("/api/providers/connect", json={"provider_id": gamma_id, "api_key": "key-gamma"})
    assert gamma_ok.status_code == 200, gamma_ok.text
    assert client.portal.call(db.get_provider_configuration, gamma_id)["catalog_id"] == "plan"

    # Failed list_models rolls back only beta_id's key and leaves alpha_id untouched.
    before_beta = client.portal.call(db.get_provider_configuration, beta_id)
    before_alpha = client.portal.call(db.get_provider_configuration, alpha_id)
    monkeypatch.setattr(
        OpenAICompatibleAdapter,
        "list_models",
        AsyncMock(side_effect=ProviderRequestError("custom", 401)),
    )
    failed = client.post("/api/providers/connect", json={"provider_id": beta_id, "api_key": "rejected"})
    assert failed.status_code == 401
    assert failed.json()["detail"]["step"] == "list"
    assert store.get(beta_id) == "key-beta-2"
    assert store.get(alpha_id) == "key-alpha"
    assert client.portal.call(db.get_provider_configuration, beta_id) == before_beta
    assert client.portal.call(db.get_provider_configuration, alpha_id) == before_alpha


def test_connect_rejects_unknown_disabled_and_legacy_custom_provider_ids(connect):
    client, _store = connect
    gamma_id = client.post("/api/providers/custom-profiles", json={
        "display_name": "Disabled", "base_url": "https://connect.invalid/v1",
    }).json()["provider_id"]
    assert client.delete(f"/api/providers/custom-profiles/{gamma_id}").status_code == 200

    for bad_id in ("custom:00000000-0000-0000-0000-000000000000", gamma_id, "custom"):
        resp = client.post("/api/providers/connect", json={"provider_id": bad_id, "api_key": "any-key"})
        assert resp.status_code == 422, (bad_id, resp.text)
        assert resp.json()["detail"]["code"] == "invalid_provider_configuration"
