"""PyInstaller collection, byte-checked DLL deduplication and bundle inventory."""
from __future__ import annotations

from collections import defaultdict
import ctypes
from ctypes import wintypes
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import sys
import zipfile


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def verify_frontend_assets(exe: Path, frontend: Path) -> None:
    """Require every frontend file's Tauri asset key in the executable."""
    # tauri-codegen 2.6.3 strips the dist prefix; tauri-utils 2.9.3 AssetKey
    # adds a leading slash and uses forward slashes, including on Windows.
    executable = exe.read_bytes()
    count = 0
    for path in sorted(frontend.rglob("*")):
        if path.is_file():
            key = "/" + path.relative_to(frontend).as_posix()
            if key.encode("utf-8") not in executable:
                raise RuntimeError(f"Frontend asset not embedded in {exe}: {key}")
            count += 1
    print("FRONTEND_EMBEDDED " + json.dumps({"files": count}), flush=True)


BUILD_ENV_NAMES = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "OS",
    "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA", "ALLUSERSPROFILE", "PUBLIC",
    "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432",
    "CARGO_HOME", "RUSTUP_HOME", "RUSTUP_TOOLCHAIN",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO",
    "NODE_EXTRA_CA_CERTS", "PIP_CERT",
})


def sanitized_build_environment() -> dict[str, str]:
    """Inherit only Windows/tool paths, proxy settings and public CA trust paths."""
    env = {key: value for key, value in os.environ.items() if key.upper() in BUILD_ENV_NAMES}
    removed = [key for key in os.environ if key.upper() not in BUILD_ENV_NAMES]
    print("BUILD_ENV_REMOVED " + json.dumps(sorted(removed)), flush=True)
    return env


def collect_inputs(config: dict) -> tuple[list, list, list, list]:
    from PyInstaller.utils.hooks import collect_all

    repo = Path(config["repo"])
    datas = [(str(repo / "backend" / relative), str(Path(relative).parent))
             for relative in config["app_files"]]
    datas.append((config["hf_cache"], "hf_cache"))
    binaries = []
    hidden = [
        "compression.zstd", "model_bundle",
        "uvicorn.logging", "uvicorn.loops.asyncio", "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets.websockets_impl", "uvicorn.lifespan.on",
        "sherpa_onnx.lib._sherpa_onnx",
    ]
    onnxruntime_skip = (
        "onnxruntime.transformers",
        "onnxruntime.quantization",
        "onnxruntime.tools",
        "onnxruntime.datasets",
    )

    def _keep_submodule(name: str) -> bool:
        if ".tests" in name or ".test_" in name:
            return False
        return not any(name == prefix or name.startswith(prefix + ".") for prefix in onnxruntime_skip)

    exclude_datas_by_package = {
        "sherpa_onnx": ["**/*.lib", "include/**", "**/include/**"],
        "onnxruntime": ["datasets/**", "**/datasets/**", "tools/**", "**/tools/**"],
    }
    for package in ("sqlite_vec", "sherpa_onnx", "onnxruntime", "tokenizers"):
        data, binary, imports = collect_all(
            package, include_py_files=False,
            filter_submodules=_keep_submodule,
            exclude_datas=exclude_datas_by_package.get(package),
        )
        datas.extend(data)
        binaries.extend(binary)
        hidden.extend(imports)
    excludes = [
        "pytest", "_pytest", "pytest_asyncio", "pytest_timeout", "ruff",
        "tkinter", "IPython", "notebook", "matplotlib", "pandas", "tensorflow",
        "jax", "flax", "librosa", "numba", "llvmlite", "numpy.tests",
        "pythonwin", "win32ui", "win32uiole",
        # Legacy/unused search & scraping dependencies never invoked by packaged chat.
        "ddgs", "duckduckgo_search", "primp", "lxml", "fake_useragent",
        "bs4", "soupsieve", "tavily", "tiktoken", "regex",
        "brotli", "_brotli", "h2", "hpack", "hyperframe",
        # Frozen mode resolves bundled hf_cache directly without huggingface_hub/requests.
        "huggingface_hub", "hf_xet", "fsspec", "filelock",
        "requests", "urllib3", "charset_normalizer", "yaml", "tqdm",
        # Unused training/conversion/test/build subpackages.
        "onnxruntime.transformers", "onnxruntime.quantization",
        "onnxruntime.tools", "onnxruntime.datasets",
        "numpy.f2py", "numpy.testing",
        "numpy._core._multiarray_tests", "numpy._core._rational_tests",
        "numpy._core._struct_ufunc_tests", "numpy._core._operand_flag_tests",
        "numpy._core._umath_tests",
        "setuptools", "pkg_resources", "pydoc_data", "_pyrepl",
    ]
    return datas, binaries, sorted(set(hidden)), excludes


