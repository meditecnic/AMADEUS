"""Setting up her voice from inside the app: reference clips, the voice model, and a line to try it with."""

from __future__ import annotations

import json
import os
import re
import wave
from pathlib import Path

from app.db import get_data_root
from app.domain.segments import AudioErrorCode
from app.services.tts_queue import (
    REFERENCE_LINES,
    TTSServiceError,
    build_reference_map,
    console_safe,
    reference_path,
    tts_manager,
)
from app.services.tts_sidecar import VOICE_MODEL_FILE, sidecar_supervisor

SAMPLE_LINE = "はじめまして、Amadeus の牧瀬紅莉栖です。"
MAX_FILES = 5000
MAX_CLIP_BYTES = 20 * 1024 * 1024
MAX_LINE_CHARS = 200
# GPT-SoVITS refuses a reference clip outside this range.
CLIP_SECONDS = (3.0, 10.0)
_CLIP_RE = re.compile(rf"(?:ref_)?({'|'.join(REFERENCE_LINES)})\.wav", re.I)


class VoiceOutputError(Exception):
    def __init__(self, code: str, status: int, **detail: object) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.detail = detail


def _files(folder: Path) -> list[Path]:
    found: list[Path] = []
    for parent, _, names in os.walk(folder):
        found += (Path(parent) / name for name in names)
        if len(found) > MAX_FILES:
            raise VoiceOutputError("too_many_files", 422)
    return sorted(found, key=lambda path: (len(path.parts), str(path)))


def _clip_problem(path: Path) -> str | None:
    if path.stat().st_size > MAX_CLIP_BYTES:
        return "unreadable"
    try:
        with wave.open(str(path), "rb") as clip:
            seconds = clip.getnframes() / clip.getframerate()
    except (wave.Error, EOFError, ZeroDivisionError):
        return "unreadable"
    low, high = CLIP_SECONDS
    return None if low <= seconds <= high else "length"


def _spoken_line(clip: Path) -> str | None:
    """What the clip says, from a .txt of the same name beside it."""
    try:
        text = clip.with_suffix(".txt").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    return console_safe(" ".join(text.split()))[:MAX_LINE_CHARS] or None


def _write(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    part.write_bytes(content)
    os.replace(part, target)


def _voice_model(files: list[Path]) -> tuple[str, dict[str, str] | None]:
    pairs = [[path for path in files if path.suffix.lower() == suffix] for suffix in (".ckpt", ".pth")]
    if not pairs[0] and not pairs[1]:
        return "none", None
    if any(len(found) != 1 for found in pairs):
        return "unclear", None
    return "found", {"gpt": str(pairs[0][0]), "sovits": str(pairs[1][0])}


def import_folder(source_path: str) -> dict[str, object]:
    """Copy the clips in, and remember where the model files are. Whatever the folder lacks stays as it was."""
    folder = Path(source_path)
    if not folder.is_absolute() or not folder.is_dir():
        raise VoiceOutputError("folder_not_found", 422)
    files = _files(folder)
    clips: dict[str, Path] = {}
    rejected = []
    for path in files:
        match = _CLIP_RE.fullmatch(path.name)
        if match is None or match[1].lower() in clips:
            continue
        problem = _clip_problem(path)
        if problem:
            rejected.append({"file": path.name, "reason": problem})
        else:
            clips[match[1].lower()] = path
    model, paths = _voice_model(files)
    if not clips and paths is None:
        raise VoiceOutputError("nothing_to_import", 422, rejected=rejected, model=model)
    if "neutral" not in clips and not reference_path("neutral").is_file():
        raise VoiceOutputError("neutral_missing", 422, rejected=rejected, model=model)
    for emotion, clip in clips.items():
        target = get_data_root() / "voice-pack" / "ref" / f"ref_{emotion}.wav"
        if clip.resolve() == target.resolve():
            continue
        _write(target, clip.read_bytes())
        line = _spoken_line(clip)
        if line:
            _write(target.with_suffix(".txt"), line.encode("utf-8"))
        else:
            target.with_suffix(".txt").unlink(missing_ok=True)
    if paths is not None:
        _write(get_data_root() / VOICE_MODEL_FILE, json.dumps(paths, ensure_ascii=False).encode("utf-8"))
    return {"imported": sorted(clips), "rejected": rejected, "model": model}


def use_imported_voice() -> None:
    """Take up what was just imported, without a restart."""
    tts_manager.emotion_ref_map = build_reference_map()
    sidecar_supervisor.forget()


async def status(sovits_url: str | None) -> dict[str, object]:
    return {
        "service": await sidecar_supervisor.check(sovits_url) or "ready",
        "references": {emotion: bool(tts_manager.emotion_ref_map.get(emotion)) for emotion in REFERENCE_LINES},
        "folder": str(get_data_root() / "voice-pack" / "ref"),
    }


async def sample(sovits_url: str | None) -> bytes:
    if tts_manager.reference_for("neutral") is None:
        raise VoiceOutputError("no_reference", 409)
    problem = await sidecar_supervisor.check(sovits_url)
    if problem:
        raise VoiceOutputError(problem, 503)
    try:
        return await tts_manager.synthesize_async(SAMPLE_LINE, "neutral", sovits_url=sovits_url)
    except TTSServiceError as exc:
        code = {
            AudioErrorCode.SERVICE_UNAVAILABLE: "service_off",
            AudioErrorCode.TIMEOUT: "timeout",
        }.get(exc.code, "synthesis_failed")
        raise VoiceOutputError(code, 503) from exc
