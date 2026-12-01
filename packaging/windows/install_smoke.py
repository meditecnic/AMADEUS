"""Install, log in, close and uninstall on a disposable, elevated Windows runner."""
from __future__ import annotations

import argparse
import base64
import contextlib
import ctypes
from ctypes import wintypes
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlsplit

from smoke_frozen import fake_service, process_snapshot, update_children, verify_listeners, write_json
from bundle_support import digest, sanitized_build_environment

IDENTIFIER = "com.amadeus.desktop"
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
                    if winreg.QueryValueEx(key, "DisplayName")[0] == "Amadeus":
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


def visible_windows(pid: int) -> list[tuple[int, bool]]:
    """Visible top-level windows of one process, each with whether it has an owner window."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetWindow.restype = wintypes.HWND
    found = []

    @callback
    def visit(window, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(window):
            found.append((window, bool(user.GetWindow(window, 4))))  # GW_OWNER
        return True

    user.EnumWindows(visit, 0)
    return found


def post_message(window: int, message: int, wparam: int = 0) -> bool:
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    return bool(user.PostMessageW(window, message, wparam, 0))


def close_windows(pid: int) -> int:
    windows = visible_windows(pid)
    require(all([post_message(window, 0x0010) for window, _ in windows]), "WM_CLOSE could not be posted")
    return len(windows)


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


# Files only an older release would have: the new installer must remove them on upgrade and
# the new uninstaller must remove them too, although neither knows their names.
STALE_PROGRAM_FILES = (
    "backend/_internal/python3_stale_probe.dll",
    "backend/_internal/stale_probe/_wrapper.cp311-win_amd64.pyd",
    "backend/THIRD_PARTY_LICENSES/stale-probe.txt",
    "licenses/stale-probe/LICENSE.txt",
)
# Junctions below the removed directories, pointing at a directory outside the installation.
# Removing the installation may remove the junctions but never the target's files.
STALE_LINKS = ("backend/_internal/stale_probe_link", "licenses/stale-probe/link")
SENTINEL = b"outside the installation; must survive upgrade and uninstall\n"


def make_junction(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:  # Portable logic tests only.
        link.symlink_to(target, target_is_directory=True)


def plant_stale_program_files(install: Path, outside: Path) -> list[Path]:
    planted = [install / name for name in STALE_PROGRAM_FILES]
    for path in planted:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"left behind by an older Amadeus\n")
    outside.mkdir(parents=True, exist_ok=True)
    (outside / "sentinel.txt").write_bytes(SENTINEL)
    for name in STALE_LINKS:
        (install / name).parent.mkdir(parents=True, exist_ok=True)
        make_junction(install / name, outside)
    return planted


def require_outside_intact(outside: Path, stage: str) -> None:
    sentinel = outside / "sentinel.txt"
    require(sentinel.is_file() and sentinel.read_bytes() == SENTINEL,
            f"{stage} deleted a file outside the installation through a junction")


def program_file_sizes(install: Path) -> dict[str, int]:
    return {p.relative_to(install).as_posix(): p.stat().st_size for p in install.rglob("*") if p.is_file()}


@contextlib.contextmanager
def unwritable(path: Path):
    """Deny writing one file, as security software can, without any process holding it open."""
    everyone = "*S-1-1-0"
    subprocess.run(["icacls.exe", str(path), "/deny", f"{everyone}:(WD)"], check=True, stdout=subprocess.DEVNULL)
    try:
        yield
    finally:
        subprocess.run(["icacls.exe", str(path), "/remove:d", everyone], check=True, stdout=subprocess.DEVNULL)


def abort_on_copy_error(process: subprocess.Popen, timeout: float = 120) -> int:
    """Choose Abort on the installer's file-write error, then Cancel on its failed page."""
    answered = False
    deadline = time.monotonic() + timeout
    while process.poll() is None:
        require(time.monotonic() < deadline, "Installer did not finish after the file-write error")
        for window, owned in visible_windows(process.pid):
            if owned:  # The Abort/Retry/Ignore box is owned by the installer window.
                answered |= post_message(window, 0x0111, 3)  # WM_COMMAND, IDABORT
            elif answered:
                post_message(window, 0x0111, 2)  # IDCANCEL; NSIS then runs .onInstFailed
        time.sleep(0.5)
    require(answered, "Installer showed no file-write error")
    return process.returncode


