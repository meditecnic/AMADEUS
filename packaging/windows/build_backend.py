"""Build a Windows x64 onedir backend in an isolated CPython 3.14.11 venv."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from bundle_support import sanitized_build_environment

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PYTHON_VERSION = "3.14.11"
VENV_NAME = f"venv-{PYTHON_VERSION}"
TEST_ONLY = {"pytest", "pytest-asyncio", "pytest-timeout", "ruff", "iniconfig", "pluggy", "pygments"}
# Dev/legacy packages never imported in the packaged Windows runtime (all leaf or
# self-contained trees; none are required by any remaining runtime distribution).
FROZEN_UNUSED = {
    "beautifulsoup4", "soupsieve",
    "ddgs", "primp", "lxml", "fake-useragent",
    "brotli", "h2", "hpack", "hyperframe",
    "tavily-python", "tiktoken", "regex",
}
EMBEDDING_CACHE_MODEL = "models--jinaai--jina-embeddings-v5-text-nano-retrieval"
EMBEDDING_REVISION = "ac5d898c8d382b17167c33e5c8af644a3519b47d"
EMBEDDING_FILES = {
    "onnx/model.onnx": "ad8244eea593ae8488cfd821a7d573aa51a350bc817702d6da99f3bccab24f49",
    "onnx/model.onnx_data": "7eeca7c5e63a9047991df400cdd57c3cf05fabc0168700a4ecee42d1eba8093d",
    "tokenizer.json": "98d4a1d32152d6cedf85b5e88f3b205106dca1fe72aaab34e0ac13c238421069",
    "README.md": "9f2433969e7962fffd5cd2bfef18bb319032dc973090d5449628d9bb4d219381",
}
APP_FILES = (
    "characters/amadeus_sg.json", "characters/amadeus_beta.json",
    "characters/persona_bible_v1.json", "characters/model_capability_manifest_v1.json",
    "characters/models-dev-v2.json.gz",
    "characters/tts_pronunciation_lexicon_v1.json", "prompts/kurisu_fewshot.json",
)


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def runtime_lock(source: Path) -> str:
    """Retain the repository's pins, markers and hashes, excluding test/unused blocks."""
    excluded = TEST_ONLY | FROZEN_UNUSED
    blocks = re.split(r"(?=^[a-zA-Z0-9_.-]+==)", source.read_text(encoding="utf-8"), flags=re.M)
    selected = ["# Derived from backend/requirements-dev.lock; test-only and unused distributions excluded.\n"]
    for block in blocks:
        match = re.match(r"([a-zA-Z0-9_.-]+)==", block)
        if match and match[1].lower().replace("_", "-") not in excluded:
            selected.append(block)
    return "".join(selected)


