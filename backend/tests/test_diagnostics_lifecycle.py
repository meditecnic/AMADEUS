"""Lifecycle-only integration tests for diagnostics health exposure."""

import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import pytest

from app.services.diagnostics import DiagnosticRuntime


class _BrokenStore:
    def initialize(self):
        raise sqlite3.OperationalError("cannot open C:\\private\\diagnostics.sqlite3")


def test_runtime_failure_is_redacted_and_never_raises():
    runtime = DiagnosticRuntime(store_factory=_BrokenStore)
    assert runtime.start() is False
    assert runtime.public_health() == {
        "state": "degraded",
        "observing": False,
        "mapping_fallbacks": 0,
        "cumulative_failures": 1,
        "last_failure_time": runtime.public_health()["last_failure_time"],
        "last_error_category": "open_failed",
    }
    assert "private" not in str(runtime.public_health())


def test_broken_diagnostics_store_does_not_block_application_startup(
    tmp_path,
    monkeypatch,
):
    from app import main
    from app.routers import system_api
    from app.services import diagnostics

    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    broken_runtime = DiagnosticRuntime(store_factory=_BrokenStore)
    monkeypatch.setattr(diagnostics, "diagnostic_runtime", broken_runtime)
    monkeypatch.setattr(main, "diagnostic_runtime", broken_runtime)
    monkeypatch.setattr(system_api, "diagnostic_runtime", broken_runtime)
    with patch(
        "app.main.sidecar_supervisor.ensure_available",
        new=AsyncMock(return_value=SimpleNamespace(url=None)),
    ), patch(
        "app.main.sidecar_supervisor.close",
        new=AsyncMock(),
    ):
        with TestClient(app=main.app, base_url="http://localhost", headers={"host": "localhost", "origin": "http://localhost:1420"}) as client:
            response = client.get("/health/dependencies")
    assert response.status_code == 200
    body = response.json()
    assert set(body["dependencies"]["diagnostics"]) == {
        "state",
        "observing",
        "mapping_fallbacks",
        "cumulative_failures",
        "last_failure_time",
        "last_error_category",
    }
    assert body["dependencies"]["diagnostics"]["state"] == "degraded"
    assert body["status"] in {"ready", "degraded"}
    assert "path" not in str(body["dependencies"]["diagnostics"]).lower()


@pytest.mark.asyncio
async def test_diagnostics_sweep_loop_runs_immediately_then_waits_one_day(tmp_path, monkeypatch):
    from app import main
    from app.services.diagnostics import diagnostic_runtime

    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    calls = []
    swept = asyncio.Event()
    observed_timeouts = []
    real_wait_for = asyncio.wait_for

    def record_sweep():
        calls.append("sweep")
        swept.set()

    async def spy_wait_for(awaitable, timeout):
        observed_timeouts.append(timeout)
        return await real_wait_for(awaitable, timeout)

    monkeypatch.setattr(type(diagnostic_runtime), "sweep_best_effort", staticmethod(record_sweep))
    monkeypatch.setattr(main.asyncio, "wait_for", spy_wait_for)
    async with main.lifespan(main.app):
        await real_wait_for(swept.wait(), timeout=2.0)
        # Allow the sweep loop to yield into its daily wait.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert calls == ["sweep"]
    assert 24 * 60 * 60 in observed_timeouts
