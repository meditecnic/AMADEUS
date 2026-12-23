from __future__ import annotations

import asyncio
import hashlib
import io
import sys
import tarfile
import threading
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.services.speech import MODEL_PACKAGE, ModelFile, ModelSource, speech_service
from foreground_gates import env, voice_commit  # noqa: F401  (env is a fixture)

pytestmark = pytest.mark.timeout(30)

REAL_TRANSCRIBE = type(speech_service).transcribe_pcm


def _open_voice(env, stack):
    voice = env.voice(stack)
    voice.send({"type": "auth"})
    voice.expect("voice.ready")
    return voice


def test_quiet_speech_can_be_previewed_when_short_packets_miss_vad(env):
    from unittest.mock import AsyncMock

    env.monkeypatch.setattr(speech_service, "local_usable", lambda: True)
    env.monkeypatch.setattr(speech_service, "has_speech", AsyncMock(return_value=False))
    env.monkeypatch.setattr(speech_service, "preview_pcm", AsyncMock(return_value="先说这一句"))
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice.session.send_bytes(b"\x98\x00\x68\xff" * 24000)
        assert voice.expect("stt.partial", timeout=2)["content"] == "先说这一句"


def test_slow_preview_cannot_overtake_commit_or_build_a_backlog(env):
    started, release = threading.Event(), threading.Event()
    calls = []

    async def slow(pcm, *_):
        calls.append(len(pcm))
        started.set()
        await asyncio.to_thread(release.wait, 5)
        return "unfinished"

    env.monkeypatch.setattr(speech_service, "local_usable", lambda: True)
    env.monkeypatch.setattr(speech_service, "preview_pcm", slow)
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice.session.send_bytes(b"\x00\x10" * 48000)
        assert started.wait(3)
        for _ in range(3):
            voice.session.send_bytes(b"\x00\x10" * 48000)
        voice.send({"type": "voice.commit"})
        release.set()
        voice.expect("stt.final")
        voice.send({"type": "ping"})
        voice.expect("pong")
        assert calls == [96000]
        assert not any(f["type"] == "stt.partial" for f in voice.frames)


