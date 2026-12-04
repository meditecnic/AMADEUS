"""Build-time list of files earlier releases installed that this installer does not."""
from pathlib import Path
import contextlib
import io
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stale_files  # noqa: E402

NSI = r'''!define MAINBINARYNAME "desktop"
Section Install
  File "${MAINBINARYSRCPATH}"
  CreateDirectory "$INSTDIR\backend\_internal"
    File /a "/oname=backend\amadeus-backend.exe" "C:\build\backend\amadeus-backend.exe"
    File /a "/oname=backend\_internal\Python314.DLL" "C:\build\backend\_internal\python314.dll"
    File /a "/oname=licenses\a$$b.txt" "C:\build\licenses\a$$b.txt"
  File "/oname=$TEMP\MicrosoftEdgeWebview2Setup.exe" "${WEBVIEW2BOOTSTRAPPERPATH}"
SectionEnd
'''


def manifest(directory: Path, *lines: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "v0.0.1.txt").write_text("\n".join(["# header", "", *lines, ""]), encoding="utf-8")
    return directory


class StaleFilesTests(unittest.TestCase):
    def test_v010_list_is_the_published_installation(self):
        text = (stale_files.MANIFESTS / "v0.1.0.txt").read_text(encoding="utf-8")
        lines = [line for line in text.splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(lines), 798)
        self.assertEqual(lines, sorted(set(lines)))
        released = stale_files.released_files()
        self.assertEqual(len(released), 798)
        for name in ("desktop.exe", "uninstall.exe", "backend/amadeus-backend.exe", "backend/_internal/python311.dll",
                     "backend/_internal/curl_cffi/_wrapper.pyd", "backend/THIRD_PARTY_LICENSES/curl_cffi-0.15.0.zip"):
            self.assertIn(name.casefold(), released)
        self.assertEqual({name.split("/", 1)[0] for name in released.values()},
                         {"desktop.exe", "uninstall.exe", "backend", "licenses"})

    def test_list_entries_must_be_plain_relative_paths(self):
        for bad in ("/backend/a.dll", "C:/a.dll", "backend\\a.dll", "backend/../a.dll", "./a.dll", "backend//a.dll",
                    "backend/", "backend/*.dll", "backend/a?.dll", 'backend/"a.dll', "backend/a`b.dll"):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as temp:
                with self.assertRaisesRegex(ValueError, "not a plain relative path"):
                    stale_files.released_files(manifest(Path(temp), bad))

    def test_installed_files_come_from_the_compiled_script(self):
        installed = stale_files.installed_files(NSI)
        self.assertEqual(set(installed.values()), {
            "desktop.exe", "uninstall.exe", "backend/amadeus-backend.exe", "backend/_internal/Python314.DLL",
            "licenses/a$b.txt"})
        self.assertIn("backend/_internal/python314.dll", installed)
        with self.assertRaisesRegex(ValueError, "MAINBINARYNAME and Section Install"):
            stale_files.installed_files(NSI.replace("!define MAINBINARYNAME", "; "))
        with self.assertRaisesRegex(ValueError, "MAINBINARYNAME and Section Install"):
            stale_files.installed_files(NSI.replace("Section Install", "Section Other"))
        with self.assertRaisesRegex(ValueError, "no File /a /oname resources"):
            stale_files.installed_files(NSI.replace('    File /a "/oname=', '    ; '))

    def test_any_file_line_in_another_form_stops_the_build(self):
        for changed in ('    File /a /oname=backend\\x.dll "C:\\x.dll"\n', '    File "/oname=backend\\x.dll" "C:\\x.dll"\n',
                        '    File /r "C:\\build\\licenses"\n', '  File /a "/oname=licenses\\a$\\`b" "C:\\b"\n'):
            with self.subTest(changed=changed):
                with self.assertRaisesRegex(ValueError, "unknown form|not a plain relative path"):
                    stale_files.installed_files(NSI.replace("SectionEnd", changed + "SectionEnd"))

    def test_only_files_this_installer_does_not_install_are_listed(self):
        with tempfile.TemporaryDirectory() as temp:
            released = stale_files.released_files(manifest(
                Path(temp), "desktop.exe", "uninstall.exe", "backend/amadeus-backend.exe",
                "backend/_internal/python314.dll", "backend/_internal/python311.dll",
                "backend/_internal/curl_cffi/_wrapper.pyd", "licenses/a$b.txt", "licenses/old/LICENSE"))
        stale = stale_files.stale_files(released, stale_files.installed_files(NSI))
        self.assertEqual(stale, ["backend/_internal/curl_cffi/_wrapper.pyd", "backend/_internal/python311.dll",
                                 "licenses/old/LICENSE"])

    def test_render_deletes_listed_files_then_empty_directories_deepest_first(self):
        rendered = stale_files.render(["backend/_internal/curl_cffi/_wrapper.pyd", "backend/x$y.dll",
                                       "licenses/old/LICENSE"])
        self.assertEqual(rendered.splitlines(), [
            "!macro AMADEUS_STALE_FILES",
            '  !insertmacro AMADEUS_DELETE_STALE_FILE "backend\\_internal\\curl_cffi\\_wrapper.pyd"',
            '  !insertmacro AMADEUS_DELETE_STALE_FILE "backend\\x$$y.dll"',
            '  !insertmacro AMADEUS_DELETE_STALE_FILE "licenses\\old\\LICENSE"',
            '  RMDir "$INSTDIR\\backend\\_internal\\curl_cffi"',
            '  RMDir "$INSTDIR\\backend\\_internal"',
            '  RMDir "$INSTDIR\\licenses\\old"',
            '  RMDir "$INSTDIR\\backend"',
            '  RMDir "$INSTDIR\\licenses"',
            "  ClearErrors",
            "!macroend",
        ])
        self.assertEqual(stale_files.render([]), "!macro AMADEUS_STALE_FILES\n  ClearErrors\n!macroend\n")

    def test_main_writes_the_fragment_for_the_script_in_the_working_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            nsi, output = Path(temp) / "installer.nsi", Path(temp) / "stale.nsh"
            nsi.write_text("\ufeff" + NSI.replace("Python314.DLL", "python311.dll"), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                stale_files.main([str(nsi), str(output)])
            text = output.read_text(encoding="utf-8")
            exported = (Path(temp) / "installed-files.txt").read_text(encoding="utf-8").splitlines()
        self.assertTrue(exported[0].startswith("# "))
        self.assertEqual(exported[1:], ["backend/_internal/python311.dll", "backend/amadeus-backend.exe",
                                        "desktop.exe", "licenses/a$b.txt", "uninstall.exe"])
        self.assertIn('AMADEUS_DELETE_STALE_FILE "backend\\_internal\\curl_cffi\\_wrapper.pyd"', text)
        self.assertNotIn("python311.dll", text.casefold())
        self.assertNotIn("amadeus-backend.exe", text)
        self.assertNotIn('"desktop.exe"', text)

    def test_release_build_requires_the_previous_release_list(self):
        with contextlib.redirect_stdout(io.StringIO()):
            stale_files.main(["--require-list", "v0.1.0"])
        with self.assertRaises(SystemExit) as missing, contextlib.redirect_stderr(io.StringIO()) as error:
            stale_files.main(["--require-list", "v0.1.1"])
        self.assertEqual(missing.exception.code, 1)
        self.assertIn("installed-files/v0.1.1.txt", error.getvalue())
        for bad in ("v0.1", "../v0.1.0", "0.1.0"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                stale_files.main(["--require-list", bad])


if __name__ == "__main__":
    unittest.main()
