"""Prepare and commit for each request that changes the chat foreground.

Preparation only reads: the target conversation, the runtime it implies and
its emotion. The commit is the foreground manager's; it re-checks the target
under the commit lock and writes the durable selection in the same step.
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from app import config, models
from app.db import normalize_identity_mode, normalize_worldline
from app.services.conversation_slots import registry
from app.services.conversations import ConversationNotFound, conversation_service
from app.services.credentials import credential_store
from app.services.foreground import RUNTIME_LOCK_SECONDS, CommitFailed, Foreground
from app.services.model_catalog import ModelUnavailableError, model_catalog
from app.services.session_manager import session_coordinator
from app.services.turn_pipeline.session_runtime import (
    invalid_runtime_fields,
    normalize_effort,
    resolve_runtime,
)
from app.services.turn_pipeline.session_state import (
    _extract_last_assistant_emotion,
    get_session_allowed_emotions,
)

if TYPE_CHECKING:
    from app.services.turn_pipeline.session_state import ChatSession


@asynccontextmanager
async def runtime_locked(session: ChatSession):
    """Hold the session's runtime lock, waiting at most ``RUNTIME_LOCK_SECONDS`` for it."""
    try:
        await asyncio.wait_for(session.runtime_lock.acquire(), RUNTIME_LOCK_SECONDS)
    except TimeoutError:
        raise CommitFailed("the runtime lock is busy") from None
    try:
        yield
    finally:
        session.runtime_lock.release()


async def settle_change(session: ChatSession, old_generation: int, new_generation: int) -> None:
    """Stop the voice of turns that lost the foreground and end a tts_debug task of an older generation."""
    await session.turn_queue.hide_lost(old_generation)
    if (session.active_task is not None and not session.active_task.done()
            and session.active_task_generation != new_generation):
        state = session.active_task_state
        if state is not None and state.active_segment_pipeline is not None:
            await state.active_segment_pipeline.cancel(reason="superseded_generation")
        session.active_task.cancel()


async def conversation_emotion(session: ChatSession, worldline: str, conversation_id: str | None,
                               client_type: str | None = None) -> str:
    """The emotion a conversation opens with: its cached fallback, else its last reply's tag."""
    if not conversation_id:
        return "neutral"
    slot = registry.get(worldline, session.session_id, conversation_id)
    cache = None if slot is None else slot.cache
    if cache is not None and cache.no_emo_tags and cache.fallback_emotion:
        return cache.fallback_emotion
    rows = await models.get_recent_messages(
        session.session_id, limit=config.HISTORY_RAW_KEEP_MESSAGES, worldline=worldline,
        conversation_id=conversation_id,
    )
    allowed = get_session_allowed_emotions(SimpleNamespace(client_type=client_type or session.client_type))
    return _extract_last_assistant_emotion(rows, allowed)


def exists(session: ChatSession, worldline: str, conversation_id: str):
    """A commit check: the target conversation still exists and is not sealed."""

    async def check(_old: Foreground, deadline: float) -> None:
        if registry.sealed(worldline, session.session_id, conversation_id):
            raise CommitFailed("the target is being erased")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise CommitFailed("the commit budget ran out")
        try:
            await conversation_service.require_owned(
                conversation_id, session.session_id, worldline, timeout=remaining,
            )
        except ConversationNotFound as exc:
            raise CommitFailed("the target no longer exists") from exc
        except sqlite3.Error as exc:
            raise CommitFailed("the target could not be read within the budget") from exc

    return check


def owned_by(connection_id: str | None, inner=None):
    async def check(old: Foreground, deadline: float) -> None:
        if connection_id is not None and old.owner != connection_id:
            raise CommitFailed("the connection is no longer the owner")
        if inner is not None:
            await inner(old, deadline)

    return check


def record_runtime(record: dict) -> tuple[str, str]:
    return str(record.get("provider_id") or "deepseek"), str(record.get("model_id") or config.DEEPSEEK_MODEL)


async def switch_conversation(session: ChatSession, connection_id: str, conversation_id: str,
                              data: dict) -> tuple[Foreground, Foreground, str]:
    """Raises ConversationNotFound for a missing or sealed target, CommitFailed otherwise."""
    worldline = session.worldline
    if registry.sealed(worldline, session.session_id, conversation_id):
        raise ConversationNotFound(conversation_id)
    record = await conversation_service.require_owned(conversation_id, session.session_id, worldline)
    provider_id, model = record_runtime(record)
    effort = normalize_effort(provider_id, model, data.get("reasoning_effort", session.reasoning_effort))
    emotion = await conversation_emotion(session, worldline, conversation_id)
    identity = normalize_identity_mode(record.get("identity_mode"))
    old = session.current

    def change(current: Foreground) -> Foreground:
        return replace(current, generation=current.generation + 1, worldline=worldline, mode="history",
                       conversation_id=conversation_id, identity_mode=identity, reasoning_effort=effort,
                       draft_provider_id=None, draft_model=None)

    new = await session.foreground.commit(
        change, check=owned_by(connection_id, exists(session, worldline, conversation_id)),
        persist=True, bind=connection_id,
    )
    return old, new, emotion


