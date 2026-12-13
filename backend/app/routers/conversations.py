"""Durable, worldline-scoped conversation HTTP API."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager, nullcontext
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app import models
from app.db import normalize_worldline
from app.db import normalize_identity_mode
from app.routers.providers import snapshot_with_model_discovery
from app.services.conversation_admission import conversation_admission
from app.services.conversation_erasure import TruncateError, request_erasure
from app.services.conversations import (
    ConversationNotFound,
    IdentityModeImmutableError,
    conversation_service,
)
from app.services.model_catalog import ModelUnavailableError


router = APIRouter(prefix="/api/conversations", tags=["conversations"])
logger = logging.getLogger(__name__)


@asynccontextmanager
async def _erasure_runtime(conversation_id: str, session_id: str, worldline: str, *, deleting: bool = False):
    async with conversation_admission(worldline, session_id, conversation_id):
        async with _clear_runtime(conversation_id, session_id, worldline, deleting=deleting):
            yield


def _matching_session(conversation_id: str, session_id: str, worldline: str):
    from app.routers.chat_ws import sessions

    session = sessions.get(session_id)
    if session is not None and session.worldline == worldline and session.conversation_id == conversation_id:
        return session
    return None


@asynccontextmanager
async def _clear_runtime(conversation_id: str, session_id: str, worldline: str, *, deleting: bool):
    await conversation_service.require_owned(conversation_id, session_id, worldline)
    from app.routers.chat_ws import sessions
    from app.services.session_manager import cancel_inflight

    owner = sessions.get(session_id)
    turn_queue = getattr(owner, "turn_queue", None)
    if turn_queue is not None:
        await turn_queue.erase(worldline, conversation_id)
    foreground = getattr(owner, "foreground", None) if deleting else None
    async with foreground(worldline) if foreground is not None else nullcontext():
        session = _matching_session(conversation_id, session_id, worldline)
        if session is None:
            yield
            return
        if getattr(session, 'erasure_pending', False):
            raise HTTPException(status_code=409, detail={'code':'conversation_erasure_pending'})
        session.erasure_pending = True
        session.history_epoch += 1
        session.current_epoch += 1
        session.revision = session.current_epoch
        try:
            if session.active_segment_pipeline is not None:
                await session.active_segment_pipeline.cancel(reason='superseded_generation')
            await cancel_inflight(session)
            session.history = []
            session.memory_summary = ''
            session._reset_emotion()
            yield
            if deleting and session.worldline == worldline and session.conversation_id == conversation_id:
                await session.load_from_db()
            if not deleting and session.worldline == worldline and session.conversation_id == conversation_id:
                session.content_epoch = await models.get_conversation_content_epoch(
                    session_id, worldline=worldline, conversation_id=conversation_id,
                )
        finally:
            session.erasure_pending = False


class ConversationCreate(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    worldline: str = "steins_gate"
    title: str | None = Field(default=None, max_length=200)
    provider_id: str | None = None
    model_id: str | None = Field(default=None, max_length=200)
    # Q20-A default okabe when omitted; only okabe|self accepted.
    identity_mode: str | None = Field(default=None, max_length=32)


class ConversationPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    is_pinned: bool | None = None
    provider_id: str | None = None
    model_id: str | None = Field(default=None, max_length=200)
    # Present only so clients that send it get an explicit immutable error (Q21).
    identity_mode: str | None = Field(default=None, max_length=32)


class ConversationForget(BaseModel):
    forget_long_term: bool = False


class ConversationTruncate(BaseModel):
    from_message_id: int = Field(gt=0, strict=True)
    expected_last_message_id: int = Field(gt=0, strict=True)


def _not_found(exc: ConversationNotFound) -> HTTPException:
    return HTTPException(status_code=404, detail={"code": "conversation_not_found"})


async def _provider(provider_id: str, model_id: str | None = None):
    try:
        return await snapshot_with_model_discovery(provider_id, model_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "unknown_provider"},
        ) from exc
    except ModelUnavailableError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "provider_model_required" if str(exc) == "provider_model_required" else "model_unavailable"},
        ) from exc


@router.get("")
async def list_conversations(
    session_id: str,
    worldline: str = "steins_gate",
    query: str | None = None,
):
    wl = normalize_worldline(worldline)
    rows = await conversation_service.list_for_session(
        session_id,
        wl,
        query=query,
    )
    selected = await conversation_service.get_selected(session_id, wl)
    for row in rows:
        row["is_selected"] = selected is not None and row["id"] == selected["id"]
    return rows


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_conversation(request: ConversationCreate):
    wl = normalize_worldline(request.worldline)
    provider_id = request.provider_id or "deepseek"
    provider = await _provider(provider_id, request.model_id)
    try:
        identity_mode = normalize_identity_mode(request.identity_mode)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_identity_mode"},
        ) from exc
    return await conversation_service.create(
        request.session_id,
        wl,
        title=request.title,
        provider_id=provider_id,
        model_id=provider.model_id,
        identity_mode=identity_mode,
    )


@router.get("/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    session_id: str,
    worldline: str = "steins_gate",
):
    try:
        return await conversation_service.require_owned(
            conversation_id,
            session_id,
            normalize_worldline(worldline),
        )
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc


@router.patch("/{conversation_id}")
async def patch_conversation(
    conversation_id: str,
    request: ConversationPatch,
    session_id: str,
    worldline: str = "steins_gate",
):
    wl = normalize_worldline(worldline)
    try:
        current = await conversation_service.require_owned(
            conversation_id, session_id, wl
        )
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc
    changes = request.model_dump(exclude_unset=True)
    if "identity_mode" in changes:
        raise HTTPException(
            status_code=422,
            detail={"code": "identity_mode_immutable"},
        )
    if "title" in changes and not str(changes["title"] or "").strip():
        raise HTTPException(status_code=422, detail={"code": "invalid_title"})
    if "provider_id" in changes or "model_id" in changes:
        provider_id = str(
            changes.get("provider_id") or current.get("provider_id") or "deepseek"
        )
        provider = await _provider(provider_id, changes.get("model_id"))
        changes["provider_id"] = provider_id
        changes["model_id"] = provider.model_id
    try:
        return await conversation_service.update(
            conversation_id,
            session_id,
            wl,
            changes,
        )
    except IdentityModeImmutableError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "identity_mode_immutable"},
        ) from exc


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str,
    session_id: str,
    worldline: str = "steins_gate",
    forget_long_term: bool = Query(default=False),
):
    try:
        async with _erasure_runtime(conversation_id, session_id, normalize_worldline(worldline), deleting=True):
            await conversation_service.delete(
                conversation_id, session_id, normalize_worldline(worldline), forget_long_term=forget_long_term,
            )
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{conversation_id}/messages")
async def get_conversation_messages(
    conversation_id: str,
    session_id: str,
    worldline: str = "steins_gate",
):
    wl = normalize_worldline(worldline)
    try:
        await conversation_service.require_owned(conversation_id, session_id, wl)
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc
    return await models.get_session_messages(
        session_id,
        worldline=wl,
        conversation_id=conversation_id,
    )


@router.post("/{conversation_id}/forget")
async def forget_conversation(
    conversation_id: str,
    request: ConversationForget,
    session_id: str,
    worldline: str = "steins_gate",
):
    try:
        async with _erasure_runtime(conversation_id, session_id, normalize_worldline(worldline)):
            return await conversation_service.forget(
                conversation_id, session_id, normalize_worldline(worldline),
                forget_long_term=request.forget_long_term,
            )
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc


@router.post("/{conversation_id}/truncate")
async def truncate_conversation(
    conversation_id: str, request: ConversationTruncate, session_id: str, worldline: str = "steins_gate",
):
    wl = normalize_worldline(worldline)
    async with conversation_admission(wl, session_id, conversation_id):
        try:
            record = await conversation_service.require_owned(conversation_id, session_id, wl)
            session = _matching_session(conversation_id, session_id, wl)
            from app.routers.chat_ws import sessions

            turn_queue = getattr(sessions.get(session_id), "turn_queue", None)
            if (session is not None and session.is_busy) or (
                turn_queue is not None and turn_queue.busy(wl, conversation_id)
            ):
                raise TruncateError("conversation_busy")
            counts = await request_erasure(
                session_id=session_id, identity_mode=record["identity_mode"], worldline=wl,
                conversation_id=conversation_id, action="forget", forget_long_term=True,
                cutoff=(request.from_message_id, request.expected_last_message_id),
            )
        except ConversationNotFound as exc:
            raise _not_found(exc) from exc
        except TruncateError as exc:
            code = str(exc)
            raise HTTPException(422 if code == "invalid_truncate_point" else 409, detail={"code": code}) from exc
        epoch = await models.get_conversation_content_epoch(session_id, wl, conversation_id)
        session = _matching_session(conversation_id, session_id, wl)
        if session is not None:
            session.history_epoch += 1
            session.content_epoch = epoch
            await session.reload_history()
        try:
            await conversation_service.retitle_after_truncate(record, session_id, wl)
        except Exception as exc:
            logger.warning("Could not schedule title after truncation (%s)", type(exc).__name__)
        return counts


class RegenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: int = Field(ge=1)


def _not_open() -> HTTPException:
    return HTTPException(status_code=501, detail={"code": "not_open"})


@router.post("/{conversation_id}/attachments", status_code=status.HTTP_201_CREATED)
async def upload_attachment(conversation_id: str, session_id: str, name: str, worldline: str = "steins_gate",
                            kind: Literal["file", "paste"] = "file"):
    raise _not_open()


@router.delete("/{conversation_id}/attachments/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_attachment(conversation_id: str, attachment_id: str, session_id: str, worldline: str = "steins_gate"):
    raise _not_open()


@router.get("/{conversation_id}/attachments/{attachment_id}/thumbnail")
async def attachment_thumbnail(conversation_id: str, attachment_id: str, session_id: str, worldline: str = "steins_gate"):
    raise _not_open()


@router.post("/{conversation_id}/regenerate", status_code=status.HTTP_202_ACCEPTED)
async def regenerate_reply(conversation_id: str, request: RegenerateRequest, session_id: str, worldline: str = "steins_gate"):
    raise _not_open()


@router.post("/{conversation_id}/messages/{message_id}/replay")
async def replay_conversation_message(
    conversation_id: str,
    message_id: int,
    session_id: str,
    worldline: str = "steins_gate",
):
    from app.services.voice_cache import ReplayError, replay_message_audio

    wl = normalize_worldline(worldline)
    try:
        await conversation_service.require_owned(conversation_id, session_id, wl)
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc
    if message_id <= 0:
        raise HTTPException(status_code=404, detail={"code": "message_not_found"})
    try:
        return await replay_message_audio(
            worldline=wl,
            session_id=session_id,
            conversation_id=conversation_id,
            message_id=message_id,
        )
    except ReplayError as exc:
        detail: dict[str, object] = {"code": exc.code}
        if exc.reason:
            detail["reason"] = exc.reason
        raise HTTPException(status_code=exc.status_code, detail=detail) from exc
