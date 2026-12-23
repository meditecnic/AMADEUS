from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import io
from array import array
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import threading
import wave

import httpx

from app.db import get_data_root
from app.services import credentials
from app.services.model_usage import save_asr_usage


MODEL_PACKAGE = 'sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17'
MODEL_ID = 'sensevoice-small-int8'
FALLBACK_SETTING = 'voice_input.deepseek_asr_fallback'
DEEPSEEK_ASR_URL = 'https://api.deepseek.com/v1/tools/asr'
DEEPSEEK_ASR_MAX_BYTES = 8 * 1024 * 1024
DEEPSEEK_ASR_MODEL_ID = 'deepseek-asr'
_RELEASES = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models'
_MODELSCOPE = 'https://www.modelscope.cn/models'
_ARCHIVE_MEMBERS = ('model.int8.onnx', 'tokens.txt', 'LICENSE', 'README.md')
NO_SPEECH_EMOTION = ('NEUTRAL', 0.0)


class SpeechUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelFile:
    url: str
    sha256: str
    size: int
    name: str = ''


@dataclass(frozen=True)
class ModelSource:
    label: str
    files: tuple[ModelFile, ...]
    archive: bool = False


MODEL_SOURCES = (
    ModelSource('GitHub', (ModelFile(
        f'{_RELEASES}/{MODEL_PACKAGE}.tar.bz2',
        '7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e', 163_002_883),), archive=True),
    ModelSource('ModelScope', (ModelFile(
        f'{_MODELSCOPE}/fuyuantech/fuyuan-{MODEL_PACKAGE}/resolve/master/{MODEL_PACKAGE}.tar.bz2',
        '7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e', 163_002_883),), archive=True),
    ModelSource('ModelScope', (
        ModelFile(f'{_MODELSCOPE}/pengzhendong/sherpa-onnx-sense-voice-zh-en-ja-ko-yue/resolve/master/model.int8.onnx',
                  'c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51', 239_233_841, 'model.int8.onnx'),
        ModelFile(f'{_MODELSCOPE}/pengzhendong/sherpa-onnx-sense-voice-zh-en-ja-ko-yue/resolve/master/tokens.txt',
                  'f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc', 315_894, 'tokens.txt'),
    )),
)
_VAD_SHA256 = '9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6'
VAD_SOURCES = (
    ModelSource('GitHub', (ModelFile(f'{_RELEASES}/silero_vad.onnx', _VAD_SHA256, 643_854, 'silero_vad.onnx'),)),
    ModelSource('ModelScope', (ModelFile(
        f'{_MODELSCOPE}/xnnehang/k2-fsa-silero-vad/resolve/master/silero_vad.onnx',
        _VAD_SHA256, 643_854, 'silero_vad.onnx'),)),
)


class _SourceFailed(Exception):
    pass


