from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.services import tts_sidecar
from app.services.tts_sidecar import SidecarState, SidecarSupervisor


def _install_http(monkeypatch, handler):
    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        tts_sidecar.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )


def _openapi_ok() -> httpx.Response:
    return httpx.Response(200, json={"paths": {"/tts": {}}})


@pytest.mark.asyncio
async def test_configured_weights_are_loaded_before_existing_endpoint_is_ready(monkeypatch, tmp_path):
    gpt_weight = tmp_path / "kurisu.ckpt"
    sovits_weight = tmp_path / "kurisu.pth"
    monkeypatch.setenv("SOVITS_GPT_WEIGHTS", str(gpt_weight))
    monkeypatch.setenv("SOVITS_SOVITS_WEIGHTS", str(sovits_weight))
    weight_calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return _openapi_ok()
        if request.url.path in {"/set_gpt_weights", "/set_sovits_weights"}:
            weight_calls.append((request.url.path, request.url.params["weights_path"]))
            return httpx.Response(200, json={"message": "success"})
        raise httpx.ConnectError("unexpected", request=request)

    _install_http(monkeypatch, handler)
    supervisor = SidecarSupervisor()
    state = await supervisor.ensure_available()

    assert state.status == "ready"
    assert state.url == "http://127.0.0.1:9880"
    assert weight_calls == [
        ("/set_gpt_weights", str(gpt_weight)),
        ("/set_sovits_weights", str(sovits_weight)),
    ]


@pytest.mark.asyncio
async def test_http_200_weight_rejection_does_not_report_ready(monkeypatch, tmp_path):
    monkeypatch.setenv("SOVITS_GPT_WEIGHTS", str(tmp_path / "kurisu.ckpt"))
    monkeypatch.setenv("SOVITS_SOVITS_WEIGHTS", str(tmp_path / "kurisu.pth"))
    weight_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return _openapi_ok()
        weight_paths.append(request.url.path)
        return httpx.Response(200, json={"message": "weight loading failed"})

    _install_http(monkeypatch, handler)
    supervisor = SidecarSupervisor()
    state = await supervisor.ensure_available()

    assert state.status == "degraded"
    assert state.error == "configured GPT-SoVITS weights failed to load"
    assert weight_paths == ["/set_gpt_weights"]


@pytest.mark.asyncio
async def test_partial_weight_configuration_is_degraded(monkeypatch, tmp_path):
    monkeypatch.setenv("SOVITS_GPT_WEIGHTS", str(tmp_path / "kurisu.ckpt"))
    monkeypatch.delenv("SOVITS_SOVITS_WEIGHTS", raising=False)
    weight_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return _openapi_ok()
        weight_calls.append(request.url.path)
        return httpx.Response(200, json={"message": "success"})

    _install_http(monkeypatch, handler)
    supervisor = SidecarSupervisor()
    state = await supervisor.ensure_available()

    assert state.status == "degraded"
    assert state.error == "configured GPT-SoVITS weights failed to load"
    assert weight_calls == []


@pytest.mark.asyncio
async def test_health_reprobes_a_sidecar_that_died_after_ready_and_reloads_weights(monkeypatch, tmp_path):
    monkeypatch.setenv("SOVITS_GPT_WEIGHTS", str(tmp_path / "kurisu.ckpt"))
    monkeypatch.setenv("SOVITS_SOVITS_WEIGHTS", str(tmp_path / "kurisu.pth"))
    alive = True
    weight_loads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not alive:
            raise httpx.ConnectError("sidecar stopped", request=request)
        if request.url.path == "/openapi.json":
            return _openapi_ok()
        if request.url.path in {"/set_gpt_weights", "/set_sovits_weights"}:
            weight_loads.append(request.url.path)
            return httpx.Response(200, json={"message": "success"})
        raise httpx.ConnectError("unreachable", request=request)

    _install_http(monkeypatch, handler)
    supervisor = SidecarSupervisor()

    first = await supervisor.health()
    assert first["ok"] is True
    assert len(weight_loads) == 2

    alive = False
    down = await supervisor.health()
    assert down["ok"] is False
    assert down["status"] == "degraded"

    # When the sidecar comes back, weights must be loaded again because ready state cleared.
    alive = True
    recovered = await supervisor.health()
    assert recovered["ok"] is True
    assert len(weight_loads) == 4


