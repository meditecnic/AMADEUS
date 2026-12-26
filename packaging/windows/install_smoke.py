"""Install, log in, close and uninstall on a disposable, elevated Windows runner."""
from __future__ import annotations

import argparse
import base64
import contextlib
import ctypes
from ctypes import wintypes
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit

from smoke_frozen import fake_service, process_snapshot, update_children, verify_listeners, wait_ready, write_json
from bundle_support import digest, sanitized_build_environment

IDENTIFIER = os.environ.get("SMOKE_IDENTIFIER", "com.amadeus.desktop")
PRODUCT_NAME = os.environ.get("SMOKE_PRODUCT_NAME", "Amadeus")
AUDIT_GUID = "{0CCE9226-69AE-11D9-BED3-505054503030}"  # Filtering Platform Connection
WEBVIEW2_POLICY = r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"


def require(condition: object, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def safe_text(value: str) -> str:
    # Evidence never includes request headers/bodies, IPC values, or full CDP frames.
    return re.sub(r"[A-Za-z0-9_-]{32,}", "[redacted]", value)


def safe_url(value: str) -> str:
    parts = urlsplit(value)
    return f"{parts.scheme}://{parts.hostname or ''}{parts.path}"


def is_update_url(value: str) -> bool:
    parts = urlsplit(value)
    return (parts.hostname == "github.com" and
            parts.path.lower().startswith("/meditecnic/amadeus/releases/"))


def is_external_url(value: str) -> bool:
    parts = urlsplit(value)
    if parts.scheme in {"data", "blob", "about", "javascript"} or not parts.hostname:
        return False
    host = parts.hostname.lower()
    if host in {"localhost", "tauri.localhost", "asset.localhost"} or host.endswith(".localhost"):
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


def check_clean(local: Path, custom_data: Path | None = None) -> Path:
    root = local / IDENTIFIER
    require(not root.exists(), f"Refusing existing user data: {root}; use a clean disposable runner")
    if custom_data is not None:
        require(custom_data.is_absolute(), f"--data-dir must be an absolute path: {custom_data}")
        require(not custom_data.exists(), f"Refusing existing custom data directory: {custom_data}")
        return custom_data
    return root / "data"


def installer_command(installer: Path, custom_data: Path | None = None) -> list[str]:
    if custom_data is None:
        return [str(installer), "/S"]
    require(custom_data.is_absolute(), f"--data-dir must be an absolute path: {custom_data}")
    return [str(installer), "/S", f"/DATADIR={custom_data}"]


def installed_backend_logs(data: Path, identity_root: Path | None = None) -> Path:
    desktop_logs = ("backend-stdout.log", "backend-stderr.log", "backend-startup.log")
    misplaced = [name for name in desktop_logs if (data / "logs" / name).exists()]
    require(not misplaced, f"Desktop logs found inside movable data: {', '.join(misplaced)}")
    return (identity_root or data.parent) / "logs"


def save_backend_logs(logs: Path, evidence: Path) -> None:
    for path in logs.glob("backend-*.log"):
        (evidence / path.name).write_text(safe_text(path.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")


def powershell(script: str) -> object:
    output = subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); $ErrorActionPreference='Stop'; " + script],
        text=True, encoding="utf-8", timeout=30,
    )
    return json.loads(output.lstrip("\ufeff"))


def registration() -> dict | None:
    import winreg

    key_name = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    try:
        parent_key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name)
    except FileNotFoundError:
        return None  # A clean profile may not have the Uninstall key until something installs.
    with parent_key as parent:
        for index in range(winreg.QueryInfoKey(parent)[0]):
            # The uninstaller deletes keys while this polls, so a key can vanish after it is counted.
            try:
                key = winreg.OpenKey(parent, winreg.EnumKey(parent, index))
            except OSError:
                continue
            with key:
                try:
                    if winreg.QueryValueEx(key, "DisplayName")[0] == PRODUCT_NAME:
                        # Tauri's NSIS template stores this value with enclosing quotes.
                        return {"location": winreg.QueryValueEx(key, "InstallLocation")[0].strip('"')}
                except FileNotFoundError:
                    continue
    return None


@contextlib.contextmanager
def webview2_debug_policy(exe_name: str, arguments: str):
    """Open the CDP port through HKLM policy for the duration of the launch.

    WebView2 Runtime 150+ ignores WEBVIEW2_* variables and HKCU policy in elevated hosts, and hosted
    runners run elevated; HKLM policy still applies (MicrosoftEdge/WebView2Feedback#5640, #5645).
    """
    import winreg

    access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, WEBVIEW2_POLICY, 0, access) as key:
        try:
            previous = winreg.QueryValueEx(key, exe_name)
        except FileNotFoundError:
            previous = None
        winreg.SetValueEx(key, exe_name, 0, winreg.REG_SZ, arguments)
        try:
            yield
        finally:
            if previous is None:
                winreg.DeleteValue(key, exe_name)
            else:
                winreg.SetValueEx(key, exe_name, 0, previous[1], previous[0])