async def worldline_target(session: ChatSession, worldline: str, mode: str, data: dict):
    """The foreground a worldline switch moves to, read without writing the foreground."""
    selected = await conversation_service.get_selected(session.session_id, worldline)
    if selected is not None and registry.sealed(worldline, session.session_id, str(selected["id"])):
        selected = None
    if mode == "history" and selected is not None:
        provider_id, model = record_runtime(selected)
        identity = normalize_identity_mode(selected.get("identity_mode"))
        conversation_id = str(selected["id"])
    else:
        mode = "draft"
        conversation_id = None
        provider_id = str((selected or {}).get("provider_id") or "deepseek")
        model = str((selected or {}).get("model_id") or config.DEEPSEEK_MODEL)
        identity = normalize_identity_mode(session.default_identity_mode)
    effort = normalize_effort(provider_id, model, data.get("reasoning_effort", session.reasoning_effort))
    emotion = await conversation_emotion(session, worldline, conversation_id)
    return mode, conversation_id, identity, provider_id, model, effort, emotion


async def switch_worldline(session: ChatSession, worldline: str, mode: str, data: dict, *,
                           connection_id: str | None, bind: bool):
    """Move the foreground to ``worldline``; HTTP passes no connection and binds nobody."""
    target = normalize_worldline(worldline)
    mode, conversation_id, identity, provider_id, model, effort, emotion = await worldline_target(
        session, target, mode, data,
    )
    old = session.current

    def change(current: Foreground) -> Foreground:
        return replace(
            current, generation=current.generation + 1, worldline=target, mode=mode,
            conversation_id=conversation_id, identity_mode=identity, reasoning_effort=effort,
            draft_provider_id=provider_id if mode == "draft" else None,
            draft_model=model if mode == "draft" else None,
        )

    check = exists(session, target, conversation_id) if conversation_id else None
    new = await session.foreground.commit(
        change, check=owned_by(connection_id, check), persist=True,
        bind=connection_id if bind else None,
    )
    return old, new, (provider_id, model), emotion


async def reset_generation(session: ChatSession, connection_id: str) -> tuple[Foreground, Foreground] | None:
    """A persona reset or v1 interrupt: a new generation for the same target, only with a valid binding."""
    manager = session.foreground
    binding = manager.implicit(connection_id)
    if binding is None:
        return None
    target = (binding.worldline, binding.mode, binding.conversation_id)
    old = session.current

    def change(current: Foreground) -> Foreground:
        if current.target != target or current.owner != connection_id:
            raise CommitFailed("the binding moved")
        if registry.sealed(current.worldline, session.session_id, current.conversation_id):
            raise CommitFailed("the conversation is being erased")
        return replace(current, generation=current.generation + 1)

    try:
        new = await manager.commit(change, persist=True, bind=connection_id)
    except CommitFailed:
        return None
    return old, new


async def update_runtime(session: ChatSession, connection_id: str | None, **fields) -> bool:
    """A memory-only change of the draft runtime, identity or reasoning effort."""
    manager = session.foreground
    target = session.current.target

    def change(current: Foreground) -> Foreground:
        if current.target != target:
            raise CommitFailed("the foreground moved")
        if connection_id is not None and current.owner != connection_id:
            raise CommitFailed("the connection is no longer the owner")
        return replace(current, **fields)

    try:
        await manager.commit(change, budget=None)
    except CommitFailed:
        return False
    return True


class MaterializeFailed(Exception):
    """Creating or committing the draft's conversation failed; the send gets send_failed."""


async def create_draft_conversation(session: ChatSession) -> str:
    current = session.current
    try:
        created = await conversation_service.create(
            session.session_id, current.worldline,
            provider_id=current.draft_provider_id, model_id=current.draft_model,
            identity_mode=current.identity_mode,
        )
    except Exception as exc:
        raise MaterializeFailed("could not create the draft conversation") from exc
    return str(created["id"])


