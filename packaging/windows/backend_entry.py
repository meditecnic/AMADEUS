"""Run the frozen loopback backend and honor the desktop lifetime signals."""
from __future__ import annotations

import argparse
import asyncio
import ctypes
from ctypes import wintypes
import json
import math
import os
from pathlib import Path
import re
import socket
import sys
import threading


def lifecycle_log(message: str, *, file=None) -> None:
    # The desktop may already be gone, leaving either output pipe without a reader.
    try:
        print(message, file=file, flush=True)
    except (OSError, ValueError):
        pass


def configure_environment() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ.pop("AMADEUS_DB_PATH", None)
    if not getattr(sys, "frozen", False):
        raise RuntimeError("use the frozen executable for this entry point")
    root = Path(sys._MEIPASS)
    # The adapter uses the model ID, so keep Hugging Face's hub cache layout.
    os.environ["HF_HOME"] = str(root / "huggingface")
    os.environ["HF_HUB_CACHE"] = str(root / "hf_cache")
    os.environ["HUGGINGFACE_HUB_CACHE"] = str(root / "hf_cache")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    os.environ.setdefault("ASSETS_DIR", str(root / "desktop/public/assets"))


def watch_parent(pid: int, shutdown: threading.Event) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        shutdown.set()
        return
    try:
        while not shutdown.is_set():
            if kernel.WaitForSingleObject(handle, 100) != 0x102:
                shutdown.set()
    finally:
        kernel.CloseHandle(handle)


def watch_stdin(shutdown: threading.Event) -> None:
    # Peek the native pipe without retaining Python stdin's lock during imports.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetFileType.argtypes = [wintypes.HANDLE]
    kernel.GetFileType.restype = wintypes.DWORD
    kernel.PeekNamedPipe.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel.PeekNamedPipe.restype = wintypes.BOOL
    kernel.ReadFile.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    kernel.ReadFile.restype = wintypes.BOOL
    handle = kernel.GetStdHandle(-10)
    if kernel.GetFileType(handle) != 3:  # FILE_TYPE_PIPE
        lifecycle_log("AMADEUS_BACKEND_STDIN is not a pipe; waiting for EOF", file=sys.stderr)
        if sys.stdin is not None:
            for _ in sys.stdin:
                pass
        shutdown.set()
        lifecycle_log("AMADEUS_BACKEND_STDIN non-pipe EOF; requesting shutdown", file=sys.stderr)
        return
    while not shutdown.is_set():
        available = wintypes.DWORD()
        if not kernel.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None):
            shutdown.set()
            return
        if available.value:
            buffer = ctypes.create_string_buffer(min(available.value, 65536))
            count = wintypes.DWORD()
            if not kernel.ReadFile(handle, buffer, len(buffer), ctypes.byref(count), None):
                shutdown.set()
                return
        shutdown.wait(0.05)


def self_check() -> int:
    from ctypes.util import dllist
    import ssl

    expected_dlls = {"libssl-3.dll", "libcrypto-3.dll"}
    openssl_dlls = sorted(path for path in map(Path, dllist()) if path.name.lower() in expected_dlls)
    print("SELF_CHECK_RUNTIME " + json.dumps({
        "python": sys.version,
        "openssl": ssl.OPENSSL_VERSION,
        "openssl_dlls": [str(path) for path in openssl_dlls],
    }), flush=True)
    if ssl.OPENSSL_VERSION_INFO[:2] != (3, 5):
        raise RuntimeError(f"expected OpenSSL 3.5.x, got {ssl.OPENSSL_VERSION}")
    bundle = Path(sys._MEIPASS).resolve()
    if len(openssl_dlls) != len(expected_dlls) or {
        path.name.lower() for path in openssl_dlls if path.resolve().is_relative_to(bundle)
    } != expected_dlls:
        raise RuntimeError("expected exactly one bundled copy of each OpenSSL DLL")

    from app.main import app
    from app.services.memory import EmbeddingAdapter
    import sherpa_onnx
    import sqlite_vec
    import sqlite3

    # Resolve sherpa's core and ORT DLLs before loading the embedding runtime.
    from sherpa_onnx.lib import _sherpa_onnx
    if not hasattr(_sherpa_onnx, "OfflineRecognizer"):
        raise RuntimeError("sherpa native recognizer is missing")
    vector = asyncio.run(EmbeddingAdapter().encode_query("离线打包检查"))
    if len(vector) != 768 or not all(math.isfinite(value) for value in vector):
        raise RuntimeError("invalid embedding")
    norm = sum(value * value for value in vector) ** 0.5
    if not 0.99 < norm < 1.01:
        raise RuntimeError("embedding is not normalized")
    with sqlite3.connect(":memory:") as connection:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        vec_version = connection.execute("select vec_version()").fetchone()[0]
    print("SELF_CHECK " + json.dumps({
        "app": bool(app), "embedding": {"dimensions": len(vector), "norm": norm},
        "sherpa_onnx": sherpa_onnx.__version__, "sqlite_vec": vec_version,
        "offline": os.environ["HF_HUB_OFFLINE"],
        "cache": os.environ["HF_HUB_CACHE"],
    }, ensure_ascii=False), flush=True)
    return 0


