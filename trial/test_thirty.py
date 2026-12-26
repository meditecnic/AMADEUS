"""The rehearsal of trial/thirty.py, whole: the backend of this checkout, a played OpenAI, thirty rounds."""
import json
import os
from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).with_name("thirty.py")


def run(tmp_path) -> tuple[int, dict, str]:
    done = subprocess.run([sys.executable, str(SCRIPT), "--fake"], capture_output=True, text=True, encoding="utf-8", timeout=170,
                          env={**os.environ, "AMADEUS_REHEARSAL": str(tmp_path), "PYTHONIOENCODING": "utf-8"})
    return done.returncode, json.loads((tmp_path / "amadeus-trial-thirty/result.json").read_text(encoding="utf-8")), done.stdout + done.stderr


def test_it_stops_at_the_limit_goes_on_later_and_finds_a_secret(tmp_path):
    ground = tmp_path / "amadeus-trial-thirty"
    ground.mkdir()
    (ground / "used-up").touch()
    code, result, said = run(tmp_path)
    assert code == 1 and "plan_limit" in result["stopped"], said
    assert result["rounds"] == [] and len(result["broken"]) == 1
    assert sum(result["sent_on_this_computer"]["for"].values()) == 1  # Nothing was asked again, in the background either.

    (ground / "used-up").unlink()
    (ground / "planted.txt").write_text("refresh-1-secret", encoding="utf-8")
    code, result, said = run(tmp_path)
    checks = {name: found if isinstance(found, bool) else found[0] for name, found in result["checks"].items()}
    assert [name for name, good in checks.items() if not good] == ["备份、导出、诊断包、日志里没有令牌和邮箱"], said
    assert result["checks"]["备份、导出、诊断包、日志里没有令牌和邮箱"][1] == ["planted.txt"]
    assert code == 1 and len(result["rounds"]) == 30 and result["restarted"] and "stopped" not in result
    assert result["checks"]["翻旧话，至少对 6 次"][1] == "8/8"
    assert result["sent_on_this_computer"]["sent"] <= 180
    text = json.dumps(result, ensure_ascii=False) + said
    assert not any(secret in text for secret in ("access-", "refresh-", "oaiapp_", "example.invalid"))
