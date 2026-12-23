from app.services.turn_pipeline.session_state import SessionState


def test_session_state_default_temperature():
    s = SessionState("temp_test")
    assert s.temperature == 0.75


def test_base_prompt_defines_user_as_okabe():
    from app.security.prompt import SYSTEM_PROMPT_BASE
    p = SYSTEM_PROMPT_BASE
    assert "岡部倫太郎" in p
    assert "鳳凰院凶真" in p
    assert "岡部" in p
    assert "対話相手は岡部倫太郎" in p
