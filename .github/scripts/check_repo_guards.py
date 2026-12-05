"""Mechanically enforceable repository guards for AMADEUS CI.

Enforces rules previously kept only as prose in AGENTS.md / ops RULES.md:
1. Commit metadata hygiene: official noreply author/committer emails, no personal
   emails, secrets, or session links in commit messages or identity fields.
2. Secret & PII scanning: PEM private keys, cloud/provider API keys, personal
   emails, session links, and disallowed local secret filenames (.env, *.pem, etc.)
   across tracked files and PR commit diffs.
3. Media & weight bans: no audio files or ML/voice model weight binaries.
4. Image & provenance policy: images outside assets/screenshots/ must be WebP or PNG
   (icons under desktop/src-tauri/icons/ may also be SVG/ICO/ICNS), <= 500 KB each,
   and every newly added image must be registered in assets/PROVENANCE.md in the
   same commit with complete metadata and a valid non-empty prompt section anchor.
5. Windows compatibility guards:
   - No non-ASCII characters in Python strftime() format strings.
   - No case-insensitive path collisions in tracked files/directories.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import pathlib
import re
import subprocess
import sys
from typing import Iterable

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

MAX_IMAGE_BYTES = 500 * 1024  # 500 KB (512,000 bytes)
ALLOW_SECRET_MARKER = "guard: allow-test-secret"
ZERO_SHA = "0" * 40

# Personal email domains that must never appear in code, docs, or commit metadata.
PERSONAL_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+-]+@(?:"
    r"gmail|googlemail|hotmail|outlook|live|msn|qq|163|126|yeah|foxmail|"
    r"sina|sohu|yahoo|icloud|proton|protonmail|fastmail|yandex|aol|zoho|"
    r"tutanota|tuta"
    r")\.[a-z.]+|"
    r"[A-Za-z0-9._%+-]+@(?:me\.com|mac\.com|pm\.me|hey\.com|mail\.ru)\b",
    re.IGNORECASE,
)

ALLOWED_COMMIT_EMAIL_RE = re.compile(
    r"^(?:[^@\s]+@users\.noreply\.github\.com|noreply@[A-Za-z0-9.-]+\.[A-Za-z]{2,})$",
    re.IGNORECASE,
)

SESSION_LINK_RE = re.compile(
    r"https?://(?:claude\.ai/(?:code|chat)/|chatgpt\.com/(?:c|codex/tasks)/|"
    r"app\.factory\.ai/sessions/)\S+|(?:conversation|antigravity)://\S+",
    re.IGNORECASE,
)

# High-confidence secret patterns that NEVER permit placeholder exemptions.
UNCONDITIONAL_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Private key PEM block", re.compile(r"-{5}BEGIN [A-Z0-9 ]*PRIVATE KEY-{5}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)

# Key-prefix patterns that may have synthetic placeholders in redaction tests.
PREFIXED_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GitHub classic token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}(?![A-Za-z0-9_-])")),
    ("GitHub fine-grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}(?![A-Za-z0-9_-])")),
    ("Google API key (AIza)", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}(?![A-Za-z0-9_-])")),
    ("Google Gemini key (AQ.)", re.compile(r"(?<![A-Za-z0-9_.])AQ\.[A-Za-z0-9._-]{24,}(?![A-Za-z0-9_-])")),
    (
        "API key (sk-)",
        re.compile(r"(?<![A-Za-z0-9_])sk-(?:proj-|ant-api\d+-|or-v1-)?[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
    ),
    ("xAI API key", re.compile(r"(?<![A-Za-z0-9_])xai-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Groq API key", re.compile(r"\bgsk_[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{20,}(?![A-Za-z0-9_-])")),
    ("NVIDIA API key", re.compile(r"(?<![A-Za-z0-9_])nvapi-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Perplexity API key", re.compile(r"(?<![A-Za-z0-9_])pplx-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Tavily API key", re.compile(r"(?<![A-Za-z0-9_])tvly-(?:dev-|prod-)?[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Firecrawl API key", re.compile(r"(?<![A-Za-z0-9_])fc-[0-9a-f]{24,}(?![A-Za-z0-9_-])")),
    ("Together API key", re.compile(r"\btgp_v1_[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Fireworks API key", re.compile(r"\bfw_[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Cerebras API key", re.compile(r"(?<![A-Za-z0-9_])csk-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Vercel AI key", re.compile(r"\bvck_[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
)

# Universal sequential/placeholder signatures (virtually impossible in random keys).
UNIVERSAL_PLACEHOLDER_RE = re.compile(
    r"01234567|12345678|abcdefgh|dummy|placeholder|example|your[_-]?api[_-]?key|redacted",
    re.IGNORECASE,
)

# Additional synthetic words allowed only inside test / probe code.
TEST_ONLY_PLACEHOLDER_RE = re.compile(
    r"fake|sentinel|unconfigured|private-value|should-not-echo|offline|"
    r"non-test-key|super-secret|must-disappear|plaintext|boundary|"
    r"secretkey|secret8k|retry-secret|draft-unsaved|should-reset|"
    r"(?<![a-z])test(?![a-z])|(?<![a-z])sample(?![a-z])",
    re.IGNORECASE,
)

BANNED_SECRET_FILENAMES = frozenset({
    ".env",
    "known_hosts",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "CLAUDE.local.md",
})

ALLOWED_ENV_EXAMPLES = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
})

BANNED_SECRET_EXTENSIONS = frozenset({
    ".pem",
    ".key",
    ".p12",
    ".pfx",
})

BANNED_AUDIO_EXTENSIONS = frozenset({
    ".wav",
    ".mp3",
    ".ogg",
    ".flac",
    ".m4a",
    ".aac",
    ".opus",
    ".wma",
    ".aiff",
    ".aif",
    ".mid",
    ".midi",
})

BANNED_WEIGHT_EXTENSIONS = frozenset({
    ".onnx",
    ".onnx_data",
    ".safetensors",
    ".pt",
    ".pth",
    ".ckpt",
    ".gguf",
    ".pb",
    ".h5",
    ".hdf5",
    ".pkl",
    ".pickle",
    ".joblib",
    ".bin",
})

RASTER_IMAGE_EXTENSIONS = frozenset({
    ".png",
    ".webp",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".avif",
    ".heic",
    ".ico",
    ".icns",
})

GENERATED_ALLOWED_EXTENSIONS = frozenset({".png", ".webp"})
ICON_DIR_PREFIX = "desktop/src-tauri/icons/"
ICON_ALLOWED_EXTENSIONS = frozenset({".png", ".webp", ".svg", ".ico", ".icns"})
SCREENSHOT_DIR_PREFIX = "assets/screenshots/"
PROVENANCE_PATH = "assets/PROVENANCE.md"


def run_git(repo: pathlib.Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def run_git_bytes(repo: pathlib.Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
        capture_output=True,
        check=False,
    )


def _is_test_or_probe_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    lower = norm.lower()
    name = pathlib.PurePosixPath(lower).name
    if "/tests/" in f"/{lower}/" or "/test/" in f"/{lower}/":
        return True
    if name.startswith("test_") or ".test." in name or ".spec." in name:
        return True
    if name.endswith("_probe.py") or "/dev-mock/" in f"/{lower}/":
        return True
    return False


def _rust_test_start_line(text: str) -> int | None:
    for idx, line in enumerate(text.splitlines(), start=1):
        if re.match(r"^\s*#\[cfg\(test\)\]", line):
            return idx
    return None


def _is_synthetic_placeholder(token: str, *, in_test_context: bool) -> bool:
    if UNIVERSAL_PLACEHOLDER_RE.search(token):
        return True
    if in_test_context and TEST_ONLY_PLACEHOLDER_RE.search(token):
        return True
    return False


def scan_text_for_secrets(
    text: str,
    source_label: str,
    *,
    is_test_file: bool = False,
    test_start_line: int | None = None,
    line_numbers: list[int] | None = None,
) -> list[str]:
    errors: list[str] = []
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        lineno = line_numbers[idx] if line_numbers is not None else idx + 1
        in_test = is_test_file or (test_start_line is not None and lineno >= test_start_line)

        if PERSONAL_EMAIL_RE.search(line):
            errors.append(f"{source_label}:{lineno}: matched personal email address")

        if SESSION_LINK_RE.search(line):
            errors.append(f"{source_label}:{lineno}: matched session link")

        for label, pat in UNCONDITIONAL_SECRET_PATTERNS:
            if pat.search(line):
                errors.append(f"{source_label}:{lineno}: matched {label}")

        if ALLOW_SECRET_MARKER in line:
            continue

        for label, pat in PREFIXED_SECRET_PATTERNS:
            for match in pat.finditer(line):
                token = match.group(0)
                if not _is_synthetic_placeholder(token, in_test_context=in_test):
                    masked = token[:8] + "..."
                    errors.append(f"{source_label}:{lineno}: matched {label} ({masked})")
    return errors


def check_commit_email(email: str, role: str, commit_label: str) -> list[str]:
    cleaned = email.strip()
    if not cleaned:
        return [f"{commit_label}: empty {role} email"]
    if PERSONAL_EMAIL_RE.search(cleaned):
        return [f"{commit_label}: personal {role} email '{cleaned}' is disallowed"]
    if not ALLOWED_COMMIT_EMAIL_RE.match(cleaned):
        return [
            f"{commit_label}: {role} email '{cleaned}' must be an official noreply address "
            "(e.g. <id>+<user>@users.noreply.github.com)"
        ]
    return []


def check_file_bans(rel_path: str) -> list[str]:
    norm = rel_path.replace("\\", "/")
    p = pathlib.PurePosixPath(norm)
    name = p.name
    ext = p.suffix.lower()
    errors: list[str] = []

    if name in BANNED_SECRET_FILENAMES or (
        name.startswith(".env.") and name not in ALLOWED_ENV_EXAMPLES
    ):
        errors.append(f"{norm}: disallowed secret/local file")
    if ext in BANNED_SECRET_EXTENSIONS:
        errors.append(f"{norm}: disallowed private-key/certificate extension ({ext})")
    if ext in BANNED_AUDIO_EXTENSIONS:
        errors.append(f"{norm}: disallowed audio file ({ext}); audio belongs only in the external asset pack")
    if ext in BANNED_WEIGHT_EXTENSIONS:
        errors.append(f"{norm}: disallowed model weight/binary extension ({ext})")
    return errors


def _slugify_github_heading(heading: str) -> str:
    """Match GitHub Markdown heading anchor generation for ASCII/Unicode headings."""
    text = heading.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    text = re.sub(r"\s+", "-", text)
    return text


def _expand_provenance_cell(cell: str) -> list[str]:
    """Expand backtick path entries in a PROVENANCE.md File column cell."""
    tokens = re.findall(r"`([^`\r\n]+)`", cell)
    patterns: list[str] = []
    current_dir = ""

    def resolve(tok: str) -> str:
        nonlocal current_dir
        clean = tok.strip().replace("\\", "/")
        if "/" in clean:
            current_dir = clean.rsplit("/", 1)[0]
            return clean
        if current_dir:
            return f"{current_dir}/{clean}"
        return clean

    parts = re.split(r"(`[^`\r\n]+`)", cell)
    i = 0
    while i < len(parts):
        part = parts[i]
        if part.startswith("`") and part.endswith("`"):
            tok = part[1:-1]
            resolved = resolve(tok)
            if (
                i + 2 < len(parts)
                and re.fullmatch(r"\s*(?:…|\.\.\.)\s*", parts[i + 1])
                and parts[i + 2].startswith("`")
                and parts[i + 2].endswith("`")
            ):
                end_tok = parts[i + 2][1:-1]
                end_resolved = resolve(end_tok)
                m1 = re.match(r"^(.*?)(\d+)(\.[^./]+)$", resolved)
                m2 = re.match(r"^(.*?)(\d+)(\.[^./]+)$", end_resolved)
                if m1 and m2 and m1.group(1) == m2.group(1) and m1.group(3) == m2.group(3):
                    start_n = int(m1.group(2))
                    end_n = int(m2.group(2))
                    if 0 <= start_n <= end_n and (end_n - start_n) <= 200:
                        for n in range(start_n, end_n + 1):
                            patterns.append(f"{m1.group(1)}{n}{m1.group(3)}")
                        i += 3
                        continue
            patterns.append(resolved)
        i += 1

    if not patterns and tokens:
        for tok in tokens:
            patterns.append(resolve(tok))
    return patterns


def parse_provenance(text: str) -> tuple[list[str], list[str]]:
    """Parse assets/PROVENANCE.md and return (registered_patterns, validation_errors)."""
    errors: list[str] = []
    lines = text.splitlines()
    # Map heading slug -> whether section has non-empty body lines before the next heading.
    heading_has_body: dict[str, bool] = {}
    current_heading: str | None = None
    for line in lines:
        hm = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if hm:
            current_heading = _slugify_github_heading(hm.group(1))
            heading_has_body.setdefault(current_heading, False)
        elif current_heading is not None and line.strip():
            heading_has_body[current_heading] = True

    registered: list[str] = []
    in_table = False
    for lineno, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if line.startswith("| File |"):
            in_table = True
            continue
        if in_table:
            if not line.startswith("|"):
                in_table = False
                continue
            if re.match(r"^\|[\s:|-]+\|$", line):
                continue
            cols = [c.strip() for c in line.strip("|").split("|")]
            if len(cols) < 5:
                errors.append(f"{PROVENANCE_PATH}:{lineno}: table row must have 5 columns")
                continue
            file_col, generator, date_str, generated_by, prompt_col = cols[:5]
            row_patterns = _expand_provenance_cell(file_col)
            if not row_patterns:
                errors.append(f"{PROVENANCE_PATH}:{lineno}: no backtick file paths in File column")
            registered.extend(row_patterns)
            if not generator:
                errors.append(f"{PROVENANCE_PATH}:{lineno}: missing Generator value")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
                errors.append(f"{PROVENANCE_PATH}:{lineno}: invalid Date '{date_str}' (expected YYYY-MM-DD)")
            if not generated_by:
                errors.append(f"{PROVENANCE_PATH}:{lineno}: missing Generated by value")
            anchor_m = re.search(r"\(#([^)]+)\)", prompt_col)
            if not anchor_m:
                errors.append(f"{PROVENANCE_PATH}:{lineno}: Prompt column must link to a '#section' anchor")
            else:
                anchor = anchor_m.group(1).strip().lower()
                if anchor not in heading_has_body:
                    errors.append(f"{PROVENANCE_PATH}:{lineno}: broken prompt anchor '#{anchor}'")
                elif not heading_has_body[anchor]:
                    errors.append(f"{PROVENANCE_PATH}:{lineno}: prompt section '#{anchor}' is empty")
    if not registered:
        errors.append(f"{PROVENANCE_PATH}: no registered asset entries found in provenance table")
    return registered, errors


def is_registered_in_provenance(rel_path: str, patterns: Iterable[str]) -> bool:
    norm = rel_path.replace("\\", "/")
    return any(fnmatch.fnmatchcase(norm, pat) for pat in patterns)


def _is_checked_image_path(rel_path: str, *, include_public_svg: bool = True) -> bool:
    norm = rel_path.replace("\\", "/")
    ext = pathlib.PurePosixPath(norm).suffix.lower()
    if ext in RASTER_IMAGE_EXTENSIONS:
        return True
    if ext == ".svg" and include_public_svg:
        if norm.startswith(ICON_DIR_PREFIX) or norm.startswith("desktop/public/") or norm.startswith("assets/"):
            return True
    return False


def check_image_file(
    rel_path: str,
    size_bytes: int,
    provenance_patterns: Iterable[str],
    *,
    require_provenance: bool = True,
) -> list[str]:
    norm = rel_path.replace("\\", "/")
    ext = pathlib.PurePosixPath(norm).suffix.lower()
    errors: list[str] = []

    if norm.startswith(SCREENSHOT_DIR_PREFIX):
        if ext not in GENERATED_ALLOWED_EXTENSIONS:
            errors.append(f"{norm}: screenshot must be PNG or WebP (got {ext})")
        return errors

    if norm.startswith(ICON_DIR_PREFIX):
        if ext not in ICON_ALLOWED_EXTENSIONS:
            errors.append(
                f"{norm}: icon asset has disallowed format {ext} (allowed: PNG, WebP, SVG, ICO, ICNS)"
            )
    else:
        if ext not in GENERATED_ALLOWED_EXTENSIONS:
            errors.append(f"{norm}: image must be WebP or PNG (got {ext})")

    if size_bytes > MAX_IMAGE_BYTES:
        errors.append(
            f"{norm}: image size {size_bytes} B exceeds {MAX_IMAGE_BYTES} B (500 KB) limit"
        )

    if require_provenance and not is_registered_in_provenance(norm, provenance_patterns):
        errors.append(f"{norm}: image is not registered in {PROVENANCE_PATH}")

    return errors


def _extract_string_literals(node: ast.AST, scopes: list[dict[str, str]]) -> list[str]:
    """Extract constant string pieces from an AST expression (literal, f-string, +, scoped const)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [
            val.value
            for val in node.values
            if isinstance(val, ast.Constant) and isinstance(val.value, str)
        ]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _extract_string_literals(node.left, scopes) + _extract_string_literals(
            node.right, scopes
        )
    if isinstance(node, ast.Name):
        for scope in reversed(scopes):
            if node.id in scope:
                return [scope[node.id]]
    return []


