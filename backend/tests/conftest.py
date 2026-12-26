import hashlib
import http.client
import math
import os
import shutil
import sqlite3
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import httpx
from fastapi.testclient import TestClient

# ---------------------------------------------------------------------------
# User-directory isolation (audit P0).
#
# Some paths are resolved at import time (for example
# app.services.tts_queue looks up the reference clips while it is imported, and
# app.config loads backend/.env on import). Test modules import app code during collection,
# before any fixture runs, so the environment is prepared here, when pytest
# imports this conftest and before any test module (and therefore any app
# module) is imported.
# ---------------------------------------------------------------------------

# Path-like variables read by backend/app and backend/scripts. An inherited
# value would point tests at real files, so they are removed for the whole
# session and again before every test. A test may still set its own value
# with monkeypatch; that takes effect normally.
_CLEARED_PATH_ENV_KEYS = (
    "AMADEUS_DB_PATH",  # app/db.py: takes precedence over AMADEUS_DATA_DIR
    "AMADEUS_ASSET_PACK_DIR",  # app/routers/asset_pack.py
    "ASSETS_DIR",  # app/config.py (default: repo desktop/public/assets)
    "AMADEUS_REF_NEUTRAL",  # app/config.py reference audio paths ...
    "AMADEUS_REF_TSUNDERE",
    "AMADEUS_REF_EMBARRASSED",
    "AMADEUS_REF_INTELLECTUAL",
    "AMADEUS_REF_HAPPY",
    "AMADEUS_REF_SURPRISED",
    "AMADEUS_REF_ANNOYED",
    "AMADEUS_REF_DISAPPOINTED",
    "AMADEUS_REF_SAD",  # ... (default: <data root>/voice-pack/ref)
    "AMADEUS_VAD_MODEL",  # app/services/speech.py
    "SENSEVOICE_MODEL",  # app/services/speech.py
    "SENSEVOICE_TOKENS",  # app/services/speech.py
    "SOVITS_GPT_WEIGHTS",  # app/services/tts_sidecar.py
    "SOVITS_SOVITS_WEIGHTS",  # app/services/tts_sidecar.py
    "SOVITS_SIDECAR_COMMAND",  # app/services/tts_sidecar.py (launches a process)
    "SOVITS_SIDECAR_CWD",  # app/services/tts_sidecar.py
    # Model caches: never read or fill the user's Hugging Face cache.
    "HF_HUB_CACHE",
    "TRANSFORMERS_CACHE",
    "SENTENCE_TRANSFORMERS_HOME",
)
# Secrets and real-network switches read by backend/app and backend/scripts.
# An inherited value would hand tests a real key or let them reach a real
# service, so they are cleared exactly like the path variables above (session
# start and before every test). A test may still set its own fake value with
# monkeypatch; that takes effect normally.
_CLEARED_SECRET_ENV_KEYS = (
    "AMADEUS_LOCAL_API_TOKEN",  # optional local transport authentication
    "DEEPSEEK_API_KEY",  # app/config.py
    "TAVILY_API_KEY",  # app/services/search.py env fallback
    "FIRECRAWL_API_KEY",  # app/services/search.py env fallback
    "SOVITS_URL",  # app/config.py TTS endpoint (default: 127.0.0.1)
    "HF_TOKEN",  # Hugging Face libraries
    "HUGGING_FACE_HUB_TOKEN",
    # app/services/provider_runtime.py reads these two while it is imported
    # and registers the shared "custom" provider with them. An inherited base
    # URL would end up in the provider registry (and an invalid one makes
    # normalize_custom_base_url fail at collection).
    "AMADEUS_CUSTOM_PROVIDER_BASE_URL",
    # Not a secret: cleared only so the registry's default model is the code
    # default ("local-model") on every machine.
    "AMADEUS_CUSTOM_PROVIDER_MODEL",
    # app/security/local_transport.py security switches.
    "AMADEUS_ALLOW_REMOTE_SOVITS",  # allows a non-loopback TTS address
    "AMADEUS_ALLOW_MISSING_WS_ORIGIN",  # accepts WebSockets without Origin
)
_CLEARED_ENV_KEYS = (*_CLEARED_PATH_ENV_KEYS, *_CLEARED_SECRET_ENV_KEYS)
# Opt-in for tests marked real_credential_store: set to 1 to let them construct
# the real Windows Credential Manager store. Unset by default.
_REAL_CREDENTIAL_STORE_OPT_IN = os.environ.get("AMADEUS_TEST_REAL_CREDENTIAL_STORE", "").strip() == "1"
# Opt-in for tests marked real_embedding: a local, already-populated Hugging
# Face cache directory to read the model from (offline). Unset by default.
_REAL_EMBEDDING_HF_HOME = os.environ.get("AMADEUS_TEST_HF_HOME", "").strip()

