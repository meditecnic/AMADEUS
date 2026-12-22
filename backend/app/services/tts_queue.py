import os
import re
import unicodedata
import httpx
import asyncio
from app import config
from app.db import get_data_root
from app.security.local_transport import sovits_tts_url
from app.domain.segments import (
    AudioErrorCode,
    prepare_tts_text,
    render_tts_pronunciation_surface,
)
from pathlib import Path

class TTSServiceError(Exception):
    """Sanitized synthesis failure with a stable client-facing code."""

    def __init__(
        self,
        code: AudioErrorCode | str,
        message: str | None = None,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        diagnostic: str | None = None,
    ) -> None:
        if isinstance(code, AudioErrorCode):
            self.code = code
            safe_message = message or f"TTS synthesis failed: {code.value}"
        else:
            self.code = AudioErrorCode.SYNTHESIS_FAILED
            safe_message = message or code
        self.retryable = retryable
        self.status_code = status_code
        self.diagnostic = diagnostic
        super().__init__(safe_message)

# What each recommended reference clip says. A clip imported with a .txt beside it says that instead.
REFERENCE_LINES = {
    "neutral": "あなたに会いに来たの、岡部倫太郎さん。あ、じゃなくて…",
    "tsundere": "別に、確信があって言ったわけじゃない。単に…",
    "embarrassed": "別に確信があって言ったわけじゃない。単に…",
    "intellectual": "超重力による無限圧縮、およびカーブラックホール内の特異点通過に耐えられなかったと思われる。",
    "happy": "大好きな鳳凰院凶真からお前は男だったと言われて…",
    "surprised": "そうなのかな… 携帯の電波なんて…",
    "annoyed": "私は、あんたの言葉が冗談なのか本気なのか見極められるほど付き合いが長くない。",
    "disappointed": "まったく… ノルアドレナリンが過剰分泌されてる気分よ。",
    "sad": "あんたが死んだら、まゆりも助けられなくなると思いなさい。",
}


def reference_path(emotion: str) -> Path:
    chosen = os.getenv(f"AMADEUS_REF_{emotion.upper()}", "").strip()
    if chosen and Path(chosen).is_file():
        return Path(chosen)
    return get_data_root() / "voice-pack" / "ref" / f"ref_{emotion}.wav"


def build_reference_map() -> dict[str, dict[str, str] | None]:
    """The reference clip and its words for every emotion; None where there is no clip.

    Reference clips are RMS-normalized (≈0.15, -16.5 dBFS) and peak-limited
    (-1 dBFS) for consistent TTS output, except the embarrassed clip which uses
    the original unprocessed recording for natural synthesis of short utterances.
    """
    ref_map: dict[str, dict[str, str] | None] = {}
    for emotion, line in REFERENCE_LINES.items():
        path = reference_path(emotion)
        if not path.is_file():
            ref_map[emotion] = None
            continue
        words = path.with_suffix(".txt")
        try:
            line = words.read_text(encoding="utf-8").strip() or line
        except (OSError, UnicodeDecodeError):
            pass
        ref_map[emotion] = {"ref_audio_path": str(path), "prompt_text": line}
    missing = [emotion for emotion, ref in ref_map.items() if ref is None]
    if missing:
        print("[WARN] TTS reference audio not found: " + ", ".join(missing))
    return ref_map


EMOTION_REF_MAP = build_reference_map()

# Production V2Pro settings recovered from the embarrassed-emotion tuning
# matrix. In particular, repetition_penalty=1.5 prevents the model from
# extending short boundary fragments into an audible stray mora.
V2PRO_GENERATION_PARAMS = {
    "top_k": 10,
    "top_p": 0.9,
    "temperature": 0.6,
    "speed_factor": 1.0,
    "repetition_penalty": 1.5,
    "text_split_method": "cut5",
    "batch_size": 1,
}
# With the calm neutral clip, short lines such as 「ええ。」 came out garbled or trailing at 0.6. Heard side by side, 0.3 is
# steadier and no flatter. The other moods have not been compared.
NEUTRAL_TEMPERATURE = 0.3

_QUOTED_SPAN_RE = re.compile(
    r'「[^「」\r\n]{1,32}」|『[^『』\r\n]{1,32}』|“[^“”\r\n]{1,32}”|"[^"\r\n]{1,32}"'
)
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HAN_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_HAN_RUN_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]+")


