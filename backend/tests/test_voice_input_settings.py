from __future__ import annotations

import hashlib
import io
import tarfile
import threading
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
