"""Deterministically partition backend pytest files into shards and verify coverage."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

_COLLECTED_RE = re.compile(r"(\d+)\s+tests?\s+collected\b")
_TEST_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+test_", re.MULTILINE)
_SUBPROCESS_MARKERS = ("subprocess.run", "subprocess.Popen", "create_subprocess")
_APP_STARTUP_MARKERS = ("app_client", "isolated_client", "TestClient(", "lifespan(")
_DB_MARKERS = ("init_db", "get_db", "sqlite3.connect", "aiosqlite", "data_startup", "DiagnosticStore", "create_backup")


def _file_profile(file_path: str, test_count: int) -> tuple[int, int]:
    """Return (tier, estimated_cost) using static markers only (no hardcoded filenames).

    Tiers (packed heaviest-first so each shard gets an even share of Windows-expensive files):
    0 = subprocess-spawning tests
    1 = full FastAPI/lifespan startup tests
    2 = SQLite/DB or pure unit tests
    """
    path = Path(file_path)
    if not path.is_file():
        return 2, max(1, test_count)
    source = path.read_text(encoding="utf-8")
    has_subproc = any(marker in source for marker in _SUBPROCESS_MARKERS)
    has_app = any(marker in source for marker in _APP_STARTUP_MARKERS)
    has_db = any(marker in source for marker in _DB_MARKERS)
    if has_subproc:
        return 0, 25 + test_count * 12 + (test_count * 4 if has_app else 0)
    if has_app:
        return 1, 10 + test_count * 6 + (test_count * 2 if has_db else 0)
    if has_db:
        return 2, 5 + test_count * 3
    return 2, 1 + test_count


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

    profiles = {fp: _file_profile(fp, len(nodes)) for fp, nodes in by_file.items()}
    tiers: tuple[list[str], ...] = (
        [fp for fp, (tier, _cost) in profiles.items() if tier == 0],
        [fp for fp, (tier, _cost) in profiles.items() if tier == 1],
        [fp for fp, (tier, _cost) in profiles.items() if tier == 2],
    )

    shard_files: list[list[str]] = [[] for _ in range(total)]
    total_costs: list[int] = [0] * total
    total_counts: list[int] = [0] * total
    for group in tiers:
        tier_costs = [0] * total
        for file_path in sorted(group, key=lambda fp: (-profiles[fp][1], -len(by_file[fp]), fp)):
            target = min(
                range(total),
                key=lambda idx: (total_costs[idx], tier_costs[idx], total_counts[idx], idx),
            )
            shard_files[target].append(file_path)
            cost = profiles[file_path][1]
            count = len(by_file[file_path])
            tier_costs[target] += cost
            total_costs[target] += cost
            total_counts[target] += count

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


def _extract_flag(args: list[str], flag: str) -> tuple[str | None, list[str]]:
    """Extract the last value of `--flag VALUE` or `--flag=VALUE` and return remaining args."""
    value: str | None = None
    remaining: list[str] = []
    prefix = f"{flag}="
    idx = 0
    while idx < len(args):
        token = args[idx]
        if token == flag and idx + 1 < len(args):
            value = args[idx + 1]
            idx += 2
            continue
        if token.startswith(prefix):
            value = token[len(prefix) :]
            idx += 1
            continue
        remaining.append(token)
        idx += 1
    return value, remaining


def _estimate_test_count(file_path: str) -> int:
    path = Path(file_path)
    if not path.is_file():
        return 1
    source = path.read_text(encoding="utf-8")
    return max(1, len(_TEST_DEF_RE.findall(source)))


def _split_files_for_workers(files: list[str], workers: int) -> list[list[str]]:
    """Deterministically pack one shard's files across `workers` local processes."""
    worker_count = max(1, min(workers, len(files)))
    if worker_count == 1:
        return [list(files)]

    profiles = {fp: _file_profile(fp, _estimate_test_count(fp)) for fp in files}
    buckets: list[list[str]] = [[] for _ in range(worker_count)]
    bucket_costs = [0] * worker_count
    bucket_counts = [0] * worker_count

    for fp in sorted(files, key=lambda item: (profiles[item][0], -profiles[item][1], item)):
        target = min(range(worker_count), key=lambda idx: (bucket_costs[idx], bucket_counts[idx], idx))
        buckets[target].append(fp)
        bucket_costs[target] += profiles[fp][1]
        bucket_counts[target] += 1

    non_empty = [sorted(bucket) for bucket in buckets if bucket]
    flat = [fp for bucket in non_empty for fp in bucket]
    if len(flat) != len(files) or set(flat) != set(files):
        raise RuntimeError("Worker file split is not an exact disjoint cover of shard files.")
    return non_empty