def record_analysis(analysis, config: dict) -> None:
    """Record ownership evidence before pruning duplicate root DLLs."""
    work = Path(config["work"])
    roots = {
        "venv": Path(sys.prefix).resolve(), "base_python": Path(sys.base_prefix).resolve(),
        "windows": Path(os.environ["SystemRoot"]).resolve(),
    }
    for destination, source, kind in analysis.binaries:
        if kind in {"BINARY", "EXTENSION"}:
            origin = Path(source).resolve(strict=True)
            if not any(origin.is_relative_to(root) for root in roots.values()):
                raise RuntimeError(f"Disallowed binary source: {destination} <- {origin}")
    rows = [list(row) for row in (*analysis.scripts, *analysis.pure, *analysis.binaries, *analysis.datas)]
    write_json(work / "analysis.json", rows)
    libraries = defaultdict(list)
    for row in analysis.binaries:
        destination = Path(row[0]).as_posix()
        if destination.lower().endswith(".dll"):
            libraries[Path(destination).name.lower()].append(row)
    removed = set()
    changes = []
    # These packages configure their own library search directory on import.
    canonical_dirs = ("onnxruntime/capi/", "numpy.libs/", "sherpa_onnx/lib/")
    for group in libraries.values():
        root_copies = [row for row in group if "/" not in Path(row[0]).as_posix()]
        packaged = [row for row in group if Path(row[0]).as_posix().startswith(canonical_dirs)]
        if not root_copies or not packaged:
            continue
        keep = sorted(packaged, key=lambda row: row[0])[0]
        for redundant in root_copies:
            kept_hash = digest(Path(keep[1]))
            removed_hash = digest(Path(redundant[1]))
            if kept_hash != removed_hash:
                print(f"DLL_DIFFERENT kept both: {redundant[0]} / {keep[0]}", flush=True)
                continue
            removed.add(redundant[0])
            change = {"removed": redundant[0], "kept": keep[0], "sha256": kept_hash,
                      "bytes": Path(redundant[1]).stat().st_size}
            changes.append(change)
            print("DLL_DEDUPE " + json.dumps(change), flush=True)
    analysis.binaries = [row for row in analysis.binaries if row[0] not in removed]
    analysis.datas = [row for row in analysis.datas
                      if ".dist-info/licenses/" not in Path(row[0]).as_posix()]
    write_json(work / "dll-deduplication.json", changes)
    non_venv = []
    for destination, source, kind in analysis.binaries:
        origin = Path(source).resolve(strict=True)
        if kind in {"BINARY", "EXTENSION"} and not origin.is_relative_to(roots["venv"]):
            non_venv.append({
                "bundle_path": "_internal/" + Path(destination).as_posix(),
                "source_path": str(origin), "file_version": file_version(origin), "sha256": digest(origin),
            })
    write_json(work / "binary-sources.json", {
        "allowed_roots": {name: str(path) for name, path in roots.items()},
        "non_venv_binaries": sorted(non_venv, key=lambda item: item["bundle_path"]),
    })


def file_version(path: Path) -> str | None:
    version = ctypes.WinDLL("version", use_last_error=True)
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    version.VerQueryValueW.restype = wintypes.BOOL
    size = version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, buffer):
        raise ctypes.WinError(ctypes.get_last_error())
    pointer, length = ctypes.c_void_p(), wintypes.UINT()
    if not version.VerQueryValueW(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)) or length.value < 52:
        return None
    fields = ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD * 13)).contents
    if fields[0] != 0xFEEF04BD:
        raise RuntimeError(f"Invalid version resource: {path}")
    return ".".join(str(part) for part in (fields[2] >> 16, fields[2] & 65535, fields[3] >> 16, fields[3] & 65535))


