"""Regression tests for the test-isolation sentinel scenarios (audit P0).

A small sample of the suite is run in a child pytest process against a
throwaway copy of the backend, with a real-looking configuration aimed at an
empty sentinel directory:

* inherited_env: the shell that starts pytest already exports
  AMADEUS_DB_PATH / AMADEUS_DATA_DIR pointing at the sentinel directory, a
  fake DEEPSEEK_API_KEY, a fake custom provider address and model, and the
  two local_transport security switches turned on;
* dotenv_file: backend/.env (the file app/config.py loads) contains the same
  values. PYTHON_DOTENV_DISABLED is removed from the child environment, so
  only tests/conftest.py itself can stop the file from being loaded.

The copied tests/conftest.py is the one under test. After the run the
sentinel directory must still be empty, the fake key must not be visible to
app code, the custom provider must keep its code defaults and both security
switches must read as off. Without the isolation each scenario wrote 7 files into the
sentinel directory (5 SQLite databases, .migration.lock and
.migration-v11.complete).

The copy lives under tmp_path, so the repository never gets a backend/.env.
"""
from __future__ import annotations

import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "sk-sentinel-fake-value-not-a-key"
# Inherited only in the inherited_env scenario. The address does not exist
# (.invalid is a reserved top-level domain) and is never contacted.
INHERITED_ONLY_VALUES = {
    "AMADEUS_CUSTOM_PROVIDER_BASE_URL": "http://sentinel-custom-provider.invalid:9/v1",
    "AMADEUS_CUSTOM_PROVIDER_MODEL": "sentinel-fake-model",
    "AMADEUS_ALLOW_REMOTE_SOVITS": "1",
    "AMADEUS_ALLOW_MISSING_WS_ORIGIN": "1",
}

PROBE_TEST = '''
import asyncio
import os

import pytest

INHERITED_ONLY_KEYS = {inherited_only_keys!r}


def test_sentinel_configuration_does_not_reach_app_code():
    from app import config, db
    from app.security import local_transport
    from app.services.provider_runtime import custom_provider_settings

    sentinel = os.path.realpath(os.environ["AMADEUS_SENTINEL_DIR"])
    assert config.DEEPSEEK_API_KEY != "{fake_key}"
    assert os.environ.get("DEEPSEEK_API_KEY") is None
    assert os.environ.get("AMADEUS_DB_PATH") is None
    data_root = db.get_data_root()
    assert not os.path.realpath(str(data_root)).startswith(sentinel), data_root

    # Real database initialization writes into the isolated temp dir, never the sentinel dir.
    asyncio.run(db.init_db())
    assert (data_root / "control.sqlite3").is_file()

    for key in INHERITED_ONLY_KEYS:
        assert os.environ.get(key) is None, key
    # The shared "custom" provider was registered with the code defaults.
    custom = custom_provider_settings()
    assert custom["base_url"] == "http://127.0.0.1:1234/v1"
    assert custom["default_model"] == "local-model"
    # Both local_transport security switches read as off.
    with pytest.raises(ValueError, match="loopback"):
        local_transport.sovits_tts_url("http://sentinel-tts.invalid:9880")
'''.format(fake_key=FAKE_KEY, inherited_only_keys=sorted(INHERITED_ONLY_VALUES))


def _copy_minimal_backend(dst: Path) -> None:
    ignore = shutil.ignore_patterns("__pycache__", ".env")
    for name in ("app", "characters"):
        shutil.copytree(BACKEND_ROOT / name, dst / name, ignore=ignore)
    shutil.copy2(BACKEND_ROOT / "pytest.ini", dst / "pytest.ini")
    tests = dst / "tests"
    tests.mkdir()
    shutil.copy2(BACKEND_ROOT / "tests" / "conftest.py", tests / "conftest.py")
    (tests / "test_zz_sentinel_probe.py").write_text(PROBE_TEST, encoding="utf-8")


