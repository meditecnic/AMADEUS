import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, MagicMock
from pipeline_patch import pipeline_patch
from app.domain.segments import clean_text_for_tts


@pytest_asyncio.fixture(autouse=True)
async def setup_test_db(tmp_path, monkeypatch):
    from app.db import init_db
    from app.services.chat_sessions import sessions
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
async def test_a_bare_stage_direction_is_neither_shown_nor_spoken():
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
    
    mock_tts = MagicMock()
    mock_tts.synthesize_async = AsyncMock(return_value=b"audio")
    
    send_queue = asyncio.Queue()
    
    with pipeline_patch("deepseek_service", mock_ds), \
         pipeline_patch("tts_manager", mock_tts):
        
        # Run processor loop
        await processor_loop(session, "Hello", send_queue, 1)
        
        responses = []
        while not send_queue.empty():
            epoch, payload = await send_queue.get()
            responses.append(payload)
            
        segments = [r["ja"] for r in responses if r.get("type") == "segment.ready"]
        assert segments and "ため息" not in "".join(segments)
        assert [call.args[0] for call in mock_tts.synthesize_async.await_args_list] == segments