def shortcuts(exe: Path) -> list[Path]:
    # Resolve targets, rather than assuming the Windows UI language or shortcut folder layout.
    target = str(exe).replace("'", "''")
    result = powershell(
        "$ws=New-Object -ComObject WScript.Shell; "
        "$base=Join-Path $env:APPDATA 'Microsoft/Windows/Start Menu/Programs'; "
        f"ConvertTo-Json -Compress -InputObject @(Get-ChildItem $base -Recurse -Filter *.lnk | Where-Object {{ "
        f"$ws.CreateShortcut($_.FullName).TargetPath -eq '{target}' }} | "
        "ForEach-Object { $_.FullName })"
    )
    return [Path(path) for path in result]


def command_step(command: list[str], label: str, root: Path, env: dict) -> dict:
    started = time.monotonic()
    with (root / f"{label}.log").open("wb") as stream:
        done = subprocess.run(command, env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=300)
    result = {"exit_code": done.returncode, "seconds": round(time.monotonic() - started, 3)}
    print(label.upper() + " " + json.dumps(result), flush=True)
    require(done.returncode == 0, f"{label} exited {done.returncode}; see {label}.log")
    return result


def close_windows(pid: int) -> int:
    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    count = 0
    failed = False

    @callback
    def visit(window, _):
        nonlocal count, failed
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(window):
            failed |= not bool(user.PostMessageW(window, 0x0010, 0, 0))
            count += 1
        return True

    user.EnumWindows(visit, 0)
    require(not failed, "WM_CLOSE could not be posted")
    return count


