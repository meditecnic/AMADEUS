"""Upgrade the previous GitHub release to a candidate through the installed in-app updater.

Runs only on a disposable GitHub-hosted Windows runner: it installs software, edits the hosts
file and trusts a throwaway root certificate for the duration of the rehearsal.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from urllib.parse import unquote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import websocket

from bundle_support import digest, sanitized_build_environment, write_json
from install_smoke import (
    IDENTIFIER,
    backend_pids,
    check_clean,
    close_windows,
    describe_close,
    top_windows,
    command_step,
    connect_cdp,
    installer_command,
    registration,
    require,
    save_backend_logs,
    settled,
    wait_until,
    webview2_debug_policy,
)
from smoke_frozen import process_snapshot, update_children
from verify_update_signature import verify_update

SESSION = "upgrade-rehearsal"
WORLDLINE = "steins_gate"
SCOPE = f"session_id={SESSION}&worldline={WORLDLINE}"
MODEL = "rehearsal-local"
USER_TEXT = "我每天早上都喝黑咖啡。"
REPLY = "毎朝ブラックコーヒーを飲むのね。"
FACT = "每天早上喝黑咖啡"
OPENER = build_opener(ProxyHandler({}))
CONFIG = Path(__file__).resolve().parents[2] / "desktop/src-tauri/tauri.conf.json"
HOSTS = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/drivers/etc/hosts"


def record(result, key, value):
    result[key] = value
    print(f"{key} {json.dumps(value, ensure_ascii=False, sort_keys=True)}", flush=True)


def installer_version(installer):
    return re.fullmatch(r"Amadeus_(.+)_x64-setup\.exe", installer.name).group(1)


def release_number(version):
    return tuple(int(part) for part in version.split("."))


def previous_release(directory):
    installer, = directory.glob("*_x64-setup.exe")
    sums = dict(line.split("  ", 1)[::-1] for line in
                (directory / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines())
    require(digest(installer) == sums.get(installer.name), "Previous release installer SHA-256 mismatch")
    return installer, installer_version(installer)


def prepare_feed(target, old_version):
    """Verify the candidate exactly as the updater will receive it from the release feed."""
    installer, = target.glob("*_x64-setup.exe")
    latest = target / "latest.json"
    require(latest.is_file(), "Candidate has no latest.json; use a signed (tag or manual) release run")
    verified = verify_update(installer, installer.with_name(installer.name + ".sig"), CONFIG, latest)
    manifest = json.loads(latest.read_text(encoding="utf-8"))
    version = manifest["version"]
    require(installer_version(installer) == version, "Candidate installer name and latest.json version differ")
    require(release_number(version) > release_number(old_version),
            f"Candidate {version} is not newer than previous release {old_version}; the updater would not offer it")
    require(manifest["notes"].strip(), "Candidate latest.json has no update notes")
    endpoint = urlsplit(json.loads(CONFIG.read_text(encoding="utf-8"))["plugins"]["updater"]["endpoints"][0])
    download = urlsplit(manifest["platforms"]["windows-x86_64"]["url"])
    require(endpoint.scheme == download.scheme == "https" and endpoint.hostname == download.hostname,
            "Updater endpoint and installer download must share one HTTPS host")
    return {"installer": installer, "latest": latest.read_bytes(), "version": version,
            "notes": manifest["notes"], "host": endpoint.hostname, "manifest_path": endpoint.path,
            "installer_path": unquote(download.path)}, verified


def certificates(host, directory):
    """Issue a one-hour root and a server certificate for the redirected release host."""
    now = datetime.now(timezone.utc)
    root_key = ec.generate_private_key(ec.SECP256R1())
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AMADEUS upgrade rehearsal root")])
    root = (x509.CertificateBuilder().subject_name(root_name).issuer_name(root_name)
            .public_key(root_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .sign(root_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])).issuer_name(root_name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(root_key, hashes.SHA256()))
    root_path, chain, key_path = directory / "root.crt", directory / "chain.pem", directory / "key.pem"
    root_path.write_bytes(root.public_bytes(serialization.Encoding.DER))
    chain.write_bytes(leaf.public_bytes(serialization.Encoding.PEM) + root.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain, key_path)
    key_path.unlink()
    return context, root_path, root.fingerprint(hashes.SHA1()).hex()


def run_quiet(command):
    subprocess.run(command, check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


@contextmanager
def redirected_release_host(feed, traffic):
    """Answer the release host from loopback over TLS trusted by Windows, as the installed updater sees it."""
    host = feed["host"]
    # Keep the update feed silent until the explicit click in About.
    enabled = {"manifest": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            kind = {feed["manifest_path"]: "manifest", feed["installer_path"]: "installer"}.get(path)
            traffic.append({"get": kind or path, "available": enabled["manifest"]})
            if kind is None:
                self.send_error(404)
            elif not enabled["manifest"]:
                self.send_response(204)
                self.end_headers()
            elif kind == "manifest":
                self.send(feed["latest"], "application/json")
            else:
                with feed["installer"].open("rb") as source:
                    self.send(source, "application/octet-stream", feed["installer"].stat().st_size)

        def send(self, body, content_type, size=None):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body) if size is None else size))
            self.end_headers()
            if size is None:
                self.wfile.write(body)
            else:
                shutil.copyfileobj(body, self.wfile)

    class Server(ThreadingHTTPServer):
        def get_request(self):
            connection, address = super().get_request()
            return context.wrap_socket(connection, server_side=True), address

    class Server6(Server):
        address_family = socket.AF_INET6

    original = HOSTS.read_bytes()
    with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as scratch:
        context, root, thumbprint = certificates(host, Path(scratch))
        servers = [Server(("127.0.0.1", 443), Handler), Server6(("::1", 443), Handler)]
        threads = [Thread(target=server.serve_forever, daemon=True) for server in servers]
        try:
            for thread in threads:
                thread.start()
            run_quiet(["certutil.exe", "-addstore", "-f", "Root", str(root)])
            HOSTS.write_bytes(original.rstrip(b"\r\n") + f"\r\n127.0.0.1 {host}\r\n::1 {host}\r\n".encode("ascii"))
            run_quiet(["ipconfig.exe", "/flushdns"])
            addresses = {row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
            require(addresses <= {"127.0.0.1", "::1"}, f"{host} still resolves outside loopback")
            yield enabled
        finally:
            HOSTS.write_bytes(original)
            run_quiet(["ipconfig.exe", "/flushdns"])
            subprocess.run(["certutil.exe", "-delstore", "Root", thumbprint], timeout=60,
                           stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            for server in servers:
                server.shutdown()
                server.server_close()


@contextmanager
def model_service(traffic):
    """Deterministic OpenAI-compatible replies for seeding one chat turn and its memory."""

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
            if self.path != "/v1/models":
                self.send_error(404)
                return
            self.respond({"object": "list", "data": [{"id": MODEL, "object": "model"}]})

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
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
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


def api(backend, path, payload=None):
    request = Request(backend["http_origin"] + path, headers={
        "Authorization": "Bearer " + backend["token"], "Content-Type": "application/json",
    }, data=json.dumps(payload).encode("utf-8") if payload is not None else None)
    with OPENER.open(request, timeout=60) as response:
        return json.load(response)


def seed_chat(backend):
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


def seed_records(backend):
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


def check_records(backend, ids):
    conversation = ids["conversation"]
    rows = api(backend, f"/api/conversations/{conversation}/messages?{SCOPE}")
    require(any(row["role"] == "user" and USER_TEXT in row["content"] for row in rows), "Synthetic user message missing")
    require(any(row["role"] == "assistant" and REPLY in row["content"] for row in rows), "Synthetic reply missing")
    facts = api(backend, f"/api/memory/facts?{SCOPE}&identity_mode={ids['mode']}")["facts"]
    require(any(item["fact_id"] == ids["fact"] and item["display_text"] == FACT for item in facts),
            "Synthetic fact missing or changed")


def click(cdp, selector, label=None):
    text_match = "true" if label is None else f"el.textContent.trim() === {json.dumps(label)}"
    expression = (
        f"(() => {{ const target = [...document.querySelectorAll({json.dumps(selector)})].find("
        f"el => !el.disabled && ({text_match})); if (!target) return false; target.click(); return true; }})()"
    )
    wait_until(lambda: settled(cdp, expression), 20, f"Could not click {label or selector}")


def ready_window(port, evidence, stage, version):
    cdp = connect_cdp(port, 130)
    try:
        cdp.call("Page.enable")
        wait_until(
            lambda: settled(cdp, "document.querySelector('#salieri-user')?.value === 'Salieri' && "
                            "document.querySelector('.salieri-login-form button[type=submit]')?.disabled === false"),
            130, f"{stage}: login screen unavailable",
        )
        cdp.evaluate("document.querySelector('#salieri-pwd').focus()")
        # Built-in clean-install fixture used by install_smoke.py.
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


def close_app(cdp, pids, log, process=None, released=False):
    tracked = set(pids)
    update_children(pids[0], tracked)
    cdp.ws.close()
    started = time.monotonic()
    require(close_windows(pids[0]), "No visible desktop window for WM_CLOSE")
    try:
        wait_until(lambda: not (tracked & process_snapshot().keys()) and not backend_pids(), 30,
                   "Closing app left a desktop, backend or WebView2 process")
    except RuntimeError:
        describe_close(started, tracked | backend_pids(), pids[0],
                       [log, *sorted((Path(os.environ["LOCALAPPDATA"]) / IDENTIFIER / "logs").glob("backend-*.log"))], process)
        # The released app's known close defect, fixed in the candidate ([463]): with its backend and WebView2 gone,
        # desktop.exe stays idle with no window. Only that, and only for the released app, is ended here.
        left = tracked & process_snapshot().keys()
        if not (released and left == {pids[0]} and not backend_pids() and not top_windows(pids[0])):
            raise
        subprocess.run(["taskkill.exe", "/PID", str(pids[0]), "/F"], timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        wait_until(lambda: pids[0] not in process_snapshot(), 15, "Released desktop survived taskkill")
        print("RELEASED_CLOSE_DEFECT " + json.dumps({"pid": pids[0], "seconds": round(time.monotonic() - started, 3)}),
              flush=True)
        return False
    print("CLOSE_SECONDS " + json.dumps({"tree_clear": round(time.monotonic() - started, 3)}), flush=True)
    return True


def check_pointer(pointer, data, baseline, backend):
    require(pointer.read_bytes() == baseline, "data-location.json changed")
    location = api(backend, "/api/data/location")
    require(location["source"] == "file" and Path(location["path"]) == data, "App booted with wrong data location")


def quick_check(data):
    found = []
    for db in sorted(data.rglob("*.sqlite3")):
        with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=5)) as connection:
            require(connection.execute("PRAGMA quick_check").fetchall() == [("ok",)],
                    f"SQLite quick_check failed: {db.name}")
        found.append(db.relative_to(data).as_posix())
    require(set(found) >= {"control.sqlite3", "worldlines/sg/history.sqlite3", "worldlines/sg/memory.sqlite3"},
            "SQLite quick_check missed a required data store")
    return found


def update_notes_shown(cdp):
    return cdp.evaluate("[...document.querySelectorAll('.ws2-update-notes li')].map(e => e.textContent)")


def exercise(args, evidence, result, traffic):
    identity = Path(os.environ["LOCALAPPDATA"]) / IDENTIFIER
    default_data = check_clean(identity.parent)
    require(registration() is None and not backend_pids(), "Expected a clean Windows runner")
    moved_data = Path(os.environ["RUNNER_TEMP"]).resolve() / "upgrade-rehearsal-moved"
    require(not moved_data.exists(), "Move target already exists")
    pointer = identity / "data-location.json"
    old_installer, old_version = previous_release(args.old)
    record(result, "OLD_INSTALLER", {"version": old_version, "sha256": digest(old_installer)})
    feed, verified = prepare_feed(args.target, old_version)
    version = feed["version"]
    record(result, "UPDATE_SIGNATURE_OK", {"version": version, **verified})
    notes = [line.strip() for line in feed["notes"].split("\n") if line.strip()]
    notes = [re.sub(r"^[-*•]\s*", "", line) for line in notes]
    env = sanitized_build_environment()
    env.update({"AMADEUS_CREDENTIAL_BACKEND": "memory", "PYTHON_DOTENV_DISABLED": "1",
                "AMADEUS_CUSTOM_PROVIDER_MODEL": MODEL})
    result["install"] = command_step(installer_command(old_installer), "install", evidence, env)
    entry = registration()
    require(entry is not None, "Installed app missing uninstall registration")
    exe = Path(entry["location"]) / "desktop.exe"
    require(exe.is_file(), "Installed desktop.exe missing")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        debug_port = listener.getsockname()[1]
    debug = f"--remote-debugging-port={debug_port}"
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = debug

    with model_service(traffic) as model, redirected_release_host(feed, traffic) as enabled, \
            webview2_debug_policy(exe.name, debug):
        env["AMADEUS_CUSTOM_PROVIDER_BASE_URL"] = model
        with (evidence / "desktop.log").open("wb") as log:
            launch = partial(subprocess.Popen, [str(exe)], env=env, stdout=log, stderr=subprocess.STDOUT)
            initial = launch()
            with closing_cdp(ready_window(debug_port, evidence, "old-before-move", old_version)) as cdp:
                backend = local_backend(cdp)
                ids = seed_records(backend)
                check_records(backend, ids)
                record(result, "SEED_VERIFIED", ids)
                require(not pointer.exists(), "Default installation already has a data-location pointer")
                move = api(backend, "/api/data/location/move", {"path": str(moved_data), "acknowledge_warnings": True})
                require(move["restart_required"], "Data move did not request a restart")
                baseline = pointer.read_bytes()
                location = json.loads(baseline)
                require(Path(location["path"]) == moved_data and Path(location["previous_path"]) == default_data,
                        "Data move wrote the wrong pointer")
                initial_pids = wait_until(running_app, 15, "Initial app did not have a single backend")
                require(initial_pids[0] == initial.pid, "Initial WebView2 session attached to the wrong launch")
                closed = close_app(cdp, initial_pids, evidence / "desktop.log", initial, released=True)
            require(initial.wait(timeout=15) == 0 or not closed, "Old app did not close cleanly after data move")

            old = launch()
            with closing_cdp(ready_window(debug_port, evidence, "old-after-move", old_version)) as cdp:
                backend = local_backend(cdp)
                check_pointer(pointer, moved_data, baseline, backend)
                check_records(backend, ids)
                record(result, "DATA_MOVE_OK", {"pointer_sha256": digest(pointer), "version": old_version})
                old_pids = wait_until(running_app, 15, "Old app did not have a single backend")
                require(old_pids[0] == old.pid, "Old WebView2 session attached to the wrong launch")
                check_selector = '.ws2-m-sec[aria-labelledby="ws2-about-update"] button'
                wait_until(lambda: cdp.evaluate(
                    f"Array.from(document.querySelectorAll({json.dumps(check_selector)})).some(b => "
                    "!b.disabled && b.textContent.trim() === '检查更新')"
                ), 30, "Automatic update check did not settle")
                start = len(traffic)
                enabled["manifest"] = True
                click(cdp, check_selector, "检查更新")
                offer = json.dumps("新版本 " + version)
                wait_until(lambda: cdp.evaluate(f"document.querySelector('.ws2-update-head b')?.textContent === {offer}"),
                           30, "About did not offer the signed update")
                require({"get": "manifest", "available": True} in traffic[start:],
                        "Manual check missed the redirected release feed")
                shown = update_notes_shown(cdp)
                require(shown == notes, f"About shows other update notes: {shown}")
                cdp.screenshot(evidence / "update-offered.png")
                record(result, "UPDATE_OFFERED", {"version": version, "notes": shown})
                click(cdp, ".ws2-update button", "下载并安装")

            require(old.wait(timeout=240) == 0, "Old desktop did not exit cleanly for the updater")
            require({"get": "installer", "available": True} in traffic, "Updater never fetched the signed installer")
            with closing_cdp(ready_window(debug_port, evidence, "updated", version)) as cdp:
                new_pids = wait_until(running_app, 30, "Updated app did not start a single backend")
                require(not (set(new_pids) & set(old_pids)), "An old desktop or backend process survived")
                backend = local_backend(cdp)
                check_pointer(pointer, moved_data, baseline, backend)
                check_records(backend, ids)
                record(result, "UPDATED_APP_OK", {"version": version, "old_pids": old_pids, "new_pids": new_pids,
                                                   "pointer_sha256": digest(pointer), **ids})
                close_app(cdp, new_pids, evidence / "desktop.log")
            record(result, "SQLITE_QUICK_CHECK_OK", quick_check(moved_data))
            reopened = launch()
            with closing_cdp(ready_window(debug_port, evidence, "reopened", version)) as cdp:
                reopened_pids = wait_until(running_app, 30, "Reopened app did not start a single backend")
                require(reopened_pids[0] == reopened.pid, "Reopen attached to the wrong launch")
                backend = local_backend(cdp)
                check_pointer(pointer, moved_data, baseline, backend)
                check_records(backend, ids)
                record(result, "REOPEN_OK", {"version": version, "pids": reopened_pids})
                close_app(cdp, reopened_pids, evidence / "desktop.log", reopened)


@contextmanager
def closing_cdp(cdp):
    with closing(cdp.ws):
        yield cdp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, required=True, help="previous release: installer and SHA256SUMS.txt")
    parser.add_argument("--target", type=Path, required=True, help="candidate release run artifact")
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    require(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted",
            "Run the upgrade rehearsal on a GitHub-hosted Windows runner")
    args.evidence.mkdir(parents=True)
    result = {"run_id": os.environ["GITHUB_RUN_ID"], "head": os.environ["GITHUB_SHA"]}
    traffic = []
    try:
        exercise(args, args.evidence, result, traffic)
        result["passed"] = True
    finally:
        write_json(args.evidence / "result.json", result)
        write_json(args.evidence / "loopback-requests.json", traffic)
        save_backend_logs(Path(os.environ["LOCALAPPDATA"]) / IDENTIFIER / "logs", args.evidence)


if __name__ == "__main__":
    main()
