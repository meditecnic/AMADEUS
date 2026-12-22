#!/usr/bin/env python3
"""Keep the backend's type errors from growing.

Runs pyright on backend/app and compares each file's error count with backend/pyright-baseline.json. More errors than
the baseline fails; so do fewer, until the baseline is lowered with --update, so that a gain cannot be lost again.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

PYRIGHT = "pyright@1.1.407"
BACKEND = Path(__file__).resolve().parents[2] / "backend"
BASELINE = BACKEND / "pyright-baseline.json"


def compare(errors: dict[str, int], baseline: dict[str, int]) -> tuple[list[str], list[str]]:
    """Return the files with more errors than the baseline, and those with fewer."""
    files = sorted(set(errors) | set(baseline))
    worse = [name for name in files if errors.get(name, 0) > baseline.get(name, 0)]
    better = [name for name in files if errors.get(name, 0) < baseline.get(name, 0)]
    return worse, better


def run_pyright() -> list[dict]:
    npx = shutil.which("npx")
    if npx is None:
        sys.exit("npx not found: install Node.js")
    done = subprocess.run([npx, "-y", PYRIGHT, "--pythonpath", sys.executable, "--outputjson"], cwd=BACKEND,
                          capture_output=True, text=True, encoding="utf-8")
    if done.returncode not in (0, 1):
        sys.exit(f"pyright failed:\n{done.stdout}\n{done.stderr}")
    report = json.loads(done.stdout)
    if not report["summary"]["filesAnalyzed"]:
        sys.exit("pyright analysed no files")
    return [item for item in report["generalDiagnostics"] if item["severity"] == "error"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="write the current counts to the baseline")
    update = parser.parse_args().update
    found = run_pyright()
    name = lambda item: Path(os.path.relpath(item["file"], BACKEND)).as_posix()  # noqa: E731
    errors = Counter(map(name, found))
    if update:
        BASELINE.write_text(json.dumps(dict(sorted(errors.items())), indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"baseline: {errors.total()} errors in {len(errors)} files")
        return 0
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    worse, better = compare(errors, baseline)
    for file in worse:
        print(f"{file}: {errors[file]} type errors, baseline {baseline.get(file, 0)}")
        for item in found:
            if name(item) == file:
                print(f"  line {item['range']['start']['line'] + 1}: {item['message'].splitlines()[0]}")
    if better and not worse:
        print("Fewer type errors than the baseline in: " + ", ".join(better))
        print("Keep the gain: python .github/scripts/type_ratchet.py --update")
    if worse or better:
        return 1
    print(f"OK: {errors.total()} known type errors, none new.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