_SESSION_ROOT = Path(tempfile.mkdtemp(prefix="amadeus-tests-"))
_SESSION_HOME = _SESSION_ROOT / "home"


def _isolated_env(data_dir: Path, home_dir: Path) -> dict[str, str]:
    return {
        "AMADEUS_DATA_DIR": str(data_dir),
        "HOME": str(home_dir),
        "USERPROFILE": str(home_dir),  # Path.home() on Windows
        "APPDATA": str(home_dir / "AppData" / "Roaming"),  # data root default on Windows
        "LOCALAPPDATA": str(home_dir / "AppData" / "Local"),
        "HF_HOME": _REAL_EMBEDDING_HF_HOME or str(home_dir / ".cache" / "huggingface"),
    }


_SESSION_ENV = _isolated_env(_SESSION_ROOT / "data", _SESSION_HOME)
_FIXED_ENV = {
    # app/config.py skips backend/.env when this is set: no real config/keys.
    "PYTHON_DOTENV_DISABLED": "1",
    # Never download models during tests.
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    # app/services/credentials.py picks its process-wide store when it is
    # imported; "memory" keeps it (and child processes) away from the
    # Windows Credential Manager. Must be set before any app import.
    "AMADEUS_CREDENTIAL_BACKEND": "memory",
    # Python child processes started by tests (CLI scripts, nested pytest)
    # write stdout/stderr as UTF-8 instead of the locale code page (cp1252
    # on English Windows cannot encode the Japanese the scripts print). The
    # parent side reads them with an explicit encoding="utf-8".
    "PYTHONIOENCODING": "utf-8",
}
_ORIGINAL_ENV = {
    key: os.environ.get(key)
    for key in (*_SESSION_ENV, *_FIXED_ENV, *_CLEARED_ENV_KEYS)
}
for _key in _CLEARED_ENV_KEYS:
    os.environ.pop(_key, None)
for _key in ("AMADEUS_DATA_DIR", "HOME", "APPDATA", "LOCALAPPDATA"):
    Path(_SESSION_ENV[_key]).mkdir(parents=True, exist_ok=True)
os.environ.update(_SESSION_ENV)
os.environ.update(_FIXED_ENV)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_embedding: needs the real SentenceTransformer embedding model; "
        "skipped unless AMADEUS_TEST_HF_HOME points at a local HF cache that has it",
    )
    config.addinivalue_line(
        "markers",
        "real_credential_store: may construct the real Windows Credential Manager store; "
        "skipped unless AMADEUS_TEST_REAL_CREDENTIAL_STORE=1",
    )


def pytest_unconfigure(config):
    for key, value in _ORIGINAL_ENV.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    shutil.rmtree(_SESSION_ROOT, ignore_errors=True)


@pytest.fixture(autouse=True)
def isolated_user_dirs(tmp_path_factory):
    """Point the data root and every home-directory variable at fresh temp dirs.

    Ordering is enforced by fixture dependency, not definition order: the
    ``monkeypatch`` override below requests this fixture, so isolation is set
    up before any fixture or test can use ``monkeypatch`` and is undone only
    after that ``monkeypatch`` has been undone. It uses its own MonkeyPatch,
    so a test calling ``monkeypatch.undo()`` cannot remove this isolation.
    """
    base = tmp_path_factory.mktemp("amadeus")
    data_dir = base / "data"
    home_dir = base / "home"
    data_dir.mkdir()
    home_dir.mkdir()
    mp = pytest.MonkeyPatch()
    try:
        for key in _CLEARED_ENV_KEYS:
            if key in os.environ:
                mp.delenv(key, raising=False)
        for key, value in _isolated_env(data_dir, home_dir).items():
            mp.setenv(key, value)
        for key, value in _FIXED_ENV.items():
            if os.environ.get(key) != value:
                mp.setenv(key, value)
        yield data_dir
    finally:
        mp.undo()