# Marks where quoted Chinese starts and ends. GPT-SoVITS splits languages on it exactly as on a zero-width space, but a
# GBK console can print it.
_LANGUAGE_BOUNDARY = "‖"
# GPT-SoVITS (cut5) cuts after these, and LangSegmenter turns CJK brackets/quotes or spaces touching `‖` into a
# wordless Chinese segment whose empty BERT tensor crashes with HTTP 400. Quotes have no sound, so we drop them around
# marked Chinese spans, clear silent brackets/spaces adjacent to `‖`, and trim dangling `‖` at cut edges.
_CUTS = ",.;?!、，。？！：…"
_SILENT_MARKS_RE = re.compile(r"[「」『』【】《》〈〉\"'“”‘’]")
_BOUNDARY_LEFT_NOISE_RE = re.compile(rf"[「」『』【】《》〈〉． ]+{_LANGUAGE_BOUNDARY}")
_BOUNDARY_RIGHT_NOISE_RE = re.compile(rf"{_LANGUAGE_BOUNDARY}[「」『』【】《》〈〉 ]+")
_MULTI_BOUNDARY_RE = re.compile(rf"{_LANGUAGE_BOUNDARY}{{2,}}")
_EDGE_BOUNDARY_RE = re.compile(
    rf"(?:(^|[{_CUTS}]){_LANGUAGE_BOUNDARY}+|{_LANGUAGE_BOUNDARY}+([{_CUTS}]|$))"
)
_CONSOLE_SUBSTITUTES = {"〜": "～", "・": "·", "−": "-", "\u2011": "-", "〟": "”"}
_KATAKANA_DOTS_RE = re.compile("・{2,}")


def _in_gbk(text: str) -> bool:
    try:
        text.encode("gbk")
        return True
    except UnicodeEncodeError:
        return False


def console_safe(text: str) -> str:
    """Keep to what GBK can encode.

    GPT-SoVITS prints the text before it speaks. On a Chinese Windows its console is GBK, where one ♪, 〜 or ・ raises
    and the whole line comes back as HTTP 400. What has no GBK form (♡, emoji) has no sound either, and is dropped.
    """
    if _in_gbk(text):
        return text
    safe = []
    for ch in _KATAKANA_DOTS_RE.sub("…", text):
        if not _in_gbk(ch):
            ch = _CONSOLE_SUBSTITUTES.get(ch) or unicodedata.normalize("NFKC", ch)
            ch = "".join(_CONSOLE_SUBSTITUTES.get(part, part) for part in ch)
        safe.append(ch if _in_gbk(ch) else "")
    return "".join(safe)


def _is_gb2312_han(ch: str) -> bool:
    if not _HAN_RE.fullmatch(ch):
        return False
    try:
        ch.encode("gb2312")
        return True
    except UnicodeEncodeError:
        return False


def _is_simplified_chinese_only_han(ch: str) -> bool:
    """High-confidence simplified Chinese Hanzi: in GB2312 and absent from JIS X 0213."""
    if not _is_gb2312_han(ch):
        return False
    try:
        ch.encode("euc_jis_2004")
        return False
    except UnicodeEncodeError:
        return True


def _narrow_to_quoted_span(token: str, quoted_source: str | None) -> tuple[int, int]:
    """Narrow a mixed Han run to the longest quoted substring covering all simplified Hanzi."""
    if not quoted_source or token in quoted_source:
        return 0, len(token)
    zh_positions = [i for i, ch in enumerate(token) if _is_simplified_chinese_only_han(ch)]
    first_zh, last_zh = zh_positions[0], zh_positions[-1]
    best: tuple[int, int] | None = None
    for start in range(first_zh + 1):
        for end in range(len(token), last_zh, -1):
            if best is not None and (end - start) <= (best[1] - best[0]):
                break
            if token[start:end] in quoted_source:
                best = (start, end)
                break
    return best if best is not None else (0, len(token))