async def serve(shutdown: threading.Event, port: int) -> int:
    import uvicorn
    from app.main import app

    if shutdown.is_set():
        return 0
    with socket.socket() as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", port))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, lifespan="on", log_level="info",
            timeout_graceful_shutdown=3, access_log=False,
        ))

        async def request_shutdown() -> None:
            await asyncio.to_thread(shutdown.wait)
            server.should_exit = True
            lifecycle_log("AMADEUS_BACKEND_SHUTDOWN requested")

        watcher = asyncio.create_task(request_shutdown())
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started and not serving.done():
                await asyncio.sleep(0.005)
            if server.started:
                lifecycle_log("AMADEUS_BACKEND_READY " + json.dumps({
                    "version": 1, "port": port, "pid": os.getpid(),
                }))
            await serving
            return 0 if server.started else 1
        finally:
            shutdown.set()
            await watcher


def unpack_bundled_model(
    onnx_dir: Path | None,
    progress_hwnd: int,
    status_hwnd: int,
    progress_start: int,
    progress_end: int,
) -> int:
    from model_bundle import find_packed_onnx_dir, unpack_model_dir

    target_dir = onnx_dir
    if target_dir is None:
        if not getattr(sys, "frozen", False):
            raise RuntimeError("--onnx-dir is required outside the frozen executable")
        target_dir = find_packed_onnx_dir(Path(sys._MEIPASS) / "hf_cache")
        if target_dir is None:
            raise FileNotFoundError("No packed embedding model found in bundled hf_cache")
    result = unpack_model_dir(
        target_dir,
        progress_hwnd=progress_hwnd,
        status_hwnd=status_hwnd,
        progress_start=progress_start,
        progress_end=progress_end,
    )
    lifecycle_log("MODEL_UNPACK_OK " + json.dumps(result, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--unpack-model", action="store_true")
    parser.add_argument("--onnx-dir", type=Path, default=None)
    parser.add_argument("--progress-hwnd", type=int, default=0)
    parser.add_argument("--status-hwnd", type=int, default=0)
    parser.add_argument("--progress-start", type=int, default=0)
    parser.add_argument("--progress-end", type=int, default=30000)
    args = parser.parse_args()
    if args.unpack_model:
        try:
            return unpack_bundled_model(
                args.onnx_dir,
                args.progress_hwnd,
                args.status_hwnd,
                args.progress_start,
                args.progress_end,
            )
        except Exception as error:
            lifecycle_log(f"MODEL_UNPACK_FAILED {type(error).__name__}: {error}", file=sys.stderr)
            return 1
    if not os.environ.get("AMADEUS_LOCAL_API_TOKEN", "").strip():
        print("AMADEUS_LOCAL_API_TOKEN required for the packaged backend", file=sys.stderr, flush=True)
        return 1
    if not os.environ.get("AMADEUS_DATA_DIR", "").strip():
        print("AMADEUS_DATA_DIR required; set it to an explicit data directory", file=sys.stderr, flush=True)
        return 1
    try:
        configure_environment()
        if args.self_check:
            return self_check()
        value = os.environ.get("BACKEND_PORT", "0")
        if not re.fullmatch(r"\d+", value, flags=re.ASCII) or not 0 <= int(value) <= 65535:
            raise ValueError("BACKEND_PORT must be an integer between 0 and 65535")
        port = int(value)
        parent = os.environ.get("AMADEUS_PARENT_PID", "")
        shutdown = threading.Event()
        if parent:
            if not parent.isdecimal() or int(parent) <= 0:
                raise ValueError("AMADEUS_PARENT_PID must be a positive integer")
            threading.Thread(target=watch_parent, args=(int(parent), shutdown), daemon=True).start()
        threading.Thread(target=watch_stdin, args=(shutdown,), daemon=True).start()
        return asyncio.run(serve(shutdown, port))
    except Exception as error:
        lifecycle_log(f"AMADEUS_BACKEND_FAILED {type(error).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
