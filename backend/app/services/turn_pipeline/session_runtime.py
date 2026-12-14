from typing import TYPE_CHECKING

from app import config
from app.services.credentials import credential_store
from app.services.model_catalog import ModelUnavailableError, model_catalog
from app.services.provider_runtime import provider_registry
from app.services.turn_pipeline.log import logger

if TYPE_CHECKING:
    from app.services.turn_pipeline.session_state import ChatSession


def _system_prompt_changes_persona(session, incoming) -> bool:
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


async def foreground_runtime(session: "ChatSession") -> tuple[str, str]:
    """The provider and model of the foreground: the conversation row, or the draft's own."""
    from app.services.conversations import conversation_service

    current = session.current
    if current.mode == "history" and current.conversation_id:
        record = await conversation_service.require_owned(
            current.conversation_id, session.session_id, current.worldline,
        )
        return str(record.get("provider_id") or "deepseek"), str(record.get("model_id") or config.DEEPSEEK_MODEL)
    return current.draft_provider_id or "deepseek", current.draft_model or config.DEEPSEEK_MODEL


def normalize_effort(provider_id: str, model: str, effort) -> str | None:
    try:
        provider = provider_registry.snapshot(provider_id, model, allow_unavailable=True)
    except KeyError:
        provider = None
    return model_catalog.normalize_control(
        provider_id, model, effort.strip() if isinstance(effort, str) else effort,
        getattr(getattr(provider, "adapter", None), "base_url", None),
    )


def queued_effort(session: "ChatSession", worldline: str, conversation_id: str | None, effort) -> None:
    for turn in session.turn_queue.turns(worldline):
        if turn.task is None and turn.conversation_id == conversation_id:
            turn.reasoning_effort = effort


def invalid_runtime_fields(data: dict) -> dict | None:
    for field in ("request_id", "provider_id", "model", "reasoning_effort"):
        if field != "request_id" and field not in data:
            continue
        value = data.get(field)
        if field == "reasoning_effort" and value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            return _runtime_error(data, "invalid_request", f"{field} 必须是非空字符串。")
    return None


def resolve_runtime(data: dict, provider_id: str, model: str, effort):
    """The provider and effort ``data`` asks for, from the current ones; validation only, never writes."""
    requested = data.get("provider_id", provider_id).strip()
    requested_model = data.get("model", None if requested != provider_id else model)
    try:
        provider = provider_registry.snapshot(
            requested, requested_model.strip() if requested_model is not None else None,
        )
    except KeyError:
        return None, None, _runtime_error(data, "unknown_provider", "请求的模型供应商不存在。")
    except ModelUnavailableError:
        return None, None, _runtime_error(data, "model_unavailable", "请求的模型当前不可用。")
    wanted = data.get("reasoning_effort", effort)
    effective = model_catalog.normalize_control(
        provider.provider_id, provider.model_id,
        wanted.strip() if isinstance(wanted, str) else wanted,
        getattr(provider.adapter, "base_url", None),
    )
    if provider.credential_required and not credential_store.get(provider.provider_id):
        return None, None, _runtime_error(data, "missing_credential", "请先在设置中保存供应商凭据。")
    return provider, effective, None


async def set_runtime(session: "ChatSession", connection_id: str, data: dict) -> dict:
    """Apply ``session.set_runtime`` for the connection's bound conversation.

    Called with the session's runtime lock held. A history conversation's
    provider and model live in its row; a draft's live in the foreground and
    change by a memory-only commit, as does the reasoning effort.
    """
    from dataclasses import replace

    from app.services.conversation_admission import conversation_admission
    from app.services.conversations import conversation_service
    from app.services.foreground import CommitFailed

    invalid = invalid_runtime_fields(data)
    if invalid is not None:
        return invalid
    mismatch = _runtime_error(data, "runtime_scope_mismatch", "当前会话或世界线已切换，本次模型设置未生效。")
    manager = session.foreground
    binding = manager.binding(connection_id)
    if "worldline" in data:
        expected_worldline = data.get("worldline")
        if expected_worldline not in ("steins_gate", "beta"):
            return _runtime_error(data, "invalid_request", "worldline 必须是有效的世界线。")
        if binding is None or expected_worldline != binding.worldline:
            return mismatch
    if "conversation_id" in data:
        expected_conversation_id = data.get("conversation_id")
        if expected_conversation_id is not None:
            if not isinstance(expected_conversation_id, str) or not expected_conversation_id.strip():
                return _runtime_error(
                    data, "invalid_request", "conversation_id 必须是非空字符串或 null。",
                )
            expected_conversation_id = expected_conversation_id.strip()
        if binding is None or expected_conversation_id != binding.conversation_id:
            return mismatch
    if "worldline" not in data and "conversation_id" not in data and manager.implicit(connection_id) is None:
        return mismatch
    if binding is None:
        return mismatch
    target = (binding.worldline, binding.mode, binding.conversation_id)

    try:
        current_provider, current_model = await foreground_runtime(session)
    except Exception as exc:
        logger.warning("[Runtime] could not read session %s (%s)", session.session_id, type(exc).__name__)
        return _runtime_error(data, "runtime_update_failed", "无法更新会话设置，请稍后再试。")
    if data.get("read_only") is True:
        return {
            "type": "session.runtime_updated",
            "request_id": data["request_id"],
            "provider_id": current_provider,
            "model": current_model,
            "reasoning_effort": session.reasoning_effort,
            "effective": "immediate",
        }

    running = session.turn_queue.active() is not None
    if running and data.get("provider_id", current_provider).strip() != current_provider:
        return _runtime_error(data, "provider_busy", "请等当前回复结束后再切换供应商。")
    provider, effective_effort, error = resolve_runtime(data, current_provider, current_model, session.reasoning_effort)
    if error is not None:
        return error
    worldline, mode, conversation_id = target
    try:
        if mode == "history" and ("provider_id" in data or "model" in data):
            async with conversation_admission(worldline, session.session_id, conversation_id):
                await conversation_service.update(
                    conversation_id, session.session_id, worldline,
                    {"provider_id": provider.provider_id, "model_id": provider.model_id},
                )
    except Exception as exc:
        logger.warning("[Runtime] could not update session %s (%s)", session.session_id, type(exc).__name__)
        return _runtime_error(data, "runtime_update_failed", "无法更新会话设置，请稍后再试。")

    def change(old):
        if old.target != target:
            raise CommitFailed("the foreground moved")
        if mode == "draft":
            return replace(old, draft_provider_id=provider.provider_id, draft_model=provider.model_id,
                           reasoning_effort=effective_effort)
        return replace(old, reasoning_effort=effective_effort)

    try:
        await manager.commit(change, budget=None)
    except CommitFailed:
        return mismatch
    queued_effort(session, worldline, conversation_id, effective_effort)
    return {
        "type": "session.runtime_updated",
        "request_id": data["request_id"],
        "provider_id": provider.provider_id,
        "model": provider.model_id,
        "reasoning_effort": effective_effort,
        "effective": "next_turn" if running else "immediate",
    }
