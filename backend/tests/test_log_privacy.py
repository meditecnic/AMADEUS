import logging

from pipeline_patch import patch_pipeline
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.security.log_privacy import configure_logging
from app.services.turn_pipeline.session_state import SessionState


class _SequencedStreamProvider:
    def __init__(self, outputs: list[str]):
        self.outputs = outputs
        self.call_count = 0

    async def get_chat_stream(self, **kwargs):
        self.call_count += 1
        output = self.outputs[min(self.call_count - 1, len(self.outputs) - 1)]
        midpoint = max(1, len(output) // 2)
        yield {"content": output[:midpoint], "tool_calls": None}
        yield {"content": output[midpoint:], "tool_calls": None}

    async def translate_to_zh(self, text, api_key=None):
        return f"译:{text}"

    async def compress_history(self, history, api_key=None, old_summary=""):
        return old_summary


def test_server_tracebacks_and_client_urls_do_not_reach_logs(caplog):
    caplog.set_level(logging.DEBUG)
    configure_logging()
    logger = logging.getLogger("uvicorn.error")
    secret = "private-216-error-content"
    try:
        raise ValueError(secret)
    except ValueError:
        logger.exception("Exception in ASGI application")
    logger.error("Traceback\n" + secret)
    logging.getLogger("httpx").info("POST https://example.invalid/" + secret)
    logging.getLogger("aiosqlite").debug("SQL parameter %s", secret)
    assert secret not in caplog.text
    assert "ValueError" in caplog.text and "startup" in caplog.text


async def test_rejected_model_response_and_memory_body_are_not_logged(monkeypatch, capsys, caplog):
    caplog.set_level("DEBUG", logger="app.routers.chat_ws")
    private = "The weather in my private diary is warm today."
    memory = "private-memory-body-216"
    provider = _SequencedStreamProvider([private, "今日は暖かいわね。"])
    session = SessionState("log-privacy-rejected-output")
    session.api_key = "test-216-fake-key"
    patch_pipeline(monkeypatch, "deepseek_service", provider)
    await get_clean_text_stream(
        active_history=[{"role": "user", "content": "private-user-body-216"}],
        memory_summary=memory, session=session,
    )
    captured = capsys.readouterr()
    output = captured.out + captured.err + caplog.text
    assert "high-confidence foreign" in output
    for value in (private, private[:30], memory, session.api_key, "private-user-body-216"):
        assert value not in output
