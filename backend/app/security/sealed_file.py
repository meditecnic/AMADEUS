"""One small record that only this Windows user can read, replaced as a whole or not at all.

Windows Credential Manager holds 2560 bytes, which is less than a set of sign-in tokens. Without Windows there is no
such encryption, so a source run elsewhere keeps the record in memory; it is never written in the clear.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

import portalocker

LOCK_TIMEOUT_SECONDS = 60.0
# Someone who reads the file at that moment, a virus scanner for one, holds up its replacement on Windows.
_BUSY_SECONDS = 2.0


class UnreadableRecord(Exception):
    """There is a record, but not one that this user on this computer can read."""


if sys.platform == "win32":
    class _Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _blob = ctypes.POINTER(_Blob)
    for _call in (_crypt32.CryptProtectData, _crypt32.CryptUnprotectData):
        _call.argtypes = [_blob, ctypes.c_void_p, _blob, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, _blob]
        _call.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    _kernel32.MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    _kernel32.MoveFileExW.restype = wintypes.BOOL
    _NO_WINDOWS = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    _REPLACE_AND_WAIT = 0x1 | 0x8  # MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH

    def _crypt(call, data: bytes) -> bytes:
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        given = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        made = _Blob()
        if not call(ctypes.byref(given), None, None, None, None, _NO_WINDOWS, ctypes.byref(made)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(made.data, made.size)
        finally:
            _kernel32.LocalFree(made.data)

    def seal(data: bytes) -> bytes:
        return _crypt(_crypt32.CryptProtectData, data)

    def unseal(data: bytes) -> bytes:
        return _crypt(_crypt32.CryptUnprotectData, data)

    def _replace(source: str, target: Path) -> None:
        # Returns once the new name is on the disk: a power cut after that cannot bring the old file back.
        if not _kernel32.MoveFileExW(source, str(target), _REPLACE_AND_WAIT):
            raise ctypes.WinError(ctypes.get_last_error())
else:
    def seal(data: bytes) -> bytes:
        raise RuntimeError("only Windows can seal a file for its user")

    unseal = seal

    def _replace(source: str, target: Path) -> None:
        os.replace(source, target)
        directory = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def _patiently(action: Callable[[], bytes | None]) -> bytes | None:
    deadline = time.monotonic() + _BUSY_SECONDS
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


class SealedFile:
    """Read and replace under `locked`, which holds off every other thread and process."""

    def __init__(
        self, path: Callable[[], Path],
        seal: Callable[[bytes], bytes] = seal, unseal: Callable[[bytes], bytes] = unseal,
    ) -> None:
        self._path, self._seal, self._unseal = path, seal, unseal

    @contextmanager
    def locked(self) -> Iterator[None]:
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = portalocker.Lock(path.with_suffix(".lock"), "w", timeout=LOCK_TIMEOUT_SECONDS, check_interval=0.05)
        try:
            lock.acquire()
        except portalocker.LockException:
            raise BlockingIOError("the record is in use") from None
        try:
            yield
        finally:
            lock.release()

    def read(self) -> dict | None:
        try:
            sealed = _patiently(self._path().read_bytes)
        except FileNotFoundError:
            return None
        try:
            record = json.loads(self._unseal(sealed or b""))
        except (OSError, ValueError) as exc:
            raise UnreadableRecord(type(exc).__name__) from None
        if not isinstance(record, dict):
            raise UnreadableRecord("not a record")
        return record

    def write(self, record: dict) -> None:
        path = self._path()
        sealed = self._seal(json.dumps(record).encode())
        handle, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(sealed)
                file.flush()
                os.fsync(file.fileno())
            _patiently(lambda: _replace(name, path))
        finally:
            Path(name).unlink(missing_ok=True)


class RecordInMemory:
    """The same for one process, gone when it ends."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._record: str | None = None

    @contextmanager
    def locked(self) -> Iterator[None]:
        with self._lock:
            yield

    def read(self) -> dict | None:
        return None if self._record is None else json.loads(self._record)

    def write(self, record: dict) -> None:
        self._record = json.dumps(record)
