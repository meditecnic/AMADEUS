"""Portable rejection probes for the installed-desktop release gate."""
import contextlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import install_smoke as smoke


class InstallSmokeLogicTests(unittest.TestCase):
    def test_arguments_bound_timeouts(self):
        common = ["--installer", "setup.exe", "--evidence-dir", "evidence"]
        self.assertEqual(smoke.arguments(common).startup_timeout, 120)
        for value in ("0", "-1", "301", "nan", "inf"):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    smoke.arguments([*common, "--startup-timeout", value])

    def test_existing_identity_root_refused_even_without_data_subdirectory(self):
        with tempfile.TemporaryDirectory() as temp:
            local = Path(temp)
            self.assertEqual(smoke.check_clean(local), local / smoke.IDENTIFIER / "data")
            (local / smoke.IDENTIFIER).mkdir()
            with self.assertRaisesRegex(RuntimeError, "Refusing existing user data"):
                smoke.check_clean(local)

    def test_default_logs_use_identity_root_and_preserve_redacted_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            data = smoke.check_clean(Path(temp))
            logs = smoke.installed_backend_logs(data)
            self.assertEqual(logs, Path(temp) / smoke.IDENTIFIER / "logs")
            data.mkdir(parents=True)
            logs.mkdir()
            evidence = Path(temp) / "evidence"
            evidence.mkdir()
            payloads = {
                "backend-stdout.log": 'AMADEUS_BACKEND_READY {"pid":42,"port":1234}\n',
                "backend-stderr.log": "Bearer " + "x" * 43,
                "backend-startup.log": "data_location_missing: selected-directory",
            }
            for name, payload in payloads.items():
                (logs / name).write_text(payload, encoding="utf-8")
            smoke.save_backend_logs(logs, evidence)
            self.assertEqual({p.name for p in evidence.iterdir()}, set(payloads))
            self.assertEqual((evidence / "backend-stdout.log").read_text(encoding="utf-8"),
                             payloads["backend-stdout.log"])
            self.assertEqual((evidence / "backend-startup.log").read_text(encoding="utf-8"),
                             payloads["backend-startup.log"])
            self.assertNotIn("x" * 43, (evidence / "backend-stderr.log").read_text(encoding="utf-8"))
            self.assertEqual(smoke.installed_backend_logs(data), logs)

    def test_any_desktop_log_inside_default_data_fails_gate(self):
        for name in ("backend-stdout.log", "backend-stderr.log", "backend-startup.log"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                data = smoke.check_clean(Path(temp))
                (data / "logs").mkdir(parents=True)
                (data / "logs" / name).write_text("misplaced", encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, "Desktop logs found inside movable data"):
                    smoke.installed_backend_logs(data)

    def test_nsis_quoted_install_location_is_resolved(self):
        winreg = MagicMock()
        winreg.QueryInfoKey.return_value = (1, 0, 0)
        winreg.QueryValueEx.side_effect = [("Amadeus", 1), ('"C:\\Apps\\Amadeus"', 1)]
        with patch.dict(sys.modules, {"winreg": winreg}):
            self.assertEqual(smoke.registration(), {"location": r"C:\Apps\Amadeus"})

    def test_registration_skips_keys_deleted_while_polling(self):
        winreg = MagicMock()
        winreg.QueryInfoKey.return_value = (3, 0, 0)
        winreg.EnumKey.side_effect = ["Gone", OSError(259, "No more data"), "Amadeus"]
        key = MagicMock()
        winreg.OpenKey.side_effect = [MagicMock(), FileNotFoundError(2, "missing"), key]
        winreg.QueryValueEx.side_effect = [("Amadeus", 1), ('"C:\\Apps\\Amadeus"', 1)]
        with patch.dict(sys.modules, {"winreg": winreg}):
            self.assertEqual(smoke.registration(), {"location": r"C:\Apps\Amadeus"})

    def test_logs_strip_auth_headers_and_url_queries(self):
        token = "a" * 43
        self.assertNotIn(token, smoke.safe_text("Bearer " + token))
        self.assertEqual(smoke.safe_url(f"https://user:secret@example.com/path?token={token}#fragment"),
                         "https://example.com/path")
        self.assertTrue(smoke.is_update_url("https://github.com/meditecnic/AMADEUS/releases/latest/download/latest.json"))
        self.assertTrue(smoke.is_update_url("https://github.com/meditecnic/AMADEUS/releases/download/v1/setup.exe"))
        self.assertFalse(smoke.is_update_url("http://127.0.0.1:1234/health"))

    def test_is_external_url_classification(self):
        for local_url in (
            "http://127.0.0.1:8000/api/health",
            "http://[::1]:8000/api/health",
            "http://localhost:1420/",
            "http://tauri.localhost/index.html",
            "https://tauri.localhost/assets/app.js",
            "tauri://localhost/index.html",
            "data:image/png;base64,AA==",
            "blob:http://tauri.localhost/123",
        ):
            with self.subTest(url=local_url):
                self.assertFalse(smoke.is_external_url(local_url))
        for external_url in (
            "https://github.com/meditecnic/AMADEUS/releases/latest",
            "https://140.82.112.3/api",
        ):
            with self.subTest(url=external_url):
                self.assertTrue(smoke.is_external_url(external_url))

    def test_failed_installer_is_nonzero_and_has_timing(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(smoke.subprocess, "run", return_value=subprocess.CompletedProcess([], 17)):
                with self.assertRaisesRegex(RuntimeError, "install exited 17"):
                    smoke.command_step(["setup.exe", "/S"], "install", Path(temp), {})
            with patch.object(smoke.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
                result = smoke.command_step(["setup.exe", "/S"], "install", Path(temp), {})
                self.assertEqual(result["exit_code"], 0)
                self.assertGreaterEqual(result["seconds"], 0)

    def test_stale_file_upgrade_probe_needs_abort_restore_cleanup_and_no_link_following(self):
        def fake_installer(install: Path, cleans: bool, aborts_while_open: bool, follows_links: bool):
            calls = []

            def run(command, **_):
                calls.append(command)
                if len(calls) == 1:  # The probe holds an old file open during the first run.
                    return subprocess.CompletedProcess(command, 2 if aborts_while_open else 0)
                if follows_links:
                    for link in smoke.STALE_LINKS:
                        for path in (install / link).iterdir():
                            path.unlink()
                if cleans:
                    # Remove the links themselves first: on Windows, rglob walks into a junction
                    # (it is not is_symlink() there) and would delete the outside sentinel.
                    for link in smoke.STALE_LINKS:
                        (install / link).rmdir() if os.name == "nt" else (install / link).unlink()
                    for name in ("backend", "licenses"):
                        for path in sorted((install / name).rglob("*"), reverse=True):
                            path.unlink() if path.is_file() or path.is_symlink() else path.rmdir()
                (install / "backend").mkdir(exist_ok=True)
                (install / "backend/amadeus-backend.exe").write_bytes(b"new")
                (install / "licenses").mkdir(exist_ok=True)
                (install / "licenses/LICENSE").write_bytes(b"new")
                return subprocess.CompletedProcess(command, 0)

            return run

        def copy_error(install: Path, exit_code: int, restores: bool):
            def run(*_):
                if not restores:
                    (install / "backend/amadeus-backend.exe").unlink()
                return exit_code

            return run

        good = dict(cleans=True, aborts=True, follows=False, copy_exit=2, restores=True)
        cases = (
            (good, None),
            ({**good, "cleans": False}, "left old program files"),
            ({**good, "aborts": False}, "went ahead while an old backend file was still open"),
            ({**good, "follows": True}, "deleted a file outside the installation through a junction"),
            ({**good, "copy_exit": 0}, "reported success although desktop.exe could not be written"),
            ({**good, "restores": False}, "did not restore the old installation"),
        )
        for case, failure in cases:
            with self.subTest(**case), tempfile.TemporaryDirectory() as temp:
                install, root = Path(temp) / "Amadeus", Path(temp) / "evidence"
                (install / "backend").mkdir(parents=True)
                (install / "backend/amadeus-backend.exe").write_bytes(b"old")
                root.mkdir()
                installer = fake_installer(install, case["cleans"], case["aborts"], case["follows"])
                with patch.object(smoke.subprocess, "run", side_effect=installer), \
                        patch.object(smoke, "upgrade_with_copy_error",
                                     copy_error(install, case["copy_exit"], case["restores"])), \
                        contextlib.redirect_stdout(io.StringIO()):
                    if failure:
                        with self.assertRaisesRegex(RuntimeError, failure):
                            smoke.upgrade_over_stale_files(Path("setup.exe"), install, root, {})
                    else:
                        result = smoke.upgrade_over_stale_files(Path("setup.exe"), install, root, {})
                        self.assertEqual(result["removed"], len(smoke.STALE_PROGRAM_FILES))
                        self.assertEqual(result["aborted_while_open_exit_code"], 2)
                        self.assertEqual(result["copy_error_exit_code"], 2)
                        self.assertEqual((root / "outside-install/sentinel.txt").read_bytes(), smoke.SENTINEL)

    def test_uninstall_probe_needs_stop_while_open_and_foreign_files_kept(self):
        for held_exit, failure in ((2, None), (0, "reported success although an open file")):
            with self.subTest(held_exit=held_exit), tempfile.TemporaryDirectory() as temp:
                install, root = Path(temp) / "Amadeus", Path(temp) / "evidence"
                install.mkdir()
                root.mkdir()
                for name in ("desktop.exe", "uninstall.exe"):
                    (install / name).write_bytes(b"app")
                done = subprocess.CompletedProcess([], held_exit)
                with patch.object(smoke.subprocess, "run", return_value=done), \
                        patch.object(smoke, "registration", return_value={"location": str(install)}), \
                        patch.object(smoke, "command_step", return_value={"exit_code": 0}), \
                        contextlib.redirect_stdout(io.StringIO()):
                    if failure:
                        with self.assertRaisesRegex(RuntimeError, failure):
                            smoke.uninstall_over_stale_files(install, root, {})
                    else:
                        self.assertEqual(smoke.uninstall_over_stale_files(install, root, {})["held_exit_code"], 2)

        for removes, failure in ((False, None), (True, "removed files that were not Amadeus program files")):
            with self.subTest(removes=removes), tempfile.TemporaryDirectory() as temp:
                install = Path(temp) / "Amadeus"

                def install_step(*_):
                    if removes:
                        (install / "backend/notes.txt").unlink()
                    return {"exit_code": 0}

                with patch.object(smoke, "recorded_install_location", return_value=str(install)), \
                        patch.object(smoke, "registration", return_value={"location": str(install)}), \
                        patch.object(smoke, "command_step", side_effect=install_step), \
                        contextlib.redirect_stdout(io.StringIO()):
                    if failure:
                        with self.assertRaisesRegex(RuntimeError, failure):
                            smoke.reinstall_over_foreign_directory(Path("setup.exe"), install, Path(temp), {})
                    else:
                        result = smoke.reinstall_over_foreign_directory(Path("setup.exe"), install, Path(temp), {})
                        self.assertEqual(result["kept"], 2)

    def test_timeout_has_stage_specific_diagnostic(self):
        ticks = Mock()
        with patch.object(smoke.time, "monotonic", side_effect=[0, 0, 2]), patch.object(smoke.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "residual backend"):
                smoke.wait_until(lambda: False, 1, "residual backend", ticks)
        ticks.assert_called_once()

    def test_main_emits_result_json_on_success_and_failure(self):
        for failure in (None, RuntimeError("second backend detected")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "evidence"
                installer = Path(temp) / "setup.exe"
                installer.touch()

                @contextlib.contextmanager
                def fake(*args, **kwargs):
                    yield 1234, []

                output = io.StringIO()
                with patch.object(smoke, "os", SimpleNamespace(name="nt")), patch.object(smoke, "fake_service", fake), \
                        patch.object(smoke, "exercise", side_effect=failure), contextlib.redirect_stdout(output):
                    code = smoke.main(["--installer", str(installer), "--evidence-dir", str(root)])
                result = json.loads((root / "result.json").read_text(encoding="utf-8"))
                self.assertEqual(result["ok"], failure is None)
                self.assertEqual(code, 0 if failure is None else 1)
                if failure:
                    self.assertNotIn("INSTALL_SMOKE_OK", output.getvalue())
                    self.assertIn("second backend detected", output.getvalue())
                else:
                    payload = output.getvalue().split("INSTALL_SMOKE_OK ", 1)[1]
                    self.assertEqual(json.loads(payload), result)

    def test_bad_installer_step_makes_entire_gate_fail_with_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root, installer = Path(temp) / "evidence", Path(temp) / "setup.exe"
            installer.touch()

            @contextlib.contextmanager
            def fake(*args, **kwargs):
                yield 1234, []

            observed = io.StringIO()
            with patch.object(smoke, "os", SimpleNamespace(name="nt", environ={"LOCALAPPDATA": temp})), \
                    patch.object(smoke, "fake_service", fake), patch.object(smoke, "registration", return_value=None), \
                    patch.object(smoke, "backend_pids", return_value=set()), \
                    patch.object(smoke, "sanitized_build_environment", return_value={}), \
                    patch.object(smoke.subprocess, "run", return_value=subprocess.CompletedProcess([], 17)), \
                    contextlib.redirect_stdout(observed):
                code = smoke.main(["--installer", str(installer), "--evidence-dir", str(root)])
            self.assertEqual(code, 1)
            result = json.loads((root / "result.json").read_text(encoding="utf-8"))
            self.assertFalse(result["ok"])
            self.assertIn("install exited 17", result["error"])
            self.assertIn("INSTALL_SMOKE_FAILED", observed.getvalue())
            self.assertNotIn("INSTALL_SMOKE_OK", observed.getvalue())

    @unittest.skipIf(os.name == "nt", "Linux platform rejection probe")
    def test_linux_rejected_without_installing(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(smoke, "exercise") as exercise:
            code = smoke.main(["--installer", "missing.exe", "--evidence-dir", str(Path(temp) / "evidence")])
            self.assertEqual(code, 1)
            exercise.assert_not_called()


class CDPTests(unittest.TestCase):
    class ReceiveTimeout(Exception):
        pass

    def client(self, create_connection=None):
        if create_connection is None:
            create_connection = Mock(return_value=Mock())
        websocket = SimpleNamespace(
            create_connection=create_connection,
            WebSocketTimeoutException=self.ReceiveTimeout,
        )
        with patch.dict(sys.modules, {"websocket": websocket}):
            return smoke.CDP("ws://127.0.0.1:9222/page")

    def test_response_after_idle_gap_respects_call_deadline(self):
        for reply_at in (8, 16):
            with self.subTest(reply_at=reply_at):
                now = 0
                ws = Mock()

                def set_timeout(timeout):
                    ws.gettimeout.return_value = timeout

                def connect(url, *, timeout, **options):
                    set_timeout(timeout)
                    return ws

                def recv():
                    nonlocal now
                    if now == 0:
                        now = 2
                        return '{"method":"Page.loadEventFired"}'
                    now = min(reply_at, now + ws.gettimeout())
                    if now < reply_at:
                        raise self.ReceiveTimeout("socket was idle")
                    return '{"id":1,"result":{"value":true}}'

                ws.settimeout.side_effect = set_timeout
                ws.recv.side_effect = recv
                with patch.object(smoke.time, "monotonic", side_effect=lambda: now):
                    client = self.client(connect)
                    if reply_at == 8:
                        self.assertEqual(client.call("Page.enable"), {"value": True})
                    else:
                        with self.assertRaisesRegex(RuntimeError, "CDP Page.enable timed out"):
                            client.call("Page.enable")
                        self.assertEqual(now, 15)

    def test_replays_events_while_waiting_for_rpc_response(self):
        client = self.client()
        client.ws.recv.side_effect = [
            json.dumps({"method": "Network.requestWillBeSent", "params": {"request": {
                "method": "GET", "url": "http://127.0.0.1/health?token=secret", "headers": {"Authorization": "secret"}}}}),
            json.dumps({"id": 1, "result": {"result": {"value": True}}}),
        ]
        self.assertTrue(client.evaluate("true"))
        self.assertEqual(client.requests, [{"method": "GET", "url": "http://127.0.0.1/health"}])
        self.assertNotIn("secret", json.dumps(client.requests))

    def test_console_network_and_js_errors_fail_but_only_expected_404_allowed(self):
        client = self.client()
        for url, text, source in (
            ("http://127.0.0.1/api/asset-pack/manifest.json", "Failed to load resource: 404", "network"),
            ("http://127.0.0.1/api/other", "Failed to load resource: 404", "network"),
            ("http://127.0.0.1/api/asset-pack/manifest.json", "Failed to load resource: 500", "network"),
            ("", "Content Security Policy refused connection", "security"),
        ):
            client.event({"method": "Log.entryAdded", "params": {"entry": {
                "level": "error", "source": source, "text": text, "url": url}}})
        client.event({"method": "Runtime.consoleAPICalled", "params": {
            "type": "warning", "args": [{"value": "THREE.WebGLProgram X4122"}]}})
        client.event({"method": "Runtime.consoleAPICalled", "params": {
            "type": "error", "args": [{"value": "fatal render error"}]}})
        client.event({"method": "Runtime.exceptionThrown", "params": {"exceptionDetails": {"text": "Uncaught"}}})
        self.assertEqual(len(client.allowed), 1)
        self.assertEqual(len(client.errors), 5)

    def test_websocket_evidence_keeps_types_without_auth_payloads(self):
        client = self.client()
        for payload in ('{"type":"auth","token":"secret"}', '{"type":"chat.send","content":"no"}', 'ping'):
            client.event({"method": "Network.webSocketFrameSent", "params": {"response": {"payloadData": payload}}})
        self.assertEqual(client.sent_types, ["auth", "chat.send"])
        self.assertNotIn("secret", json.dumps(client.sent_types))


class NetworkAuditTests(unittest.TestCase):
    def row(
        self,
        address="127.0.0.1",
        application=r"\device\harddiskvolume3\Apps\Amadeus\desktop.exe",
        direction="%%14593",
        port="443",
    ):
        return {"Application": application, "ProcessID": "0x1234", "DestAddress": address,
                "DestPort": port, "Direction": direction}

    def inspect(self, rows, path, *, allow_desktop_updater=False):
        calibration = self.row(application=r"\device\python.exe")
        calibration.update(ProcessID=hex(os.getpid()), DestPort="4567")
        with patch.object(smoke, "powershell", return_value=[calibration, *rows]):
            return smoke.audit_finish(
                10,
                PureWindowsPath(r"C:\Apps\Amadeus"),
                4567,
                path,
                allow_desktop_updater=allow_desktop_updater,
            )

    def test_accepts_only_loopback_for_installed_native_processes(self):
        with tempfile.TemporaryDirectory() as temp:
            rows = self.inspect([self.row(), self.row("::1"), self.row("8.8.8.8", r"\device\runner.exe")],
                                Path(temp) / "network.json")
            self.assertEqual(len(rows), 2)

    def test_external_connection_attempt_and_missing_audit_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "network.json"
            for address in ("140.82.112.3", "::ffff:140.82.112.3", "0.0.0.0"):
                with self.subTest(address=address), self.assertRaisesRegex(RuntimeError, "external network"):
                    self.inspect([self.row(address)], path)
                self.assertIn(address, path.read_text(encoding="utf-8"))
            with patch.object(smoke, "powershell", return_value=[]):
                with self.assertRaisesRegex(RuntimeError, "calibration"):
                    smoke.audit_finish(10, PureWindowsPath(r"C:\Apps\Amadeus"), 4567, path)

    def test_pre_login_audit_rejects_desktop_certificate_revocation(self):
        with tempfile.TemporaryDirectory() as temp:
            crl_row = self.row("104.18.21.213", port="80")
            with self.assertRaisesRegex(RuntimeError, "external network"):
                self.inspect([crl_row], Path(temp) / "network.json")

    def test_post_login_audit_allows_desktop_updater_and_certificate_revocation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "network.json"
            https_row = self.row("140.82.112.3")
            crl_row = self.row("104.18.21.213", port="80")
            rows = self.inspect([self.row(), https_row, crl_row], path, allow_desktop_updater=True)
            self.assertEqual(len(rows), 3)

    def test_post_login_audit_rejects_other_native_external_connections(self):
        backend = r"\device\harddiskvolume3\Apps\Amadeus\resources\backend\amadeus-backend.exe"
        blocked = [
            self.row("140.82.112.3", port="8080"),
            self.row("104.18.21.213", direction="%%14592", port="80"),
            self.row("140.82.112.3", direction="%%14592"),
            self.row("104.18.21.213", application=backend, port="80"),
            self.row("140.82.112.3", application=backend),
        ]
        with tempfile.TemporaryDirectory() as temp:
            for row in blocked:
                with self.subTest(row=row), self.assertRaisesRegex(RuntimeError, "external network"):
                    self.inspect([row], Path(temp) / "network.json", allow_desktop_updater=True)

    def test_webview2_debug_policy_is_set_for_launch_and_restored(self):
        values = {}

        @contextlib.contextmanager
        def create_key(hive, path, reserved, access):
            self.assertEqual((hive, path), ("HKLM", smoke.WEBVIEW2_POLICY))
            yield "key"

        def query(key, name):
            if name not in values:
                raise FileNotFoundError(name)
            return values[name]

        fake = SimpleNamespace(
            HKEY_LOCAL_MACHINE="HKLM", KEY_QUERY_VALUE=1, KEY_SET_VALUE=2, REG_SZ=1, CreateKeyEx=create_key,
            QueryValueEx=query, SetValueEx=lambda key, name, _, kind, value: values.__setitem__(name, (value, kind)),
            DeleteValue=lambda key, name: values.pop(name))
        with patch.dict(sys.modules, {"winreg": fake}):
            with smoke.webview2_debug_policy("desktop.exe", "--remote-debugging-port=4567"):
                self.assertEqual(values, {"desktop.exe": ("--remote-debugging-port=4567", 1)})
            self.assertEqual(values, {})
            values["desktop.exe"] = ("--keep", 1)
            with self.assertRaises(RuntimeError):
                with smoke.webview2_debug_policy("desktop.exe", "--remote-debugging-port=4567"):
                    raise RuntimeError("launch failed")
            self.assertEqual(values, {"desktop.exe": ("--keep", 1)})

    @unittest.skipUnless(os.name == "nt", "Win32 APIs require Windows")
    def test_native_snapshot_and_window_enumeration(self):
        self.assertIn(os.getpid(), smoke.process_snapshot())
        self.assertEqual(smoke.close_windows(0), 0)


if __name__ == "__main__":
    unittest.main()
