"""Chunked float32 byte-shuffled Zstandard container for the bundled embedding weights."""
from __future__ import annotations

from compression import zstd
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import time

MAGIC = b"AMZFP32\x00"
FORMAT_VERSION = 1
FLAG_SHUFFLE4 = 1
HEADER_STRUCT = struct.Struct("<8sHHIHHQ32sQ")
CHUNK_STRUCT = struct.Struct("<II")

MODEL_FILENAME = "model.onnx_data"
PART_PREFIX = "model.amz."
TMP_SUFFIX = ".amadeus-tmp"
PACK_RECEIPT = "model-pack.json"
PART_REMOVAL_ATTEMPTS = 5
PART_REMOVAL_WAIT = 0.5
DEFAULT_CHUNK_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_PART_BYTES = 20 * 1024 * 1024
DEFAULT_ZSTD_LEVEL = 6

PBM_SETPOS = 0x0402
WM_SETTEXT = 0x000C
SMTO_ABORTIFHUNG = 0x0002


def _part_path(directory: Path, index: int) -> Path:
    return directory / f"{PART_PREFIX}{index:02d}"


def _shuffle4(raw: bytes) -> bytearray:
    length = len(raw)
    quarter = length // 4
    mv = memoryview(raw)
    out = bytearray(length)
    out[0:quarter] = mv[0::4]
    out[quarter : 2 * quarter] = mv[1::4]
    out[2 * quarter : 3 * quarter] = mv[2::4]
    out[3 * quarter : 4 * quarter] = mv[3::4]
    return out


def _unshuffle4(shuffled: bytes, target: bytearray | None = None) -> bytearray:
    length = len(shuffled)
    quarter = length // 4
    mv = memoryview(shuffled)
    out = target if (target is not None and len(target) == length) else bytearray(length)
    out[0::4] = mv[0:quarter]
    out[1::4] = mv[quarter : 2 * quarter]
    out[2::4] = mv[2 * quarter : 3 * quarter]
    out[3::4] = mv[3 * quarter : 4 * quarter]
    return out


class _MultiPartWriter:
    def __init__(self, directory: Path, max_part_bytes: int) -> None:
        if max_part_bytes <= HEADER_STRUCT.size:
            raise ValueError(f"max_part_bytes too small: {max_part_bytes}")
        self.directory = directory
        self.max_part_bytes = max_part_bytes
        self.parts: list[Path] = []
        self._stream = None
        self._current_written = 0
        self.total_bytes = 0
        self._open_next()

    def _open_next(self) -> None:
        if self._stream is not None:
            self._stream.close()
        path = _part_path(self.directory, len(self.parts))
        self.parts.append(path)
        self._stream = path.open("wb")
        self._current_written = 0

    def write(self, data: bytes | bytearray | memoryview) -> None:
        mv = memoryview(data)
        offset = 0
        while offset < len(mv):
            remaining = self.max_part_bytes - self._current_written
            if remaining <= 0:
                self._open_next()
                remaining = self.max_part_bytes
            take = min(remaining, len(mv) - offset)
            assert self._stream is not None
            self._stream.write(mv[offset : offset + take])
            self._current_written += take
            self.total_bytes += take
            offset += take

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None


class _MultiPartReader:
    def __init__(self, parts: list[Path]) -> None:
        self._parts = parts
        self._index = 0
        self._stream = parts[0].open("rb") if parts else None

    def read_exact(self, size: int) -> bytes:
        if size == 0:
            return b""
        chunks: list[bytes] = []
        remaining = size
        while remaining > 0:
            if self._stream is None:
                raise ValueError("Unexpected EOF while reading packed model archive")
            data = self._stream.read(remaining)
            if data:
                chunks.append(data)
                remaining -= len(data)
                continue
            self._stream.close()
            self._index += 1
            if self._index >= len(self._parts):
                self._stream = None
                raise ValueError("Unexpected EOF while reading packed model archive")
            self._stream = self._parts[self._index].open("rb")
        return chunks[0] if len(chunks) == 1 else b"".join(chunks)

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None