_CACHED_IMPORTS: dict[str, object] = {}


def _cached_sidecar():
    cached = _CACHED_IMPORTS.get("sidecar")
    if cached is None:
        from app.services.tts_sidecar import SidecarState, sidecar_supervisor

        cached = (SidecarState, sidecar_supervisor)
        _CACHED_IMPORTS["sidecar"] = cached
    return cached


def _cached_shared_services():
    cached = _CACHED_IMPORTS.get("shared_services")
    if cached is None:
        from app.services.conversations import conversation_service
        from app.services.memory import memory_service
        from app.services.model_catalog import model_catalog
        from app.services.provider_runtime import (
            deepseek_service,
            gemini_adapter,
            openai_adapter,
            provider_registry,
        )
        from app.services.search import search_service
        from app.services.tts_queue import tts_manager

        cached = (
            deepseek_service,
            openai_adapter,
            gemini_adapter,
            provider_registry,
            model_catalog,
            conversation_service,
            memory_service,
            search_service,
            tts_manager,
        )
        _CACHED_IMPORTS["shared_services"] = cached
    return cached


def _cached_credential_targets():
    cached = _CACHED_IMPORTS.get("credential_targets")
    if cached is None:
        from app.routers import providers, system_api
        from app.services import chat_turn_queue, credentials, foreground_flows, search
        from app.services.credentials import InMemoryCredentialStore
        from app.services.model_catalog import model_catalog
        from app.services.turn_pipeline import session_runtime

        cached = (
            credentials,
            chat_turn_queue,
            foreground_flows,
            providers,
            system_api,
            search,
            InMemoryCredentialStore,
            model_catalog,
            session_runtime,
        )
        _CACHED_IMPORTS["credential_targets"] = cached
    return cached


@pytest.fixture(scope="session", autouse=True)
def fast_ephemeral_sqlite():
    """Skip disk-platter sync barriers for throwaway test directories.

    SQLite transactions, rollback, WAL snapshots, PRAGMA quick_check/integrity_check,
    exclusive locking, and atomic os.replace() remain unchanged; only hardware
    power-loss fsync/FlushFileBuffers calls on ephemeral temp dirs are skipped.
    """
    original_connect = sqlite3.connect

    def fast_connect(*args, **kwargs):
        connection = original_connect(*args, **kwargs)
        is_readonly = bool(kwargs.get("uri")) and args and "mode=ro" in str(args[0])
        if not is_readonly and kwargs.get("timeout") != 0:
            try:
                connection.execute("PRAGMA synchronous=OFF")
            except sqlite3.Error:
                pass
        return connection

    def noop_fsync(_fd):
        return None

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sqlite3, "connect", fast_connect)
        mp.setattr(os, "fsync", noop_fsync)
        yield


# ---------------------------------------------------------------------------
# Offline TTS sidecar.
#
# app.main's lifespan calls sidecar_supervisor.ensure_available() and
# /health/dependencies calls sidecar_supervisor.health(), which probes it
# again while the state is not "ready". The real methods GET
# http://127.0.0.1:9880/openapi.json (then /) -- a port fixed in
# app/services/tts_sidecar.py, independent of SOVITS_URL -- so a test that
# starts the whole app would reach a GPT-SoVITS server running on the same
# machine. By default the shared sidecar_supervisor instance is given
# stand-ins that return exactly what the real code returns when nothing
# listens on 9880 and SOVITS_SIDECAR_COMMAND is unset. A test that needs
# other behaviour still patches these methods itself. SidecarSupervisor()
# instances built by a test (tests/test_tts_sidecar.py) are not affected.
# ---------------------------------------------------------------------------
_OFFLINE_SIDECAR_ERROR = "no compatible GPT-SoVITS endpoint on ports 9880-9890"


