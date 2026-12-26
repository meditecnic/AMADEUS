"""A trial copy runs next to the real app: other data, other keys. Its smoke test covers the data directory."""
import json
import os
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "backend"))

TRIALS = [json.loads((REPO / "trial" / f"{name}.json").read_text(encoding="utf-8")) for name in ("her", "table", "live", "chatgpt", "whole")]


def test_every_trial_copy_has_its_own_identity():
    real = json.loads((REPO / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    for key in ("identifier", "productName"):
        names = [real[key], *(trial[key] for trial in TRIALS)]
        assert len(set(names)) == len(names) == 6
    assert all(trial["identifier"].startswith("com.amadeus.trial.") for trial in TRIALS)


def test_the_branch_names_a_trial_copy_that_exists():
    assert (REPO / "trial" / f"{(REPO / 'trial/which').read_text(encoding='utf-8').strip()}.json").is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows Credential Manager")
def test_no_copy_can_read_change_or_delete_a_key_of_another(monkeypatch):
    """The real app and every trial copy each write their own key, then each delete it: nobody else's moves."""
    from app.services.credentials import WindowsCredentialStore

    store, provider, copies = WindowsCredentialStore(), "trial-copy-check", (None, "her", "table", "live", "chatgpt")

    def become(copy):
        monkeypatch.setenv("AMADEUS_TRIAL", copy) if copy else monkeypatch.delenv("AMADEUS_TRIAL", raising=False)

    def held():
        found = {}
        for copy in copies:
            become(copy)
            found[copy] = store.get(provider)
        return found

    try:
        for copy in copies:
            become(copy)
            assert store.get(provider) is None
            store.set(provider, f"of-{copy}")
        expected = {copy: f"of-{copy}" for copy in copies}
        assert held() == expected
        for copy in reversed(copies):
            become(copy)
            store.delete(provider)
            expected[copy] = None
            assert held() == expected
    finally:
        for copy in copies:
            become(copy)
            store.delete(provider)