class _NsisProgressReporter:
    def __init__(self, progress_hwnd: int, status_hwnd: int, start_pos: int, end_pos: int) -> None:
        self.progress_hwnd = progress_hwnd if progress_hwnd > 0 else 0
        self.status_hwnd = status_hwnd if status_hwnd > 0 else 0
        self.start_pos = max(0, min(30000, start_pos))
        self.end_pos = max(self.start_pos, min(30000, end_pos))
        self._user32 = None
        if os.name == "nt" and (self.progress_hwnd or self.status_hwnd):
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL
            user32.SendMessageTimeoutW.argtypes = [
                wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPWSTR,
                wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
            ]
            user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
            self._user32 = user32

    def update(self, done_bytes: int, total_bytes: int) -> None:
        if self._user32 is None or total_bytes <= 0:
            return
        ratio = max(0.0, min(1.0, done_bytes / total_bytes))
        if self.progress_hwnd:
            pos = self.start_pos + int((self.end_pos - self.start_pos) * ratio)
            self._user32.PostMessageW(self.progress_hwnd, PBM_SETPOS, pos, 0)
        if self.status_hwnd:
            pct = int(ratio * 100)
            total_mb = max(1, round(total_bytes / (1024 * 1024)))
            done_mb = total_mb if done_bytes >= total_bytes else min(total_mb, round(done_bytes / (1024 * 1024)))
            label = f"正在安装本地记忆模型… {pct}% ({done_mb} / {total_mb} MB)"
            result = ctypes.c_size_t()
            self._user32.SendMessageTimeoutW(
                self.status_hwnd, WM_SETTEXT, 0, label, SMTO_ABORTIFHUNG, 50, ctypes.byref(result)
            )


def pack_model_file(
    source: Path,
    output_dir: Path,
    *,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
    max_part_bytes: int = DEFAULT_MAX_PART_BYTES,
    level: int = DEFAULT_ZSTD_LEVEL,
) -> dict:
    """Compress a float32 model weights file into multi-part shuffle4+zstd archives."""
    if not source.is_file() or source.is_symlink():
        raise FileNotFoundError(f"Missing regular model source file: {source}")
    if chunk_size <= 0 or chunk_size % 4 != 0:
        raise ValueError(f"chunk_size must be a positive multiple of 4, got {chunk_size}")
    output_dir.mkdir(parents=True, exist_ok=True)
    for stale in output_dir.glob(f"{PART_PREFIX}*"):
        stale.unlink()

    raw_size = source.stat().st_size
    hasher = hashlib.sha256()
    chunk_count = 0
    writer = _MultiPartWriter(output_dir, max_part_bytes)
    try:
        writer.write(b"\x00" * HEADER_STRUCT.size)
        with source.open("rb") as fin:
            while True:
                raw = fin.read(chunk_size)
                if not raw:
                    break
                hasher.update(raw)
                payload = _shuffle4(raw) if len(raw) % 4 == 0 else raw
                compressed = zstd.compress(payload, level=level)
                writer.write(CHUNK_STRUCT.pack(len(raw), len(compressed)))
                writer.write(compressed)
                chunk_count += 1
    finally:
        writer.close()

    if len(writer.parts) > 99:
        raise RuntimeError(f"Too many packed model parts: {len(writer.parts)}")

    sha_digest = hasher.digest()
    payload_bytes = writer.total_bytes - HEADER_STRUCT.size
    header = HEADER_STRUCT.pack(
        MAGIC, FORMAT_VERSION, FLAG_SHUFFLE4, chunk_size,
        len(writer.parts), 0, raw_size, sha_digest, payload_bytes,
    )
    with writer.parts[0].open("r+b") as first:
        first.seek(0)
        first.write(header)

    return {
        "raw_bytes": raw_size,
        "compressed_bytes": writer.total_bytes,
        "sha256": sha_digest.hex(),
        "chunk_size": chunk_size,
        "chunk_count": chunk_count,
        "part_count": len(writer.parts),
        "parts": [part.name for part in writer.parts],
        "level": level,
    }


def unpack_bundled_model(backend: Path, **progress: int) -> dict:
    """Unpack the one model this installer shipped, whatever other snapshots an earlier version left behind."""
    receipt = json.loads((backend / PACK_RECEIPT).read_text(encoding="utf-8"))
    return unpack_model_dir(
        backend.joinpath(receipt["model_relative_path"]).parent, expected_sha256=receipt["sha256"], **progress,
    )


