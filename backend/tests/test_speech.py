from __future__ import annotations

import hashlib
import io
import sys
import tarfile
from types import SimpleNamespace

import numpy as np
import pytest

from app.db import get_data_root
from app.services import speech
from app.services.speech import SpeechService


def _fake_model_archive() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as archive:
        for name, content in (
            ("model.int8.onnx", b"synthetic-model"),
            ("tokens.txt", b"tokens"),
            ("LICENSE", b"Apache-2.0"),
            ("README.md", b"SenseVoice"),
        ):
            info = tarfile.TarInfo(f"{speech.MODEL_PACKAGE}/{name}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("valid", [False, True])
async def test_download_verifies_digest_before_publishing(monkeypatch, valid):
    payload = _fake_model_archive()
    monkeypatch.delenv("SENSEVOICE_MODEL", raising=False)
    monkeypatch.setattr(speech.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(payload))
    monkeypatch.setattr(
        speech,
        "DOWNLOAD_SHA256",
        {speech.MODEL_URL: hashlib.sha256(payload if valid else b"other").hexdigest()},
        raising=False,
    )

    stream = SimpleNamespace(
        accept_waveform=lambda rate, samples: None,
        result=SimpleNamespace(text="今日は晴れです。", emotion=""),
    )
    recognizer = SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda s: None)
    monkeypatch.setitem(
        sys.modules,
        "sherpa_onnx",
        SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_sense_voice=lambda **kw: recognizer)),
    )

    destination = get_data_root() / "models" / "speech" / f"{speech.MODEL_PACKAGE}.tar.bz2"
    pcm = np.zeros(4, dtype="<i2").tobytes()
    service = SpeechService()

    if valid:
        assert await service.transcribe_pcm(pcm, 16000, 1) == ("今日は晴れです。", "NEUTRAL", 0.5)
        assert destination.read_bytes() == payload
    else:
        with pytest.raises(ValueError, match="SHA-256"):
            await service.transcribe_pcm(pcm, 16000, 1)
        assert not destination.exists()
    assert not destination.with_suffix(".bz2.part").exists()


def test_readiness_without_sherpa_does_not_download(monkeypatch):
    monkeypatch.setitem(sys.modules, "sherpa_onnx", None)
    status = SpeechService().readiness()
    assert status["ok"] is False
    assert status["degraded"] is True
    assert status["error"] == "sherpa-onnx/SenseVoice is not installed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw,emotion_tag,expected",
    [
        ("今日は晴れです。", "", ("今日は晴れです。", "NEUTRAL", 0.5)),
        ("<|zh|><|HAPPY|><|Speech|>今天很好。", "", ("今天很好。", "HAPPY", 0.85)),
        ("今天很好。", "<|HAPPY|>", ("今天很好。", "HAPPY", 0.85)),
    ],
)
async def test_transcribe_local_onnx_stereo_pcm(tmp_path, monkeypatch, raw, emotion_tag, expected):
    (tmp_path / "model.int8.onnx").write_bytes(b"local-model")
    (tmp_path / "tokens.txt").write_text("tokens")
    monkeypatch.setenv("SENSEVOICE_MODEL", str(tmp_path))
    captured = {}

    def accept_waveform(rate, samples):
        captured.update(rate=rate, samples=samples)

    stream = SimpleNamespace(accept_waveform=accept_waveform, result=SimpleNamespace(text=raw, emotion=emotion_tag))
    model = SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda s: None)
    monkeypatch.setitem(
        sys.modules,
        "sherpa_onnx",
        SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_sense_voice=lambda **kw: model)),
    )
    stereo = np.array([[3276, 0], [-3276, 0]], dtype="<i2").tobytes()
    assert await SpeechService().transcribe_pcm(stereo, 16000, 2) == expected
    assert captured["rate"] == 16000
    np.testing.assert_allclose(captured["samples"], [0.04998779, -0.04998779])


@pytest.mark.asyncio
async def test_vad_missing_sherpa_keeps_rms_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "sherpa_onnx", None)
    service = SpeechService()
    assert await service.has_speech(b"\0\0" * 16000) is False
    assert await service.has_speech(np.full(16000, 10000, dtype="<i2").tobytes()) is True


@pytest.mark.asyncio
async def test_missing_model_override_does_not_enter_native_loader(tmp_path, monkeypatch):
    monkeypatch.setenv("SENSEVOICE_MODEL", str(tmp_path / "missing.onnx"))

    def native_loader(**kwargs):
        pytest.fail("Missing configured files must be rejected before native initialization")

    monkeypatch.setitem(
        sys.modules,
        "sherpa_onnx",
        SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_sense_voice=native_loader)),
    )
    with pytest.raises(FileNotFoundError):
        await SpeechService().transcribe_pcm(b"\0\0", 16000, 1)
