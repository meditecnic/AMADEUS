"""A license inventory that leaves a distributed component without its license text must not verify."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from license_bundle import verify


def inventory(directory: Path, *, bare: bool) -> Path:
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
                "version_mismatches": [], "coverage_gaps": []}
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


if __name__ == "__main__":
    unittest.main()