@pytest.fixture(autouse=True)
def offline_tts_sidecar(isolated_user_dirs):
    """Replace the shared sidecar_supervisor's network-facing methods.

    Instance attributes are set and removed through the instance ``__dict__``
    (the real methods stay on the class), and the ``monkeypatch`` override
    below depends on this fixture, so a test's own replacement is undone
    before this one is.
    """
    SidecarState, sidecar_supervisor = _cached_sidecar()

    async def ensure_available():
        sidecar_supervisor.state = SidecarState("degraded", None, False, _OFFLINE_SIDECAR_ERROR)
        return sidecar_supervisor.state

    async def health():
        # Same steps as SidecarSupervisor.health(); a "ready" state is
        # treated as stopped because nothing is listening.
        if sidecar_supervisor.state.status == "ready" and sidecar_supervisor.state.url:
            sidecar_supervisor.state = SidecarState("not_probed", None, False, "sidecar stopped")
            sidecar_supervisor._weights_ready_url = None
        if sidecar_supervisor.state.status != "ready":
            await sidecar_supervisor.ensure_available()
        state = sidecar_supervisor.state
        return {"ok": state.status == "ready", "status": state.status, "url": state.url, "managed": state.managed, "error": state.error}

    async def close():
        return None

    instance_dict = vars(sidecar_supervisor)
    saved = {name: instance_dict[name] for name in ("state", "_weights_ready_url") if name in instance_dict}
    replaced = {"ensure_available": ensure_available, "health": health, "close": close}
    previous = {name: instance_dict[name] for name in replaced if name in instance_dict}
    instance_dict.update(replaced)
    try:
        yield sidecar_supervisor
    finally:
        for name in replaced:
            if name in previous:
                instance_dict[name] = previous[name]
            else:
                instance_dict.pop(name, None)
        instance_dict.update(saved)


@pytest.fixture(scope="session", autouse=True)
def forbid_external_http():
    """Reject non-local HTTP before the real transport opens a connection."""
    local_hosts = {"127.0.0.1", "::1", "localhost", "testserver"}

    def check(host):
        if host not in local_hosts:
            pytest.fail(f"external HTTP forbidden in tests: {host}", pytrace=False)

    async_send = httpx.AsyncHTTPTransport.handle_async_request
    sync_send = httpx.HTTPTransport.handle_request
    connect = http.client.HTTPConnection.connect

    async def guard_async(self, request):
        check(request.url.host)
        return await async_send(self, request)

    def guard_sync(self, request):
        check(request.url.host)
        return sync_send(self, request)

    def guard_connect(self):
        check(self.host)
        if self._tunnel_host is not None:
            check(self._tunnel_host)
        return connect(self)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(httpx.AsyncHTTPTransport, "handle_async_request", guard_async)
        mp.setattr(httpx.HTTPTransport, "handle_request", guard_sync)
        mp.setattr(http.client.HTTPConnection, "connect", guard_connect)
        yield


@pytest.fixture(scope="session", autouse=True)
def reuse_default_httpx_ssl_context():
    """Reuse httpx's default certifi SSLContext across the test session.

    On Windows Python 3.11.9 (OpenSSL 3.0.13), parsing certifi's CA bundle
    takes ~160-200 ms per httpx transport, and app.main.lifespan builds two
    AsyncClients on every TestClient startup. Only the default verify=True,
    cert=None path (without SSL_CERT_FILE/SSL_CERT_DIR overrides) is cached;
    custom SSL arguments still delegate to httpx's original create_ssl_context.
    """
    import httpx._config as httpx_config
    import httpx._transports.default as httpx_default_transport

    original = httpx_config.create_ssl_context
    lock = threading.Lock()
    cached_default = None

    def cached_create_ssl_context(verify=True, cert=None, trust_env=True):
        nonlocal cached_default
        if (
            verify is True
            and cert is None
            and (
                not trust_env
                or (
                    not os.environ.get("SSL_CERT_FILE")
                    and not os.environ.get("SSL_CERT_DIR")
                )
            )
        ):
            if cached_default is None:
                with lock:
                    if cached_default is None:
                        cached_default = original(verify=True, cert=None, trust_env=False)
            return cached_default
        return original(verify=verify, cert=cert, trust_env=trust_env)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(httpx, "create_ssl_context", cached_create_ssl_context)
        mp.setattr(httpx_config, "create_ssl_context", cached_create_ssl_context)
        mp.setattr(httpx_default_transport, "create_ssl_context", cached_create_ssl_context)
        yield