def run(command: list[str], env: dict[str, str], cwd: Path, log: Path) -> None:
    print("RUN " + subprocess.list2cmdline(command), flush=True)
    with log.open("w", encoding="utf-8") as stream:
        result = subprocess.run(command, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        print(log.read_text(encoding="utf-8", errors="replace")[-10000:], flush=True)
        raise RuntimeError(f"command failed ({result.returncode}); see {log}")


def build_environment(work: Path, venv: Path, base_python: Path) -> dict[str, str]:
    env = sanitized_build_environment()
    system = Path(os.environ["SystemRoot"]).resolve()
    env.update({
        "PATH": os.pathsep.join(str(path) for path in (venv / "Scripts", base_python, system / "System32", system)),
        "TEMP": str(work / "tmp"), "TMP": str(work / "tmp"),
        "PIP_CACHE_DIR": str(work / "pip-cache"), "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PYINSTALLER_CONFIG_DIR": str(work / f"pyinstaller-cache-{PYTHON_VERSION}"),
        "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1", "PYTHON_DOTENV_DISABLED": "1",
        "HF_HOME": str(work / "unused-hf-home"), "HF_HUB_OFFLINE": "1",
        "AMADEUS_CREDENTIAL_BACKEND": "memory",
        "AMADEUS_DATA_DIR": str(work / "analysis-data"),
    })
    return env


def embedding_snapshot(cache: Path) -> Path:
    return cache / EMBEDDING_CACHE_MODEL / "snapshots" / EMBEDDING_REVISION


def _embedding_cache_paths() -> tuple[set[Path], set[Path]]:
    snapshot = embedding_snapshot(Path("."))
    files = {snapshot / name for name in EMBEDDING_FILES} | {Path(EMBEDDING_CACHE_MODEL) / "refs/main"}
    directories = {parent for path in files for parent in path.parents if parent != Path(".")}
    return files, directories


def _clean_embedding_cache(cache: Path) -> None:
    """Prune only the staging cache, preserving pinned files for reuse."""
    if cache.is_symlink():
        raise RuntimeError(f"staged embedding cache must not be a symlink: {cache}")
    cache.mkdir(parents=True, exist_ok=True)
    files, directories = _embedding_cache_paths()

    def clean(directory: Path) -> None:
        for path in sorted(directory.iterdir()):
            relative = path.relative_to(cache)
            allowed = relative in (directories if path.is_dir() else files)
            if path.is_symlink() or not path.resolve().is_relative_to(cache.resolve()) or not allowed:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                print(f"Removed staged embedding entry: {path}", flush=True)
            elif path.is_dir():
                clean(path)

    clean(cache)


def validate_embedding_cache(cache: Path) -> None:
    """Reject extra/missing frozen model entries and verify pinned bytes."""
    files, directories = _embedding_cache_paths()
    expected = files | directories
    entries = {path.relative_to(cache): path for path in cache.rglob("*")}
    extra, missing = entries.keys() - expected, expected - entries.keys()
    if extra or missing:
        raise RuntimeError(f"embedding cache layout mismatch: extra={sorted(map(str, extra))}, missing={sorted(map(str, missing))}")
    for relative, path in entries.items():
        if path.is_symlink() or path.is_dir() != (relative in directories):
            raise RuntimeError(f"embedding cache entry type mismatch: {relative}")
    snapshot = embedding_snapshot(cache)
    for name, expected_hash in EMBEDDING_FILES.items():
        if sha256(snapshot / name) != expected_hash:
            raise RuntimeError(f"embedding cache hash mismatch: {snapshot / name}")
    if (cache / EMBEDDING_CACHE_MODEL / "refs/main").read_text(encoding="utf-8") != EMBEDDING_REVISION:
        raise RuntimeError("embedding cache revision mismatch: refs/main")


def embedding_model_card(cache: Path) -> Path:
    card = embedding_snapshot(cache) / "README.md"
    if not card.is_file() or sha256(card) != EMBEDDING_FILES["README.md"]:
        raise RuntimeError(f"embedding model card missing or hash mismatch: {card}")
    return card


def stage_embedding(source: Path, cache: Path) -> list[dict]:
    """Copy only pinned model files; verify the source and each staged copy."""
    _clean_embedding_cache(cache)
    model = cache / EMBEDDING_CACHE_MODEL
    snapshot = embedding_snapshot(cache)
    snapshot.mkdir(parents=True, exist_ok=True)
    model_files = []
    for relative, expected in EMBEDDING_FILES.items():
        if expected is None:
            raise RuntimeError(f"embedding SHA-256 not yet verified: {relative}; complete EMBEDDING_FILES before packaging")
        origin = source / relative
        target = snapshot / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not origin.is_file():
            raise FileNotFoundError(f"missing embedding file: {relative}")
        if sha256(origin) != expected:
            raise RuntimeError(f"embedding source hash mismatch: {relative}")
        if not target.is_file() or sha256(target) != expected:
            shutil.copyfile(origin, target)
        if sha256(target) != expected:
            raise RuntimeError(f"embedding copy mismatch: {relative}")
        model_files.append({"path": relative, "sha256": expected, "bytes": target.stat().st_size})
    (model / "refs").mkdir(exist_ok=True)
    reference = model / "refs/main"
    if not reference.is_file() or reference.read_text(encoding="utf-8") != EMBEDDING_REVISION:
        reference.write_text(EMBEDDING_REVISION, encoding="utf-8")
    return model_files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, default=Path(sys.executable), help=f"CPython {PYTHON_VERSION} x64 used to create the venv")
    parser.add_argument("--work-dir", type=Path, required=True, help="venv, cache, temp, logs and build output")
    parser.add_argument("--venv", type=Path, help=f"defaults to WORK_DIR/{VENV_NAME}")
    parser.add_argument("--embedding-source", type=Path, required=True, help=f"read-only embedding snapshot {EMBEDDING_REVISION}")
    parser.add_argument("--vc-redist", type=Path, required=True, help="Build Tools Redist/MSVC/<version>/x64 directory")
    parser.add_argument("--output", type=Path, default=REPO / "desktop/src-tauri/resources/backend")
    parser.add_argument("--prepare-only", action="store_true", help="install dependencies without freezing")
    parser.add_argument("--clean", action="store_true", help="discard PyInstaller analysis caches")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("build on Windows x64")
    from vc_runtime import redist_inventory
    redist = redist_inventory(args.vc_redist)
    started = time.monotonic()
    work = args.work_dir.resolve()
    output = args.output.resolve()
    venv = (args.venv or work / VENV_NAME).resolve()
    if not venv.is_relative_to(work):
        parser.error("--venv must be inside --work-dir")
    if output.exists() and not args.prepare_only:
        parser.error("--output already exists; preserve it and choose a fresh directory")
    if output.is_relative_to(work) or work.is_relative_to(output):
        parser.error("--output and --work-dir must not contain each other")
    source = args.embedding_source.resolve(strict=True)
    if source.name != EMBEDDING_REVISION:
        parser.error(f"--embedding-source must be the pinned snapshot directory {EMBEDDING_REVISION}")
    for relative, expected in EMBEDDING_FILES.items():
        if expected is None:
            raise RuntimeError(f"embedding SHA-256 not yet verified: {relative}; complete EMBEDDING_FILES before packaging")
        if not (source / relative).is_file():
            parser.error(f"missing embedding file: {relative}")
        if sha256(source / relative) != expected:
            raise RuntimeError(f"embedding source hash mismatch: {relative}")
    work.mkdir(parents=True, exist_ok=True)
    for name in ("tmp", "pip-cache", f"pyinstaller-cache-{PYTHON_VERSION}", "logs"):
        (work / name).mkdir(exist_ok=True)
    check_python = (
        "import sys, sysconfig; "
        f"assert sys.version.split()[0] == {PYTHON_VERSION!r} "
        "and sys.implementation.name == 'cpython' and sysconfig.get_platform() == 'win-amd64' "
        "and not sysconfig.get_config_var('Py_GIL_DISABLED'), "
        f"'CPython {PYTHON_VERSION} x64 with the GIL is required'"
    )
    base_python = Path(subprocess.check_output(
        [str(args.python), "-I", "-c", check_python + "; print(sys.base_prefix)"], text=True, encoding="utf-8",
        env=sanitized_build_environment(),
    ).strip()).resolve(strict=True)
    env = build_environment(work, venv, base_python)
    python = venv / "Scripts/python.exe"
    if not python.exists():
        run([str(args.python), "-m", "venv", str(venv)], env, work, work / "logs/venv.log")
    run([str(python), "-I", "-c", check_python], env, work, work / "logs/python.log")
    lock = work / "requirements-runtime.lock"
    lock.write_text(runtime_lock(REPO / "backend/requirements-dev.lock"), encoding="utf-8")
    for name, requirement in (("build", HERE / "requirements-build.txt"), ("runtime", lock)):
        run([str(python), "-m", "pip", "install", "--only-binary=:all:", "--require-hashes",
             "--report", str(work / f"install-{name}.json"), "-r", str(requirement)],
            env, work, work / f"logs/install-{name}.log")
    run([str(python), "-m", "pip", "check"], env, work, work / "logs/pip-check.log")
    if args.prepare_only:
        print(f"Prepared build venv: {python}", flush=True)
        return 0
    cache = work / "model-stage/hf_cache"
    model_files = stage_embedding(source, cache)
    config = {
        "repo": str(REPO), "work": str(work), "packaging": str(HERE),
        "hf_cache": str(cache), "app_files": APP_FILES,
        "build_path": env["PATH"], "venv": str(venv), "base_python": str(base_python),
        "vc_redist": redist["path"],
        "model": {"id": "jinaai/jina-embeddings-v5-text-nano-retrieval", "revision": EMBEDDING_REVISION, "files": model_files},
        "inputs": {p.relative_to(REPO).as_posix(): sha256(p) for p in (
            REPO / "backend/requirements.txt", REPO / "backend/requirements-dev.lock",
            HERE / "requirements-build.txt", HERE / "backend.spec", *sorted(HERE.glob("*.py")),
        )},
    }
    config_path = work / "build-config.json"
    write_json(config_path, config)
    env["AMADEUS_BUILD_CONFIG"] = str(config_path)
    run([str(python), "-m", "PyInstaller", "--noconfirm", *(["--clean"] if args.clean else []),
         "--distpath", str(work / "dist"), "--workpath", str(work / f"build-{PYTHON_VERSION}"),
         str(HERE / "backend.spec")], env, work, work / "logs/pyinstaller.log")
    dist = work / "dist/amadeus-backend"
    validate_embedding_cache(dist / "_internal/hf_cache")
    run([str(python), str(HERE / "vc_runtime.py"), str(config_path)],
        env, work, work / "logs/vc-runtime.log")
    run([str(python), str(HERE / "bundle_support.py"), str(config_path)],
        env, work, work / "logs/inventory.log")
    shutil.copytree(dist, output)
    write_json(work / "build-result.json", {
        "elapsed_seconds": round(time.monotonic() - started, 3), "output": str(output),
        "python": subprocess.check_output([str(python), "--version"], env=env, text=True, encoding="utf-8").strip(),
        "inputs": config["inputs"],
    })
    print(f"Backend staged at {output}; elapsed={time.monotonic() - started:.3f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
