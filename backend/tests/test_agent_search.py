import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, MagicMock
from pipeline_patch import pipeline_patch
from app.domain.segments import clean_text_for_tts


@pytest_asyncio.fixture(autouse=True)
async def setup_test_db(tmp_path, monkeypatch):
    from app.db import init_db
    from app.routers.chat_ws import sessions
    db_file = tmp_path / "test_amadeus_search.db"
    monkeypatch.setenv("AMADEUS_DB_PATH", str(db_file))
    await init_db()
    yield db_file
    sessions.clear()


def test_clean_text_for_tts():
    # Remove action parentheses
    assert clean_text_for_tts("（ため息をつく）岡部、何言ってるの？") == "岡部、何言ってるの？"
    assert clean_text_for_tts("(sigh) What are you saying?") == "What are you saying?"
    assert clean_text_for_tts("*sigh* Hello") == "Hello"
    assert clean_text_for_tts("[laugh] Yes") == "Yes"
    
    # Pure action text becomes empty
    assert clean_text_for_tts("（ため息）") == ""
    assert clean_text_for_tts("(sigh)") == ""
    assert clean_text_for_tts("[action]") == ""
    assert clean_text_for_tts("*smile*") == ""

@pytest.mark.asyncio
async def test_action_only_tts_degradation():
    from app.services.turn_pipeline.session_state import SessionState
    from app.services.turn_pipeline.processor import processor_loop
    import asyncio
    
    session = SessionState("test_action_degrade")
    session.enable_tts = True
    session.system_prompt = "You are Kurisu."
    session.api_key = "dummy_key"
    
    # We will mock deepseek_service.get_chat_stream to return a pure action sentence
    class MockDeepSeek:
        async def get_chat_stream(self, *args, **kwargs):
            yield {"content": "[EMO:neutral] （ため息をつく）", "tool_calls": None}
            
        async def translate_to_zh(self, text, *args, **kwargs):
            return "（叹气）"
            
    mock_ds = MockDeepSeek()
    
    # Model the current ordered TTS contract and ensure action-only text never
    # enters synthesis.
    mock_tts = MagicMock()
    callback_holder = {}

    def reset_sequence(session_id, callback):
        callback_holder[session_id] = callback

    async def queue_silent(session_id, text, emotion, reason):
        await callback_holder[session_id](
            0,
            {"audio": None, "error": reason, "text": text, "emotion": emotion},
        )
        return 0

    mock_tts.reset_sequence.side_effect = reset_sequence
    mock_tts.queue_silent = AsyncMock(side_effect=queue_silent)
    mock_tts.synthesize_and_queue = AsyncMock()
    mock_tts.gather_pending = AsyncMock()
    
    send_queue = asyncio.Queue()
    
    with pipeline_patch("deepseek_service", mock_ds), \
         pipeline_patch("tts_manager", mock_tts):
        
        # Run processor loop
        await processor_loop(session, "Hello", send_queue, 1)
        
        responses = []
        while not send_queue.empty():
            epoch, payload = await send_queue.get()
            responses.append(payload)
            
        text_chunks = [r for r in responses if r.get("type") == "text_chunk"]
        assert len(text_chunks) == 1
        assert text_chunks[0]["content"] == "（ため息をつく）"
        assert text_chunks[0]["audio_degraded"] is True
        assert text_chunks[0]["degraded_reason"] == "action_only"
        
        # Verify ordered synthesis was never entered because it's action_only.
        mock_tts.synthesize_and_queue.assert_not_awaited()