async def materialize(session: ChatSession, connection_id: str, binding, conversation_id: str) -> Foreground:
    """Make the bound draft history on ``conversation_id`` in the same generation.

    Called with the new conversation's admission held. Raises CommitFailed
    when the binding or the conversation moved; the conversation is kept.
    """
    expected = (binding.worldline, "draft", None, binding.generation)
    worldline = binding.worldline

    async def check(old: Foreground, deadline: float) -> None:
        current_binding = session.foreground.implicit(connection_id)
        if (current_binding is None or old.owner != connection_id
                or (*old.target, old.generation) != expected):
            raise CommitFailed("the binding moved")
        await exists(session, worldline, conversation_id)(old, deadline)

    def change(current: Foreground) -> Foreground:
        return replace(current, mode="history", conversation_id=conversation_id,
                       draft_provider_id=None, draft_model=None)

    return await session.foreground.commit(change, check=check, persist=True, bind=connection_id)


class ClaimRefused(Exception):
    """Authentication stops before the commit; ``frame`` answers the connection."""

    def __init__(self, frame: dict):
        super().__init__(frame.get("code") or frame.get("message"))
        self.frame = frame


@dataclass
class Claim:
    worldline: str
    mode: str
    conversation_id: str | None
    identity_mode: str
    provider_id: str
    model: str
    reasoning_effort: str | None
    emotion: str
    settings: dict[str, Any] = field(default_factory=dict)
    row_update: dict[str, str] | None = None


def _auth_error(message: str, code: str | None = None) -> dict:
    frame = {"type": "error", "message": message}
    if code is not None:
        frame.update({"code": code, "recoverable": True})
    return frame


def claim_settings(session: ChatSession, data: dict) -> dict[str, Any]:
    """The connection settings an auth frame carries, parsed without touching the session."""
    from app.security.prompt import SYSTEM_PROMPT_BASE
    from app.services.prompt_compiler import sanitize_self_name

    requested_protocol = data.get("protocol_version", data.get("protocol", 1))
    settings: dict[str, Any] = {"protocol_version": 2 if requested_protocol in (2, "2", "v2") else 1}
    raw_default_mode = data.get("default_identity_mode", data.get("identity_mode"))
    if raw_default_mode is not None:
        try:
            settings["default_identity_mode"] = normalize_identity_mode(str(raw_default_mode))
        except ValueError:
            settings["default_identity_mode"] = "okabe"
    if "self_name" in data:
        settings["self_name"] = sanitize_self_name(data.get("self_name"))
    if "client" in data:
        settings["client_type"] = data["client"]
    if "sovits_url" in data:
        settings["sovits_url"] = data["sovits_url"]
    settings["base_system_prompt"] = data.get("system_prompt") or SYSTEM_PROMPT_BASE
    if "temperature" in data:
        try:
            settings["temperature"] = max(0.0, min(1.2, float(data["temperature"])))
        except (ValueError, TypeError):
            pass
    if "enable_tts" in data:
        settings["enable_tts"] = bool(data["enable_tts"])
    return settings


