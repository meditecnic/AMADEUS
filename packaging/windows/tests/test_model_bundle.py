"""Unit and compiled NSIS tests for chunked shuffle4+zstd model packing and unpacking."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "packaging/windows"))
import model_bundle  # noqa: E402
from backend_stub import write_backend_stub  # noqa: E402


def _find_makensis() -> Path | None:
    found = shutil.which("makensis")
    if found:
        return Path(found)
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cached = Path(local_app) / "tauri/NSIS/makensis.exe"
        if cached.is_file():
            return cached
    return None


class ModelBundleTests(unittest.TestCase):
    def test_roundtrip_multipart_float32_and_non_multiple_of_4(self):
        payload = b"".join(struct.pack("<f", (i % 1024) * 0.00125) for i in range(40000)) + b"\xab\xcd\xef"
        expected_sha = hashlib.sha256(payload).hexdigest()

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            src = root / "model.onnx_data"
            src.write_bytes(payload)
            out_dir = root / "packed"

            meta = model_bundle.pack_model_file(
                src, out_dir, chunk_size=16 * 1024, max_part_bytes=8 * 1024, level=3
            )
            self.assertEqual(meta["raw_bytes"], len(payload))
            self.assertEqual(meta["sha256"], expected_sha)
            self.assertGreater(meta["part_count"], 1)
            self.assertLess(meta["compressed_bytes"], len(payload))

            res = model_bundle.unpack_model_dir(out_dir)
            target = out_dir / model_bundle.MODEL_FILENAME
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_bytes(), payload)
            self.assertEqual(res["sha256"], expected_sha)
            self.assertEqual(list(out_dir.glob("model.amz.*")), [])
            self.assertEqual(list(out_dir.glob("*.amadeus-tmp")), [])

    def test_corrupted_payload_aborts_without_leaving_target_or_tmp(self):
        payload = bytes(range(256)) * 200
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            src = root / "model.onnx_data"
            src.write_bytes(payload)
            out_dir = root / "packed"
            model_bundle.pack_model_file(src, out_dir, chunk_size=16 * 1024, max_part_bytes=64 * 1024, level=3)

            part0 = out_dir / "model.amz.00"
            data = bytearray(part0.read_bytes())
            data[-1] ^= 0xFF
            part0.write_bytes(data)

            with self.assertRaises(Exception):
                model_bundle.unpack_model_dir(out_dir)

            self.assertFalse((out_dir / model_bundle.MODEL_FILENAME).exists())
            self.assertEqual(list(out_dir.glob("*.amadeus-tmp")), [])

    def test_missing_part_raises_before_writing(self):
        payload = os.urandom(40_000)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            src = root / "model.onnx_data"
            src.write_bytes(payload)
            out_dir = root / "packed"
            meta = model_bundle.pack_model_file(src, out_dir, chunk_size=8 * 1024, max_part_bytes=12 * 1024, level=1)
            self.assertGreater(meta["part_count"], 1)
            (out_dir / "model.amz.01").unlink()
            with self.assertRaises(FileNotFoundError):
                model_bundle.unpack_model_dir(out_dir)
            self.assertFalse((out_dir / model_bundle.MODEL_FILENAME).exists())

    def test_stage_nsis_backend_preserves_original_and_packs_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backend = root / "backend"
            onnx_dir = backend / "_internal/hf_cache/models--test/snapshots/rev1/onnx"
            onnx_dir.mkdir(parents=True)
            model_bytes = b"".join(struct.pack("<f", i * 0.5) for i in range(4096))
            (onnx_dir / "model.onnx_data").write_bytes(model_bytes)
            (onnx_dir / "model.onnx").write_bytes(b"onnx-graph")
            (backend / "amadeus-backend.exe").write_bytes(b"exe")

            staged = root / "backend-nsis"
            meta = model_bundle.stage_nsis_backend(backend, staged, chunk_size=4096, max_part_bytes=8192, level=3)
            self.assertEqual(meta["raw_bytes"], len(model_bytes))
            self.assertTrue((onnx_dir / "model.onnx_data").is_file())
            staged_onnx = staged / "_internal/hf_cache/models--test/snapshots/rev1/onnx"
            self.assertFalse((staged_onnx / "model.onnx_data").exists())
            self.assertTrue((staged_onnx / "model.amz.00").is_file())
            self.assertEqual((staged_onnx / "model.onnx").read_bytes(), b"onnx-graph")
            model_bundle.unpack_bundled_model(staged)
            self.assertEqual((staged_onnx / "model.onnx_data").read_bytes(), model_bytes)

    def _staged(self, root: Path, revision: str, model: bytes) -> tuple[Path, Path]:
        backend = root / f"built-{revision}"
        onnx = Path("_internal/hf_cache/models--test/snapshots", revision, "onnx")
        (backend / onnx).mkdir(parents=True)
        (backend / onnx / "model.onnx_data").write_bytes(model)
        staged = root / f"staged-{revision}"
        model_bundle.stage_nsis_backend(backend, staged, chunk_size=4096, max_part_bytes=8192, level=1)
        return staged, staged / onnx

    def test_upgrade_unpacks_the_shipped_snapshot_not_one_left_by_an_older_version(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            installed, old = self._staged(root, "aaa", os.urandom(20_000))
            wanted = os.urandom(20_000)
            shipped, _ = self._staged(root, "bbb", wanted)
            shutil.copytree(shipped, installed, dirs_exist_ok=True)

            model_bundle.unpack_bundled_model(installed)

            new = old.parents[1] / "bbb/onnx"
            self.assertEqual((new / "model.onnx_data").read_bytes(), wanted)
            self.assertFalse((old / "model.onnx_data").exists())

    def test_incomplete_or_foreign_package_is_refused_and_keeps_the_old_model(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            foreign, foreign_onnx = self._staged(root, "other", os.urandom(20_000))
            for case, error in (("first_part", FileNotFoundError), ("receipt", FileNotFoundError), ("foreign", ValueError)):
                with self.subTest(case):
                    installed, onnx = self._staged(root, case, os.urandom(20_000))
                    (onnx / "model.onnx_data").write_bytes(b"old model")
                    if case == "first_part":
                        (onnx / "model.amz.00").unlink()
                    elif case == "receipt":
                        (installed / "model-pack.json").unlink()
                    else:
                        for part in foreign_onnx.glob("model.amz.*"):
                            shutil.copyfile(part, onnx / part.name)
                    with self.assertRaises(error):
                        model_bundle.unpack_bundled_model(installed)
                    self.assertEqual((onnx / "model.onnx_data").read_bytes(), b"old model")

    def test_part_held_open_by_a_scanner_does_not_fail_a_model_already_in_place(self):
        with tempfile.TemporaryDirectory() as temp:
            model = os.urandom(20_000)
            installed, onnx = self._staged(Path(temp), "rev", model)
            held = onnx / "model.amz.01"
            self.assertTrue(held.is_file())
            real_unlink = Path.unlink

            def unlink(path, *args, **kwargs):
                if path == held:
                    raise PermissionError(32, "in use")
                return real_unlink(path, *args, **kwargs)

            with mock.patch.object(Path, "unlink", unlink), mock.patch.object(model_bundle.time, "sleep"):
                result = model_bundle.unpack_bundled_model(installed)

            self.assertEqual((onnx / "model.onnx_data").read_bytes(), model)
            self.assertEqual(result["parts_left"], ["model.amz.01"])
            self.assertEqual([part.name for part in onnx.glob("model.amz.*")], ["model.amz.01"])


@unittest.skipUnless(os.name == "nt" and _find_makensis() is not None, "Requires Windows and makensis.exe")
class NsisModelHookTests(unittest.TestCase):
    def _compile(self, work: Path) -> tuple[Path, Path]:
        makensis = _find_makensis()
        assert makensis is not None
        hooks_path = REPO / "desktop/src-tauri/windows/hooks.nsh"
        identity_root = (work / "localappdata/com.amadeus.nsis.test").resolve()
        install_dir = (work / "inst").resolve()
        out_exe = work / "harness.exe"
        nsi = work / "harness.nsi"
        nsi.write_text(
            f"""Unicode true