class SpeechService:
    EMOTION_PATTERN = re.compile(r'<\|?(HAPPY|SAD|ANGRY|NEUTRAL|FEARFUL|DISGUSTED|SURPRISED)\|?>', re.I)

    def __init__(self):
        self._model = None
        self._vad = None
        self._vad_key: tuple[str, float, int, int, int] | None = None
        self._vad_window_size = 512
        self._pending: set[asyncio.Task] = set()
        self._lock = threading.RLock()
        self._vad_lock = threading.Lock()
        self._model_override = os.getenv('SENSEVOICE_MODEL', '')
        self.model_name = self._model_override or MODEL_PACKAGE
        self.sources = MODEL_SOURCES
        self.vad_sources = VAD_SOURCES
        self.deepseek_asr_url = DEEPSEEK_ASR_URL
        self._download: asyncio.Task | None = None
        self._progress = {'size': 0, 'done': 0, 'error': None}

    @property
    def _cache_dir(self) -> Path:
        return get_data_root() / 'models' / 'speech'

    async def _run(self, function, *args):
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        self._pending.add(task)
        def finished(done):
            self._pending.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def drain_pending(self):
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)

    @staticmethod
    def pcm_has_speech(pcm: bytes, threshold: float = 0.012) -> bool:
        if len(pcm) < 2:
            return False
        samples = array('h')
        samples.frombytes(pcm[:len(pcm) - len(pcm) % 2])
        rms = (sum(float(sample) * sample for sample in samples) / len(samples)) ** 0.5 / 32768.0
        return rms >= threshold

    async def has_speech(self, pcm: bytes, sample_rate: int = 16000, threshold: float = 0.5) -> bool:
        try:
            return await self._run(self._silero_has_speech, pcm, sample_rate, threshold)
        except (ImportError, OSError, RuntimeError, ValueError):
            return self.pcm_has_speech(pcm)

    def _vad_path(self) -> Path:
        override = os.getenv('AMADEUS_VAD_MODEL', '')
        return Path(override).expanduser() if override else self._cache_dir / 'silero_vad.onnx'

    def _clear_vad(self) -> None:
        self._vad = None
        self._vad_key = None
        self._vad_window_size = 512

    def _silero_has_speech(self, pcm: bytes, sample_rate: int, threshold: float) -> bool:
        if not pcm or sample_rate != 16000:
            return self.pcm_has_speech(pcm)
        import numpy as np
        import sherpa_onnx

        with self._vad_lock:
            path = self._vad_path()
            try:
                info = path.stat()
            except OSError:
                self._clear_vad()
                raise FileNotFoundError(f'Silero VAD model not found: {path}') from None
            if not stat.S_ISREG(info.st_mode):
                self._clear_vad()
                raise FileNotFoundError(f'Silero VAD model not found: {path}')
            key = (str(path), threshold, sample_rate, info.st_mtime_ns, info.st_size)
            if self._vad is None or self._vad_key != key:
                self._clear_vad()
                config = sherpa_onnx.VadModelConfig()
                config.silero_vad.model = str(path)
                config.silero_vad.threshold = threshold
                config.silero_vad.min_speech_duration = 0.0
                config.sample_rate = sample_rate
                self._vad = sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=1)
                self._vad_key = key
                self._vad_window_size = config.silero_vad.window_size
            vad = self._vad
            size = self._vad_window_size
            reset = getattr(vad, 'reset', None)
            if reset is not None:
                reset()
            values = np.frombuffer(pcm[:len(pcm) - len(pcm) % 2], dtype='<i2').astype(np.float32) / 32768.0
            for offset in range(0, len(values), size):
                frame = values[offset:offset + size]
                if len(frame) < size:
                    frame = np.pad(frame, (0, size - len(frame)))
                vad.accept_waveform(frame)
                if vad.is_speech_detected():
                    return True
            return False

    async def preview_pcm(self, pcm: bytes, sample_rate: int, channels: int) -> str:
        text, _, _ = await self._run(self._transcribe_sync, pcm, sample_rate, channels)
        return text

    async def transcribe_pcm(self, pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> tuple[str, str, float]:
        if self.local_usable():
            return await self._run(self._transcribe_sync, pcm, sample_rate, channels)
        if self.fallback_active():
            return await self._run(self._deepseek_transcribe, pcm, sample_rate, channels)
        raise SpeechUnavailable('no speech transcriber is available')

    def _model_paths(self) -> tuple[Path, Path]:
        if self._model_override:
            path = Path(self._model_override).expanduser()
            model = path if path.suffix == '.onnx' else path / 'model.int8.onnx'
            if path.is_dir() and not model.is_file():
                model = path / 'model.onnx'
            return model, Path(os.getenv('SENSEVOICE_TOKENS', str(model.parent / 'tokens.txt'))).expanduser()
        directory = self._cache_dir / MODEL_PACKAGE
        return directory / 'model.int8.onnx', directory / 'tokens.txt'

    def model_ready(self) -> bool:
        model, tokens = self._model_paths()
        return model.is_file() and tokens.is_file()

    @staticmethod
    def runtime_available() -> bool:
        try:
            import sherpa_onnx  # noqa: F401
        except (ImportError, OSError):
            return False
        return True

    def local_usable(self) -> bool:
        return self.model_ready() and self.runtime_available()

    def unavailable_message(self) -> str:
        local = '本机缺语音识别运行库' if not self.runtime_available() else '本地模型没下载'
        fallback = (
            'DeepSeek 兜底已打开但还没填 DeepSeek 密钥'
            if self.fallback_enabled() and not self.deepseek_key_configured()
            else 'DeepSeek 兜底也没打开'
        )
        return f'语音识别还不能用：{local}，{fallback}。'

    def _load(self):
        if self._model is None:
            import sherpa_onnx
            model, tokens = self._model_paths()
            for path in (model, tokens):
                if not path.is_file():
                    raise FileNotFoundError(f'SenseVoice model file not found: {path}')
            self._model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model), tokens=str(tokens), num_threads=2, use_itn=True, provider='cpu')
        return self._model

    def _transcribe_sync(self, pcm: bytes, sample_rate: int, channels: int) -> tuple[str, str, float]:
        if sample_rate <= 0 or channels <= 0 or len(pcm) % (2 * channels):
            raise ValueError('Expected complete signed 16-bit PCM frames and a positive sample rate')
        if not pcm:
            return '', 'NEUTRAL', 0.5
        import numpy as np
        samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32).reshape(-1, channels).mean(axis=1) / 32768.0
        with self._lock:
            model = self._load()
            stream = model.create_stream()
            stream.accept_waveform(sample_rate, samples)
            model.decode_stream(stream)
            raw = stream.result.text
            emotion_tag = getattr(stream.result, 'emotion', '')
        match = self.EMOTION_PATTERN.search(emotion_tag) or self.EMOTION_PATTERN.search(raw)
        emotion = match.group(1).upper() if match else 'NEUTRAL'
        return re.sub(r'<[^>]+>', '', raw).strip(), emotion, 0.85 if match else 0.5

    @staticmethod
    def _deepseek_key() -> str | None:
        try:
            return credentials.credential_store.get('deepseek')
        except (OSError, ValueError):
            return None

    @staticmethod
    def fallback_enabled() -> bool:
        try:
            return credentials.credential_store.get(FALLBACK_SETTING) == '1'
        except (OSError, ValueError):
            return False

    @staticmethod
    def set_fallback_enabled(enabled: bool) -> None:
        credentials.credential_store.set(FALLBACK_SETTING, '1' if enabled else '0')

    def deepseek_key_configured(self) -> bool:
        return bool(self._deepseek_key())

    def fallback_active(self) -> bool:
        return self.fallback_enabled() and self.deepseek_key_configured() and not self.local_usable()

    def _deepseek_transcribe(self, pcm: bytes, sample_rate: int, channels: int) -> tuple[str, str, float]:
        if sample_rate <= 0 or channels <= 0 or len(pcm) % (2 * channels):
            raise ValueError('Expected complete signed 16-bit PCM frames and a positive sample rate')
        if not pcm:
            return '', 'NEUTRAL', 0.0
        samples = array('h')
        samples.frombytes(pcm)
        if channels > 1:
            samples = array('h', (sum(samples[i:i + channels]) // channels for i in range(0, len(samples), channels)))
        body = io.BytesIO()
        with wave.open(body, 'wb') as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate)
            wav.writeframes(samples.tobytes())
        if body.tell() > DEEPSEEK_ASR_MAX_BYTES:
            raise ValueError('recording is too large for DeepSeek ASR')
        key = self._deepseek_key()
        if not key:
            raise SpeechUnavailable('DeepSeek key is not configured')
        response = httpx.post(
            self.deepseek_asr_url,
            headers={'Authorization': f'Bearer {key}'},
            files={'file': ('speech.wav', body.getvalue(), 'audio/wav')},
            timeout=60,
        )
        response.raise_for_status()
        save_asr_usage('deepseek', DEEPSEEK_ASR_MODEL_ID, len(samples) / sample_rate)
        text = response.json().get('text')
        if not isinstance(text, str):
            raise ValueError('DeepSeek ASR returned no text')
        return (text.strip(), *NO_SPEECH_EMOTION)

    def downloading(self) -> bool:
        return self._download is not None and not self._download.done()

    def start_download(self) -> None:
        if self.downloading():
            return
        source = self.sources[0] if self.sources else None
        self._progress = {'size': sum(f.size for f in source.files) if source else 0, 'done': 0, 'error': None}
        self._download = asyncio.create_task(self._run(self._download_all))

    def _fetch(self, file: ModelFile, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + '.part')
        digest = hashlib.sha256()
        received = 0
        try:
            with httpx.stream('GET', file.url, follow_redirects=True, timeout=60) as response:
                if response.status_code != 200:
                    raise _SourceFailed(f'HTTP {response.status_code}')
                with partial.open('wb') as output:
                    for chunk in response.iter_bytes(1024 * 1024):
                        received += len(chunk)
                        if received > file.size:
                            raise _SourceFailed('文件比预期大')
                        output.write(chunk)
                        digest.update(chunk)
                        self._progress['done'] += len(chunk)
            if digest.hexdigest() != file.sha256:
                raise _SourceFailed('SHA-256 校验不符')
            partial.replace(destination)
        except httpx.HTTPError as exc:
            raise _SourceFailed('连不上' if isinstance(exc, httpx.TransportError) else '下载中断') from None
        finally:
            partial.unlink(missing_ok=True)

    def _install_from(self, source: ModelSource, directory: Path) -> None:
        staging = self._cache_dir / f'{MODEL_PACKAGE}.staging'
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            for file in source.files:
                target = staging / (file.name or Path(file.url).name)
                self._fetch(file, target)
                if source.archive:
                    self._copy_named_members(target, staging)
                    target.unlink()
            directory.mkdir(parents=True, exist_ok=True)
            for item in staging.iterdir():
                item.replace(directory / item.name)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def _copy_named_members(archive: Path, directory: Path) -> None:
        try:
            with tarfile.open(archive, 'r:bz2') as package:
                for name in _ARCHIVE_MEMBERS:
                    member = package.getmember(f'{MODEL_PACKAGE}/{name}')
                    if not member.isfile():
                        raise _SourceFailed('压缩包内容不对')
                    extracted = package.extractfile(member)
                    assert extracted is not None
                    with extracted as source, (directory / name).open('wb') as output:
                        shutil.copyfileobj(source, output)
        except (KeyError, tarfile.TarError):
            raise _SourceFailed('压缩包内容不对') from None

    def _download_all(self) -> None:
        directory = self._cache_dir / MODEL_PACKAGE
        failures = []
        for source in self.sources:
            self._progress['size'] = sum(file.size for file in source.files)
            self._progress['done'] = 0
            try:
                self._install_from(source, directory)
                break
            except _SourceFailed as exc:
                failures.append(f'{source.label}：{exc}')
            except OSError:
                failures.append(f'{source.label}：写入磁盘失败')
        else:
            self._progress['error'] = '所有下载源都失败了（' + '；'.join(failures) + '）。可以手动把 model.int8.onnx 和 tokens.txt 放进模型文件夹。'
            return
        vad = self._vad_path()
        if not vad.is_file():
            for source in self.vad_sources:
                try:
                    self._fetch(source.files[0], vad)
                    break
                except (_SourceFailed, OSError):
                    continue

    def local_model_state(self) -> dict[str, object]:
        model, tokens = self._model_paths()
        ready = model.is_file() and tokens.is_file()
        progress = self._progress
        if ready:
            state, size, done = 'ready', model.stat().st_size + tokens.stat().st_size, 0
        elif self.downloading():
            state, size, done = 'downloading', progress['size'], progress['done']
        else:
            state = 'failed' if progress['error'] else 'absent'
            size, done = sum(file.size for file in self.sources[0].files) if self.sources else 0, 0
        return {
            'id': MODEL_ID,
            'state': state,
            'runtime': 'available' if self.runtime_available() else 'missing',
            'size_bytes': size,
            'downloaded_bytes': min(done, size),
            'error': progress['error'] if state == 'failed' else None,
            'manual_path': str(model.parent),
        }

    def readiness(self) -> dict[str, object]:
        if self.runtime_available():
            return {'ok': True, 'model': self.model_name, 'loaded': self._model is not None,
                    'model_ready': self.model_ready(), 'vad': 'silero'}
        return {'ok': False, 'degraded': True, 'model': self.model_name,
                'error': 'sherpa-onnx/SenseVoice is not installed'}


speech_service = SpeechService()