async def prepare_claim(session: ChatSession, data: dict, scope: list) -> Claim:
    """Read what an auth frame asks for; raises ``ClaimRefused`` with the answer.

    ``scope`` holds the connection's last refused runtime scope: a retry may
    carry ``runtime_update`` only for that same scope.
    """
    from app.routers.providers import snapshot_with_model_discovery

    runtime_update = data.get("runtime_update")
    requested_worldline = data.get("worldline", session.worldline)
    worldline = requested_worldline if requested_worldline in ("steins_gate", "beta") else session.worldline
    settings = claim_settings(session, data)
    mode = str(data.get("conversation_mode") or "history").strip()
    if settings["protocol_version"] < 2 or mode not in {"draft", "history"}:
        mode = "history"
    requested_id = str(data.get("conversation_id") or "").strip() or None
    current = session.current
    if runtime_update is not None and (
        not isinstance(runtime_update, dict)
        or scope[0] != (current.owner, current.generation, worldline, requested_id)
        or (mode == "draft") != (requested_id is None)
        or runtime_update.get("worldline") != worldline
        or runtime_update.get("conversation_id") != requested_id
        or runtime_update.get("read_only") is True
    ):
        raise ClaimRefused(_auth_error("当前会话或世界线已切换，本次模型设置未生效。", "runtime_scope_mismatch"))

    if mode == "history" and requested_id:
        if registry.sealed(worldline, session.session_id, requested_id):
            raise ClaimRefused(_auth_error("请求的会话不存在或不属于当前世界线。"))
        try:
            record = await conversation_service.require_owned(requested_id, session.session_id, worldline)
        except ConversationNotFound:
            raise ClaimRefused(_auth_error("请求的会话不存在或不属于当前世界线。")) from None
        selected = record
    else:
        selected = await conversation_service.get_selected(session.session_id, worldline)
        if selected is not None and registry.sealed(worldline, session.session_id, str(selected["id"])):
            selected = None
        record = selected if mode == "history" else None
    default_identity = settings.get("default_identity_mode", session.default_identity_mode)

    if record is not None:
        mode, conversation_id = "history", str(record["id"])
        identity = normalize_identity_mode(record.get("identity_mode"))
        provider_id, model = record_runtime(record)
    else:
        mode, conversation_id = "draft", None
        identity = normalize_identity_mode(default_identity)
        provider_id = str((selected or {}).get("provider_id") or current.draft_provider_id or "deepseek")
        model = str((selected or {}).get("model_id") or current.draft_model or config.DEEPSEEK_MODEL)
    scope[0] = (current.owner, current.generation, worldline, conversation_id)

    if mode == "draft" and runtime_update is None:
        requested_provider = str(data.get("provider_id") or provider_id).strip()
        try:
            draft = await snapshot_with_model_discovery(
                requested_provider, str(data.get("model") or "").strip() or None,
            )
        except (KeyError, ModelUnavailableError):
            raise ClaimRefused(_auth_error("请求的模型供应商不可用。", "model_unavailable")) from None
        provider_id, model = draft.provider_id, draft.model_id

    row_update = None
    effort = None
    if runtime_update is not None:
        invalid = invalid_runtime_fields(runtime_update)
        provider, effort, error = (None, None, invalid) if invalid else resolve_runtime(
            runtime_update, provider_id, model, data.get("reasoning_effort"),
        )
        if error is not None:
            raise ClaimRefused(_auth_error(error["message"], error["code"]))
        if mode == "history" and ("provider_id" in runtime_update or "model" in runtime_update):
            row_update = {"provider_id": provider.provider_id, "model_id": provider.model_id}
        provider_id, model = provider.provider_id, provider.model_id

    try:
        snapshot = await snapshot_with_model_discovery(provider_id, model)
    except (KeyError, ModelUnavailableError):
        raise ClaimRefused(_auth_error("请求的模型当前不可用。", "model_unavailable")) from None
    if snapshot.credential_required and not credential_store.get(provider_id):
        raise ClaimRefused(_auth_error(
            f"缺失 {provider_id} API Key。请打开设置保存供应商凭据后重新连接。",
        ))
    if runtime_update is None:
        effort = data.get("reasoning_effort")
        if conversation_id is not None and (
            data.get("provider_id", provider_id) != provider_id or data.get("model", model) != model
        ):
            effort = None
        effort = model_catalog.normalize_control(
            provider_id, model, effort, getattr(snapshot.adapter, "base_url", None),
        )
    return Claim(
        worldline=worldline, mode=mode, conversation_id=conversation_id, identity_mode=identity,
        provider_id=provider_id, model=model, reasoning_effort=effort,
        emotion=await conversation_emotion(session, worldline, conversation_id, settings.get("client_type")),
        settings=settings, row_update=row_update,
    )


@dataclass
class Takeover:
    """What a claim replaced, captured when it committed: only these may be closed or cancelled."""

    sockets: list = field(default_factory=list)
    owners: set[str] = field(default_factory=set)
    inflight: Any = None


async def commit_claim(session: ChatSession, connection_id: str, websocket, claim: Claim):
    """Make the connection the owner of ``claim``'s target; returns the new value and what it replaced."""
    replaced = Takeover()

    def change(current: Foreground) -> Foreground:
        draft = claim.mode == "draft"
        return replace(
            current, generation=current.generation + 1, owner=connection_id, worldline=claim.worldline,
            mode=claim.mode, conversation_id=claim.conversation_id, identity_mode=claim.identity_mode,
            reasoning_effort=claim.reasoning_effort,
            draft_provider_id=claim.provider_id if draft else None, draft_model=claim.model if draft else None,
        )

    def applied(_old: Foreground, new: Foreground) -> None:
        for name, value in claim.settings.items():
            setattr(session, name, value)
        replaced.sockets.extend(session_coordinator.claim(session.session_id, new.worldline, websocket))
        replaced.owners.update(turn.owner for turn in session.turn_queue.turns() if turn.owner != connection_id)
        if (session.active_task is not None and not session.active_task.done()
                and session.active_task_connection_id != connection_id):
            replaced.inflight = session.active_task_state

    check = exists(session, claim.worldline, claim.conversation_id) if claim.conversation_id else None
    new = await session.foreground.commit(change, check=check, persist=True, bind=connection_id, applied=applied)
    return new, replaced