@pytest.fixture(scope="module")
def throwaway_backend(tmp_path_factory) -> Path:
    backend = tmp_path_factory.mktemp("sentinel-backend") / "backend"
    _copy_minimal_backend(backend)
    return backend


def _files_under(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


@pytest.mark.parametrize("scenario", ["inherited_env", "dotenv_file"])
def test_sentinel_configuration_is_never_used(tmp_path, throwaway_backend, scenario):
    sentinel = tmp_path / "sentinel"
    sentinel.mkdir()
    backend = throwaway_backend
    dotenv_path = backend / ".env"

    sentinel_values = {
        "AMADEUS_DB_PATH": str(sentinel / "amadeus.db"),
        "AMADEUS_DATA_DIR": str(sentinel),
        "DEEPSEEK_API_KEY": FAKE_KEY,
    }
    env = dict(os.environ)
    for key in ("PYTHON_DOTENV_DISABLED", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST"):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["AMADEUS_SENTINEL_DIR"] = str(sentinel)
    if scenario == "inherited_env":
        dotenv_path.unlink(missing_ok=True)
        env.update(sentinel_values)
        env.update(INHERITED_ONLY_VALUES)
    else:
        for key in (*sentinel_values, *INHERITED_ONLY_VALUES):
            env.pop(key, None)
        dotenv_path.write_text(
            "".join(f"{key}={value}\n" for key, value in sentinel_values.items()),
            encoding="utf-8",
        )

    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
            cwd=str(backend),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=600,
        )
    finally:
        dotenv_path.unlink(missing_ok=True)

    assert _files_under(sentinel) == []
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    assert FAKE_KEY not in result.stdout + result.stderr


def test_credential_store_is_in_memory_and_windows_store_is_refused():
    from app.services import credentials

    assert os.environ.get("AMADEUS_CREDENTIAL_BACKEND") == "memory"
    assert credentials.WINDOWS_CREDENTIAL_STORE_CONSTRUCTED is False
    assert isinstance(credentials.credential_store, credentials.InMemoryCredentialStore)
    reloaded = runpy.run_path(credentials.__file__)
    assert reloaded["WINDOWS_CREDENTIAL_STORE_CONSTRUCTED"] is False
    assert isinstance(reloaded["credential_store"], reloaded["InMemoryCredentialStore"])
    with pytest.raises(RuntimeError, match="must not construct WindowsCredentialStore"):
        credentials.WindowsCredentialStore()


def test_shared_tts_sidecar_stand_in_matches_real_offline_result(monkeypatch):
    """conftest's offline_tts_sidecar returns what the real code returns when
    nothing listens on 9880 and SOVITS_SIDECAR_COMMAND is unset; supervisors
    built by tests keep the real methods."""
    import asyncio
    from dataclasses import asdict

    from app.services.tts_sidecar import SidecarSupervisor, sidecar_supervisor

    monkeypatch.setattr(
        httpx.AsyncClient,
        "get",
        AsyncMock(side_effect=httpx.ConnectError("unreachable")),
    )
    real = SidecarSupervisor()
    assert "ensure_available" not in vars(real)
    assert os.environ.get("SOVITS_SIDECAR_COMMAND") is None

    async def run():
        real_state = asdict(await real.ensure_available())
        real.state = SidecarSupervisor().state
        real_health = await real.health()
        stand_in_state = asdict(await sidecar_supervisor.ensure_available())
        sidecar_supervisor.state = SidecarSupervisor().state
        stand_in_health = await sidecar_supervisor.health()
        return real_state, real_health, stand_in_state, stand_in_health

    real_state, real_health, stand_in_state, stand_in_health = asyncio.run(run())
    assert stand_in_state == real_state
    assert stand_in_health == real_health
    assert real_health == {
        "ok": False,
        "status": "degraded",
        "url": None,
        "managed": False,
        "error": "no compatible GPT-SoVITS endpoint on ports 9880-9890",
    }