@pytest.fixture(autouse=True)
def clean_shared_service_method_overrides(isolated_user_dirs):
    services = _cached_shared_services()
    existing = [(service, set(vars(service))) for service in services]
    yield
    # Undoing an instance patch can restore a bound method as an attribute
    # and hide class-level patches installed by the next test.
    for service, before in existing:
        attrs = vars(service)
        for name in attrs.keys() - before:
            if callable(attrs[name]) and callable(getattr(type(service), name, None)):
                del attrs[name]


@pytest.fixture
def monkeypatch(isolated_user_dirs, offline_tts_sidecar, clean_shared_service_method_overrides):
    """Built-in ``monkeypatch``, made to depend on ``isolated_user_dirs``.

    It also depends on ``offline_tts_sidecar`` so that fixture's stand-ins
    are installed before, and removed after, anything a test patches.
    Shared service overrides are checked after the patches have been undone.
    """
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


# ---------------------------------------------------------------------------
# Offline embeddings.
#
# EmbeddingAdapter lazily loads jina through ONNX Runtime. Tests must not
# download it, so by default loading and encoding use a deterministic local
# stand-in returning a unit vector of the configured dimension. Prefixes such as
# "Query: " / "Document: " are ignored and the vector is built from hashed
# character n-grams, so texts sharing words still score as similar. Subclasses
# that override encode_* (e.g. test_memory_v11_api's stub) are unaffected.
# Tests that need the real model use @pytest.mark.real_embedding.
# ---------------------------------------------------------------------------
class _DeterministicVector(list):
    def tolist(self):
        return list(self)