class _StrftimeAsciiVisitor(ast.NodeVisitor):
    def __init__(self, rel_path: str) -> None:
        self.rel_path = rel_path
        self.scopes: list[dict[str, str]] = [{}]
        self.errors: list[str] = []

    def _visit_scoped(self, node: ast.AST) -> None:
        self.scopes.append({})
        self.generic_visit(node)
        self.scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_scoped(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_scoped(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_scoped(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.scopes[-1][target.id] = node.value.value
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if (
            isinstance(node.target, ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            self.scopes[-1][node.target.id] = node.value.value
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        is_strftime = (
            isinstance(node.func, ast.Attribute) and node.func.attr == "strftime"
        ) or (isinstance(node.func, ast.Name) and node.func.id == "strftime")
        if is_strftime:
            arg_nodes: list[ast.AST] = list(node.args) + [kw.value for kw in node.keywords]
            for arg_node in arg_nodes:
                for piece in _extract_string_literals(arg_node, self.scopes):
                    if not piece.isascii():
                        self.errors.append(
                            f"{self.rel_path}:{node.lineno}: non-ASCII character in strftime() "
                            f"format {piece!r} (breaks Windows CPython locale/CRT)"
                        )
        self.generic_visit(node)


def check_strftime_ascii_source(raw_bytes: bytes, rel_path: str) -> list[str]:
    """Fail if any Python strftime() call passes a format string with non-ASCII characters."""
    try:
        tree = ast.parse(raw_bytes, filename=rel_path)
    except SyntaxError as exc:
        return [f"{rel_path}:{exc.lineno}: syntax error while scanning strftime: {exc.msg}"]
    visitor = _StrftimeAsciiVisitor(rel_path)
    visitor.visit(tree)
    return visitor.errors


def check_case_collisions(paths: Iterable[str]) -> list[str]:
    """Detect files or directories whose paths collide on case-insensitive filesystems (Windows/macOS)."""
    errors: list[str] = []
    seen_files: dict[str, str] = {}
    seen_dirs: dict[str, str] = {}

    for raw in sorted(paths):
        norm = raw.replace("\\", "/")
        key = norm.casefold()
        if key in seen_files and seen_files[key] != norm:
            errors.append(
                f"case-insensitive file collision: '{seen_files[key]}' vs '{norm}'"
            )
        else:
            seen_files[key] = norm

        parts = norm.split("/")
        for depth in range(1, len(parts)):
            dir_path = "/".join(parts[:depth])
            dkey = dir_path.casefold()
            if dkey in seen_dirs and seen_dirs[dkey] != dir_path:
                err = f"case-insensitive directory collision: '{seen_dirs[dkey]}' vs '{dir_path}'"
                if err not in errors:
                    errors.append(err)
            else:
                seen_dirs[dkey] = dir_path

    for fkey, fpath in seen_files.items():
        if fkey in seen_dirs:
            errors.append(
                f"case-insensitive file/directory collision: '{fpath}' vs '{seen_dirs[fkey]}/'"
            )
    return errors


def _parse_added_lines_with_numbers(diff_text: str) -> tuple[list[str], list[int]]:
    added_lines: list[str] = []
    line_numbers: list[int] = []
    current_line = 0
    for line in diff_text.splitlines():
        if line.startswith("@@ "):
            m = re.search(r"\+(\d+)(?:,\d+)?", line)
            if m:
                current_line = int(m.group(1))
        elif line.startswith("+") and not line.startswith("+++ "):
            added_lines.append(line[1:])
            line_numbers.append(current_line)
            current_line += 1
    return added_lines, line_numbers


def check_repo(repo: pathlib.Path) -> list[str]:
    """Run whole-repository invariant checks on the tracked working tree."""
    errors: list[str] = []
    ls_res = run_git(repo, ["ls-files", "-z"])
    if ls_res.returncode != 0:
        return [f"git ls-files failed: {ls_res.stderr.strip()}"]
    tracked = [p for p in ls_res.stdout.split("\x00") if p]

    errors.extend(check_case_collisions(tracked))

    prov_file = repo / PROVENANCE_PATH
    provenance_patterns: list[str] = []
    if prov_file.is_file():
        prov_text = prov_file.read_text(encoding="utf-8")
        provenance_patterns, prov_errors = parse_provenance(prov_text)
        errors.extend(prov_errors)
    else:
        errors.append(f"missing required {PROVENANCE_PATH}")

    for rel in tracked:
        full = repo / rel
        if not full.is_file():
            continue

        errors.extend(check_file_bans(rel))

        if _is_checked_image_path(rel):
            errors.extend(
                check_image_file(rel, full.stat().st_size, provenance_patterns, require_provenance=True)
            )

        raw = full.read_bytes()
        if rel.endswith(".py"):
            errors.extend(check_strftime_ascii_source(raw, rel))

        if b"\x00" in raw[:8192]:
            continue
        text = raw.decode("utf-8", errors="replace")
        is_test = _is_test_or_probe_path(rel)
        rust_test_line = _rust_test_start_line(text) if rel.endswith(".rs") else None
        errors.extend(
            scan_text_for_secrets(
                text,
                rel,
                is_test_file=is_test,
                test_start_line=rust_test_line,
            )
        )

    return errors


def _git_blob_size(repo: pathlib.Path, commit: str, rel_path: str) -> int | None:
    res = run_git(repo, ["cat-file", "-s", f"{commit}:{rel_path}"])
    if res.returncode != 0:
        return None
    try:
        return int(res.stdout.strip())
    except ValueError:
        return None


def _git_show_text(repo: pathlib.Path, commit: str, rel_path: str) -> str | None:
    res = run_git_bytes(repo, ["show", f"{commit}:{rel_path}"])
    if res.returncode != 0:
        return None
    return res.stdout.decode("utf-8", errors="replace")


def check_commit_range(repo: pathlib.Path, rev_range: str) -> list[str]:
    """Inspect every commit in rev_range (e.g. BASE..HEAD) for metadata, secrets, bans, and same-commit provenance."""
    errors: list[str] = []

    all_commits_res = run_git(repo, ["rev-list", rev_range])
    if all_commits_res.returncode != 0:
        return [f"git rev-list {rev_range} failed: {all_commits_res.stderr.strip()}"]
    all_commits = [c for c in all_commits_res.stdout.splitlines() if c.strip()]

    for sha in all_commits:
        short = sha[:8]
        meta_res = run_git(repo, ["show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce%x00%B", sha])
        if meta_res.returncode != 0:
            errors.append(f"commit {short}: failed to read metadata")
            continue
        parts = meta_res.stdout.split("\x00", 4)
        if len(parts) < 5:
            errors.append(f"commit {short}: malformed metadata")
            continue
        an, ae, cn, ce, body = parts
        label = f"commit {short}"
        errors.extend(check_commit_email(ae, "author", label))
        errors.extend(check_commit_email(ce, "committer", label))
        errors.extend(scan_text_for_secrets(f"{an}\n{cn}\n{body}", f"{label} metadata"))

    non_merge_res = run_git(repo, ["rev-list", "--no-merges", rev_range])
    if non_merge_res.returncode != 0:
        return errors + [f"git rev-list --no-merges {rev_range} failed: {non_merge_res.stderr.strip()}"]
    non_merge_commits = [c for c in non_merge_res.stdout.splitlines() if c.strip()]

    for sha in non_merge_commits:
        short = sha[:8]
        dt = run_git(repo, ["diff-tree", "--no-commit-id", "--name-status", "-r", "--root", "-z", sha])
        if dt.returncode != 0:
            errors.append(f"commit {short}: diff-tree failed: {dt.stderr.strip()}")
            continue

        tokens = [t for t in dt.stdout.split("\x00") if t]
        entries: list[tuple[str, str | None, str]] = []
        idx = 0
        while idx < len(tokens):
            status = tokens[idx]
            if status.startswith(("R", "C")) and idx + 2 < len(tokens):
                entries.append((status, tokens[idx + 1], tokens[idx + 2]))
                idx += 3
            elif idx + 1 < len(tokens):
                entries.append((status, None, tokens[idx + 1]))
                idx += 2
            else:
                break

        touched_paths = {new_path for _, _, new_path in entries}
        added_images_requiring_prov: list[str] = []

        prov_patterns_at_commit: list[str] | None = None

        def get_prov_patterns() -> list[str]:
            nonlocal prov_patterns_at_commit
            if prov_patterns_at_commit is not None:
                return prov_patterns_at_commit
            prov_text = _git_show_text(repo, sha, PROVENANCE_PATH)
            if prov_text is None:
                prov_patterns_at_commit = []
                return prov_patterns_at_commit
            pats, prov_errs = parse_provenance(prov_text)
            for pe in prov_errs:
                errors.append(f"commit {short}: {pe}")
            prov_patterns_at_commit = pats
            return prov_patterns_at_commit

        for status, old_path, rel in entries:
            if status.startswith("D"):
                continue

            for err in check_file_bans(rel):
                errors.append(f"commit {short}: {err}")

            if _is_checked_image_path(rel):
                size = _git_blob_size(repo, sha, rel)
                if size is not None:
                    is_screenshot = rel.startswith(SCREENSHOT_DIR_PREFIX)
                    is_new_image = status.startswith(("A", "C")) or (
                        status.startswith("R") and (old_path is None or old_path != rel)
                    )
                    require_prov = is_new_image and not is_screenshot
                    pats = get_prov_patterns() if require_prov else ()
                    for err in check_image_file(
                        rel,
                        size,
                        pats,
                        require_provenance=require_prov,
                    ):
                        errors.append(f"commit {short}: {err}")
                    if require_prov:
                        added_images_requiring_prov.append(rel)

            diff_res = run_git(repo, ["diff-tree", "-p", "-U0", "--no-color", "--root", sha, "--", rel])
            if diff_res.returncode == 0 and diff_res.stdout:
                added_lines, line_numbers = _parse_added_lines_with_numbers(diff_res.stdout)
                if added_lines:
                    is_test = _is_test_or_probe_path(rel)
                    rust_test_line: int | None = None
                    if rel.endswith(".rs"):
                        full_text = _git_show_text(repo, sha, rel)
                        if full_text is not None:
                            rust_test_line = _rust_test_start_line(full_text)
                    errors.extend(
                        scan_text_for_secrets(
                            "\n".join(added_lines),
                            f"commit {short} ({rel})",
                            is_test_file=is_test,
                            test_start_line=rust_test_line,
                            line_numbers=line_numbers,
                        )
                    )

        if added_images_requiring_prov and PROVENANCE_PATH not in touched_paths:
            errors.append(
                f"commit {short}: added/moved image(s) {added_images_requiring_prov} without updating "
                f"{PROVENANCE_PATH} in the same commit"
            )

    return errors


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="AMADEUS repository CI guard checks")
    parser.add_argument("--repo", type=pathlib.Path, default=REPO_ROOT, help="Repository root")
    parser.add_argument(
        "--check-repo",
        action="store_true",
        help="Run whole-repository checks (bans, images/PROVENANCE, secrets, strftime ASCII, case collisions)",
    )
    parser.add_argument(
        "--commit-range",
        help="Git rev-list range (e.g. BASE..HEAD) for commit metadata, diff secrets, and same-commit provenance",
    )
    args = parser.parse_args(argv)

    if not args.check_repo and not args.commit_range:
        parser.print_help()
        return 2

    errors: list[str] = []
    if args.check_repo:
        errors.extend(check_repo(args.repo))

    if args.commit_range:
        rev_range = args.commit_range.strip()
        if rev_range and not rev_range.startswith(f"{ZERO_SHA}.."):
            errors.extend(check_commit_range(args.repo, rev_range))

    if errors:
        for err in errors:
            print(f"ERROR: {err}")
        print(f"FAILED: {len(errors)} guard violation(s) found.")
        return 1

    print("OK: all AMADEUS repository guard checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