def unpack_model_dir(
    onnx_dir: Path,
    *,
    progress_hwnd: int = 0,
    status_hwnd: int = 0,
    progress_start: int = 0,
    progress_end: int = 30000,
    expected_sha256: str | None = None,
) -> dict:
    """Stream-unpack model.amz.* into model.onnx_data with SHA-256 verification and atomic replace."""
    first_part = _part_path(onnx_dir, 0)
    if not first_part.is_file() or first_part.is_symlink():
        raise FileNotFoundError(f"Missing packed model header part: {first_part}")

    with first_part.open("rb") as header_in:
        header_bytes = header_in.read(HEADER_STRUCT.size)
    if len(header_bytes) != HEADER_STRUCT.size:
        raise ValueError("Packed model header is truncated")
    magic, version, flags, chunk_size, part_count, _reserved, raw_size, expected_sha, payload_bytes = (
        HEADER_STRUCT.unpack(header_bytes)
    )
    if magic != MAGIC or version != FORMAT_VERSION:
        raise ValueError(f"Unsupported packed model header: magic={magic!r}, version={version}")
    if part_count < 1 or chunk_size <= 0:
        raise ValueError(f"Invalid packed model metadata: parts={part_count}, chunk_size={chunk_size}")
    if expected_sha256 not in (None, expected_sha.hex()):
        raise ValueError(f"Packed model belongs to another build: {expected_sha.hex()} != {expected_sha256}")

    parts: list[Path] = []
    actual_total = 0
    for idx in range(part_count):
        part = _part_path(onnx_dir, idx)
        if not part.is_file() or part.is_symlink():
            raise FileNotFoundError(f"Missing packed model part: {part.name}")
        actual_total += part.stat().st_size
        parts.append(part)
    if actual_total != HEADER_STRUCT.size + payload_bytes:
        raise ValueError(
            f"Packed model size mismatch: expected {HEADER_STRUCT.size + payload_bytes}, got {actual_total}"
        )

    target = onnx_dir / MODEL_FILENAME
    tmp_path = onnx_dir / (MODEL_FILENAME + TMP_SUFFIX)
    if tmp_path.is_symlink():
        raise RuntimeError(f"Refusing symlink temp path: {tmp_path}")
    if target.is_symlink():
        raise RuntimeError(f"Refusing symlink target path: {target}")

    reporter = _NsisProgressReporter(progress_hwnd, status_hwnd, progress_start, progress_end)
    reporter.update(0, raw_size)
    hasher = hashlib.sha256()
    reader = _MultiPartReader(parts)
    unshuffle_buf = bytearray(chunk_size) if (flags & FLAG_SHUFFLE4) else None
    written = 0
    try:
        _ = reader.read_exact(HEADER_STRUCT.size)
        with tmp_path.open("wb", buffering=4 * 1024 * 1024) as fout:
            while written < raw_size:
                raw_len, comp_len = CHUNK_STRUCT.unpack(reader.read_exact(CHUNK_STRUCT.size))
                if raw_len == 0 or raw_len > chunk_size or written + raw_len > raw_size:
                    raise ValueError(f"Invalid chunk size: {raw_len}")
                compressed = reader.read_exact(comp_len)
                decompressed = zstd.decompress(compressed)
                if len(decompressed) != raw_len:
                    raise ValueError(f"Decompressed chunk size mismatch: {len(decompressed)} != {raw_len}")
                if (flags & FLAG_SHUFFLE4) and raw_len % 4 == 0:
                    block = _unshuffle4(decompressed, unshuffle_buf)
                    hasher.update(block)
                    fout.write(block)
                else:
                    hasher.update(decompressed)
                    fout.write(decompressed)
                written += raw_len
                reporter.update(written, raw_size)
            fout.flush()
        if written != raw_size:
            raise ValueError(f"Unpacked byte count mismatch: {written} != {raw_size}")
        actual_sha = hasher.digest()
        if actual_sha != expected_sha:
            raise ValueError(f"Unpacked model SHA-256 mismatch: {actual_sha.hex()} != {expected_sha.hex()}")
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        reader.close()

    left = _remove_parts(parts)

    return {
        "target": str(target),
        "raw_bytes": written,
        "sha256": expected_sha.hex(),
        "parts_removed": len(parts) - len(left),
        "parts_left": left,
    }


def _remove_parts(parts: list[Path]) -> list[str]:
    """The model is already in place, so a part a virus scanner still holds only costs disk space until uninstall."""
    for attempt in range(PART_REMOVAL_ATTEMPTS):
        if attempt:
            time.sleep(PART_REMOVAL_WAIT)
        left = []
        for part in parts:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                left.append(part)
        parts = left
        if not parts:
            break
    return [part.name for part in parts]


def _link_or_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def stage_nsis_backend(
    backend: Path,
    destination: Path,
    *,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
    max_part_bytes: int = DEFAULT_MAX_PART_BYTES,
    level: int = DEFAULT_ZSTD_LEVEL,
) -> dict:
    """Create a hardlinked NSIS staging copy of backend with model.onnx_data packed as shuffle4+zstd parts."""
    if destination.exists():
        raise FileExistsError(f"NSIS backend staging directory already exists: {destination}")
    model_candidates = sorted((backend / "_internal" / "hf_cache").rglob(MODEL_FILENAME))
    if len(model_candidates) != 1:
        raise RuntimeError(f"Expected exactly one {MODEL_FILENAME} in {backend}, found {len(model_candidates)}")
    model_source = model_candidates[0]
    model_rel = model_source.relative_to(backend)

    destination.mkdir(parents=True)
    packed_info: dict | None = None
    for path in sorted(backend.rglob("*")):
        rel = path.relative_to(backend)
        target = destination / rel
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif rel == model_rel:
            packed_info = pack_model_file(
                path,
                target.parent,
                chunk_size=chunk_size,
                max_part_bytes=max_part_bytes,
                level=level,
            )
        else:
            _link_or_copy(path, target)

    if packed_info is None:
        raise RuntimeError(f"Failed to pack {model_rel}")
    receipt = {"model_relative_path": model_rel.as_posix(), **packed_info}
    (destination / PACK_RECEIPT).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt
