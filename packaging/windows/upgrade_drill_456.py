"""[456] Independent recheck B upgrade drill: v0.1.0 -> PR #132 (3.14) + PR #135 rework 2.

Part 1: Clean v0.1.0 upgrade (/S or /S /UPDATE) with user files and a junction to an outside sentinel,
verifying 65 old-only files cleared to 0, user files/junction/sentinel intact, license_bundle --verify,
--self-check, login, data retention, SQLite quick_check, reopen, and uninstall.

Part 2: Locked stale file during upgrade (Requirement 5: must not abort, other stale files still deleted),
followed by unlocking and uninstalling (Requirement 3: POSTUNINSTALL deletes the remaining old-release file
and removes the empty installation directory).
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import ctypes
from ctypes import wintypes
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
from threading import Thread
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import websocket

from bundle_support import digest, sanitized_build_environment, write_json
from install_smoke import (
    IDENTIFIER,
    SENTINEL,
    USER_FILES as SMOKE_USER_FILES,
    backend_pids,
    check_clean,
    close_windows,
    command_step,
    connect_cdp,
    installer_command,
    is_link,
    make_junction,
    powershell,
    registration,
    require,
    save_backend_logs,
    settled,
    tree,
    wait_until,
    webview2_debug_policy,
)
from smoke_frozen import process_snapshot, update_children

APP_VERSION = "0.1.0"
SESSION = "upgrade-drill-456"
WORLDLINE = "steins_gate"
SCOPE = f"session_id={SESSION}&worldline={WORLDLINE}"
MODEL = "drill-local"
USER_TEXT = "我每天早上都喝黑咖啡。"
REPLY = "毎朝ブラックコーヒーを飲むのね。"
FACT = "每天早上喝黑咖啡"
OPENER = build_opener(ProxyHandler({}))
# backend/ only: licenses/ must hold exactly the bundle for license_bundle.py --verify.
# install-smoke covers licenses/ user files and junction separately.
USER_FILES = {name: content for name, content in SMOKE_USER_FILES.items() if name.startswith("backend/")}
USER_LINKS = ("backend/_internal/user_link",)
LOCKED_STALE_FILE = "backend/_internal/curl_cffi/_wrapper.pyd"
UNLOCKED_STALE_FILE = "backend/_internal/python311.dll"


def plant_user_files(install: Path, outside: Path) -> None:
    for name, content in USER_FILES.items():
        (install / name).parent.mkdir(parents=True, exist_ok=True)
        (install / name).write_bytes(content)
    outside.mkdir(parents=True, exist_ok=True)
    (outside / "sentinel.txt").write_bytes(SENTINEL)
    for name in USER_LINKS:
        make_junction(install / name, outside)


def require_user_files_kept(install: Path, outside: Path, stage: str) -> None:
    require(all((install / name).is_file() and (install / name).read_bytes() == content
                for name, content in USER_FILES.items()), f"{stage} changed or removed user files")
    require(all(is_link(install / name) for name in USER_LINKS), f"{stage} removed a user junction")
    require((outside / "sentinel.txt").read_bytes() == SENTINEL, f"{stage} deleted the sentinel through a junction")


def record(result: dict, key: str, value: object) -> None:
    result[key] = value
    print(f"{key} {json.dumps(value, ensure_ascii=False, sort_keys=True)}", flush=True)


def snapshot_dir(root: Path) -> dict[str, dict]:
    """Files below root; junctions are listed by install_smoke.tree but never entered."""
    if not root.exists():
        return {}
    return {name: {"size": (root / name).stat().st_size, "sha256": digest(root / name)}
            for name, kind in sorted(tree(root).items()) if kind == "file"}


def loaded_modules(pid: int) -> list[dict]:
    try:
        rows = powershell(
            f"ConvertTo-Json -Compress -InputObject @((Get-Process -Id {pid}).Modules | "
            "ForEach-Object { @{name=$_.ModuleName; path=$_.FileName} })"
        )
        return rows if isinstance(rows, list) else [rows]
    except (subprocess.SubprocessError, ValueError, OSError) as exc:
        return [{"error": f"{type(exc).__name__}: {exc}"}]


def filter_runtime_modules(modules: list[dict]) -> list[dict]:
    keys = ("python3", "libssl", "libcrypto", "_ssl", "_hashlib", "curl_cffi", "_wrapper", "sqlite3", "vec0")
    out = []
    for item in modules:
        name = str(item.get("name", "")).lower()
        path = str(item.get("path", "")).lower()
        if any(key in name or key in path for key in keys):
            out.append(item)
    return out


def run_self_check(backend_exe: Path, work_dir: Path, base_env: dict[str, str]) -> dict:
    data_dir = work_dir / "self-check-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    env = dict(base_env)
    env.pop("AMADEUS_DB_PATH", None)
    env.update({
        "AMADEUS_DATA_DIR": str(data_dir),
        "AMADEUS_CREDENTIAL_BACKEND": "memory",
        "PYTHON_DOTENV_DISABLED": "1",
        "AMADEUS_LOCAL_API_TOKEN": "drill-self-check-only",
    })
    done = subprocess.run(
        [str(backend_exe), "--self-check"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    runtime = None
    for line in done.stdout.splitlines():
        if line.startswith("SELF_CHECK_RUNTIME "):
            try:
                runtime = json.loads(line.split(" ", 1)[1])
            except ValueError:
                runtime = {"raw": line}
    return {
        "exit_code": done.returncode,
        "runtime": runtime,
        "stdout": done.stdout,
        "stderr": done.stderr,
    }


def run_license_verify(install: Path) -> dict:
    script = Path(__file__).resolve().with_name("license_bundle.py")
    done = subprocess.run(
        [sys.executable, str(script), "--verify", str(install)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    summary = None
    for line in done.stdout.splitlines():
        if line.startswith("LICENSES_OK "):
            try:
                summary = json.loads(line.split(" ", 1)[1])
            except ValueError:
                summary = {"raw": line}
    return {
        "exit_code": done.returncode,
        "summary": summary,
        "stdout": done.stdout,
        "stderr": done.stderr,
    }


@contextmanager
def exclusive_windows_lock(path: Path):
    """Hold a Win32 handle with dwShareMode=0 so NSIS Delete fails with ERROR_SHARING_VIOLATION."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    invalid = ctypes.c_void_p(-1).value
    handle = kernel32.CreateFileW(str(path), 0x80000000 | 0x40000000, 0, None, 3, 0x80, None)
    if handle == invalid or handle == 0:
        raise OSError(ctypes.get_last_error(), f"CreateFileW failed to lock {path}")
    try:
        yield
    finally:
        kernel32.CloseHandle(handle)


@contextmanager
def loopback_provider(traffic: list[dict]):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, payload, content_type="application/json"):
            body = payload if isinstance(payload, str) else json.dumps(payload)
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/v1/models":
                self.respond({"object": "list", "data": [{"id": MODEL, "object": "model"}]})
                return
            self.send_error(404)

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if payload.get("stream"):
                traffic.append({"completion": "chat"})
                chunks = [
                    {"choices": [{"index": 0, "delta": {"content": "[EMO:neutral] " + REPLY}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                ]
                sse = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
                self.respond(sse + "data: [DONE]\n\n", "text/event-stream")
                return
            content = json.dumps({"title": FACT}) if payload.get("response_format") else f"{FACT}。"
            messages = payload.get("messages", [])
            if messages and "extract durable user memory" in messages[0].get("content", ""):
                traffic.append({"completion": "memory"})
                content = json.dumps({"observations": [{
                    "observation_ref": "o1", "display_text": FACT, "fact_text": FACT,
                    "semantic": {"subject": "user", "predicate": "drinks",
                                 "object": {"name": "black_coffee"}, "polarity": "positive", "qualifiers": {}},
                    "evidence_kind": "direct_user", "memory_class": "stable_candidate",
                    "confidence": 0.96, "topic_label": "饮食", "relation": "new",
                }]})
            self.respond({"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_address[1]
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield port
        finally:
            server.shutdown()
            thread.join(timeout=5)


def local_backend(cdp):
    result = cdp.call("Runtime.evaluate", {
        "expression": "window.__TAURI_INTERNALS__.invoke('get_local_backend')",
        "awaitPromise": True,
        "returnByValue": True,
    })
    require("exceptionDetails" not in result, "Desktop did not provide its local backend")
    backend = result["result"]["value"]
    origin = urlsplit(backend["http_origin"])
    require(origin.scheme == "http" and origin.hostname == "127.0.0.1" and origin.port,
            "Desktop did not select an IPv4 loopback backend")
    require(backend["ws_origin"] == f"ws://127.0.0.1:{origin.port}", "Backend socket is outside loopback")
    return backend


def api(backend: dict, path: str, payload=None):
    request = Request(backend["http_origin"] + path, headers={
        "Authorization": "Bearer " + backend["token"], "Content-Type": "application/json",
    }, data=json.dumps(payload).encode("utf-8") if payload is not None else None)
    with OPENER.open(request, timeout=60) as response:
        return json.load(response)


def seed_chat(backend: dict) -> str:
    with closing(websocket.create_connection(
        backend["ws_origin"] + f"/ws/chat?session_id={SESSION}",
        origin="http://tauri.localhost", timeout=20, http_no_proxy=["127.0.0.1"],
        subprotocols=["amadeus.local.v1", f"amadeus.token.{backend['token']}"],
    )) as connection:
        connection.send(json.dumps({
            "type": "auth", "protocol_version": 2, "client": "desktop", "conversation_mode": "draft",
            "provider_id": "custom", "model": MODEL, "enable_tts": False, "worldline": WORLDLINE,
            "temperature": 0.0,
        }))
        ready = json.loads(connection.recv())
        require(ready.get("type") == "session.ready", "Synthetic chat authentication failed")
        connection.send(json.dumps({"type": "chat.send", "content": USER_TEXT}))
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            event = json.loads(connection.recv())
            require(event.get("type") != "error", f"Synthetic chat failed ({event.get('code', 'unknown')})")
            if event.get("type") == "turn.completed":
                return event["conversation_id"]
    raise RuntimeError("Synthetic chat did not finish")


def seed_records(backend: dict) -> dict:
    conversation_id = seed_chat(backend)
    require(conversation_id, "Completed turn did not identify its conversation")
    conversation = api(backend, f"/api/conversations/{conversation_id}?{SCOPE}")
    fact = wait_until(
        lambda: next((item for item in api(
            backend, f"/api/memory/facts?{SCOPE}&identity_mode={conversation['identity_mode']}"
        )["facts"] if item["display_text"] == FACT), None),
        90, "Synthetic memory job did not create the expected fact",
    )
    return {"conversation": conversation["id"], "fact": fact["fact_id"], "mode": conversation["identity_mode"]}


def check_records(backend: dict, ids: dict) -> None:
    conversation = ids["conversation"]
    rows = api(backend, f"/api/conversations/{conversation}/messages?{SCOPE}")
    require(any(row["role"] == "user" and USER_TEXT in row["content"] for row in rows), "Synthetic user message missing")
    require(any(row["role"] == "assistant" and REPLY in row["content"] for row in rows), "Synthetic reply missing")
    facts = api(backend, f"/api/memory/facts?{SCOPE}&identity_mode={ids['mode']}")["facts"]
    require(any(item["fact_id"] == ids["fact"] and item["display_text"] == FACT for item in facts),
            "Synthetic fact missing or changed")


def click(cdp, selector: str, label: str | None = None) -> None:
    text_match = "true" if label is None else f"el.textContent.trim() === {json.dumps(label)}"
    expression = (
        f"(() => {{ const target = [...document.querySelectorAll({json.dumps(selector)})].find("
        f"el => !el.disabled && ({text_match})); if (!target) return false; target.click(); return true; }})()"
    )
    wait_until(lambda: settled(cdp, expression), 20, f"Could not click {label or selector}")


def ready_window(port: int, evidence: Path, stage: str, version: str):
    cdp = connect_cdp(port, 130)
    try:
        cdp.call("Page.enable")
        wait_until(
            lambda: settled(cdp, "document.querySelector('#salieri-user')?.value === 'Salieri' && "
                            "document.querySelector('.salieri-login-form button[type=submit]')?.disabled === false"),
            130, f"{stage}: login screen unavailable",
        )
        cdp.evaluate("document.querySelector('#salieri-pwd').focus()")
        cdp.call("Input.insertText", {"text": "Gott w\u00fcrfelt nicht"})
        click(cdp, ".salieri-login-form button[type=submit]")
        click(cdp, 'button[aria-label^="系统设置"]')
        click(cdp, ".ws2-sysmenu.open .ws2-sys-item .zh", "关于")
        wait_until(lambda: cdp.evaluate("document.querySelector('.ws2-about-head .ver')?.textContent === "
                                       + json.dumps(f"v{version}")), 20, f"{stage}: About version is not v{version}")
        cdp.screenshot(evidence / f"{stage}.png")
        return cdp
    except BaseException:
        cdp.ws.close()
        raise


def running_app():
    processes = process_snapshot()
    desktop = {pid for pid, (_, name) in processes.items() if name.lower() == "desktop.exe"}
    backends = {pid for pid, (_, name) in processes.items() if name.lower() == "amadeus-backend.exe"}
    if len(desktop) == len(backends) == 1:
        desktop_pid, = desktop
        backend_pid, = backends
        if processes[backend_pid][0] == desktop_pid:
            return desktop_pid, backend_pid
    return None


def close_app(cdp, pids: tuple[int, int]) -> None:
    tracked = set(pids)
    update_children(pids[0], tracked)
    cdp.ws.close()
    require(close_windows(pids[0]), "No visible desktop window for WM_CLOSE")
    wait_until(lambda: not (tracked & process_snapshot().keys()) and not backend_pids(), 45,
               "Closing app left a desktop, backend or WebView2 process")


def check_pointer(pointer: Path, data: Path, baseline: bytes, backend: dict) -> None:
    require(pointer.read_bytes() == baseline, "data-location.json changed")
    location = api(backend, "/api/data/location")
    require(location["source"] == "file" and Path(location["path"]) == data, "App booted with wrong data location")


def quick_check(data: Path) -> list[str]:
    found = []
    for db in sorted(data.rglob("*.sqlite3")):
        with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=5)) as connection:
            require(connection.execute("PRAGMA quick_check").fetchall() == [("ok",)],
                    f"SQLite quick_check failed: {db.name}")
        found.append(db.relative_to(data).as_posix())
    require(set(found) >= {"control.sqlite3", "worldlines/sg/history.sqlite3", "worldlines/sg/memory.sqlite3"},
            "SQLite quick_check missed a required data store")
    return found


def wait_uninstall_done(install: Path, *, expect_empty: bool = False) -> None:
    """uninstall.exe returns at once; wait until only user files (or nothing) are left, or 90 s."""
    def done() -> bool:
        if registration() is not None:
            return False
        if not install.exists():
            return True
        if expect_empty:
            return False
        return all(name in USER_FILES for name, kind in tree(install).items() if kind == "file")

    try:
        wait_until(done, 90, "")
    except RuntimeError:
        pass  # Caller inspects remaining files and fails with diagnostics.
    time.sleep(2.0)


def analyze_residuals(
    v010_files: dict[str, dict],
    upgraded_files: dict[str, dict],
    clean_target_files: dict[str, dict],
    post_uninstall_files: dict[str, dict],
) -> dict:
    v010_only = sorted(p for p in v010_files if p.casefold() not in {q.casefold() for q in clean_target_files})
    leftover_all = sorted(set(upgraded_files) - set(clean_target_files) - set(USER_FILES))
    leftover_internal = [p for p in leftover_all if p.startswith("backend/_internal/")]
    leftover_outside_internal = [p for p in leftover_all if not p.startswith("backend/_internal/")]
    unreplaced = sorted(
        p for p in (set(upgraded_files) & set(clean_target_files))
        if upgraded_files[p]["sha256"] != clean_target_files[p]["sha256"]
    )
    missing_new = sorted(set(clean_target_files) - set(upgraded_files))
    user_files_kept = [p for p in USER_FILES if p in upgraded_files and p in post_uninstall_files]

    def details(paths: list[str]) -> list[dict]:
        rows = []
        for path in paths:
            up = upgraded_files[path]
            old = v010_files.get(path)
            rows.append({
                "path": path,
                "size": up["size"],
                "sha256": up["sha256"],
                "from_v010_exact": bool(old and old["sha256"] == up["sha256"]),
            })
        return rows

    return {
        "counts": {
            "v010_total": len(v010_files),
            "v010_only": len(v010_only),
            "v010_only_bytes": sum(v010_files[p]["size"] for p in v010_only),
            "upgraded_total": len(upgraded_files),
            "clean_target_total": len(clean_target_files),
            "leftover_all": len(leftover_all),
            "leftover_backend_internal": len(leftover_internal),
            "leftover_outside_backend_internal": len(leftover_outside_internal),
            "leftover_bytes": sum(upgraded_files[p]["size"] for p in leftover_all),
            "user_files_kept": len(user_files_kept),
            "unreplaced_files": len(unreplaced),
            "missing_new_files": len(missing_new),
            "post_uninstall_leftover": len(set(post_uninstall_files) - set(USER_FILES)),
        },
        "v010_only": v010_only,
        "leftover_backend_internal": details(leftover_internal),
        "leftover_outside_backend_internal": details(leftover_outside_internal),
        "unreplaced_files": unreplaced,
        "missing_new_files": missing_new,
        "post_uninstall_leftover_paths": sorted(set(post_uninstall_files) - set(USER_FILES)),
    }


def probe_locked_stale_then_uninstall(
    target: Path,
    upgrade_cmd: list[str],
    install: Path,
    evidence: Path,
    env: dict[str, str],
    result: dict,
) -> None:
    """Requirement 5 + Requirement 3: locked stale file does not abort upgrade; unlocked file is cleaned on uninstall."""
    require(not install.exists(), "Expected clean state before locked-stale probe")
    command_step(installer_command(target), "install-for-locked-probe", evidence, env)
    entry = registration()
    require(entry is not None and Path(entry["location"]) == install, "Locked-probe install location mismatch")
    locked_path = install / LOCKED_STALE_FILE
    unlocked_path = install / UNLOCKED_STALE_FILE
    locked_path.parent.mkdir(parents=True, exist_ok=True)
    locked_path.write_bytes(b"locked old release binary\n")
    unlocked_path.parent.mkdir(parents=True, exist_ok=True)
    unlocked_path.write_bytes(b"unlocked old release dll\n")

    with exclusive_windows_lock(locked_path):
        upgrade_step = command_step(upgrade_cmd, "upgrade-with-locked-stale", evidence, env)
        unlocked_deleted = not unlocked_path.exists()
        locked_survived = locked_path.is_file()
        program_intact = (install / "desktop.exe").is_file() and (install / "backend/amadeus-backend.exe").is_file()

    # Lock is released now; uninstall must delete the remaining stale file and remove $INSTDIR.
    uninstall_step = command_step(
        [str(install / "uninstall.exe"), "/S"], "uninstall-after-locked-stale", evidence, env
    )
    wait_uninstall_done(install, expect_empty=True)
    install_exists = install.exists()
    leftover = sorted(tree(install)) if install_exists else []
    record(result, "LOCKED_STALE_PROBE", {
        "upgrade_exit_code": upgrade_step["exit_code"],
        "uninstall_exit_code": uninstall_step["exit_code"],
        "unlocked_deleted_on_upgrade": unlocked_deleted,
        "locked_survived_upgrade": locked_survived,
        "program_intact_after_locked_upgrade": program_intact,
        "install_exists_after_uninstall": install_exists,
        "leftover_after_uninstall": leftover,
    })
    require(unlocked_deleted, "Locked stale file prevented deletion of another unlocked stale file")
    require(locked_survived, "Exclusive lock failed to hold stale file open during upgrade")
    require(program_intact, "Upgrade with locked stale file left program binaries missing")
    require(not install_exists and not leftover,
            f"POSTUNINSTALL did not remove unlocked stale file or installation directory: {leftover}")


@contextmanager
def closing_cdp(cdp):
    with closing(cdp.ws):
        yield cdp


def exercise(args, evidence: Path, result: dict, traffic: list[dict]) -> None:
    identity = Path(os.environ["LOCALAPPDATA"]) / IDENTIFIER
    default_data = check_clean(identity.parent)
    require(registration() is None and not backend_pids(), "Expected a clean Windows runner")
    moved_data = Path(os.environ["RUNNER_TEMP"]).resolve() / f"upgrade-drill-456-{args.mode}-moved"
    outside = Path(os.environ["RUNNER_TEMP"]).resolve() / "upgrade-drill-456-outside"
    require(not moved_data.exists(), "Move target already exists")
    pointer = identity / "data-location.json"

    upgrade_cmd = installer_command(args.target)
    if args.mode == "update":
        upgrade_cmd = [*upgrade_cmd, "/UPDATE"]

    record(result, "OLD_INSTALLER", {"version": APP_VERSION, "sha256": digest(args.old)})
    record(result, "TARGET_INSTALLER", {"version": APP_VERSION, "sha256": digest(args.target)})
    record(result, "UPGRADE_MODE", {"mode": args.mode, "args": upgrade_cmd[1:]})

    env = sanitized_build_environment()
    env.update({"AMADEUS_CREDENTIAL_BACKEND": "memory", "PYTHON_DOTENV_DISABLED": "1"})

    result["install_v010"] = command_step(installer_command(args.old), "install-v010", evidence, env)
    entry = registration()
    require(entry is not None, "v0.1.0 install missing uninstall registration")
    install = Path(entry["location"])
    exe = install / "desktop.exe"
    require(exe.is_file(), "v0.1.0 desktop.exe missing")

    v010_files = snapshot_dir(install)
    write_json(evidence / "v010-files.json", v010_files)
    record(result, "V010_SNAPSHOT", {
        "install_dir": str(install),
        "total_files": len(v010_files),
        "python311_dll": [p for p in v010_files if p.lower().endswith("python311.dll")],
        "cp311_count": sum(1 for p in v010_files if "cp311" in p.lower()),
        "curl_cffi_count": sum(1 for p in v010_files if "curl_cffi" in p.lower()),
    })

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        debug_port = listener.getsockname()[1]
    debug = f"--remote-debugging-port={debug_port}"
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = debug

    with loopback_provider(traffic) as provider_port, webview2_debug_policy(exe.name, debug):
        env.update({
            "AMADEUS_CUSTOM_PROVIDER_BASE_URL": f"http://127.0.0.1:{provider_port}/v1",
            "AMADEUS_CUSTOM_PROVIDER_MODEL": MODEL,
        })
        with (evidence / "desktop.log").open("wb") as log:
            launch = partial(subprocess.Popen, [str(exe)], env=env, stdout=log, stderr=subprocess.STDOUT)

            initial = launch()
            with closing_cdp(ready_window(debug_port, evidence, "v010-before-move", APP_VERSION)) as cdp:
                backend = local_backend(cdp)
                ids = seed_records(backend)
                check_records(backend, ids)
                record(result, "SEED_VERIFIED", ids)
                require(not pointer.exists(), "Default v0.1.0 install already has a data-location pointer")
                move = api(backend, "/api/data/location/move", {"path": str(moved_data), "acknowledge_warnings": True})
                require(move["restart_required"], "Data move did not request a restart")
                baseline = pointer.read_bytes()
                location = json.loads(baseline)
                require(Path(location["path"]) == moved_data and Path(location["previous_path"]) == default_data,
                        "Data move wrote the wrong pointer")
                initial_pids = wait_until(running_app, 15, "Initial v0.1.0 app did not have a single backend")
                require(initial_pids[0] == initial.pid, "Initial WebView2 session attached to the wrong launch")
                close_app(cdp, initial_pids)
            require(initial.wait(timeout=15) == 0, "Initial v0.1.0 app did not close cleanly after data move")

            old = launch()
            with closing_cdp(ready_window(debug_port, evidence, "v010-after-move", APP_VERSION)) as cdp:
                backend = local_backend(cdp)
                check_pointer(pointer, moved_data, baseline, backend)
                check_records(backend, ids)
                old_pids = wait_until(running_app, 15, "v0.1.0 app did not have a single backend")
                require(old_pids[0] == old.pid, "v0.1.0 WebView2 session attached to the wrong launch")
                v010_mods = loaded_modules(old_pids[1])
                write_json(evidence / "v010-loaded-modules.json", v010_mods)
                record(result, "V010_DATA_MOVE_OK", {
                    "pointer_sha256": digest(pointer),
                    "pids": old_pids,
                    "runtime_modules": filter_runtime_modules(v010_mods),
                })
                close_app(cdp, old_pids)
            require(old.wait(timeout=15) == 0, "v0.1.0 app did not close cleanly before upgrade")
            require(not backend_pids(), "v0.1.0 backend still running before upgrade")

            # Files and junctions no release lists: upgrade and uninstall must keep them as they are.
            plant_user_files(install, outside)
            record(result, "USER_FILES_PLANTED", {"files": list(USER_FILES), "junctions": list(USER_LINKS)})

            result["upgrade_step"] = command_step(upgrade_cmd, f"upgrade-{args.mode}", evidence, env)
            entry_after = registration()
            require(entry_after is not None and Path(entry_after["location"]) == install,
                    "Install location changed or disappeared after upgrade")

            upgraded_files = snapshot_dir(install)
            write_json(evidence / "upgraded-files.json", upgraded_files)
            require_user_files_kept(install, outside, "Upgrade")

            license_check = run_license_verify(install)
            write_json(evidence / "license-verify.json", license_check)
            record(result, "LICENSE_VERIFY", {
                "exit_code": license_check["exit_code"],
                "summary": license_check["summary"],
            })

            self_check = run_self_check(
                install / "backend" / "amadeus-backend.exe",
                Path(os.environ["RUNNER_TEMP"]).resolve() / "drill-self-check",
                sanitized_build_environment(),
            )
            write_json(evidence / "self-check.json", self_check)
            record(result, "UPGRADED_SELF_CHECK", {
                "exit_code": self_check["exit_code"],
                "runtime": self_check["runtime"],
            })

            upgraded_proc = launch()
            with closing_cdp(ready_window(debug_port, evidence, "upgraded", APP_VERSION)) as cdp:
                new_pids = wait_until(running_app, 30, "Upgraded app did not start a single backend")
                require(new_pids[0] == upgraded_proc.pid, "Upgraded WebView2 session attached to the wrong launch")
                require(not (set(new_pids) & set(old_pids)), "Old process PID persisted")
                upgraded_mods = loaded_modules(new_pids[1])
                write_json(evidence / "upgraded-loaded-modules.json", upgraded_mods)
                backend = local_backend(cdp)
                check_pointer(pointer, moved_data, baseline, backend)
                check_records(backend, ids)
                record(result, "UPGRADED_APP_OK", {
                    "version": APP_VERSION,
                    "old_pids": old_pids,
                    "new_pids": new_pids,
                    "pointer_sha256": digest(pointer),
                    "runtime_modules": filter_runtime_modules(upgraded_mods),
                    **ids,
                })
                close_app(cdp, new_pids)
            require(upgraded_proc.wait(timeout=15) == 0, "Upgraded app did not close cleanly")

            record(result, "SQLITE_QUICK_CHECK_OK", quick_check(moved_data))

            reopened = launch()
            with closing_cdp(ready_window(debug_port, evidence, "reopened", APP_VERSION)) as cdp:
                reopened_pids = wait_until(running_app, 30, "Reopened app did not start a single backend")
                require(reopened_pids[0] == reopened.pid, "Reopened session attached to the wrong launch")
                backend = local_backend(cdp)
                check_pointer(pointer, moved_data, baseline, backend)
                check_records(backend, ids)
                record(result, "REOPEN_OK", {"version": APP_VERSION, "pids": reopened_pids})
                close_app(cdp, reopened_pids)
            require(reopened.wait(timeout=15) == 0, "Reopened app did not close cleanly")

    data_before_uninstall = snapshot_dir(moved_data)
    result["uninstall_upgraded"] = command_step(
        [str(install / "uninstall.exe"), "/S"], "uninstall-upgraded", evidence, env
    )
    wait_uninstall_done(install)
    post_uninstall_install_exists = install.exists()
    post_uninstall_files = snapshot_dir(install)
    data_after_uninstall = snapshot_dir(moved_data)
    write_json(evidence / "post-uninstall-files.json", post_uninstall_files)
    data_unchanged = data_after_uninstall == data_before_uninstall
    require_user_files_kept(install, outside, "Uninstall")
    post_uninstall_tree = tree(install)
    post_uninstall_dbs = quick_check(moved_data)
    record(result, "POST_UNINSTALL_CHECK", {
        "install_dir_exists": post_uninstall_install_exists,
        "tree": post_uninstall_tree,
        "leftover_count": len(post_uninstall_files),
        "data_unchanged": data_unchanged,
        "data_file_count": len(data_after_uninstall),
        "data_quick_check_count": len(post_uninstall_dbs),
    })

    for name in USER_LINKS:
        os.rmdir(install / name)  # Removes the junction only.
    for name in USER_FILES:
        (install / name).unlink()
    leftovers_after_user_files = [name for name, kind in tree(install).items() if kind != "dir"]
    if install.exists():
        shutil.rmtree(install)
    result["install_clean_target"] = command_step(
        installer_command(args.target), "install-clean-target", evidence, env
    )
    clean_entry = registration()
    require(clean_entry is not None and Path(clean_entry["location"]) == install,
            "Clean target install location mismatch")
    clean_target_files = snapshot_dir(install)
    write_json(evidence / "clean-target-files.json", clean_target_files)
    result["uninstall_clean_target"] = command_step(
        [str(install / "uninstall.exe"), "/S"], "uninstall-clean-target", evidence, env
    )
    wait_uninstall_done(install, expect_empty=True)

    analysis = analyze_residuals(v010_files, upgraded_files, clean_target_files, post_uninstall_files)
    write_json(evidence / "residual-analysis.json", analysis)
    record(result, "RESIDUAL_SUMMARY", {
        "counts": analysis["counts"],
        "v010_only": analysis["v010_only"],
        "unreplaced_files": analysis["unreplaced_files"],
        "missing_new_files": analysis["missing_new_files"],
        "post_uninstall_leftover_paths": analysis["post_uninstall_leftover_paths"],
    })

    require(analysis["counts"]["leftover_all"] == 0,
            f"Upgrade left stale files: {analysis['counts']['leftover_all']}")
    require(analysis["counts"]["v010_only"] > 0, "No v0.1.0-only file to probe")
    require(analysis["counts"]["user_files_kept"] == len(USER_FILES), "User files were not kept")
    require(analysis["counts"]["unreplaced_files"] == 0,
            f"Upgrade left unreplaced files: {analysis['unreplaced_files']}")
    require(analysis["counts"]["missing_new_files"] == 0,
            f"Upgrade missed new files: {analysis['missing_new_files']}")
    require(license_check["exit_code"] == 0,
            f"license_bundle.py --verify failed: {license_check['stderr']}")
    require(self_check["exit_code"] == 0,
            f"Upgraded backend --self-check exited {self_check['exit_code']}")
    require(analysis["counts"]["post_uninstall_leftover"] == 0 and not leftovers_after_user_files,
            f"Uninstall left files behind: {analysis['post_uninstall_leftover_paths']} {leftovers_after_user_files}")
    require(data_unchanged, "Uninstall modified user data directory")

    # Part 2: Locked stale file during upgrade -> non-aborting + idempotent cleanup on uninstall.
    probe_locked_stale_then_uninstall(args.target, upgrade_cmd, install, evidence, env, result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--mode", choices=("silent", "update"), required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    require(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted",
            "Run the upgrade drill on a GitHub-hosted Windows runner")
    args.evidence.mkdir(parents=True)
    result = {"run_id": os.environ["GITHUB_RUN_ID"], "head": os.environ["GITHUB_SHA"], "mode": args.mode}
    traffic: list[dict] = []
    try:
        exercise(args, args.evidence, result, traffic)
        result["passed"] = True
    finally:
        write_json(args.evidence / "result.json", result)
        write_json(args.evidence / "loopback-requests.json", traffic)
        save_backend_logs(Path(os.environ["LOCALAPPDATA"]) / IDENTIFIER / "logs", args.evidence)


if __name__ == "__main__":
    main()