def _merge_junit_xml(worker_paths: list[Path], output_path: Path, wall_seconds: float) -> None:
    """Merge per-worker pytest JUnit XMLs into one `<testsuites>` document with wall time."""
    merged_root = ET.Element("testsuites", {"time": f"{wall_seconds:.3f}"})
    for path in worker_paths:
        if not path.is_file():
            continue
        root = ET.parse(path).getroot()
        if root.tag == "testsuite":
            merged_root.append(root)
        elif root.tag == "testsuites":
            for child in list(root):
                if child.tag == "testsuite":
                    merged_root.append(child)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(merged_root).write(output_path, encoding="utf-8", xml_declaration=True)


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

    workers = max(1, int(args.workers))
    if workers == 1 or len(files) <= 1:
        cmd = [sys.executable, "-m", "pytest", *pytest_args, *files]
        result = subprocess.run(cmd, check=False)
        return result.returncode

    basetemp_raw, cleaned_args = _extract_flag(pytest_args, "--basetemp")
    if basetemp_raw:
        Path(basetemp_raw).mkdir(parents=True, exist_ok=True)
    junit_raw, cleaned_args = _extract_flag(cleaned_args, "--junitxml")
    buckets = _split_files_for_workers(files, workers)
    junit_target = Path(junit_raw) if junit_raw else None
    worker_junits: list[Path] = []
    if junit_target is not None:
        junit_target.parent.mkdir(parents=True, exist_ok=True)
        for idx in range(len(buckets)):
            worker_junits.append(
                junit_target.with_name(f"{junit_target.stem}.w{idx + 1}{junit_target.suffix}")
            )

    def _run_worker(idx: int, bucket: list[str]) -> tuple[int, int, float, str, str]:
        worker_args = list(cleaned_args)
        if basetemp_raw:
            worker_args.extend(["--basetemp", str(Path(basetemp_raw) / f"w{idx + 1}")])
        if junit_target is not None:
            worker_args.extend(["--junitxml", str(worker_junits[idx])])
        cmd = [sys.executable, "-m", "pytest", *worker_args, *bucket]
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        started = time.monotonic()
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
        return idx, completed.returncode, time.monotonic() - started, completed.stdout, completed.stderr

    wall_start = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=len(buckets)) as pool:
            futures = [pool.submit(_run_worker, idx, bucket) for idx, bucket in enumerate(buckets)]
            results = [future.result() for future in futures]
        wall_elapsed = time.monotonic() - wall_start

        for idx, rc, elapsed, stdout, stderr in sorted(results, key=lambda item: item[0]):
            print(
                f"=== shard worker {idx + 1}/{len(buckets)} "
                f"({len(buckets[idx])} files, exit={rc}, {elapsed:.2f}s) ==="
            )
            if stdout:
                sys.stdout.write(stdout)
                if not stdout.endswith("\n"):
                    sys.stdout.write("\n")
            if stderr:
                sys.stderr.write(stderr)
                if not stderr.endswith("\n"):
                    sys.stderr.write("\n")

        if junit_target is not None:
            _merge_junit_xml(worker_junits, junit_target, wall_elapsed)

        _publish(
            [
                f"::notice title=backend shard run::"
                f"workers={len(buckets)} · files={len(files)} · wall={wall_elapsed:.2f}s"
            ]
        )

        non_zero = [rc for _, rc, _, _, _ in results if rc != 0]
        if non_zero:
            for code in non_zero:
                if code != 5:
                    return code
            return non_zero[0]
        return 0
    finally:
        for path in worker_junits:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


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
    run_parser.add_argument("--workers", type=int, default=1)
    run_parser.add_argument("pytest_args", nargs=argparse.REMAINDER)

    args = parser.parse_args()
    if args.command == "plan":
        return cmd_plan(args)
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
