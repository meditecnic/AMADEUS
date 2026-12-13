from app.services.credentials import credential_store
from app.services.model_catalog import ModelUnavailableError, model_catalog
from app.services.provider_runtime import provider_registry
from app.services.turn_pipeline.log import logger
from app.services.turn_pipeline.session_state import SessionState


def _system_prompt_changes_persona(session: "SessionState", incoming) -> bool:
    """Blank or identical prompts are not a persona change.

    The desktop settings save always includes the prompt field. An empty
    value means "unset" (the server already applied the product default at
    auth) and must not cancel an in-flight turn.
    """
    if not isinstance(incoming, str) or not incoming.strip():
        return False
    current = session.base_system_prompt or ""
    return incoming != current


def _runtime_error(data: dict, code: str, message: str) -> dict:
    request_id = data.get("request_id")
    return {
        "type": "session.runtime_error",
        "request_id": request_id if isinstance(request_id, str) else "",
        "code": code,
        "message": message,
    }


async def _set_session_runtime(session: SessionState, data: dict) -> dict:
    from app.services.conversations import conversation_service

    for field in ("request_id", "provider_id", "model", "reasoning_effort"):
        if field != "request_id" and field not in data:
            continue
        value = data.get(field)
        if field == "reasoning_effort" and value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            return _runtime_error(data, "invalid_request", f"{field} 必须是非空字符串。")

    if "worldline" in data:
        expected_worldline = data.get("worldline")
        if expected_worldline not in ("steins_gate", "beta"):
            return _runtime_error(data, "invalid_request", "worldline 必须是有效的世界线。")
        if expected_worldline != session.worldline:
            return _runtime_error(
                data, "runtime_scope_mismatch", "当前会话或世界线已切换，本次模型设置未生效。",
            )

    if "conversation_id" in data:
        expected_conversation_id = data.get("conversation_id")
        if expected_conversation_id is not None:
            if not isinstance(expected_conversation_id, str) or not expected_conversation_id.strip():
                return _runtime_error(
                    data, "invalid_request", "conversation_id 必须是非空字符串或 null。",
                )
            expected_conversation_id = expected_conversation_id.strip()
        if expected_conversation_id != session.conversation_id:
            return _runtime_error(
                data, "runtime_scope_mismatch", "当前会话或世界线已切换，本次模型设置未生效。",
            )

    if data.get("read_only") is True:
        return {
            "type": "session.runtime_updated",
            "request_id": data["request_id"],
            "provider_id": session.provider_id,
            "model": session.model,
            "reasoning_effort": session.reasoning_effort,
            "effective": "immediate",
        }

    provider_id = data.get("provider_id", session.provider_id).strip()
    provider_changed = provider_id != session.provider_id
    running = session.turn_queue.active() is not None
    if running and provider_changed:
        return _runtime_error(data, "provider_busy", "请等当前回复结束后再切换供应商。")

    model = data.get("model", None if provider_changed else session.model)
    try:
        provider = provider_registry.snapshot(provider_id, model.strip() if model is not None else None)
    except KeyError:
        return _runtime_error(data, "unknown_provider", "请求的模型供应商不存在。")
    except ModelUnavailableError:
        return _runtime_error(data, "model_unavailable", "请求的模型当前不可用。")

    effort = data.get("reasoning_effort", session.reasoning_effort)
    effective_effort = model_catalog.normalize_control(
        provider.provider_id,
        provider.model_id,
        effort.strip() if isinstance(effort, str) else effort,
        getattr(provider.adapter, "base_url", None),
    )
    try:
        api_key = credential_store.get(provider.provider_id)
        if provider.credential_required and not api_key:
            return _runtime_error(data, "missing_credential", "请先在设置中保存供应商凭据。")
        if session.conversation_id is not None and ("provider_id" in data or "model" in data):
            await conversation_service.update(
                session.conversation_id,
                session.session_id,
                session.worldline,
                {"provider_id": provider.provider_id, "model_id": provider.model_id},
            )
    except Exception as exc:
        logger.warning("[Runtime] could not update session %s (%s)", session.session_id, type(exc).__name__)
        return _runtime_error(data, "runtime_update_failed", "无法更新会话设置，请稍后再试。")

    session._set_provider_credentials(provider.provider_id, api_key or "")
    session.model = provider.model_id
    session._set_reasoning_effort(effective_effort)
    return {
        "type": "session.runtime_updated",
        "request_id": data["request_id"],
        "provider_id": provider.provider_id,
        "model": provider.model_id,
        "reasoning_effort": effective_effort,
        "effective": "next_turn" if running else "immediate",
    }


def _switch_reasoning_effort(session: SessionState, data: dict) -> str | None:
    try:
        provider = provider_registry.snapshot(session.provider_id, session.model, allow_unavailable=True)
    except KeyError:
        provider = None
    effective_effort = model_catalog.normalize_control(
        session.provider_id,
        session.model,
        data.get("reasoning_effort", session.reasoning_effort),
        getattr(getattr(provider, "adapter", None), "base_url", None),
    )
    if "reasoning_effort" in data:
        session.reasoning_effort = effective_effort
    return effective_effort
