"""Deterministically partition backend pytest files into shards and verify coverage."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

_COLLECTED_RE = re.compile(r"(\d+)\s+tests?\s+collected\b")
_APP_STARTUP_MARKERS = ("app_client", "isolated_client", "TestClient(", "lifespan(")


def _uses_app_startup(file_path: str) -> bool:
    path = Path(file_path)
    if not path.is_file():
        return False
    source = path.read_text(encoding="utf-8")
    return any(marker in source for marker in _APP_STARTUP_MARKERS)


def _escape(value: str, *, property_value: bool = False) -> str:
    text = str(value).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if property_value:
        text = text.replace(":", "%3A").replace(",", "%2C")
    return text


def _publish(lines: list[str]) -> None:
    for line in lines:
        print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8", newline="\n") as stream:
            stream.write("```text\n" + "\n".join(lines) + "\n```\n")


def collect_nodes(targets: list[str] | None = None) -> list[str]:
    """Run pytest --collect-only and return the exact collected node IDs."""
    cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q", "--disable-warnings"]
    if targets:
        cmd.extend(targets)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    if result.returncode != 0:
        if result.stdout:
            sys.stdout.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)
        raise SystemExit(result.returncode)

    nodes: list[str] = []
    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            if nodes:
                break
            continue
        if "::" in line:
            nodes.append(line)

    matches = _COLLECTED_RE.findall(result.stdout)
    if not matches:
        raise RuntimeError(
            f"Could not find pytest collection summary line.\nstdout tail:\n{result.stdout[-1000:]}"
        )
    reported = int(matches[-1])
    if len(nodes) != reported:
        raise RuntimeError(
            f"Parsed {len(nodes)} node IDs from pytest --collect-only, "
            f"but pytest reported {reported} tests collected."
        )
    if len(set(nodes)) != len(nodes):
        raise RuntimeError("Duplicate node IDs detected in pytest collection output.")
    return nodes


def partition_files(full_nodes: list[str], total: int) -> tuple[list[list[str]], list[list[str]]]:
    """Partition collected files into `total` balanced shards without hardcoding filenames.

    Uses deterministic longest-processing-time (LPT) bin packing by collected test count
    per file (tie-breaking by POSIX path), balancing full-app startup files separately
    from lightweight unit files so heavy TestClient/lifespan load is split evenly. Every
    file stays intact so module-scoped fixtures run only once, and any newly added or
    renamed test file is automatically assigned to exactly one shard.
    """
    if total < 1:
        raise ValueError(f"total shards must be >= 1, got {total}")

    by_file: dict[str, list[str]] = {}
    for node_id in full_nodes:
        file_path = node_id.split("::", 1)[0]
        by_file.setdefault(file_path, []).append(node_id)

    app_files = [fp for fp in by_file if _uses_app_startup(fp)]
    unit_files = [fp for fp in by_file if not _uses_app_startup(fp)]

    shard_files: list[list[str]] = [[] for _ in range(total)]
    total_loads: list[int] = [0] * total
    for group in (app_files, unit_files):
        group_loads = [0] * total
        for file_path in sorted(group, key=lambda fp: (-len(by_file[fp]), fp)):
            target = min(range(total), key=lambda idx: (group_loads[idx], total_loads[idx], idx))
            shard_files[target].append(file_path)
            count = len(by_file[file_path])
            group_loads[target] += count
            total_loads[target] += count

    expected_nodes: list[list[str]] = []
    for files in shard_files:
        files.sort()
        nodes: list[str] = []
        for file_path in files:
            nodes.extend(by_file[file_path])
        expected_nodes.append(nodes)

    all_assigned_files = [f for files in shard_files for f in files]
    if len(all_assigned_files) != len(by_file) or set(all_assigned_files) != set(by_file):
        raise RuntimeError("Shard file partition is not an exact disjoint cover of collected files.")
    return shard_files, expected_nodes


def cmd_plan(args: argparse.Namespace) -> int:
    if not (1 <= args.shard <= args.total):
        raise ValueError(f"--shard must be between 1 and {args.total}, got {args.shard}")

    full_nodes = collect_nodes()
    full_set = set(full_nodes)
    shard_files, expected_nodes = partition_files(full_nodes, args.total)

    verify_all = args.verify_all or (args.verify_first and args.shard == 1)
    indices = list(range(args.total)) if verify_all else [args.shard - 1]

    actual_by_shard: dict[int, list[str]] = {}
    for idx in indices:
        files = shard_files[idx]
        actual = collect_nodes(files) if files else []
        expected = expected_nodes[idx]
        if set(actual) != set(expected) or len(actual) != len(expected):
            missing = sorted(set(expected) - set(actual))[:10]
            extra = sorted(set(actual) - set(expected))[:10]
            raise RuntimeError(
                f"Shard {idx + 1}/{args.total} collection mismatch: "
                f"actual={len(actual)}, expected={len(expected)}, "
                f"missing={missing}, extra={extra}"
            )
        actual_by_shard[idx] = actual

    if verify_all:
        combined: list[str] = []
        for idx in range(args.total):
            combined.extend(actual_by_shard[idx])
        combined_set = set(combined)
        overlap = len(combined) - len(combined_set)
        missing_full = len(full_set - combined_set)
        extra_full = len(combined_set - full_set)
        if overlap or missing_full or extra_full or len(combined) != len(full_nodes):
            raise RuntimeError(
                f"Full shard partition verification failed: sum={len(combined)}, "
                f"full={len(full_nodes)}, overlap={overlap}, "
                f"missing={missing_full}, extra={extra_full}"
            )
        parts = " + ".join(
            f"shard {idx + 1} ({len(actual_by_shard[idx])} tests / {len(shard_files[idx])} files)"
            for idx in range(args.total)
        )
        message = (
            f"verified {parts} = {len(combined)} / {len(full_nodes)} full "
            f"(0 overlap, 0 missing)"
        )
    else:
        idx = args.shard - 1
        message = (
            f"shard {args.shard}/{args.total}: {len(actual_by_shard[idx])} / {len(full_nodes)} tests "
            f"({len(shard_files[idx])} / {sum(len(f) for f in shard_files)} files)"
        )

    selected_files = shard_files[args.shard - 1]
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text("\n".join(selected_files) + "\n", encoding="utf-8", newline="\n")

    title = f"{args.label} shard plan" if args.label else "backend shard plan"
    _publish([f"::notice title={_escape(title, property_value=True)}::{_escape(message)}"])
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    files = [
        line.strip()
        for line in args.files.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not files:
        raise RuntimeError(f"Shard file list is empty: {args.files}")

    pytest_args = list(args.pytest_args)
    if pytest_args and pytest_args[0] == "--":
        pytest_args = pytest_args[1:]

    cmd = [sys.executable, "-m", "pytest", *pytest_args, *files]
    result = subprocess.run(cmd, check=False)
    return result.returncode


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser("plan", help="Compute and verify shard file assignment.")
    plan_parser.add_argument("--shard", required=True, type=int)
    plan_parser.add_argument("--total", required=True, type=int)
    plan_parser.add_argument("--output", type=Path)
    plan_parser.add_argument("--label", default="")
    plan_parser.add_argument("--verify-all", action="store_true")
    plan_parser.add_argument("--verify-first", action="store_true")

    run_parser = subparsers.add_parser("run", help="Run pytest on a planned shard file list.")
    run_parser.add_argument("--files", required=True, type=Path)
    run_parser.add_argument("pytest_args", nargs=argparse.REMAINDER)

    args = parser.parse_args()
    if args.command == "plan":
        return cmd_plan(args)
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
