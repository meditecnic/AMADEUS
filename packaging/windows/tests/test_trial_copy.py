"""A trial copy runs next to the real app: other data, other keys. Its smoke test covers the data directory."""
import json
import os
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "backend"))

TRIALS = [json.loads((REPO / "trial" / f"{name}.json").read_text(encoding="utf-8")) for name in ("her", "table", "live")]


def test_every_trial_copy_has_its_own_identity():
    real = json.loads((REPO / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    for key in ("identifier", "productName"):
        names = [real[key], *(trial[key] for trial in TRIALS)]
        assert len(set(names)) == len(names) == 4
    assert all(trial["identifier"].startswith("com.amadeus.trial.") for trial in TRIALS)


def test_the_branch_names_a_trial_copy_that_exists():
    assert (REPO / "trial" / f"{(REPO / 'trial/which').read_text(encoding='utf-8').strip()}.json").is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows Credential Manager")
def test_a_trial_copy_cannot_read_change_or_delete_a_key_of_the_real_app(monkeypatch):
    from app.services.credentials import WindowsCredentialStore

    store, provider = WindowsCredentialStore(), "trial-copy-check"
    monkeypatch.delenv("AMADEUS_TRIAL", raising=False)
    store.set(provider, "of-the-real-app")
    try:
        monkeypatch.setenv("AMADEUS_TRIAL", "her")
        assert store.get(provider) is None
        store.set(provider, "of-the-trial-copy")
        monkeypatch.delenv("AMADEUS_TRIAL")
        assert store.get(provider) == "of-the-real-app"
        monkeypatch.setenv("AMADEUS_TRIAL", "her")
        store.delete(provider)
        monkeypatch.delenv("AMADEUS_TRIAL")
        assert store.get(provider) == "of-the-real-app"
    finally:
        store.delete(provider)
