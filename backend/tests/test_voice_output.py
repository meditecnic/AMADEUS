"""Setting up her voice from the sound page: import a folder, hear a line, and know what is missing when it stays silent."""

import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from app.db import get_data_root
from app.services.tts_queue import tts_manager

SPOKEN = b"RIFF....WAVEspoken"


@pytest.fixture(autouse=True)
def nothing_imported(monkeypatch):
    monkeypatch.setattr(tts_manager, "emotion_ref_map", {})
    monkeypatch.setattr(tts_manager, "client", None)


@pytest.fixture
def voice_service():
    """A voice service on a free local port, recording what it is asked for."""

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status, body):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/openapi.json":
                self._reply(200, {"paths": {"/tts": {}}})
            else:
                self.server.weights.append((url.path, parse_qs(url.query)["weights_path"][0]))
                self._reply(200, {"message": self.server.weight_reply})

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.spoken.append(request)
            self._reply(*self.server.speech)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.weights, server.spoken = [], []
    server.weight_reply, server.speech = "success", (200, SPOKEN)
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _clip(folder, name, seconds=5.0, line=None):
    folder.mkdir(parents=True, exist_ok=True)
    with wave.open(str(folder / name), "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(8000)
        clip.writeframes(b"\0\0" * int(8000 * seconds))
    if line is not None:
        (folder / name).with_suffix(".txt").write_text(line, encoding="utf-8")


def _import(client, folder):
    return client.post("/api/voice/output/import", json={"source_path": str(folder)})


def _sample(client, url):
    return client.post("/api/voice/output/sample", json={"sovits_url": url})


def test_an_imported_folder_is_heard_at_once(app_client, tmp_path, voice_service):
    pack = tmp_path / "語音包"
    _clip(pack / "clips", "ref_neutral.wav", line="これは参考の〜録音です♪")
    _clip(pack / "clips", "Happy.wav")
    (pack / "kurisu.ckpt").write_bytes(b"gpt")
    (pack / "kurisu.pth").write_bytes(b"sovits")

    imported = _import(app_client, pack)
    assert imported.status_code == 200
    assert imported.json() == {"imported": ["happy", "neutral"], "rejected": [], "model": "found"}

    status = app_client.get("/api/voice/output", params={"sovits_url": voice_service.url}).json()
    assert status["service"] == "ready"
    assert {name for name, there in status["references"].items() if there} == {"happy", "neutral"}

    heard = _sample(app_client, voice_service.url)
    assert (heard.status_code, heard.headers["content-type"], heard.content) == (200, "audio/wav", SPOKEN)
    assert voice_service.weights == [
        ("/set_gpt_weights", str(pack / "kurisu.ckpt")),
        ("/set_sovits_weights", str(pack / "kurisu.pth")),
    ]
    asked = voice_service.spoken[0]
    assert asked["prompt_text"] == "これは参考の～録音です"
    assert asked["ref_audio_path"] == str(get_data_root() / "voice-pack" / "ref" / "ref_neutral.wav")


def test_each_thing_missing_is_named(app_client, tmp_path, voice_service):
    assert _sample(app_client, voice_service.url).json()["detail"]["code"] == "no_reference"

    _clip(tmp_path / "pack", "neutral.wav")
    assert _import(app_client, tmp_path / "pack").json()["model"] == "none"
    off = _sample(app_client, "http://127.0.0.1:9")
    assert (off.status_code, off.json()["detail"]["code"]) == (503, "service_off")

    voice_service.speech = (400, {"message": "tts failed"})
    assert _sample(app_client, voice_service.url).json()["detail"]["code"] == "synthesis_failed"

    (tmp_path / "pack" / "a.ckpt").write_bytes(b"gpt")
    (tmp_path / "pack" / "a.pth").write_bytes(b"sovits")
    _import(app_client, tmp_path / "pack")
    voice_service.weight_reply = "failed"
    assert _sample(app_client, voice_service.url).json()["detail"]["code"] == "model_not_loaded"

    assert _sample(app_client, "http://example.com:9880").status_code == 422


def test_a_folder_that_cannot_be_used_says_why(app_client, tmp_path):
    def refused(folder):
        response = _import(app_client, folder)
        assert response.status_code == 422
        return response.json()["detail"]

    assert refused(tmp_path / "nowhere")["code"] == "folder_not_found"
    (tmp_path / "empty").mkdir()
    assert refused(tmp_path / "empty")["code"] == "nothing_to_import"
    _clip(tmp_path / "only-happy", "happy.wav")
    assert refused(tmp_path / "only-happy")["code"] == "neutral_missing"

    _clip(tmp_path / "short", "neutral.wav", seconds=1)
    (tmp_path / "short" / "sad.wav").write_bytes(b"not audio")
    assert refused(tmp_path / "short")["rejected"] == [
        {"file": "neutral.wav", "reason": "length"},
        {"file": "sad.wav", "reason": "unreadable"},
    ]


def test_several_models_are_left_for_the_user_to_choose(app_client, tmp_path):
    _clip(tmp_path / "pack", "neutral.wav")
    for name in ("e10.ckpt", "e15.ckpt", "e10.pth"):
        (tmp_path / "pack" / name).write_bytes(b"weights")
    assert _import(app_client, tmp_path / "pack").json()["model"] == "unclear"


@pytest.mark.asyncio
async def test_a_mood_without_its_own_clip_is_spoken_with_the_neutral_one(app_client, tmp_path, voice_service):
    _clip(tmp_path / "pack", "neutral.wav")
    _import(app_client, tmp_path / "pack")
    assert await tts_manager.synthesize_async("上出来じゃない。", "happy", sovits_url=voice_service.url) == SPOKEN
    await tts_manager.close_client()
    assert voice_service.spoken[0]["ref_audio_path"].endswith("ref_neutral.wav")