def _mark_mixed_chinese_runs(inner: str, quoted_source: str | None) -> str:
    """Isolate high-confidence simplified-Chinese GB2312 Han runs inside a mixed quote."""
    parts: list[str] = []
    cursor = 0
    idx = 0
    length = len(inner)
    while idx < length:
        if not _is_gb2312_han(inner[idx]):
            idx += 1
            continue
        end = idx + 1
        while end < length and _is_gb2312_han(inner[end]):
            end += 1
        token = inner[idx:end]
        if any(_is_simplified_chinese_only_han(ch) for ch in token):
            sub_start, sub_end = _narrow_to_quoted_span(token, quoted_source)
            span_start = idx + sub_start
            span_end = idx + sub_end
            parts.append(render_tts_pronunciation_surface(inner[cursor:span_start]))
            parts.append(f"{_LANGUAGE_BOUNDARY}{inner[span_start:span_end]}{_LANGUAGE_BOUNDARY}")
            cursor = span_end
        idx = end
    if not parts:
        return inner
    parts.append(render_tts_pronunciation_surface(inner[cursor:]))
    return "".join(parts)


def tts_speech_surface(text: str, quoted_source: str | None = None) -> tuple[str, str]:
    """Give quoted Chinese words a speech-only language boundary for GPT-SoVITS."""
    pure_chinese_source = (
        quoted_source
        if quoted_source
        and _HAN_RE.search(quoted_source)
        and not _KANA_RE.search(quoted_source)
        else None
    )

    parts = []
    cursor = 0
    mixed = False
    for match in _QUOTED_SPAN_RE.finditer(text):
        quote = match.group()
        inner = quote[1:-1]
        if not _HAN_RE.search(inner):
            continue
        has_kana = bool(_KANA_RE.search(inner))
        has_simplified_zh = any(_is_simplified_chinese_only_han(ch) for ch in inner)
        quoted_from_chinese = (
            pure_chinese_source is not None
            and not has_kana
            and inner.strip() in pure_chinese_source
        )
        if not has_simplified_zh and not quoted_from_chinese:
            continue
        has_non_gb2312_han = any(
            _HAN_RE.fullmatch(ch) and not _is_gb2312_han(ch) for ch in inner
        )
        needs_subspan = has_simplified_zh and (
            has_kana
            or has_non_gb2312_han
            or (
                bool(_HAN_RUN_RE.fullmatch(inner))
                and bool(quoted_source)
                and inner not in quoted_source
            )
        )
        if needs_subspan:
            marked = _mark_mixed_chinese_runs(inner, quoted_source)
            if marked == inner:
                continue
            parts.append(render_tts_pronunciation_surface(text[cursor:match.start()]))
            parts.append(marked)
        else:
            parts.append(render_tts_pronunciation_surface(text[cursor:match.start()]))
            # Auto detection needs a boundary to classify a short Chinese quote; drop the silent quotes around it.
            parts.append(f"{_LANGUAGE_BOUNDARY}{inner}{_LANGUAGE_BOUNDARY}")
        cursor = match.end()
        mixed = True
    if not mixed:
        return console_safe(render_tts_pronunciation_surface(text)), "ja"
    parts.append(render_tts_pronunciation_surface(text[cursor:]))
    surface = console_safe("".join(parts))
    surface = _BOUNDARY_LEFT_NOISE_RE.sub(_LANGUAGE_BOUNDARY, surface)
    surface = _BOUNDARY_RIGHT_NOISE_RE.sub(_LANGUAGE_BOUNDARY, surface)
    surface = _MULTI_BOUNDARY_RE.sub(_LANGUAGE_BOUNDARY, surface)
    surface = _EDGE_BOUNDARY_RE.sub(lambda m: m.group(1) or m.group(2) or "", surface)
    return surface, "auto"


def _conservative_fallback_text(text: str) -> str:
    """Plain Japanese-safe surface with all language boundaries and silent quotes/brackets stripped."""
    plain = console_safe(render_tts_pronunciation_surface(text))
    plain = _SILENT_MARKS_RE.sub("", plain.replace(_LANGUAGE_BOUNDARY, ""))
    return re.sub(r"\s{2,}", " ", plain).strip()