def license_inventory(dist: Path, rows: list) -> dict:
    """Attribute analyzed source files to wheel RECORDs and copy dist-info licenses."""
    sources = {str(Path(row[1]).resolve()).casefold() for row in rows if row[1]}
    root = dist / "THIRD_PARTY_LICENSES"
    root.mkdir()
    entries = []
    for distribution in sorted(metadata.distributions(), key=lambda item: item.metadata["Name"].lower()):
        files = distribution.files or []
        included = [file for file in files if str(Path(distribution.locate_file(file)).resolve()).casefold() in sources]
        if not included:
            continue
        name, version = distribution.metadata["Name"], distribution.version
        license_files = []
        declared = distribution.metadata.get_all("License-File") or []
        for file in files:
            parts = file.parts
            if not parts or not parts[0].endswith(".dist-info"):
                continue
            relative = Path(*parts[1:])
            lower = relative.as_posix().lower()
            if ("licenses" in relative.parts or relative.name.lower().startswith(("license", "licence", "copying", "notice", "authors"))
                    or relative.as_posix() in declared or lower in {value.lower() for value in declared}):
                origin = Path(distribution.locate_file(file))
                if origin.is_file():
                    license_files.append((relative.as_posix(), origin))
        # ORT's wheel keeps these notices inside the package, outside dist-info.
        if name.lower() == "onnxruntime":
            for relative in ("onnxruntime/LICENSE", "onnxruntime/ThirdPartyNotices.txt"):
                origin = Path(distribution.locate_file(relative))
                if origin.is_file():
                    license_files.append((relative, origin))
        archive_name = None
        if license_files:
            archive_name = f"{name}-{version}.zip"
            with zipfile.ZipFile(root / archive_name, "w", zipfile.ZIP_DEFLATED) as archive:
                for relative, origin in sorted(license_files):
                    info = zipfile.ZipInfo(relative, (1980, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.create_system = 3
                    info.external_attr = 0o100644 << 16
                    archive.writestr(info, origin.read_bytes())
            with zipfile.ZipFile(root / archive_name) as archive:
                for relative, origin in license_files:
                    if hashlib.sha256(archive.read(relative)).hexdigest() != digest(origin):
                        raise RuntimeError(f"license archive mismatch: {name}/{relative}")
        entries.append({
            "name": name, "version": version,
            "license": distribution.metadata.get("License"),
            "license_expression": distribution.metadata.get("License-Expression"),
            "declared_license_files": declared, "archive": archive_name,
            "files": [{"path": relative, "sha256": digest(origin)} for relative, origin in sorted(license_files)],
            "analyzed_files": len(included),
        })
    payload = {"count": len(entries), "packages": entries,
               "without_license_files": [item["name"] for item in entries if not item["files"]]}
    write_json(root / "manifest.json", payload)
    return payload


def finalize(config: dict) -> None:
    work = Path(config["work"])
    dist = work / "dist/amadeus-backend"
    rows = json.loads((work / "analysis.json").read_text(encoding="utf-8"))
    licenses = license_inventory(dist, rows)
    # A model card preserves the bundled model's license and pinned source information.
    model_notice = {
        **config["model"],
        "license": "CC-BY-NC-4.0",
        "license_url": "https://creativecommons.org/licenses/by-nc/4.0/",
        "attribution": "Jina AI, jina-embeddings-v5-text-nano-retrieval; model files redistributed unmodified.",
        "source": "https://huggingface.co/jinaai/jina-embeddings-v5-text-nano-retrieval/tree/" + config["model"]["revision"],
    }
    write_json(dist / "THIRD_PARTY_LICENSES/embedding-model.json", model_notice)
    files = [(path.relative_to(dist).as_posix(), path.stat().st_size)
             for path in dist.rglob("*") if path.is_file()]
    directories = defaultdict(int)
    for relative, size in files:
        for parent in Path(relative).parents:
            if parent != Path("."):
                directories[parent.as_posix()] += size
    dedupe = json.loads((work / "dll-deduplication.json").read_text(encoding="utf-8"))
    dlls = defaultdict(list)
    for path in dist.rglob("*"):
        if path.is_file() and path.suffix.lower() == ".dll":
            dlls[path.name.lower()].append(path)
    duplicate_dlls = []
    for name, paths in sorted(dlls.items()):
        if len(paths) > 1:
            copies = [{"path": path.relative_to(dist).as_posix(), "sha256": digest(path),
                       "bytes": path.stat().st_size} for path in sorted(paths)]
            duplicate_dlls.append({"name": name, "identical": len({item["sha256"] for item in copies}) == 1,
                                   "copies": copies, "action": "retained for package-specific loader paths"})
    write_json(work / "duplicate-dll-audit.json", duplicate_dlls)
    payload = {
        **json.loads((work / "binary-sources.json").read_text(encoding="utf-8")),
        "vc_runtime": json.loads((work / "vc-runtime-audit.json").read_text(encoding="utf-8")),
        "sherpa_imports": json.loads((work / "sherpa-imports.json").read_text(encoding="utf-8")),
        "onnxruntime_imports": json.loads((work / "onnxruntime-imports.json").read_text(encoding="utf-8")),
        "total_bytes": sum(size for _, size in files),
        "embedding_bytes": sum(size for relative, size in files if relative.startswith("_internal/hf_cache/")),
        "largest_20_files": sorted(files, key=lambda item: (-item[1], item[0]))[:20],
        "largest_20_directories": sorted(directories.items(), key=lambda item: (-item[1], item[0]))[:20],
        "deduplicated_bytes": sum(item["bytes"] for item in dedupe), "dll_deduplication": dedupe,
        "retained_duplicate_dlls": duplicate_dlls,
        "license_count": licenses["count"], "without_license_files": licenses["without_license_files"],
        "tools": {name: metadata.version(name) for name in (
            "PyInstaller", "pyinstaller-hooks-contrib", "altgraph", "pefile", "pywin32-ctypes", "packaging", "setuptools",
        )},
    }
    write_json(work / "bundle-inventory.json", payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    finalize(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