def upgrade_with_copy_error(installer: Path, install: Path, root: Path, env: dict,
                            custom_data: Path | None = None) -> int:
    """Run the in-app update's passive /P /UPDATE install while desktop.exe cannot be written."""
    command = installer_command(installer, custom_data)
    command = [command[0], "/P", "/UPDATE", *command[2:]]
    with unwritable(install / "desktop.exe"), (root / "upgrade-copy-error.log").open("wb") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            return abort_on_copy_error(process)
        finally:
            if process.poll() is None:
                process.kill()


def upgrade_over_stale_files(installer: Path, install: Path, root: Path, env: dict,
                             custom_data: Path | None = None) -> dict:
    """Reinstall into the recorded directory as an upgrade does, after two upgrades that fail."""
    outside = root / "outside-install"
    planted = plant_stale_program_files(install, outside)
    before = program_file_sizes(install)
    command = installer_command(installer, custom_data)
    with planted[0].open("rb"), (root / "upgrade-while-open.log").open("wb") as log:
        held = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=300)
    require(held.returncode != 0, "Upgrade went ahead while an old backend file was still open")
    require(program_file_sizes(install) == before, "Aborted upgrade changed the old installation")
    print("INSTALL_STEP upgrade with an old backend file open changed nothing", flush=True)
    failed = upgrade_with_copy_error(installer, install, root, env, custom_data)
    require(failed != 0, "Upgrade reported success although desktop.exe could not be written")
    require(program_file_sizes(install) == before and not (install / "backend.old").exists()
            and not (install / "licenses.old").exists(), "Failed upgrade did not restore the old installation")
    print("INSTALL_STEP upgrade that could not write desktop.exe restored the old installation", flush=True)
    step = command_step(command, "upgrade", root, env)
    require_outside_intact(outside, "Upgrade")
    left = [name for name in (*STALE_PROGRAM_FILES, *STALE_LINKS) if os.path.lexists(install / name)]
    require(not left, f"Upgrade left old program files: {left}")
    require(not (install / "backend.old").exists() and not (install / "licenses.old").exists(),
            "Upgrade left backend.old or licenses.old")
    require((install / "backend/amadeus-backend.exe").is_file() and any((install / "licenses").iterdir()),
            "Upgrade removed new backend or licence files")
    print("INSTALL_STEP upgrade removed old-only program files and kept junction targets", flush=True)
    return {"aborted_while_open_exit_code": held.returncode, "copy_error_exit_code": failed,
            "upgrade": step, "removed": len(planted)}


def uninstall_over_stale_files(install: Path, root: Path, env: dict) -> dict:
    """Uninstall stops while a file it must remove is open, then removes everything."""
    outside = root / "outside-install"
    planted = plant_stale_program_files(install, outside)
    uninstaller = install / "uninstall.exe"
    # _?= keeps the uninstaller in place and returns its own exit code.
    with planted[0].open("rb"), (root / "uninstall-while-open.log").open("wb") as log:
        held = subprocess.run([str(uninstaller), "/S", f"_?={install}"], env=env, stdout=log,
                              stderr=subprocess.STDOUT, timeout=300)
    require(held.returncode != 0, "Uninstall reported success although an open file could not be removed")
    require(registration() is not None and uninstaller.is_file() and (install / "desktop.exe").is_file(),
            "Failed uninstall did not leave the uninstaller and registration for another attempt")
    require_outside_intact(outside, "Failed uninstall")
    print("INSTALL_STEP uninstall with a program file open stopped and stayed registered", flush=True)
    step = command_step([str(uninstaller), "/S"], "uninstall", root, env)
    return {"held_exit_code": held.returncode, "uninstall": step, "outside": outside}


