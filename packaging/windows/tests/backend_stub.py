"""A stand-in for the frozen backend that the compiled installer hooks call to unpack the model."""
from pathlib import Path
import subprocess


def write_backend_stub(makensis: Path, install_dir: Path, *, exit_code: int = 0) -> Path:
    backend = install_dir / "backend"
    backend.mkdir(parents=True, exist_ok=True)
    source = backend / "stub.nsi"
    target = backend / "amadeus-backend.exe"
    source.write_text(
        f"""Unicode true
Name "stub"
OutFile "{target}"
RequestExecutionLevel user
SilentInstall silent
Section
  SetErrorLevel {exit_code}
SectionEnd
""",
        encoding="utf-8",
    )
    subprocess.run([str(makensis), str(source)], check=True, capture_output=True, timeout=60)
    source.unlink()
    return target