@pytest.fixture
def managed_sidecar(monkeypatch):
    monkeypatch.setenv("SOVITS_SIDECAR_COMMAND", "python fake_sidecar.py --port {port}")
    state = {
        "compatible_ports": set(),
        "occupied_ports": set(),
        "openapi_probes": [],
        "weight_loads": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        port = request.url.port
        if request.url.path == "/openapi.json":
            state["openapi_probes"].append(port)
            if port in state["compatible_ports"]:
                return _openapi_ok()
            raise httpx.ConnectError("down", request=request)
        if request.url.path in {"/set_gpt_weights", "/set_sovits_weights"}:
            state["weight_loads"].append((port, request.url.path))
            return httpx.Response(200, json={"message": "success"})
        if port in state["occupied_ports"]:
            return httpx.Response(200, text="other service")
        raise httpx.ConnectError("unused", request=request)

    _install_http(monkeypatch, handler)
    supervisor = SidecarSupervisor()
    process = MagicMock(returncode=None)
    process.wait = AsyncMock()

    def terminate():
        process.returncode = -15

    process.terminate.side_effect = terminate
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr("app.services.tts_sidecar.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr("app.services.tts_sidecar.asyncio.sleep", AsyncMock())
    clock = MagicMock(return_value=100.0)
    monkeypatch.setattr("app.services.tts_sidecar.monotonic", clock)
    return supervisor, process, spawn, clock, state


@pytest.mark.asyncio
async def test_concurrent_health_starts_only_one_sidecar(monkeypatch, tmp_path):
    real_sleep = asyncio.sleep
    monkeypatch.setenv("SOVITS_SIDECAR_COMMAND", "python fake_sidecar.py --port {port}")
    monkeypatch.setenv("SOVITS_GPT_WEIGHTS", str(tmp_path / "kurisu.ckpt"))
    monkeypatch.setenv("SOVITS_SOVITS_WEIGHTS", str(tmp_path / "kurisu.pth"))
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    monkeypatch.delenv("PYTHONUTF8", raising=False)

    running = False
    weight_loads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json" and running:
            return _openapi_ok()
        if request.url.path in {"/set_gpt_weights", "/set_sovits_weights"} and running:
            weight_loads.append(request.url.path)
            return httpx.Response(200, json={"message": "success"})
        raise httpx.ConnectError("not up", request=request)

    _install_http(monkeypatch, handler)
    supervisor = SidecarSupervisor()
    process = MagicMock(returncode=None)

    async def launch(*args, **kwargs):
        nonlocal running
        await real_sleep(0)
        running = True
        return process

    spawn = AsyncMock(side_effect=launch)
    monkeypatch.setattr("app.services.tts_sidecar.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr("app.services.tts_sidecar.asyncio.sleep", AsyncMock())

    results = await asyncio.gather(*(supervisor.health() for _ in range(5)))

    spawn.assert_awaited_once()
    assert spawn.await_args.args == ("python", "fake_sidecar.py", "--port", "9880")
    assert spawn.await_args.kwargs["env"]["PYTHONIOENCODING"] == "utf-8"
    # UTF-8 mode also changes how Python reads its own site files, and stops the Windows package from starting.
    assert "PYTHONUTF8" not in spawn.await_args.kwargs["env"]
    assert weight_loads == ["/set_gpt_weights", "/set_sovits_weights"]
    assert all(
        result == {
            "ok": True,
            "status": "ready",
            "url": "http://127.0.0.1:9880",
            "managed": True,
            "error": None,
        }
        for result in results
    )


@pytest.mark.asyncio
async def test_failed_and_occupied_ports_expand_and_retry_next_port(managed_sidecar):
    supervisor, process, spawn, _clock, state = managed_sidecar

    async def launch(*args, **kwargs):
        port = int(args[-1])
        if port == 9880:
            return MagicMock(returncode=1)
        state["compatible_ports"].add(port)
        return process

    spawn.side_effect = launch
    state_result = await supervisor.ensure_available()

    assert state_result == SidecarState("ready", "http://127.0.0.1:9881", True, None)
    assert [call.args[-1] for call in spawn.await_args_list] == ["9880", "9881"]

    # Occupied port 9880 skips launching on 9880 and expands {port} for 9881.
    supervisor2 = SidecarSupervisor()
    state["compatible_ports"].clear()
    state["occupied_ports"].add(9880)
    spawn.reset_mock()

    async def launch_9881(*args, **kwargs):
        state["compatible_ports"].add(int(args[-1]))
        return process

    spawn.side_effect = launch_9881
    state2 = await supervisor2.ensure_available()
    assert state2 == SidecarState("ready", "http://127.0.0.1:9881", True, None)
    assert [call.args[-1] for call in spawn.await_args_list] == ["9881"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exit", "timeout"])
async def test_failed_launch_cools_down_but_probes_external_sidecars(managed_sidecar, monkeypatch, tmp_path, failure):
    supervisor, process, spawn, clock, state = managed_sidecar
    monkeypatch.setenv("SOVITS_GPT_WEIGHTS", str(tmp_path / "kurisu.ckpt"))
    monkeypatch.setenv("SOVITS_SOVITS_WEIGHTS", str(tmp_path / "kurisu.pth"))
    if failure == "exit":
        process.returncode = 1

    failed = await supervisor.health()

    assert failed == {
        "ok": False,
        "status": "degraded",
        "url": None,
        "managed": False,
        "error": "no compatible GPT-SoVITS endpoint on ports 9880-9890",
    }
    assert spawn.await_count == 11
    assert [call.args[-1] for call in spawn.await_args_list] == [str(port) for port in range(9880, 9891)]
    if failure == "timeout":
        process.terminate.assert_called_once()
        process.wait.assert_awaited_once()
    else:
        process.terminate.assert_not_called()

    clock.return_value += supervisor.STARTUP_COOLDOWN_SECONDS - 1
    state["openapi_probes"].clear()
    results = await asyncio.gather(*(supervisor.health() for _ in range(5)))

    assert all(result == failed for result in results)
    assert spawn.await_count == 11
    assert len(state["openapi_probes"]) == 5 * 11

    # Discovery must reach later ports even while managed launches cool down.
    state["compatible_ports"].add(9884)
    recovered = await supervisor.health()

    assert recovered == {
        "ok": True,
        "status": "ready",
        "url": "http://127.0.0.1:9884",
        "managed": False,
        "error": None,
    }
    assert spawn.await_count == 11
    assert state["weight_loads"] == [(9884, "/set_gpt_weights"), (9884, "/set_sovits_weights")]


@pytest.mark.asyncio
async def test_failed_launch_retries_after_cooldown(managed_sidecar, monkeypatch):
    supervisor, process, spawn, clock, _state = managed_sidecar
    monkeypatch.setattr(supervisor, "STARTUP_COOLDOWN_SECONDS", 2.0)
    process.returncode = 1
    await supervisor.ensure_available()
    assert spawn.await_count == 11

    clock.return_value += 1.99
    await supervisor.ensure_available()
    assert spawn.await_count == 11

    clock.return_value = 102.0
    await supervisor.ensure_available()
    assert spawn.await_count == 22


@pytest.mark.asyncio
async def test_ready_ensure_available_does_not_reprobe_or_restart(managed_sidecar):
    supervisor, _, spawn, _, state = managed_sidecar
    state["compatible_ports"].add(9880)
    ready = await supervisor.ensure_available()
    assert ready.status == "ready"
    state["openapi_probes"].clear()
    spawn.reset_mock()

    results = await asyncio.gather(*(supervisor.ensure_available() for _ in range(5)))

    assert all(s is ready for s in results)
    assert state["openapi_probes"] == []
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_command_keeps_probing_without_launching(managed_sidecar, monkeypatch):
    supervisor, _, spawn, _, state = managed_sidecar
    monkeypatch.delenv("SOVITS_SIDECAR_COMMAND")

    assert (await supervisor.health())["status"] == "degraded"
    assert state["openapi_probes"] == [9880]
    state["compatible_ports"].add(9880)
    assert (await supervisor.health())["ok"] is True
    spawn.assert_not_awaited()


def test_lifespan_does_not_block_on_slow_sidecar_probe_and_cancels_on_shutdown(monkeypatch, tmp_path):
    import time
    from fastapi.testclient import TestClient
    import app.main as main
    from app.db import reset_initialization_cache

    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    probe_started = asyncio.Event()
    probe_cancelled = False

    async def slow_probe():
        nonlocal probe_cancelled
        probe_started.set()
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            probe_cancelled = True
            raise
        return SidecarState("degraded", None, False, "slow")

    monkeypatch.setattr(main.sidecar_supervisor, "ensure_available", slow_probe)
    monkeypatch.setattr(main.sidecar_supervisor, "close", AsyncMock())
    t0 = time.monotonic()
    with TestClient(main.app, base_url="http://localhost") as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        assert time.monotonic() - t0 < 5.0
    assert probe_started.is_set()
    assert probe_cancelled is True


@pytest.mark.asyncio
async def test_tts_and_replay_do_not_spawn_sidecar_after_health_resets_not_probed(
    monkeypatch, tmp_path
):
    """P2-2 regression: after health() resets state to not_probed, neither TTS nor replay spawns a sidecar."""
    from app import db, models
    from app.services import tts_queue, voice_cache
    from app.services.conversations import conversation_service

    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("SOVITS_SIDECAR_COMMAND", "python fake_sidecar.py --port {port}")
    db.reset_initialization_cache()
    await db.init_db()

    compatible_ports: set[int] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json" and request.url.port in compatible_ports:
            return _openapi_ok()
        raise httpx.ConnectError("down", request=request)

    _install_http(monkeypatch, handler)
    supervisor = SidecarSupervisor()
    process = MagicMock(returncode=None)
    process.wait = AsyncMock()
    process.terminate.side_effect = lambda: setattr(process, "returncode", -15)

    async def launch(*args, **kwargs):
        compatible_ports.add(int(args[-1]))
        return process

    spawn = AsyncMock(side_effect=launch)
    monkeypatch.setattr("app.services.tts_sidecar.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr("app.services.tts_sidecar.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(tts_sidecar, "sidecar_supervisor", supervisor)

    # 1. Initial health() launches the sidecar once and marks it ready.
    first = await supervisor.health()
    assert first["ok"] is True
    assert spawn.await_count == 1

    # 2. Sidecar stops; health() detects it and resets state to not_probed before reprobing.
    compatible_ports.clear()
    reprobe_reached = asyncio.Event()
    real_ensure = supervisor.ensure_available

    never_set = asyncio.Event()

    async def pause_on_reprobe():
        reprobe_reached.set()
        await never_set.wait()
        return await real_ensure()

    monkeypatch.setattr(supervisor, "ensure_available", pause_on_reprobe)
    health_task = asyncio.create_task(supervisor.health())
    await reprobe_reached.wait()
    health_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await health_task
    monkeypatch.setattr(supervisor, "ensure_available", real_ensure)
    assert supervisor.state.status == "not_probed"
    assert spawn.await_count == 1

    # 3. With state == not_probed and no active startup warmup, TTS and replay must NOT spawn a sidecar.
    manager = tts_queue.TTSQueueManager()
    manager.sovits_url = "http://127.0.0.1:9880"
    manager.emotion_ref_map = {"neutral": {"ref_audio_path": "ref.wav", "prompt_text": "test"}}
    posted_urls: list[str] = []

    class FakeClient:
        is_closed = False

        async def post(self, url, json=None):
            posted_urls.append(url)
            return httpx.Response(200, content=b"RIFF\x00\x00\x00\x00WAVE")

        async def aclose(self):
            self.is_closed = True

    manager.client = FakeClient()
    monkeypatch.setattr(tts_queue, "tts_manager", manager)

    audio = await manager.synthesize_async("こんにちは。", "neutral")
    assert audio.startswith(b"RIFF")
    assert posted_urls == ["http://127.0.0.1:9880/tts"]
    assert spawn.await_count == 1

    conv = await conversation_service.get_or_create_default("p22-owner", "steins_gate")
    cid = conv["id"]
    mid = int(
        await models.save_message(
            "p22-owner",
            "assistant",
            "[emotion:neutral] こんにちは。",
            worldline="steins_gate",
            conversation_id=cid,
        )
    )
    assert supervisor.state.status == "not_probed"
    replayed = await voice_cache.replay_message_audio(
        worldline="steins_gate",
        session_id="p22-owner",
        conversation_id=cid,
        message_id=mid,
    )
    assert replayed["cached"] is False
    assert supervisor.state.status == "not_probed"
    assert posted_urls == ["http://127.0.0.1:9880/tts", "http://127.0.0.1:9880/tts"]
    assert spawn.await_count == 1


@pytest.mark.asyncio
async def test_cancelling_waiting_tts_during_lifespan_warmup_keeps_warmup_alive_and_spawns_once(
    monkeypatch, tmp_path
):
    """P2-2 regression: cancelling a TTS caller waiting on startup warmup must not cancel warmup or double-spawn."""
    import app.main as main
    from app import db
    from app.services import tts_queue

    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("SOVITS_SIDECAR_COMMAND", "python fake_sidecar.py --port {port}")
    db.reset_initialization_cache()

    real_sleep = asyncio.sleep
    compatible_ports: set[int] = set()
    occupied_ports: set[int] = {9880}
    spawn_started = asyncio.Event()
    allow_ready = asyncio.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        port = request.url.port
        if request.url.path == "/openapi.json":
            if port in compatible_ports:
                return _openapi_ok()
            raise httpx.ConnectError("not ready", request=request)
        if port in occupied_ports:
            return httpx.Response(200, text="other service")
        raise httpx.ConnectError("unused", request=request)

    _install_http(monkeypatch, handler)
    supervisor = SidecarSupervisor()
    process = MagicMock(returncode=None)
    process.wait = AsyncMock()
    process.terminate.side_effect = lambda: setattr(process, "returncode", -15)

    async def launch(*args, **kwargs):
        port = int(args[-1])
        spawn_started.set()

        async def _mark_ready():
            await allow_ready.wait()
            compatible_ports.add(port)

        asyncio.create_task(_mark_ready())
        return process

    async def fast_sleep(_delay):
        await real_sleep(0.01)

    spawn = AsyncMock(side_effect=launch)
    monkeypatch.setattr("app.services.tts_sidecar.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr("app.services.tts_sidecar.asyncio.sleep", fast_sleep)
    monkeypatch.setattr(tts_sidecar, "sidecar_supervisor", supervisor)
    monkeypatch.setattr(main, "sidecar_supervisor", supervisor)

    manager = tts_queue.TTSQueueManager()
    manager.sovits_url = "http://127.0.0.1:9880"
    manager.emotion_ref_map = {"neutral": {"ref_audio_path": "ref.wav", "prompt_text": "test"}}
    posted_urls: list[str] = []

    class FakeClient:
        is_closed = False

        async def post(self, url, json=None):
            posted_urls.append(url)
            return httpx.Response(200, content=b"RIFF\x00\x00\x00\x00WAVE")

        async def aclose(self):
            self.is_closed = True

    manager.client = FakeClient()
    monkeypatch.setattr(tts_queue, "tts_manager", manager)
    monkeypatch.setattr(main, "tts_manager", manager)

    async with main.lifespan(main.app):
        await asyncio.wait_for(spawn_started.wait(), timeout=2.0)
        assert spawn.await_count == 1
        assert supervisor.state.status == "not_probed"

        # A TTS call arrives mid-warmup and is cancelled by a user interrupt.
        interrupted_tts = asyncio.create_task(manager.synthesize_async("こんにちは。", "neutral"))
        await real_sleep(0.03)
        assert not interrupted_tts.done()
        interrupted_tts.cancel()
        with pytest.raises(asyncio.CancelledError):
            await interrupted_tts

        # Shared warmup must still complete uninterrupted and reach port 9881 with spawn count == 1.
        allow_ready.set()
        audio = await asyncio.wait_for(manager.synthesize_async("こんにちは。", "neutral"), timeout=2.0)
        assert audio.startswith(b"RIFF")
        assert supervisor.state.status == "ready"
        assert supervisor.state.url == "http://127.0.0.1:9881"
        assert manager.sovits_url == "http://127.0.0.1:9881"
        assert posted_urls == ["http://127.0.0.1:9881/tts"]
        assert spawn.await_count == 1