def top_windows(pid: int) -> list[dict]:
    """Every top-level window the process owns, shown or not, with its class and title."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    found = []

    @callback
    def visit(window, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid:
            name, title = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
            user.GetClassNameW(window, name, 256)
            user.GetWindowTextW(window, title, 256)
            found.append({"class": name.value, "title": title.value, "visible": bool(user.IsWindowVisible(window))})
        return True

    user.EnumWindows(visit, 0)
    return found


def describe_close(started: float, pids: set[int], desktop: int, logs: list[Path],
                   process: subprocess.Popen | None = None) -> None:
    """After a WM_CLOSE that did not clear: what is left, the desktop's windows and log tails, then whether it clears
    within 30 more seconds (a slow shutdown) or not (a stuck one)."""
    snapshot = process_snapshot()
    print("CLOSE_RESIDUAL " + json.dumps({
        "processes": sorted(f"{pid}:{snapshot[pid][1]}" for pid in pids & snapshot.keys()),
        "desktop_exit_code": process and process.poll(), "desktop_windows": top_windows(desktop),
        "seconds": round(time.monotonic() - started, 3)}, ensure_ascii=True), flush=True)
    for path in logs:
        try:
            tail = path.read_bytes()[-3000:].decode("utf-8", "replace")
        except OSError as exc:
            tail = f"unavailable: {type(exc).__name__}"
        print(f"CLOSE_LOG_TAIL {path.name}\n" + safe_text(tail), flush=True)
    late = time.monotonic() + 30
    while time.monotonic() < late and pids & process_snapshot().keys():
        time.sleep(0.25)
    snapshot = process_snapshot()
    print("CLOSE_RESIDUAL_AFTER " + json.dumps({
        "processes": sorted(f"{pid}:{snapshot[pid][1]}" for pid in pids & snapshot.keys()),
        "desktop_exit_code": process and process.poll(), "seconds": round(time.monotonic() - started, 3)}), flush=True)
    if desktop in snapshot:
        # Where the stuck desktop waits: every thread's stack, read without stopping it.
        cdb = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits/10/Debuggers/x64/cdb.exe"
        if not cdb.is_file():
            print("CLOSE_STACKS unavailable: no cdb.exe", flush=True)
            return
        try:
            dump = subprocess.run([str(cdb), "-pv", "-p", str(desktop), "-c", ".symfix; .reload; ~*k 40; q"],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300).stdout
        except subprocess.TimeoutExpired:
            dump = "cdb timed out"
        print("CLOSE_STACKS\n" + safe_text(dump[-60000:]), flush=True)


def wait_until(check, timeout: float, message: str, tick=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if tick:
            tick()
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise RuntimeError(message)


class CDP:
    def __init__(self, url: str):
        import websocket

        self.ws = websocket.create_connection(url, timeout=5, suppress_origin=True,
                                              http_no_proxy=["127.0.0.1", "localhost"])
        self._receive_timeout_error = websocket.WebSocketTimeoutException
        self.sequence = 0
        self.requests: list[dict] = []
        self.errors: list[dict] = []
        self.allowed: list[dict] = []
        self.sent_types: list[str] = []

    def event(self, event: dict) -> None:
        method, params = event.get("method"), event.get("params", {})
        if method == "Network.requestWillBeSent":
            request = params["request"]
            self.requests.append({"method": request["method"], "url": safe_url(request["url"])})
        elif method == "Network.webSocketFrameSent":
            try:
                self.sent_types.append(json.loads(params["response"]["payloadData"]).get("type", ""))
            except (ValueError, AttributeError):
                pass
        elif method == "Log.entryAdded" and params["entry"]["level"] == "error":
            entry = params["entry"]
            item = {"source": entry.get("source"), "url": safe_url(entry.get("url", "")),
                    "text": safe_text(entry["text"])}
            # Optional asset pack is absent on clean installs: assetPack.ts; ops report [181] III.2.
            if (entry.get("source") == "network" and "404" in entry["text"] and
                    urlsplit(entry.get("url", "")).path == "/api/asset-pack/manifest.json"):
                self.allowed.append(item)
            else:
                self.errors.append(item)
        elif method == "Runtime.exceptionThrown":
            self.errors.append({"source": method, "text": safe_text(params["exceptionDetails"]["text"])})
        elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            self.errors.append({"source": method, "text": safe_text(" ".join(
                str(item.get("value", item.get("description", "object"))) for item in params["args"]))})

    def call(self, method: str, params: dict | None = None) -> dict:
        self.sequence += 1
        self.ws.send(json.dumps({"id": self.sequence, "method": method, "params": params or {}}))
        deadline = time.monotonic() + 15
        socket_timeout = self.ws.gettimeout()
        try:
            while (remaining := deadline - time.monotonic()) > 0:
                self.ws.settimeout(remaining)
                data = self.ws.recv()
                if time.monotonic() >= deadline:
                    break
                message = json.loads(data)
                if message.get("id") == self.sequence:
                    require("error" not in message, f"CDP {method} failed")
                    return message.get("result", {})
                self.event(message)
        except self._receive_timeout_error:
            pass
        finally:
            self.ws.settimeout(socket_timeout)
        raise RuntimeError(f"CDP {method} timed out")

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        require("exceptionDetails" not in result, "DOM evaluation failed")
        return result["result"].get("value")

    def screenshot(self, path: Path) -> None:
        path.write_bytes(base64.b64decode(self.call("Page.captureScreenshot", {"format": "png"})["data"]))


def cdp_diagnostics(primary: subprocess.Popen, port: int, log_path: Path) -> None:
    """Print why CDP never answered; the evidence artifact is not always reachable."""
    snapshot = process_snapshot()
    tree = {primary.pid}
    for _ in range(4):
        tree |= {pid for pid, (parent, _) in snapshot.items() if parent in tree}
    names = sorted(f"{pid}:{snapshot[pid][1]}" for pid in tree if pid in snapshot)
    session = wintypes.DWORD()
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    print("CDP_DIAG " + json.dumps({
        "desktop_exit_code": primary.poll(), "debug_port": port, "process_tree": names,
        "smoke_session_id": session.value,
    }), flush=True)
    try:
        listeners = powershell(
            "ConvertTo-Json -Compress -InputObject @(Get-NetTCPConnection -State Listen | "
            f"Where-Object {{ @({','.join(str(pid) for pid in tree)}) -contains $_.OwningProcess -or $_.LocalPort -eq {port} }} | "
            "ForEach-Object { @{port=$_.LocalPort; address=$_.LocalAddress; pid=$_.OwningProcess} })")
        print("CDP_DIAG_LISTENERS " + json.dumps(listeners), flush=True)
    except (subprocess.SubprocessError, ValueError, OSError) as exc:
        print(f"CDP_DIAG_LISTENERS unavailable: {type(exc).__name__}", flush=True)
    try:
        tail = log_path.read_bytes()[-3000:].decode("utf-8", "replace")
        print("CDP_DIAG_DESKTOP_LOG_TAIL\n" + tail, flush=True)
    except OSError as exc:
        print(f"CDP_DIAG_DESKTOP_LOG unavailable: {type(exc).__name__}", flush=True)


def settled(cdp: CDP, expression: str):
    """Evaluate while a navigation may still be replacing the execution context."""
    try:
        return cdp.evaluate(expression)
    except RuntimeError:
        return None


def connect_cdp(port: int, timeout: float) -> CDP:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def attempt():
        try:
            with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=0.5) as response:
                pages = [item for item in json.load(response) if item.get("type") == "page"]
            if pages:
                return CDP(pages[0]["webSocketDebuggerUrl"])
        except (OSError, ValueError):
            return None

    return wait_until(attempt, timeout, "WebView2 CDP unavailable: check interactive desktop, runtime and debug port")


def audit_start() -> int:
    # Also observes native Rust updater traffic, which cannot appear in renderer CDP events.
    subprocess.run(["auditpol.exe", "/set", f"/subcategory:{AUDIT_GUID}", "/success:enable", "/failure:enable"],
                   check=True, stdout=subprocess.DEVNULL, timeout=15)
    return powershell("(Get-WinEvent -LogName Security -MaxEvents 1).RecordId | ConvertTo-Json")


def open_calibration_loopback() -> int:
    with socket.socket() as calibration:
        calibration.bind(("127.0.0.1", 0))
        calibration.listen()
        calibration_port = calibration.getsockname()[1]
        with socket.create_connection(("127.0.0.1", calibration_port)), calibration.accept()[0]:
            pass
        return calibration_port


def _is_allowed_desktop_updater_row(row: dict, *, allow_desktop_updater: bool) -> bool:
    if not allow_desktop_updater:
        return False
    app_name = Path(str(row.get("Application", "")).replace("\\", "/")).name.casefold()
    # The updater uses HTTPS. Windows can fetch a certificate revocation list
    # over HTTP while validating the update server's TLS certificate.
    return (
        row.get("Direction") == "%%14593"
        and app_name == "desktop.exe"
        and str(row.get("DestPort", "")) in {"80", "443"}
    )


def audit_finish(
    bookmark: int,
    install: Path,
    calibration_port: int,
    evidence: Path,
    *,
    allow_desktop_updater: bool = False,
) -> list[dict]:
    rows = powershell(
        "$filter=\"*[System[(EventID=5156 or EventID=5157) and EventRecordID > " + str(bookmark) + "]]\"; "
        "ConvertTo-Json -Compress -InputObject @(Get-WinEvent -LogName Security -FilterXPath $filter | ForEach-Object { "
        "$xml=[xml]$_.ToXml(); $row=@{}; foreach($d in $xml.Event.EventData.Data){$row[$d.Name]=$d.'#text'}; "
        "$row })"
    )
    require(any(int(row["ProcessID"], 0) == os.getpid() and int(row["DestPort"]) == calibration_port
                for row in rows), "Windows network audit has no calibration event; evidence is incomplete")
    # Event application paths use NT device names, so compare their installation path suffix.
    suffix = str(install).replace("/", "\\")[2:].casefold() + "\\"
    native = [{key: row[key] for key in ("Application", "DestAddress", "DestPort", "Direction")}
              for row in rows if suffix in row["Application"].casefold()]
    write_json(evidence, native)
    unexpected = [
        row for row in native
        if not ipaddress.ip_address(row["DestAddress"]).is_loopback
        and not _is_allowed_desktop_updater_row(row, allow_desktop_updater=allow_desktop_updater)
    ]
    require(not unexpected, "Installed native process attempted external network access (possible updater)")
    return native


def backend_pids() -> set[int]:
    return {pid for pid, (_, name) in process_snapshot().items() if name.lower() == "amadeus-backend.exe"}


def installed_sign_in(install: Path, timeout: float) -> None:
    """The installed backend reads a sign-in that this Windows user sealed, also after being killed, and seals it itself.

    The record has no tokens, so there is nothing that could be sent anywhere.
    """
    # Alone: the package around it would need everything the backend needs.
    spec = importlib.util.spec_from_file_location("sealed_file", Path(__file__).resolve().parents[2] / "backend/app/security/sealed_file.py")
    sealed_file = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sealed_file)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as place:
        root = Path(place)
        record = root / "data/auth/chatgpt.bin"
        record.parent.mkdir(parents=True)
        store = sealed_file.SealedFile(lambda: record)
        with store.locked():
            store.write({"host_id": "urn:uuid:00000000-0000-4000-8000-000000000000", "client_id": "oaiapp_smoke",
                         "subject": "user-smoke", "email": "smoke@example.invalid", "declined": False,
                         "connection": "chatgpt-smoke", "since": None, "tokens": None, "leaving": None})
        token = "smoke-local-token"
        env = {**sanitized_build_environment(), "AMADEUS_LOCAL_API_TOKEN": token, "AMADEUS_DATA_DIR": str(root / "data"),
               "AMADEUS_TRIAL": IDENTIFIER.rsplit(".", 1)[1], "BACKEND_PORT": "0"}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def ask(method: str, *, kill: bool) -> dict:
            log = root / f"{method}.log"
            with log.open("wb") as output:
                process = subprocess.Popen([str(install / "backend/amadeus-backend.exe")], env=env, stdin=subprocess.PIPE,
                                           stdout=output, stderr=subprocess.STDOUT)
                try:
                    port = wait_ready(process, log, set(), timeout)
                    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/providers/chatgpt/account", method=method,
                                                     headers={"Authorization": f"Bearer {token}"})
                    with opener.open(request, timeout=30) as response:
                        answer = json.load(response)
                    if not kill:
                        process.stdin.close()
                        process.wait(timeout=30)
                    return answer
                finally:
                    subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                    process.wait(timeout=15)

        known = {"email": "smoke@example.invalid", "known": True}
        for _ in range(2):
            found = ask("GET", kill=True)
            require(found == {**known, "state": "sign_in_again", "problem": "ended"}, "The installed backend did not read the sealed sign-in")
        before = record.read_bytes()
        found = ask("DELETE", kill=False)
        require(found == {**known, "state": "signed_out", "problem": None}, "The installed backend did not sign out")
        after = record.read_bytes()
        with store.locked():
            kept = store.read()
        require(after != before and kept["connection"] is None and kept["client_id"] == "oaiapp_smoke",
                "The installed backend did not store the sign-out")
        require(not any(word in raw for raw in (before, after) for word in (b"smoke", b"oaiapp", b"urn:uuid")),
                "The sign-in can be read without this Windows user")


def exercise(
    installer: Path,
    root: Path,
    timeout: float,
    result: dict,
    provider_port: int,
    custom_data: Path | None = None,
) -> None:
    local_appdata = Path(os.environ["LOCALAPPDATA"])
    identity_root = local_appdata / IDENTIFIER
    data = check_clean(local_appdata, custom_data)
    logs = installed_backend_logs(data, identity_root)
    print("INSTALL_STEP clean user-data root", flush=True)
    require(registration() is None and not backend_pids(), "Existing installation/backend; use a clean runner")
    env = sanitized_build_environment()  # Removes inherited AMADEUS_*, signing keys and provider credentials.
    env.update({"AMADEUS_CUSTOM_PROVIDER_BASE_URL": f"http://127.0.0.1:{provider_port}/v1",
                "AMADEUS_CUSTOM_PROVIDER_MODEL": "frozen-smoke", "AMADEUS_CREDENTIAL_BACKEND": "memory"})
    # A trial copy must not open the data directory that this variable gives the real app.
    real = root / "data-of-the-real-app" if IDENTIFIER.startswith("com.amadeus.trial.") else None
    if real is not None:
        real.mkdir()
        env["AMADEUS_DATA_DIR"] = str(real)
    result["install"] = command_step(installer_command(installer, custom_data), "install", root, env)
    if custom_data is not None:
        location_json = identity_root / "data-location.json"
        require(location_json.is_file(), "NSIS /DATADIR install did not write data-location.json")
        require(not location_json.read_bytes().startswith(b"\xef\xbb\xbf"), "data-location.json must not have UTF-8 BOM")
        require(json.loads(location_json.read_text(encoding="utf-8")).get("path") == str(custom_data),
                "data-location.json path mismatch after /DATADIR install")
        marker_json = custom_data / "amadeus-data.json"
        require(marker_json.is_file() and json.loads(marker_json.read_text(encoding="utf-8")).get("format") == 1,
                "Custom data directory missing valid amadeus-data.json marker")
    else:
        require(not (identity_root / "data-location.json").exists(),
                "Default silent install should not write redundant data-location.json")
    entry = registration()
    require(entry is not None, "HKCU uninstall registration missing after install")
    install = Path(entry["location"])
    exe = install / "desktop.exe"
    links = shortcuts(exe)
    require(install.is_dir() and exe.is_file() and links, "Missing installation directory, desktop.exe or Start Menu shortcut")
    result["installation"] = {"directory": str(install), "shortcuts": [str(p) for p in links]}
    print("INSTALL_STEP HKCU registration, installation and Start Menu shortcut present", flush=True)
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    env.update({"WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={port}",
                "WEBVIEW2_WAIT_FOR_SCRIPT_DEBUGGER": "1"})
    bookmark = audit_start()  # Requires administrator rights on the disposable hosted runner.
    calibration_port = open_calibration_loopback()
    tracked: set[int] = set()
    launches = []
    cdp = None
    try:
        with webview2_debug_policy(exe.name, f"--remote-debugging-port={port}"), \
                (root / "desktop.log").open("wb") as log:
            started = time.monotonic()
            primary = subprocess.Popen([str(exe)], env=env, stdout=log, stderr=subprocess.STDOUT)
            launches.append(primary)
            tick = lambda: [update_children(p.pid, tracked) for p in launches]
            try:
                cdp = connect_cdp(port, timeout)
            except RuntimeError:
                log.flush()
                cdp_diagnostics(primary, port, root / "desktop.log")
                raise
            for domain in ("Network", "Log", "Runtime", "Page"):
                cdp.call(domain + ".enable")
            # Elevated hosts also ignore WEBVIEW2_WAIT_FOR_SCRIPT_DEBUGGER, so reload with every domain
            # enabled to observe startup requests and console errors from the first one.
            cdp.call("Runtime.runIfWaitingForDebugger")
            cdp.evaluate("window.__amadeusSmokeBeforeReload = true")
            cdp.call("Page.reload", {"ignoreCache": True})
            wait_until(lambda: settled(cdp, "!window.__amadeusSmokeBeforeReload && "
                       "document.querySelector('#salieri-user')?.value === 'Salieri' && "
                       "document.querySelector('.salieri-login-form button[type=submit]')?.disabled === false"), timeout,
                       "Login page not ready after reload: check backend logs and WebView2 runtime", tick)
            result["login_page_seconds"] = round(time.monotonic() - started, 3)
            cdp.screenshot(root / "login.png")
            print("INSTALL_STEP login page captured", flush=True)
            cdp.evaluate("true")
            require(not any(is_update_url(item["url"]) for item in cdp.requests),
                    "Startup contacted updater URL before login")
            require(not any(is_external_url(item["url"]) for item in cdp.requests),
                    "Startup contacted external URL before login")
            result["pre_login_native_connections"] = audit_finish(
                bookmark,
                install,
                calibration_port,
                root / "pre-login-native-network.json",
                allow_desktop_updater=False,
            )
            post_login_bookmark = audit_start()
            post_login_calibration_port = open_calibration_loopback()
            cdp.evaluate("document.querySelector('#salieri-pwd').focus()")
            cdp.call("Input.insertText", {"text": "Gott w\u00fcrfelt nicht"})
            cdp.evaluate("document.querySelector('.salieri-login-form button[type=submit]').click()")
            # The composer's model key opens the picker ([511] model panel). Found by role and name only: with more
            # than one connection, a 连接 group holds a button per connection, named by it, the one in use described
            # as 正在使用; choosing a connection there lists its models (the 模型 listbox) and choosing one switches to
            # it. With a single connection there is no 连接 group, and the picker names that connection in a line of
            # text above its models.
            picker = "document.querySelector('button[aria-label=\"模型\"]')"
            wait_until(lambda: cdp.evaluate(f"!document.querySelector('.salieri-login-form') && {picker}?.disabled === false"),
                       timeout, "Login did not reveal the workstation model picker", tick)
            cdp.evaluate(f"{picker}.click()")
            local = "OpenAI-compatible"
            rail = "document.querySelector('[role=\"group\"][aria-label=\"连接\"]')"
            tiles = f"[...({rail}?.querySelectorAll('button') ?? [])]"
            listbox = "document.querySelector('[role=\"listbox\"][aria-label=\"模型\"]')"
            # The words shown in the picker outside its models and outside anything hidden from a screen reader.
            words = ("(() => { let pop = " + listbox + "; "
                     "while (pop && !pop.querySelector('input[aria-label=\"搜索模型\"]')) pop = pop.parentElement; "
                     "if (!pop) return []; const out = []; const walk = document.createTreeWalker(pop, NodeFilter.SHOW_TEXT); "
                     "for (let n = walk.nextNode(); n; n = walk.nextNode()) { const t = n.textContent.trim(); "
                     "if (t && !n.parentElement.closest('[aria-hidden=\"true\"], [role=\"listbox\"]')) out.push(t); } "
                     "return out; })()")
            in_use = f"{tiles}.find(b => b.getAttribute('aria-description') === '正在使用')?.getAttribute('aria-label')"
            current = f"({rail} ? ({in_use} ?? null) : ({words}[0] ?? null))"
            on_local = f"({rail} ? ({in_use}) === '{local}' : {words}.includes('{local}'))"
            target = f"{tiles}.find(b => b.getAttribute('aria-label') === '{local}')"
            others = (f"{tiles}.map(b => b.getAttribute('aria-label') + "
                      "(b.getAttribute('aria-description') ? ' · ' + b.getAttribute('aria-description') : ''))")
            try:
                wait_until(lambda: cdp.evaluate(f"Boolean({target}) || {on_local}"), 10,
                           "Local keyless provider option missing", tick)
            except RuntimeError:
                print("PROVIDER_OPTIONS " + json.dumps({"current": cdp.evaluate(current), "others": cdp.evaluate(others)},
                                                       ensure_ascii=True), flush=True)
                raise
            if cdp.evaluate(on_local):
                # Already on it: close the picker.
                cdp.evaluate(f"{picker}.click()")
            else:
                # Switch to it: its models, then the first one that can be chosen.
                cdp.evaluate(f"{target}.click()")
                option = (f"[...({listbox}?.querySelectorAll('[role=\"option\"]') ?? [])]"
                          ".find(o => o.getAttribute('aria-disabled') !== 'true')")
                try:
                    wait_until(lambda: cdp.evaluate(f"{target}?.getAttribute('aria-pressed') === 'true' && Boolean({option})"),
                               10, "Local keyless provider lists no model to choose", tick)
                except RuntimeError:
                    print("PROVIDER_OPTIONS " + json.dumps({"current": cdp.evaluate(current), "others": cdp.evaluate(others),
                                                            "shown": cdp.evaluate(words)}, ensure_ascii=True), flush=True)
                    raise
                cdp.evaluate(f"{option}.click()")
                # ONLINE alone would not show the switch (the first connection may be online too): the picker, opened
                # again once it has closed, must name the local connection as the one in use, i.e. the server took it.
                gone = f"!{listbox}"

                def local_in_use() -> bool:
                    wait_until(lambda: cdp.evaluate(gone), 10, "Model picker did not close", tick)
                    cdp.evaluate(f"{picker}.click()")
                    wait_until(lambda: cdp.evaluate(f"Boolean({listbox})"), 10, "Model picker did not open again", tick)
                    named = bool(cdp.evaluate(on_local))
                    cdp.evaluate(f"{picker}.click()")
                    if not named:
                        time.sleep(0.5)
                    return named

                try:
                    wait_until(local_in_use, timeout, "Model picker never named the local keyless provider as in use", tick)
                except RuntimeError:
                    print("PROVIDER_OPTIONS " + json.dumps({"current": cdp.evaluate(current), "others": cdp.evaluate(others)},
                                                           ensure_ascii=True), flush=True)
                    raise
                wait_until(lambda: cdp.evaluate(gone), 10, "Model picker did not close", tick)
            try:
                wait_until(lambda: cdp.evaluate("document.querySelector('.ws2-online')?.textContent.trim() === 'ONLINE' && "
                           "!document.querySelector('.salieri-login-form')"), timeout,
                           "Real form login did not reach ONLINE", tick)
            except RuntimeError:
                print("CONNECTION_STATUS " + json.dumps(cdp.evaluate(
                    "document.querySelector('.ws2-online')?.textContent.trim() ?? null"), ensure_ascii=True), flush=True)
                raise
            cdp.screenshot(root / "online.png")
            print("INSTALL_STEP real login and keyless local provider reached ONLINE", flush=True)
            require(data.is_dir(), "Configured data directory was not created")
            backends = backend_pids()
            require(len(backends) == 1 and backends <= tracked, "Expected one installed backend child")
            installed_backend_logs(data, identity_root)
            stdout = (logs / "backend-stdout.log").read_text(encoding="utf-8")
            ready = [json.loads(line.split(" ", 1)[1]) for line in stdout.splitlines()
                     if line.startswith("AMADEUS_BACKEND_READY ")]
            require(len(ready) == 1 and ready[0]["pid"] in backends, "Installed backend READY missing or wrong PID")
            result["listeners"] = verify_listeners(ready[0]["pid"], ready[0]["port"])
            second = subprocess.Popen([str(exe)], env=env, stdout=log, stderr=subprocess.STDOUT)
            launches.append(second)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                tick()
                require(backend_pids() == backends, "Second launch created another backend or stopped the first")
                cdp.evaluate("true")  # Pump CDP network/console events during the observation window.
                time.sleep(0.05)
            result["second_launch_backend_count"] = len(backend_pids())
            print("INSTALL_STEP second launch kept one backend", flush=True)
            close_windows(second.pid)  # Dismiss the expected already-running modal.
            result["second_launch_exit_code"] = second.wait(timeout=10)
            cdp.evaluate("true")
            require(not cdp.errors, f"Console/runtime errors: {json.dumps(cdp.errors, ensure_ascii=True)}")
            require(not any(is_update_url(item["url"]) for item in cdp.requests), "Startup contacted updater URL")
            require(not any(is_external_url(item["url"]) for item in cdp.requests), "Unexpected external renderer request")
            require(not ({"chat", "chat.send", "voice.start"} & set(cdp.sent_types)), "Unexpected chat/voice request")
            result["console_errors"] = 0
            # Detach DevTools first so an attached client cannot keep the WebView2 browser process alive.
            cdp.ws.close()
            started = time.monotonic()
            desktop_exit: dict = {}
            names = {pid: name for pid, (_, name) in process_snapshot().items()
                     if pid in tracked | {p.pid for p in launches}}
            exits: dict[int, float] = {}

            def closed() -> bool:
                if "seconds" not in desktop_exit and primary.poll() is not None:
                    desktop_exit["seconds"] = round(time.monotonic() - started, 3)
                alive = (tracked | {p.pid for p in launches}) & process_snapshot().keys()
                for pid in names.keys() - alive - exits.keys():
                    exits[pid] = round(time.monotonic() - started, 3)
                return not alive

            require(close_windows(primary.pid), "No visible primary window; interactive desktop unavailable")
            try:
                wait_until(closed, 10, "WM_CLOSE left desktop/backend/WebView2 descendants after 10 seconds", tick)
            except RuntimeError:
                snapshot = process_snapshot()
                residual = sorted(f"{pid}:{snapshot[pid][1]}" for pid in
                                  (tracked | {p.pid for p in launches}) & snapshot.keys())
                print("RESIDUAL_PROCESSES " + json.dumps({
                    "processes": residual, "desktop_exit_code": primary.poll(),
                    "desktop_exit_seconds": desktop_exit.get("seconds"),
                    "seconds": round(time.monotonic() - started, 3)}), flush=True)
                log.flush()
                print("RESIDUAL_DESKTOP_LOG_TAIL\n" + safe_text(
                    (root / "desktop.log").read_bytes()[-2000:].decode("utf-8", "replace")), flush=True)
                for name in ("backend-stdout.log", "backend-stderr.log"):
                    try:
                        tail = (logs / name).read_bytes()[-2000:].decode("utf-8", "replace")
                        print(f"RESIDUAL_LOG_TAIL {name}\n" + safe_text(tail), flush=True)
                    except OSError as exc:
                        print(f"RESIDUAL_LOG_TAIL {name} unavailable: {type(exc).__name__}", flush=True)
                # Tells a slow shutdown (exits later on its own) from a missed stop (never exits).
                late = time.monotonic() + 30
                while time.monotonic() < late and (tracked | {p.pid for p in launches}) & process_snapshot().keys():
                    time.sleep(0.25)
                remaining = (tracked | {p.pid for p in launches}) & process_snapshot().keys()
                print("RESIDUAL_AFTER " + json.dumps({"remaining": sorted(remaining),
                      "seconds": round(time.monotonic() - started, 3)}), flush=True)
                raise
            result["close_seconds"] = round(time.monotonic() - started, 3)
            # Last exit per executable name, to show which part of the tree slows shutdown.
            timeline: dict[str, float] = {}
            for pid, name in names.items():
                timeline[name] = max(timeline.get(name, 0.0), exits.get(pid, result["close_seconds"]))
            print("CLOSE_TIMELINE " + json.dumps({"desktop_exit_seconds": desktop_exit.get("seconds"),
                  "last_exit_by_name": timeline, "processes": len(names)}), flush=True)
            result["desktop_exit_code"] = primary.wait(timeout=1)
            require(primary.returncode == 0, f"Desktop exited {primary.returncode} after WM_CLOSE")
            result["residual_processes"] = []
            print("INSTALL_STEP WM_CLOSE cleared tracked process tree", flush=True)
        result["native_connections"] = audit_finish(
            post_login_bookmark,
            install,
            post_login_calibration_port,
            root / "native-network.json",
            allow_desktop_updater=True,
        )
        result["native_audit_calibrated"] = True
    finally:
        if cdp:
            write_json(root / "cdp-network.json", cdp.requests)
            write_json(root / "console.json", {"errors": cdp.errors, "allowed": cdp.allowed})
            cdp.ws.close()
        for process in launches:
            update_children(process.pid, tracked)
        for pid in (tracked | {p.pid for p in launches}) & process_snapshot().keys():
            subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        save_backend_logs(logs, root)
    if IDENTIFIER == "com.amadeus.trial.chatgpt":
        installed_sign_in(install, timeout)
        print("INSTALL_STEP the installed backend reads and writes the sealed ChatGPT sign-in", flush=True)
    installed_backend_logs(data, identity_root)
    result["desktop_logs_outside_data"] = True
    retained = {p.relative_to(data).as_posix(): digest(p) for p in data.rglob("*") if p.is_file()}
    require(retained, "Default data directory was empty before uninstall")
    result["uninstall"] = command_step([str(install / "uninstall.exe"), "/S"], "uninstall", root, env)
    wait_until(lambda: not install.exists() and registration() is None and not any(p.exists() for p in links),
               30, "Uninstall left installation directory, registry entry or shortcut")
    require(not backend_pids() and not ((tracked | {p.pid for p in launches}) & process_snapshot().keys()),
            "Residual installed process after uninstall")
    require(data.is_dir(), "Uninstall removed default user data")
    require(all((data / name).is_file() and digest(data / name) == value for name, value in retained.items()),
            "Uninstall changed or removed retained user-data files")
    result["data_retained"] = True
    result["data_files_retained"] = len(retained)
    print("INSTALL_STEP uninstall removed application and retained default data", flush=True)
    if real is not None:
        require(not any(real.iterdir()), "The trial copy wrote into the data directory of the real app")
        print("INSTALL_STEP the data directory of the real app was left alone", flush=True)
        count = local_appdata / "amadeus-trial-openai-requests.json"
        require(count.is_file() and json.loads(count.read_text(encoding="utf-8"))["sent"] == 0, "The installed trial copy does not count its requests")
        print("INSTALL_STEP the installed copy counts requests on the ChatGPT plan: 0 so far", flush=True)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installer", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--startup-timeout", type=float, default=120)
    parser.add_argument("--data-dir", type=Path, default=None, help="Optional custom data directory for /DATADIR=...")
    args = parser.parse_args(argv)
    if not 0 < args.startup_timeout <= 300:
        parser.error("--startup-timeout must be greater than 0 and at most 300 seconds")
    if args.data_dir is not None and not args.data_dir.is_absolute():
        parser.error("--data-dir must be an absolute path")
    return args


def main(argv=None) -> int:
    args = arguments(argv)
    root = args.evidence_dir.resolve()
    root.mkdir(parents=True, exist_ok=False)
    result = {"ok": False}
    try:
        require(os.name == "nt", "install smoke requires an elevated, interactive Windows runner")
        with fake_service(root / "tts-probe.json", 9880, sentinel=True), fake_service(root / "provider.json") as (port, requests):
            if args.data_dir is not None:
                exercise(args.installer.resolve(strict=True), root, args.startup_timeout, result, port, args.data_dir)
            else:
                exercise(args.installer.resolve(strict=True), root, args.startup_timeout, result, port)
            require(not any(row["method"] == "POST" for row in requests), "Unexpected model POST request")
            result["model_requests"] = 0
        result["ok"] = True
        print("INSTALL_SMOKE_OK " + json.dumps(result, ensure_ascii=True), flush=True)
        return 0
    except Exception as error:
        result["error"] = safe_text(f"{type(error).__name__}: {error}")
        print("INSTALL_SMOKE_FAILED " + result["error"], flush=True)
        return 1
    finally:
        write_json(root / "result.json", result)


if __name__ == "__main__":
    sys.exit(main())