class _DeterministicEmbeddingModel:
    def __init__(self, dimensions: int):
        self.dimensions = dimensions

    def encode(self, text, normalize_embeddings=True, **_kwargs):
        body = str(text)
        for prefix in ("Query: ", "Document: "):
            if body.startswith(prefix):
                body = body[len(prefix):]
                break
        body = body.strip().lower()
        vector = [0.0] * self.dimensions
        grams = [body[i:i + n] for n in (1, 2, 3) for i in range(len(body) - n + 1)]
        for gram in grams or [""]:
            digest = hashlib.sha256(gram.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "little") % self.dimensions
            vector[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0.0:
            vector[0], norm = 1.0, 1.0
        return _DeterministicVector(v / norm for v in vector)


@pytest.fixture(autouse=True)
def offline_embedding_model(request, monkeypatch):
    cached = _CACHED_IMPORTS.get("memory_embedding")
    if cached is None:
        from app.services.memory import EmbeddingAdapter, memory_service

        cached = (EmbeddingAdapter, memory_service)
        _CACHED_IMPORTS["memory_embedding"] = cached
    EmbeddingAdapter, memory_service = cached

    if request.node.get_closest_marker("real_embedding"):
        if not _REAL_EMBEDDING_HF_HOME:
            pytest.skip("real_embedding: set AMADEUS_TEST_HF_HOME to a local HF cache with the model")
        try:
            EmbeddingAdapter()._load()
        except Exception as exc:  # model missing from the offline cache
            pytest.skip(f"real_embedding: model unavailable offline ({type(exc).__name__})")
        # Do not let a stand-in cached by an earlier test leak into this one.
        if isinstance(getattr(memory_service.embedder, "_model", None), _DeterministicEmbeddingModel):
            monkeypatch.setattr(memory_service.embedder, "_model", None)
        return

    def _load(self):
        if self._model is None:
            self._model = _DeterministicEmbeddingModel(self.dimensions)
        return self._model

    monkeypatch.setattr(EmbeddingAdapter, "_load", _load)

    def _encode(self, text):
        return self._load().encode(text, normalize_embeddings=True).tolist()

    monkeypatch.setattr(EmbeddingAdapter, "_encode", _encode)


_ALLOW_REAL_CREDENTIAL_STORE = False


@pytest.fixture(scope="session", autouse=True)
def _install_credential_store_guard():
    from app.services import credentials

    assert not credentials.WINDOWS_CREDENTIAL_STORE_CONSTRUCTED, (
        "app.services.credentials was imported with the Windows Credential Manager store"
    )
    original_init = credentials.WindowsCredentialStore.__init__

    def _guarded_init(self, *args, **kwargs):
        if _ALLOW_REAL_CREDENTIAL_STORE:
            return original_init(self, *args, **kwargs)
        raise RuntimeError(
            "tests must not construct WindowsCredentialStore; "
            "mark the test real_credential_store if it really needs it"
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(credentials.WindowsCredentialStore, "__init__", _guarded_init)
        yield


@pytest.fixture(autouse=True)
def forbid_real_credential_store(request, isolated_user_dirs, _install_credential_store_guard):
    """Fail any attempt to construct WindowsCredentialStore during a test.

    Covers code that builds the store directly instead of using the
    process-wide ``credential_store``. Tests marked ``real_credential_store``
    are skipped unless AMADEUS_TEST_REAL_CREDENTIAL_STORE=1, and only then may
    construct it.
    Backed by a session-level guard so ``monkeypatch.undo()`` cannot lift it.
    """
    global _ALLOW_REAL_CREDENTIAL_STORE
    if not request.node.get_closest_marker("real_credential_store"):
        yield
        return
    if not _REAL_CREDENTIAL_STORE_OPT_IN:
        pytest.skip("real_credential_store: set AMADEUS_TEST_REAL_CREDENTIAL_STORE=1 to run")
    _ALLOW_REAL_CREDENTIAL_STORE = True
    try:
        yield
    finally:
        _ALLOW_REAL_CREDENTIAL_STORE = False


@pytest.fixture(autouse=True)
def isolated_provider_credentials(monkeypatch):
    """Keep tests out of the user's real Windows Credential Manager."""
    (
        credentials,
        chat_turn_queue,
        foreground_flows,
        providers,
        system_api,
        search,
        InMemoryCredentialStore,
        model_catalog,
        session_runtime,
    ) = _cached_credential_targets()

    store = InMemoryCredentialStore()
    store.set("deepseek", "test-provider-credential")
    monkeypatch.setattr(credentials, "credential_store", store)
    monkeypatch.setattr(foreground_flows, "credential_store", store)
    monkeypatch.setattr(chat_turn_queue, "credential_store", store)
    monkeypatch.setattr(session_runtime, "credential_store", store)
    monkeypatch.setattr(providers, "credential_store", store)
    monkeypatch.setattr("app.services.model_discovery.credential_store", store)
    monkeypatch.setattr("app.services.chatgpt_account.credential_store", store)
    monkeypatch.setattr(system_api, "credential_store", store)
    monkeypatch.setattr(search, "credential_store", store)
    search.search_service._calls.clear()
    search.search_service._cache.clear()
    providers.provider_model_cache.clear()
    model_catalog._discovered.clear()
    model_catalog._discovered_metadata.clear()
    return store


@pytest.fixture
def app_client(isolated_provider_credentials, tmp_path, monkeypatch):
    """Run the ASGI app in a managed portal without launching a TTS sidecar."""
    cached = _CACHED_IMPORTS.get("app_client")
    if cached is None:
        from app.db import reset_initialization_cache
        from app.main import app

        cached = (app, reset_initialization_cache)
        _CACHED_IMPORTS["app_client"] = cached
    app, reset_initialization_cache = cached

    monkeypatch.delenv('AMADEUS_DB_PATH', raising=False)
    monkeypatch.setenv('AMADEUS_DATA_DIR', str(tmp_path))
    reset_initialization_cache()

    with patch(
        "app.main.sidecar_supervisor.ensure_available",
        new=AsyncMock(return_value=SimpleNamespace(url=None)),
    ), patch(
        "app.main.sidecar_supervisor.close",
        new=AsyncMock(),
    ):
        with TestClient(app, base_url="http://localhost", headers={"host": "localhost", "origin": "http://localhost:1420"}) as client:
            yield client
    reset_initialization_cache()


@pytest.fixture(scope="session", autouse=True)
def isolated_speech_detector():
    """Endpoint tests use synthetic speech detection without model downloads."""
    from app.services.speech import speech_service

    service_class = type(speech_service)
    original = service_class.has_speech

    async def has_speech(self, *args, **kwargs):
        if self is speech_service:
            return True
        return await original(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(service_class, "has_speech", has_speech)
        yield