class _Server:

    def __init__(self):
        self.routes: dict[str, tuple[int, bytes]] = {}
        self.requests: list[dict] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _answer(self, body: bytes = b"") -> None:
                server.requests.append({"method": self.command, "path": self.path,
                                        "headers": dict(self.headers), "body": body})
                status, payload = server.routes.get(self.path, (404, b"missing"))
                self.send_response(status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self._answer()

            def do_POST(self):
                self._answer(self.rfile.read(int(self.headers.get("Content-Length", 0))))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    running = _Server()
    yield running
    running.close()


def _real_transcription(monkeypatch, server) -> None:
    monkeypatch.setattr(type(speech_service), "transcribe_pcm", REAL_TRANSCRIBE)
    monkeypatch.setattr(speech_service, "deepseek_asr_url", f"{server.url}/asr")


def test_fallback_off_sends_nothing_out(env, server):
    _real_transcription(env.monkeypatch, server)
    server.routes["/asr"] = (200, b'{"text": "should not be used", "duration_ms": 900}')
    settings = env.client.get("/api/voice/input").json()
    assert settings["deepseek_asr_fallback"]["enabled"] is False
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        error = voice.expect("voice.error")
    assert error["code"] == "stt_unavailable"
    assert server.requests == []


def test_fallback_on_sends_the_recording_to_deepseek_only(env, server):
    _real_transcription(env.monkeypatch, server)
    server.routes["/asr"] = (200, '{"text": "明日もよろしく", "duration_ms": 900}'.encode())
    patched = env.client.patch("/api/voice/input", json={"deepseek_asr_fallback": True})
    assert patched.status_code == 200
    assert patched.json()["deepseek_asr_fallback"] == {
        "enabled": True, "visible": True, "available": True, "sends_to": "deepseek",
    }
    manifest = env.client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-flash"})
    assert manifest.json()["capabilities"]["voice_input"]["state"] == "via"
    assert manifest.json()["capabilities"]["voice_input"]["sends_to"] == ["deepseek"]
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        final = voice.expect("stt.final")
    assert final["content"] == "明日もよろしく"
    [request] = server.requests
    assert request["path"] == "/asr"
    assert request["headers"]["Authorization"] == "Bearer test-provider-credential"
    assert b'name="file"' in request["body"] and b"RIFF" in request["body"] and b"WAVE" in request["body"]


def _asr_usage(env) -> list[dict]:
    report = env.client.get("/api/data/usage", params={"range": "all"}).json()
    return [group for group in report["groups"] if group["purpose"] == "asr"]


def test_a_deepseek_transcription_is_counted_in_usage_by_its_seconds(env, server):
    _real_transcription(env.monkeypatch, server)
    server.routes["/asr"] = (200, '{"text": "明日もよろしく"}'.encode())
    env.client.patch("/api/voice/input", json={"deepseek_asr_fallback": True})
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        voice.expect("stt.final")
    [group] = _asr_usage(env)
    assert (group["provider_id"], group["model_id"], group["billing_tier"]) == ("deepseek", "deepseek-asr", "paid")
    assert group["calls"] == 1
    assert group["duration_seconds"] == pytest.approx(1.0)
    assert group["input_tokens"] is None and group["unreported_calls"] == 0


def test_a_refused_deepseek_transcription_is_not_counted(env, server):
    _real_transcription(env.monkeypatch, server)
    server.routes["/asr"] = (500, b"busy")
    env.client.patch("/api/voice/input", json={"deepseek_asr_fallback": True})
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        voice.expect("voice.error")
    assert len(server.requests) == 1
    assert _asr_usage(env) == []


def test_a_local_transcription_is_not_counted(env):
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        voice.expect("stt.final")
    assert _asr_usage(env) == []


def test_voice_input_capability_reports_absent_model_by_default(app_client):
    manifest = app_client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-flash"})
    entry = manifest.json()["capabilities"]["voice_input"]
    assert entry["state"] == "unavailable"
    assert entry["reason"] == "model_absent"
    assert entry["sends_to"] == []


def _archive() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:bz2") as package:
        for name, content in (("model.int8.onnx", b"onnx"), ("tokens.txt", b"tokens"),
                              ("LICENSE", b"license"), ("README.md", b"readme")):
            info = tarfile.TarInfo(f"{MODEL_PACKAGE}/{name}")
            info.size = len(content)
            package.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _source(server, label: str, path: str, payload: bytes, served: bytes | None = None) -> ModelSource:
    server.routes[path] = (200, payload if served is None else served)
    return ModelSource(label, (ModelFile(server.url + path, hashlib.sha256(payload).hexdigest(), len(payload)),),
                       archive=True)


def _download(app_client, monkeypatch, sources) -> dict:
    monkeypatch.setattr(speech_service, "sources", tuple(sources))
    monkeypatch.setattr(speech_service, "vad_sources", ())
    started = app_client.post("/api/voice/input/model/download")
    assert started.status_code == 202
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        model = app_client.get("/api/voice/input").json()["local_model"]
        if model["state"] != "downloading":
            return model
        time.sleep(0.05)
    raise AssertionError("download did not finish")


def test_download_rejects_a_file_whose_checksum_does_not_match(app_client, monkeypatch, server):
    archive = _archive()
    model = _download(app_client, monkeypatch, [_source(server, "GitHub", "/a.tar.bz2", archive, b"tampered")])
    assert model["state"] == "failed"
    assert "SHA-256" in model["error"]
    assert model["manual_path"]
    assert app_client.post("/api/voice/input/model/download").status_code == 202


def test_download_moves_to_the_next_mirror_when_one_fails(app_client, monkeypatch, server):
    archive = _archive()
    broken = ModelSource("GitHub", (ModelFile(server.url + "/gone.tar.bz2", "0" * 64, len(archive)),), archive=True)
    model = _download(app_client, monkeypatch, [broken, _source(server, "ModelScope", "/m.tar.bz2", archive)])
    assert model["state"] == "ready"
    assert model["error"] is None
    assert [r["path"] for r in server.requests] == ["/gone.tar.bz2", "/m.tar.bz2"]
    again = app_client.post("/api/voice/input/model/download")
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "voice_model_ready"


def test_download_failing_everywhere_says_why_and_where_to_put_the_files(app_client, monkeypatch, server):
    archive = _archive()
    sources = [
        ModelSource("GitHub", (ModelFile(server.url + "/gone", "0" * 64, 10),), archive=True),
        _source(server, "ModelScope", "/bad.tar.bz2", archive, b"x" * len(archive)),
    ]
    model = _download(app_client, monkeypatch, sources)
    assert model["state"] == "failed"
    assert "GitHub" in model["error"] and "ModelScope" in model["error"]
    assert "HTTP 404" in model["error"] and "SHA-256" in model["error"]
    assert model["manual_path"].endswith(MODEL_PACKAGE)
    manifest = app_client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-flash"})
    assert manifest.json()["capabilities"]["voice_input"]["state"] == "unavailable"


def _place_model_files(client) -> None:
    folder = Path(client.get("/api/voice/input").json()["local_model"]["manual_path"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "model.int8.onnx").write_bytes(b"onnx")
    (folder / "tokens.txt").write_bytes(b"tokens")


def _without_speech_runtime(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "sherpa_onnx", None)


def _voice_capability(client) -> dict:
    manifest = client.get("/api/capabilities", params={"provider_id": "deepseek", "model": "deepseek-flash"})
    return manifest.json()["capabilities"]["voice_input"]


def test_model_files_without_the_speech_runtime_are_not_offered_as_ready(env, server):
    _real_transcription(env.monkeypatch, server)
    _place_model_files(env.client)
    _without_speech_runtime(env.monkeypatch)
    local = env.client.get("/api/voice/input").json()["local_model"]
    assert (local["state"], local["runtime"]) == ("ready", "missing")
    capability = _voice_capability(env.client)
    assert (capability["state"], capability["reason"]) == ("unavailable", "speech_runtime_missing")
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        error = voice.expect("voice.error")
    assert error["code"] == "stt_unavailable"
    assert "运行库" in error["message"] and "没下载" not in error["message"]
    assert server.requests == []


def test_voice_input_tells_apart_no_files_files_only_and_everything_in_place(app_client):
    missing = app_client.get("/api/voice/input").json()["local_model"]
    assert missing["state"] != "ready" and missing["runtime"] == "available"
    assert _voice_capability(app_client)["reason"] == "model_absent"
    _place_model_files(app_client)
    ready = app_client.get("/api/voice/input").json()["local_model"]
    assert (ready["state"], ready["runtime"]) == ("ready", "available")
    assert _voice_capability(app_client)["state"] == "ready"


def test_deepseek_fallback_still_transcribes_when_the_speech_runtime_is_missing(env, server):
    _real_transcription(env.monkeypatch, server)
    server.routes["/asr"] = (200, '{"text": "聞こえる"}'.encode())
    _place_model_files(env.client)
    _without_speech_runtime(env.monkeypatch)
    settings = env.client.patch("/api/voice/input", json={"deepseek_asr_fallback": True}).json()
    assert settings["local_model"]["runtime"] == "missing"
    assert settings["deepseek_asr_fallback"]["enabled"] and settings["deepseek_asr_fallback"]["available"]
    assert _voice_capability(env.client)["state"] == "via"
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        final = voice.expect("stt.final")
    assert final["content"] == "聞こえる"
    assert len(server.requests) == 1


def _catalog_price(**rates) -> dict:
    return {"input": 0, "output": 0, "cached_input": 0, "currency": "CNY", "as_of": "2026-12-01",
            "source": "https://example.invalid/pricing", **rates}


@pytest.mark.parametrize("pricing, cost, unestimated", [
    (_catalog_price(per_second=0.002), 0.002, 0),
    (_catalog_price(per_second=0), 0.0, 0),
    (_catalog_price(per_call=0.05), 0.05, 0),
    (_catalog_price(), None, 1),
    (_catalog_price(input=2, output=8, cached_input=0.5), None, 1),
    (_catalog_price(per_second="free"), None, 1),
])
def test_a_priced_deepseek_transcription_is_charged_by_its_seconds_or_calls(env, server, pricing, cost, unestimated):
    from app.services.model_catalog import model_catalog

    lookup = model_catalog.pricing_for
    env.monkeypatch.setattr(model_catalog, "pricing_for",
                            lambda provider, model: pricing if model == "deepseek-asr" else lookup(provider, model))
    _real_transcription(env.monkeypatch, server)
    server.routes["/asr"] = (200, '{"text": "明日もよろしく"}'.encode())
    env.client.patch("/api/voice/input", json={"deepseek_asr_fallback": True})
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        voice.expect("stt.final")
    response = env.client.get("/api/data/usage", params={"range": "all"})
    assert response.status_code == 200
    [group] = [group for group in response.json()["groups"] if group["purpose"] == "asr"]
    assert group["duration_seconds"] == pytest.approx(1.0)
    assert group["unestimated_calls"] == unestimated
    if cost is None:
        assert group["estimated_cost"] is None
        assert "CNY" not in response.json()["totals_by_currency"]
    else:
        assert group["estimated_cost"] == pytest.approx(cost)
        assert response.json()["totals_by_currency"]["CNY"] == pytest.approx(cost)


def test_a_transcription_still_running_when_the_line_is_cancelled_issues_no_preview(env):
    release = threading.Event()
    started = threading.Event()

    async def slow(_self, pcm, sample_rate, channels):
        started.set()
        await asyncio.to_thread(release.wait, 10)
        return "取り消したはず", "NEUTRAL", 0.5

    env.monkeypatch.setattr(type(speech_service), "transcribe_pcm", slow)
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice.send({"type": "voice.start", "sample_rate": 16000, "channels": 1})
        voice.session.send_bytes(b"\x01\x00" * 16000)
        voice.expect("stt.status", reason="vad_silence")
        assert started.wait(5)
        voice.send({"type": "voice.cancel"})
        voice.expect("voice.cancelled")
        release.set()
        voice.send({"type": "voice.commit"})
        voice.send({"type": "ping"})
        voice.expect("pong")
    assert "stt.final" not in [frame["type"] for frame in voice.frames]


def test_missing_model_and_missing_runtime_reports_runtime_first(env, server):
    _real_transcription(env.monkeypatch, server)
    _without_speech_runtime(env.monkeypatch)
    local = env.client.get("/api/voice/input").json()["local_model"]
    assert local["state"] != "ready" and local["runtime"] == "missing"
    capability = _voice_capability(env.client)
    assert (capability["state"], capability["reason"]) == ("unavailable", "speech_runtime_missing")
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        error = voice.expect("voice.error")
    assert error["code"] == "stt_unavailable"
    assert "运行库" in error["message"] and "没下载" not in error["message"]
    assert server.requests == []


def test_fallback_enabled_without_deepseek_key_names_missing_key(env, server):
    _real_transcription(env.monkeypatch, server)
    assert env.client.patch("/api/voice/input", json={"deepseek_asr_fallback": True}).status_code == 200
    assert env.client.delete("/api/providers/deepseek/credentials").status_code == 200
    settings = env.client.get("/api/voice/input").json()
    assert settings["deepseek_asr_fallback"]["enabled"] is True
    assert settings["deepseek_asr_fallback"]["available"] is False
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        error = voice.expect("voice.error")
    assert error["code"] == "stt_unavailable"
    assert "密钥" in error["message"] and "也没打开" not in error["message"]
    assert server.requests == []


def test_cancel_during_manual_commit_issues_no_preview(env):
    from app.services.voice_previews import voice_previews

    release = threading.Event()
    started = threading.Event()
    issued = 0
    original_issue = voice_previews.issue

    def counted_issue(*args, **kwargs):
        nonlocal issued
        issued += 1
        return original_issue(*args, **kwargs)

    async def slow(_self, pcm, sample_rate, channels):
        started.set()
        await asyncio.to_thread(release.wait, 10)
        return "手動コミット中に取り消し", "ANGRY", 0.9

    env.monkeypatch.setattr(type(speech_service), "transcribe_pcm", slow)
    env.monkeypatch.setattr(voice_previews, "issue", counted_issue)
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        voice.expect("stt.status", reason="manual_commit")
        assert started.wait(5)
        voice.send({"type": "voice.cancel"})
        voice.expect("voice.cancelled")
        release.set()
        voice.send({"type": "ping"})
        voice.expect("pong")
    assert "stt.final" not in [frame["type"] for frame in voice.frames]
    assert issued == 0


def test_cancel_during_max_duration_commit_issues_no_preview(env):
    from app import config
    from app.services.voice_previews import voice_previews

    release = threading.Event()
    started = threading.Event()
    issued = 0
    original_issue = voice_previews.issue

    def counted_issue(*args, **kwargs):
        nonlocal issued
        issued += 1
        return original_issue(*args, **kwargs)

    async def slow(_self, pcm, sample_rate, channels):
        started.set()
        await asyncio.to_thread(release.wait, 10)
        return "上限コミット中に取り消し", "ANGRY", 0.9

    env.monkeypatch.setattr(config, "VAD_MAX_UTTERANCE_S", 1)
    env.monkeypatch.setattr(type(speech_service), "transcribe_pcm", slow)
    env.monkeypatch.setattr(voice_previews, "issue", counted_issue)
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice.send({"type": "voice.start", "sample_rate": 16000, "channels": 1})
        voice.session.send_bytes(b"\x01\x00" * 16000)
        voice.expect("stt.status", reason="max_duration")
        assert started.wait(5)
        voice.send({"type": "voice.cancel"})
        voice.expect("voice.cancelled")
        release.set()
        voice.send({"type": "ping"})
        voice.expect("pong")
    assert "stt.final" not in [frame["type"] for frame in voice.frames]
    assert issued == 0


@pytest.mark.parametrize("pricing", [
    {"per_second": 0.002},
    {"per_second": 0.002, "currency": ""},
    {"per_second": 0.002, "currency": None},
])
def test_usage_report_tolerates_asr_pricing_without_currency(env, server, pricing):
    from app.services.model_catalog import model_catalog

    lookup = model_catalog.pricing_for
    env.monkeypatch.setattr(model_catalog, "pricing_for",
                            lambda provider, model: pricing if model == "deepseek-asr" else lookup(provider, model))
    _real_transcription(env.monkeypatch, server)
    server.routes["/asr"] = (200, '{"text": "通貨なしテスト"}'.encode())
    env.client.patch("/api/voice/input", json={"deepseek_asr_fallback": True})
    with ExitStack() as stack:
        voice = _open_voice(env, stack)
        voice_commit(voice)
        voice.expect("stt.final")
    response = env.client.get("/api/data/usage", params={"range": "all"})
    assert response.status_code == 200
    [group] = [group for group in response.json()["groups"] if group["purpose"] == "asr"]
    assert group["estimated_cost"] is None
    assert group["unestimated_calls"] == 1
    assert response.json()["totals_by_currency"] == {}