!if "none" == "none"
  SetCompress off
!endif
!include MUI2.nsh
!include FileFunc.nsh
!include WordFunc.nsh
!include "StrFunc.nsh"
${{StrCase}}
${{StrLoc}}

!define AMADEUS_IDENTITY_ROOT "{identity_root}"
!include "{hooks_path}"

!define PRODUCTNAME "Amadeus Test"
!define BUNDLEID "com.amadeus.nsis.test"

Var PassiveMode
Var UpdateMode

Name "${{PRODUCTNAME}}"
OutFile "{out_exe}"
RequestExecutionLevel user
InstallDir "{install_dir}"

!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Section Install
  SetOutPath $INSTDIR
  WriteUninstaller "$INSTDIR\\uninstall.exe"
  !insertmacro NSIS_HOOK_POSTINSTALL
  WriteINIStr "$INSTDIR\\finished.ini" "install" "done" "1"
SectionEnd

Section Uninstall
  Delete "$INSTDIR\\finished.ini"
  Delete "$INSTDIR\\backend\\amadeus-backend.exe"
  Delete "$INSTDIR\\uninstall.exe"
  !insertmacro NSIS_HOOK_POSTUNINSTALL
SectionEnd
""",
            encoding="utf-8",
        )
        proc = subprocess.run([str(makensis), str(nsi)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, f"makensis failed:\n{proc.stdout}\n{proc.stderr}")
        return out_exe, install_dir

    def test_install_without_a_working_backend_stops_before_it_reports_success(self):
        for case in ("missing", "unpack_failed", "working"):
            with self.subTest(case), tempfile.TemporaryDirectory() as temp:
                out_exe, install_dir = self._compile(Path(temp))
                if case != "missing":
                    write_backend_stub(_find_makensis(), install_dir, exit_code=int(case == "unpack_failed"))
                result = subprocess.run([str(out_exe), "/S"], timeout=30)
                self.assertEqual(result.returncode == 0, case == "working")
                self.assertEqual((install_dir / "finished.ini").exists(), case == "working")

    def test_compiled_nsis_postuninstall_cleans_unpacked_model_and_empty_dirs(self):
        with tempfile.TemporaryDirectory() as temp:
            out_exe, install_dir = self._compile(Path(temp))
            write_backend_stub(_find_makensis(), install_dir)
            subprocess.run([str(out_exe), "/S"], check=True, timeout=30)
            onnx_dir = install_dir / r"backend\_internal\hf_cache\models--jinaai--test\snapshots\rev1\onnx"
            onnx_dir.mkdir(parents=True)
            (onnx_dir / "model.onnx_data").write_bytes(b"unpacked-weights")
            (onnx_dir / "model.onnx_data.amadeus-tmp").write_bytes(b"stale-tmp")

            subprocess.run([str(install_dir / "uninstall.exe"), "/S"], check=True, timeout=30)
            import time
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and install_dir.exists():
                time.sleep(0.05)
            self.assertFalse(install_dir.exists(), f"install_dir still exists after uninstall: {list(install_dir.rglob('*'))}")


if __name__ == "__main__":
    unittest.main()
