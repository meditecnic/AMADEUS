"""A license inventory that leaves a distributed component without its license text must not verify."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from license_bundle import verify


def inventory(directory: Path, *, bare: bool, mismatches: tuple = (), gaps: tuple = ()) -> Path:
    """A built license directory: one npm package with its LICENSE, and optionally one shipped without any."""
    licenses = directory / "licenses"
    text = licenses / "npm/with-license-1.0.0/LICENSE"
    text.parent.mkdir(parents=True)
    text.write_text("MIT License\n", encoding="utf-8")
    entry = {"path": "licenses/npm/with-license-1.0.0/LICENSE", "sha256": hashlib.sha256(text.read_bytes()).hexdigest()}
    components = [{"category": "npm", "name": "with-license", "version": "1.0.0", "source": {}, "license": "MIT",
                   "installed_paths": ["desktop.exe"], "license_files": [entry]}]
    if bare:
        components.append({"category": "npm", "name": "without-license", "version": "2.0.0", "source": {},
                           "license": "MIT", "installed_paths": ["desktop.exe"], "license_files": []})
    manifest = {"schema_version": 1, "components": components, "files": [entry], "counts": {"npm": len(components)},
                "without_license_files": [{key: row[key] for key in ("category", "name", "version")}
                                          for row in components if not row["license_files"]],
                "version_mismatches": list(mismatches), "coverage_gaps": list(gaps)}
    (licenses / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return licenses


class LicenseVerifyTests(unittest.TestCase):
    def test_complete_inventory_verifies(self):
        with tempfile.TemporaryDirectory() as directory:
            licenses = inventory(Path(directory), bare=False)
            self.assertEqual(verify(Path(directory), licenses)["components_checked"], 1)

    def test_component_without_license_files_fails_and_is_named(self):
        with tempfile.TemporaryDirectory() as directory:
            licenses = inventory(Path(directory), bare=True)
            with self.assertRaisesRegex(RuntimeError, "without-license@2.0.0"):
                verify(Path(directory), licenses)

    def test_summary_line_counts_mismatches_and_gaps(self):
        known = {"name": "fastdom", "installed_version": "1.0.12", "notice_ref": "2d86d20", "reason": "README of 1.0.11"}
        gap = {"category": "copyleft-provenance", "name": "libquadmath", "detail": "kept as a precaution"}
        with tempfile.TemporaryDirectory() as directory:
            licenses = inventory(Path(directory), bare=False, mismatches=(known,), gaps=(gap, gap))
            with redirect_stdout(io.StringIO()) as output:
                verify(Path(directory), licenses)
        summary = json.loads(output.getvalue().removeprefix("LICENSES_OK "))
        self.assertEqual((summary["version_mismatches"], summary["coverage_gaps"]), (1, 2))

    def test_version_drift_fails_and_names_the_component(self):
        drift = {"name": "sqlite-vec", "installed_version": "0.1.10", "notice_version": "0.1.9"}
        with tempfile.TemporaryDirectory() as directory:
            licenses = inventory(Path(directory), bare=False, mismatches=(drift,))
            with self.assertRaisesRegex(RuntimeError, "sqlite-vec installed 0.1.10 notice 0.1.9"):
                verify(Path(directory), licenses)


if __name__ == "__main__":
    unittest.main()