def recorded_install_location() -> str | None:
    """Tauri's MANUPRODUCTKEY: kept by an ordinary uninstall and used as the next default path."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\amadeus\Amadeus") as key:
            return winreg.QueryValueEx(key, "")[0]
    except OSError:
        return None


def reinstall_over_foreign_directory(installer: Path, install: Path, root: Path, env: dict,
                                     custom_data: Path | None = None) -> dict:
    """The recorded install path now holds someone else's backend/ and licenses/: keep them."""
    require(recorded_install_location() == str(install),
            "Uninstall dropped the recorded install location, so this case would not be exercised")
    foreign = {install / "backend/notes.txt": b"not an Amadeus file\n",
               install / "licenses/notes/LICENSE.txt": b"not an Amadeus licence\n"}
    for path, content in foreign.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    step = command_step(installer_command(installer, custom_data), "install-over-foreign", root, env)
    entry = registration()
    require(entry is not None and Path(entry["location"]) == install, "Reinstall did not reuse the recorded directory")
    require(all(path.is_file() and path.read_bytes() == content for path, content in foreign.items()),
            "Install removed files that were not Amadeus program files")
    print("INSTALL_STEP install into a recorded directory holding foreign files kept them", flush=True)
    return {"install": step, "kept": len(foreign)}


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
    result["stale_cleanup"] = upgrade_over_stale_files(installer, install, root, env, custom_data)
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
            wait_until(lambda: cdp.evaluate("!document.querySelector('.salieri-login-form') && "
                       "document.querySelector('button[aria-label=\"模型供应商\"]')?.disabled === false"),
                       timeout, "Login did not reveal the workstation provider selector", tick)
            cdp.evaluate("document.querySelector('button[aria-label=\"模型供应商\"]').click()")
            # Match the label span: options also render a provider mark ("O" initial) and a selected check.
            labels = ("[...document.querySelectorAll('[role=option] .salieri-select-option-label')]"
                      ".map(e => e.textContent.trim())")
            option = ("[...document.querySelectorAll('[role=option]')].find(e => "
                      "e.querySelector('.salieri-select-option-label')?.textContent.trim() === 'OpenAI-compatible')")
            try:
                wait_until(lambda: cdp.evaluate(f"Boolean({option})"), 10, "Local keyless provider option missing", tick)
            except RuntimeError:
                print("PROVIDER_OPTIONS " + json.dumps(cdp.evaluate(labels), ensure_ascii=True), flush=True)
                raise
            cdp.evaluate(f"({option}).click()")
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
    installed_backend_logs(data, identity_root)
    result["desktop_logs_outside_data"] = True
    retained = {p.relative_to(data).as_posix(): digest(p) for p in data.rglob("*") if p.is_file()}
    require(retained, "Default data directory was empty before uninstall")
    uninstalled = uninstall_over_stale_files(install, root, env)  # Removal checked by install.exists().
    result["uninstall"] = uninstalled["uninstall"]
    result["uninstall_while_open_exit_code"] = uninstalled["held_exit_code"]
    wait_until(lambda: not install.exists() and registration() is None and not any(p.exists() for p in links),
               30, "Uninstall left installation directory, registry entry or shortcut")
    require_outside_intact(uninstalled["outside"], "Uninstall")
    require(not backend_pids() and not ((tracked | {p.pid for p in launches}) & process_snapshot().keys()),
            "Residual installed process after uninstall")
    require(data.is_dir(), "Uninstall removed default user data")
    require(all((data / name).is_file() and digest(data / name) == value for name, value in retained.items()),
            "Uninstall changed or removed retained user-data files")
    result["data_retained"] = True
    result["data_files_retained"] = len(retained)
    print("INSTALL_STEP uninstall removed application and retained default data", flush=True)
    result["foreign_directory"] = reinstall_over_foreign_directory(installer, install, root, env, custom_data)
    command_step([str(install / "uninstall.exe"), "/S"], "uninstall-over-foreign", root, env)
    wait_until(lambda: registration() is None, 30, "Second uninstall left the registry entry")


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
