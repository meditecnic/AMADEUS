"""How many requests this computer has made on the ChatGPT plan, by purpose. The limit is in the backend, not here."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services.trial_requests import limit, take  # noqa: E402

now = take(0)
print(f"{now['sent']} of {limit()} requests:", ", ".join(f"{name} {n}" for name, n in now["for"].items()) or "none")