class TTSQueueManager:
    def __init__(self):
        self.sovits_url = config.SOVITS_URL
        self.timeout = config.TTS_TIMEOUT
        self.semaphore = asyncio.Semaphore(3)  # 并行度提升到 3（GPU 显存允许范围内）
        self._foreground_active = 0
        self._foreground_idle = asyncio.Event()
        self._foreground_idle.set()
        self._replay_lock = asyncio.Lock()
        self.client: httpx.AsyncClient | None = None  # Async client managed by lifespan
        self.is_online = True                  # Kept for backward compatibility

        self.emotion_ref_map = EMOTION_REF_MAP

    def reference_for(self, emotion: str) -> dict[str, str] | None:
        """The emotion's own clip, or the neutral one: a missing clip should cost the mood, not the line."""
        return self.emotion_ref_map.get(emotion) or self.emotion_ref_map.get("neutral")

    async def init_client(self) -> httpx.AsyncClient:
        """Initialize the HTTPX AsyncClient if it's closed or not created yet."""
        if self.client is None or self.client.is_closed:
            # GPT-SoVITS is a loopback-only sidecar.  In environments with an
            # HTTP(S)_PROXY configured, honoring proxy variables can route
            # 127.0.0.1 through that proxy and turn a healthy local API into a
            # misleading 502 response.
            self.client = httpx.AsyncClient(timeout=self.timeout, trust_env=False)
        return self.client

    async def close_client(self):
        """Close the HTTPX AsyncClient."""
        if self.client and not self.client.is_closed:
            await self.client.aclose()

    async def _ensure_sidecar_url(self, sovits_url: str | None) -> str | None:
        """Wait for an in-flight startup warmup without starting a new sidecar probe."""
        if sovits_url:
            return sovits_url
        from app.services.tts_sidecar import sidecar_supervisor

        state = await sidecar_supervisor.wait_for_warmup()
        discovered_url = getattr(state, "url", None)
        if isinstance(discovered_url, str) and discovered_url:
            self.sovits_url = discovered_url
        return self.sovits_url

    async def _post_tts(
        self, client: httpx.AsyncClient, url: str, payload: dict[str, object]
    ) -> httpx.Response:
        try:
            return await client.post(url, json=payload)
        except asyncio.CancelledError:
            raise
        except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
            raise TTSServiceError(
                AudioErrorCode.TIMEOUT,
                retryable=True,
                diagnostic="sidecar_timeout",
            ) from exc
        except (httpx.RequestError, OSError) as exc:
            raise TTSServiceError(
                AudioErrorCode.SERVICE_UNAVAILABLE,
                retryable=True,
                diagnostic="sidecar_network_error",
            ) from exc

    async def _async_tts_call(
        self, text: str, ref_config: dict, sovits_url: str | None = None,
        quoted_source: str | None = None,
    ) -> bytes:
        """Call the GPT-SoVITS V2Pro JSON contract, retrying once conservatively on HTTP 400."""
        speech_text, text_lang = tts_speech_surface(text, quoted_source)
        payload = {
            # Pronunciation lexicon applies only to the sidecar-bound target
            # text; callers keep the canonical surface everywhere else.
            "text": speech_text,
            "text_lang": text_lang,
            "ref_audio_path": ref_config["ref_audio_path"],
            "prompt_text": ref_config["prompt_text"],
            "prompt_lang": "ja",
            "media_type": "wav",
            **V2PRO_GENERATION_PARAMS,
        }
        if ref_config is self.emotion_ref_map.get("neutral"):
            payload["temperature"] = NEUTRAL_TEMPERATURE

        base_url = sovits_url or self.sovits_url or "http://localhost:9880"
        url = self._tts_url(base_url)
        client = await self.init_client()
        response = await self._post_tts(client, url, payload)

        status = response.status_code
        if status == 200:
            return response.content

        if status == 400:
            fallback_text = _conservative_fallback_text(text)
            if fallback_text and (fallback_text, "ja") != (speech_text, text_lang):
                fallback_payload = {
                    **payload,
                    "text": fallback_text,
                    "text_lang": "ja",
                }
                response = await self._post_tts(client, url, fallback_payload)
                status = response.status_code
                if status == 200:
                    return response.content

        body = str(getattr(response, "text", "")).lower()
        if status in {400, 422}:
            empty_hint = any(
                token in body
                for token in ("请输入有效文本", "empty text", "text is empty", "valid text")
            )
            code = AudioErrorCode.EMPTY_TEXT if empty_hint else AudioErrorCode.SYNTHESIS_FAILED
            raise TTSServiceError(code, status_code=status, diagnostic="request_validation")
        if status in {404, 405}:
            raise TTSServiceError(
                AudioErrorCode.SYNTHESIS_FAILED,
                status_code=status,
                diagnostic="endpoint_contract_mismatch",
            )
        if status == 429:
            raise TTSServiceError(
                AudioErrorCode.RATE_LIMITED,
                retryable=True,
                status_code=status,
                diagnostic="sidecar_rate_limited",
            )
        if status >= 500:
            raise TTSServiceError(
                AudioErrorCode.SERVICE_UNAVAILABLE,
                retryable=True,
                status_code=status,
                diagnostic="sidecar_server_error",
            )
        raise TTSServiceError(
            AudioErrorCode.SYNTHESIS_FAILED,
            status_code=status,
            diagnostic="sidecar_http_error",
        )

    async def synthesize_async(
        self, text: str, emotion_tag: str, sovits_url: str | None = None,
        quoted_source: str | None = None,
    ) -> bytes:
        """
        [DEPRECATED] 保留作为备用接口。
        新调用点请使用 synthesize_and_queue（并行合成 + 有序投递 + 静默兜底）。

        Synthesizes speech asynchronously using a semaphore to limit concurrency.
        Raises TTSServiceError on failure.
        """
        prepared = prepare_tts_text(text)
        if prepared.error is not None:
            raise TTSServiceError(prepared.error)

        ref_config = self.reference_for(emotion_tag)
        if ref_config is None:
            raise TTSServiceError(AudioErrorCode.NO_REFERENCE)

        await self.init_client()
        sovits_url = await self._ensure_sidecar_url(sovits_url)

        self._foreground_active += 1
        self._foreground_idle.clear()
        try:
            async with self.semaphore:
                return await self._run_tts_call(
                    prepared.text,
                    ref_config,
                    text_len=len(text),
                    sovits_url=sovits_url,
                    quoted_source=quoted_source,
                )
        finally:
            self._foreground_active = max(0, self._foreground_active - 1)
            if self._foreground_active == 0:
                self._foreground_idle.set()

    async def synthesize_replay_async(
        self, text: str, emotion_tag: str, sovits_url: str | None = None,
    ) -> bytes:
        """Synthesize one replay utterance behind any active foreground speech."""
        prepared = prepare_tts_text(text)
        if prepared.error is not None:
            raise TTSServiceError(prepared.error)

        ref_config = self.reference_for(emotion_tag)
        if ref_config is None:
            raise TTSServiceError(AudioErrorCode.NO_REFERENCE)

        await self.init_client()
        sovits_url = await self._ensure_sidecar_url(sovits_url)

        async with self._replay_lock:
            while True:
                await self._foreground_idle.wait()
                async with self.semaphore:
                    if self._foreground_active > 0:
                        continue
                    return await self._run_tts_call(
                        prepared.text,
                        ref_config,
                        text_len=len(text),
                        sovits_url=sovits_url,
                    )

    async def _run_tts_call(
        self,
        prepared_text: str,
        ref_config: dict,
        *,
        text_len: int,
        sovits_url: str | None = None,
        quoted_source: str | None = None,
    ) -> bytes:
        try:
            audio_bytes = await asyncio.wait_for(
                self._async_tts_call(
                    prepared_text, ref_config, sovits_url=sovits_url,
                    quoted_source=quoted_source,
                ),
                timeout=self.timeout,
            )
            return audio_bytes
        except asyncio.TimeoutError as exc:
            print(f"[TTS Timeout] Synthesis timed out ({self.timeout}s) for text (len={text_len})")
            raise TTSServiceError(
                AudioErrorCode.TIMEOUT,
                retryable=True,
                diagnostic="manager_timeout",
            ) from exc
        except asyncio.CancelledError:
            print(f"[TTS Cancelled] Task cancelled for text (len={text_len})")
            raise
        except TTSServiceError:
            raise
        except Exception as exc:
            print(f"[TTS Error] Synthesis failed ({type(exc).__name__})")
            raise TTSServiceError(
                AudioErrorCode.SYNTHESIS_FAILED,
                diagnostic="unexpected_manager_error",
            ) from exc

    @staticmethod
    def _tts_url(value: str) -> str:
        try:
            return sovits_tts_url(value)
        except ValueError as exc:
            raise TTSServiceError(
                AudioErrorCode.SERVICE_UNAVAILABLE,
                diagnostic='sidecar_address_rejected',
            ) from exc

# Singleton manager
tts_manager = TTSQueueManager()
