"""AMADEUS identification for outbound model HTTP requests."""
import os
import hashlib
import hmac
import secrets
from urllib.parse import urlsplit


def _session_header(base_url: str) -> str | None:
    target = urlsplit(base_url)
    path = target.path.rstrip("/") + "/"
    if target.hostname == "opencode.ai" and path.startswith("/inference/go/"):
        return "x-opencode-session"
    if target.hostname == "api.commandcode.ai" and path.startswith("/provider/"):
        return "CommandCode-Session-Id"
    return None


def _session_id() -> str:
    from app.services.model_usage import current_conversation_id
    conversation = current_conversation_id()
    if not conversation:
        return secrets.token_hex(32)
    from app.db import get_data_root
    salt_path = get_data_root() / "model-session.salt"
    salt_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with salt_path.open("xb") as handle:
            handle.write(secrets.token_bytes(32))
    except FileExistsError:
        pass
    return hmac.new(salt_path.read_bytes(), conversation.encode("utf-8"), hashlib.sha256).hexdigest()


def model_headers(base_url: str = "") -> dict[str, str]:
    headers = {"User-Agent": f"AMADEUS/{os.environ.get('AMADEUS_APP_VERSION') or 'dev'}"}
    if session_header := _session_header(base_url):
        headers[session_header] = _session_id()
    return headers
