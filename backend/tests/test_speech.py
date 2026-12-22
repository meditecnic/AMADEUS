from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from app.services.speech import SpeechService, SpeechUnavailable


def _pcm_chunk(amplitude: int, frames: int = 512) -> bytes:
    return np.full(frames, amplitude, dtype="<i2").tobytes()


def _install_fake_silero(monkeypatch, *, delay: float = 0.0):
    created: list[dict[str, object]] = []
    overlap = {"detected": False}

    class FakeVadModelConfig:
        def __init__(self):
            self.silero_vad = SimpleNamespace(model="", threshold=0.5, min_speech_duration=0.0, window_size=512)
            self.sample_rate = 16000

    class FakeVoiceActivityDetector:
        def __init__(self, config, buffer_size_in_seconds=1):
            created.append({
                "model": config.silero_vad.model,
                "threshold": config.silero_vad.threshold,
                "sample_rate": config.sample_rate,
                "buffer_size_in_seconds": buffer_size_in_seconds,
            })
            self._threshold = config.silero_vad.threshold
            self._detected = False
            self._busy = False
            self._guard = threading.Lock()

        def reset(self):
            with self._guard:
                if self._busy:
                    overlap["detected"] = True
                self._detected = False

        def accept_waveform(self, frame):
            with self._guard:
                if self._busy:
                    overlap["detected"] = True
                self._busy = True
            try:
                if delay:
                    time.sleep(delay)
                if float(np.max(np.abs(frame))) >= self._threshold:
                    self._detected = True
            finally:
                with self._guard:
                    self._busy = False

        def is_speech_detected(self):
            with self._guard:
                if self._busy:
                    overlap["detected"] = True
                return self._detected

    monkeypatch.setitem(
        sys.modules,
        "sherpa_onnx",
        SimpleNamespace(VadModelConfig=FakeVadModelConfig, VoiceActivityDetector=FakeVoiceActivityDetector),
    )
    return created, overlap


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
    with pytest.raises(SpeechUnavailable):
        await SpeechService().transcribe_pcm(b"\0\0", 16000, 1)


@pytest.mark.asyncio
async def test_silero_vad_reuses_detector_across_100_chunks(tmp_path, monkeypatch):
    vad_model = tmp_path / "silero_vad.onnx"
    vad_model.write_bytes(b"vad-model")
    monkeypatch.setenv("AMADEUS_VAD_MODEL", str(vad_model))
    created, _ = _install_fake_silero(monkeypatch)
    service = SpeechService()

    speech = _pcm_chunk(20000)
    silence = _pcm_chunk(0)
    for index in range(100):
        expected = index % 2 == 0
        result = await service.has_speech(speech if expected else silence, 16000, 0.5)
        assert result is expected

    assert len(created) == 1


@pytest.mark.asyncio
async def test_silero_vad_resets_state_between_chunks(tmp_path, monkeypatch):
    vad_model = tmp_path / "silero_vad.onnx"
    vad_model.write_bytes(b"vad-model")
    monkeypatch.setenv("AMADEUS_VAD_MODEL", str(vad_model))
    created, _ = _install_fake_silero(monkeypatch)
    service = SpeechService()

    assert await service.has_speech(_pcm_chunk(20000), 16000, 0.5) is True
    assert await service.has_speech(_pcm_chunk(0), 16000, 0.5) is False
    assert len(created) == 1


@pytest.mark.asyncio
async def test_silero_vad_reloads_on_config_and_file_changes(tmp_path, monkeypatch):
    model_a = tmp_path / "vad_a.onnx"
    model_b = tmp_path / "vad_b.onnx"
    model_a.write_bytes(b"vad-a")
    model_b.write_bytes(b"vad-b")
    monkeypatch.setenv("AMADEUS_VAD_MODEL", str(model_a))
    created, _ = _install_fake_silero(monkeypatch)
    service = SpeechService()

    medium = _pcm_chunk(20000)
    low_rms_speech = _pcm_chunk(6000)

    assert await service.has_speech(medium, 16000, 0.5) is True
    assert len(created) == 1
    assert created[-1]["model"] == str(model_a)
    assert created[-1]["threshold"] == 0.5

    assert await service.has_speech(medium, 16000, 0.7) is False
    assert len(created) == 2
    assert created[-1]["threshold"] == 0.7

    monkeypatch.setenv("AMADEUS_VAD_MODEL", str(model_b))
    assert await service.has_speech(medium, 16000, 0.7) is False
    assert len(created) == 3
    assert created[-1]["model"] == str(model_b)

    model_b.write_bytes(b"vad-b-updated-bytes")
    assert await service.has_speech(medium, 16000, 0.7) is False
    assert len(created) == 4

    assert await service.has_speech(low_rms_speech, 8000, 0.7) is True
    assert len(created) == 4


@pytest.mark.asyncio
async def test_silero_vad_absent_file_fallback_pickup_and_deletion(tmp_path, monkeypatch):
    vad_model = tmp_path / "silero_vad.onnx"
    monkeypatch.setenv("AMADEUS_VAD_MODEL", str(vad_model))
    created, _ = _install_fake_silero(monkeypatch)
    service = SpeechService()

    low_rms_speech = _pcm_chunk(6000)
    silence = _pcm_chunk(0)

    assert await service.has_speech(silence, 16000, 0.5) is False
    assert await service.has_speech(low_rms_speech, 16000, 0.5) is True
    assert len(created) == 0

    vad_model.write_bytes(b"vad-v1")
    assert await service.has_speech(low_rms_speech, 16000, 0.5) is False
    assert await service.has_speech(_pcm_chunk(20000), 16000, 0.5) is True
    assert len(created) == 1

    vad_model.unlink()
    assert await service.has_speech(low_rms_speech, 16000, 0.5) is True
    assert len(created) == 1

    vad_model.write_bytes(b"vad-v2")
    assert await service.has_speech(low_rms_speech, 16000, 0.5) is False
    assert len(created) == 2


def test_silero_vad_concurrent_calls_are_thread_safe(tmp_path, monkeypatch):
    vad_model = tmp_path / "silero_vad.onnx"
    vad_model.write_bytes(b"vad-model")
    monkeypatch.setenv("AMADEUS_VAD_MODEL", str(vad_model))
    created, overlap = _install_fake_silero(monkeypatch, delay=0.002)
    service = SpeechService()

    workers = 8
    barrier = threading.Barrier(workers)
    speech = _pcm_chunk(20000)
    silence = _pcm_chunk(0)

    def run_chunk(index: int) -> tuple[bool, bool]:
        expected = index % 2 == 0
        barrier.wait(timeout=5)
        actual = service._silero_has_speech(speech if expected else silence, 16000, 0.5)
        return actual, expected

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(run_chunk, range(workers)))

    assert all(actual is expected for actual, expected in results)
    assert overlap["detected"] is False
    assert len(created) == 1
