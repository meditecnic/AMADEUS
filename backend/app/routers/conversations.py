"""Durable, worldline-scoped conversation HTTP API."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app import models
from app.db import normalize_worldline
from app.db import normalize_identity_mode
from app.services.chat_sessions import sessions
from app.services.conversation_admission import conversation_admission
from app.services.conversation_erasure import (
    TruncateError,
    request_erasure,
)
from app.services.erasure_runs import ErasureRefused, erase
from app.services.conversation_slots import registry
from app.services.conversations import (
    ConversationNotFound,
    IdentityModeImmutableError,
    conversation_service,
)
from app.services.model_catalog import ModelUnavailableError
from app.services.model_discovery import snapshot_with_model_discovery
from app.services import estimates, sheets


router = APIRouter(prefix="/api/conversations", tags=["conversations"])
logger = logging.getLogger(__name__)


def _conflict(code: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code})


async def _erase(*args, **kwargs):
    try:
        return await erase(*args, **kwargs)
    except ErasureRefused as exc:
        raise _conflict(str(exc)) from exc


class ConversationCreate(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    worldline: str = "steins_gate"
    reuse_empty: bool = False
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


class RuntimeMove(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    from_provider_id: str = Field(min_length=1, max_length=200)
    provider_id: str = Field(min_length=1, max_length=200)
    model_id: str | None = Field(default=None, max_length=200)


class ConversationForget(BaseModel):
    forget_long_term: bool = False


class ConversationTruncate(BaseModel):
    from_message_id: int = Field(gt=0, strict=True)
    expected_last_message_id: int = Field(gt=0, strict=True)
    # The first line taken back is sent again: these of its attachments come back as drafts for it.
    keep_attachments: list[str] = []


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
    provider_id, model_id = request.provider_id, request.model_id
    if not provider_id:
        provider_id, recent_model = await conversation_service.runtime_of(None, request.session_id)
        model_id = model_id or recent_model
    provider = await _provider(provider_id, model_id)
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
        reuse_empty=request.reuse_empty,
        identity_mode=identity_mode,
    )


@router.get("/count")
async def count_conversations(session_id: str, provider_id: str):
    return {"count": await conversation_service.count_using(session_id, provider_id)}


@router.post("/move-runtime")
async def move_runtime(request: RuntimeMove):
    provider = await _provider(request.provider_id, request.model_id)
    moved = await conversation_service.move_runtime(
        request.session_id, request.from_provider_id, provider.provider_id, provider.model_id,
    )
    return {"moved": moved}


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
        provider_id = str(changes.get("provider_id") or (await conversation_service.runtime_of(current, session_id))[0])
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
    wl = normalize_worldline(worldline)

    async def work(_record, progress):
        await conversation_service.delete(conversation_id, session_id, wl, forget_long_term=forget_long_term,
                                          progress=progress)

    try:
        await _erase(conversation_id, session_id, wl, work, deleting=True)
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
        record = await conversation_service.require_owned(conversation_id, session_id, wl)
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc

    async def read_history():
        rows = await models.get_session_messages(session_id, worldline=wl, conversation_id=conversation_id)
        from app.services.memory_v11.events import failed_by_message

        failures = await failed_by_message(session_id, wl, record["identity_mode"], conversation_id)
        for row in rows:
            if row["role"] == "user" and row["id"] in failures:
                row["memory_failure"] = failures[row["id"]]
        return rows, await sheets.for_conversation(wl, conversation_id), await estimates.showed(wl, conversation_id)

    slot = registry.slot(wl, session_id, conversation_id)
    before = slot.erasures
    rows, handed_over, showed = await read_history()
    if slot.erasures != before or any(reason.startswith("erasure:regenerate:") for reason in slot.seals):
        async with conversation_admission(*slot.key):
            if slot.sealed:
                raise _conflict("conversation_erasure_pending")
            rows, handed_over, showed = await read_history()
    for row in rows:
        if row["id"] in showed:
            row["showed"] = showed[row["id"]]
        if row["id"] in handed_over:
            row["sheets"] = handed_over[row["id"]]
    return rows


@router.post("/{conversation_id}/forget")
async def forget_conversation(
    conversation_id: str,
    request: ConversationForget,
    session_id: str,
    worldline: str = "steins_gate",
):
    wl = normalize_worldline(worldline)

    async def work(_record, progress):
        return await conversation_service.forget(
            conversation_id, session_id, wl, forget_long_term=request.forget_long_term, progress=progress,
        )

    try:
        return await _erase(conversation_id, session_id, wl, work)
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc


@router.post("/{conversation_id}/truncate")
async def truncate_conversation(
    conversation_id: str, request: ConversationTruncate, session_id: str, worldline: str = "steins_gate",
):
    from app.services import attachments

    wl = normalize_worldline(worldline)
    stored = {}

    async def work(record, progress):
        stored["record"] = record
        kept = await attachments.copy_as_drafts(
            wl, session_id, conversation_id, request.from_message_id, request.keep_attachments,
        ) if request.keep_attachments else []
        try:
            counts = await request_erasure(
                session_id=session_id, identity_mode=record["identity_mode"], worldline=wl,
                conversation_id=conversation_id, action="forget", forget_long_term=True,
                cutoff=(request.from_message_id, request.expected_last_message_id), progress=progress,
            )
        except TruncateError:
            for item in kept:
                await attachments.discard(wl, session_id, conversation_id, item["id"])
            raise
        return {**counts, "attachments": kept}

    try:
        counts = await _erase(conversation_id, session_id, wl, work, require_idle=True)
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc
    except attachments.AttachmentUnavailable as exc:
        raise HTTPException(409, detail={"code": "attachment_unavailable"}) from exc
    except TruncateError as exc:
        code = str(exc)
        raise HTTPException(422 if code == "invalid_truncate_point" else 409, detail={"code": code}) from exc
    try:
        await conversation_service.retitle_after_truncate(stored["record"], session_id, wl)
    except Exception as exc:
        logger.warning("Could not schedule title after truncation (%s)", type(exc).__name__)
    return counts


class RegenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: int = Field(ge=1, strict=True)


def _not_open() -> HTTPException:
    return HTTPException(status_code=501, detail={"code": "not_open"})


async def _read_bounded_body(request: Request, limit: int) -> bytes:
    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > limit:
            raise HTTPException(status_code=413, detail={"code": "attachment_too_large"})
    return bytes(buf)


@router.post("/{conversation_id}/attachments", status_code=status.HTTP_201_CREATED)
async def upload_attachment(
    conversation_id: str,
    request: Request,
    session_id: str,
    name: str,
    worldline: str = "steins_gate",
    kind: Literal["file", "paste"] = "file",
):
    from app.services import attachments

    wl = normalize_worldline(worldline)
    try:
        await conversation_service.require_owned(conversation_id, session_id, wl)
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc
    if registry.sealed(wl, session_id, conversation_id):
        raise _conflict("conversation_erasure_pending")
    mime = attachments.normalize_mime(request.headers.get("content-type"))
    if mime not in attachments.UPLOAD_MIMES:
        raise HTTPException(status_code=415, detail={"code": "unsupported_attachment"})
    try:
        clean_name = attachments.sanitize_name(name)
    except attachments.AttachmentError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code}) from exc
    limit = attachments.max_bytes_for_mime(mime)
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > limit:
        raise HTTPException(status_code=413, detail={"code": "attachment_too_large"})
    raw = await _read_bounded_body(request, limit)
    try:
        prepared = await asyncio.to_thread(
            attachments.prepare_upload, mime, raw, name=clean_name, kind=kind,
        )
    except attachments.AttachmentError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code}) from exc
    async with conversation_admission(wl, session_id, conversation_id):
        try:
            await conversation_service.require_owned(conversation_id, session_id, wl)
        except ConversationNotFound as exc:
            raise _not_found(exc) from exc
        if registry.sealed(wl, session_id, conversation_id):
            raise _conflict("conversation_erasure_pending")
        return await attachments.store(
            wl,
            session_id,
            conversation_id,
            kind=prepared.kind,
            name=prepared.name,
            mime=prepared.mime,
            data=prepared.data,
            original_size=len(raw),
            pages=prepared.pages,
            chars=prepared.chars,
            thumbnail=prepared.thumbnail,
            cut=prepared.cut,
        )


@router.delete("/{conversation_id}/attachments/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_attachment(
    conversation_id: str,
    attachment_id: str,
    session_id: str,
    worldline: str = "steins_gate",
):
    from app.services import attachments

    wl = normalize_worldline(worldline)
    async with conversation_admission(wl, session_id, conversation_id):
        try:
            await conversation_service.require_owned(conversation_id, session_id, wl)
        except ConversationNotFound as exc:
            raise _not_found(exc) from exc
        if registry.sealed(wl, session_id, conversation_id):
            raise _conflict("conversation_erasure_pending")
        if attachments.is_reserved(wl, session_id, conversation_id, attachment_id):
            raise _conflict("conversation_busy")
        existing = await attachments.get_attachment(wl, session_id, conversation_id, attachment_id)
        if existing is None:
            raise HTTPException(status_code=404, detail={"code": "attachment_not_found"})
        if existing["message_id"] is not None:
            raise _conflict("attachment_already_sent")
        removed = await attachments.discard(wl, session_id, conversation_id, attachment_id)
        if not removed:
            raise HTTPException(status_code=404, detail={"code": "attachment_not_found"})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{conversation_id}/attachments/{attachment_id}/thumbnail")
async def attachment_thumbnail(
    conversation_id: str,
    attachment_id: str,
    session_id: str,
    worldline: str = "steins_gate",
):
    from app.services import attachments

    wl = normalize_worldline(worldline)
    try:
        await conversation_service.require_owned(conversation_id, session_id, wl)
    except ConversationNotFound as exc:
        raise _not_found(exc) from exc
    path = await attachments.thumbnail_file(wl, session_id, conversation_id, attachment_id)
    if path is None:
        raise HTTPException(status_code=404, detail={"code": "attachment_missing"})
    data = await asyncio.to_thread(path.read_bytes)
    return Response(
        content=data,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post("/{conversation_id}/regenerate", status_code=status.HTTP_202_ACCEPTED)
async def regenerate_reply(conversation_id: str, request: RegenerateRequest, session_id: str, worldline: str = "steins_gate"):
    from app.services import attachments, sheets
    from app.services.chat_turn_queue import ChatTurn, Replacement

    wl = normalize_worldline(worldline)
    slot = registry.slot(wl, session_id, conversation_id)
    if slot.sealed or slot.busy():
        raise _conflict("turn_busy")
    async with conversation_admission(*slot.key):
        try:
            record = await conversation_service.require_owned(conversation_id, session_id, wl)
        except ConversationNotFound:
            raise HTTPException(status_code=404, detail={"code": "stale_message"}) from None
        rows = await models.get_recent_messages(session_id, 2, wl, conversation_id)
        if slot.sealed or slot.busy():
            raise _conflict("turn_busy")
        if (len(rows) != 2 or rows[0]["role"] != "user" or rows[1]["role"] != "assistant"
                or rows[1]["id"] != request.message_id):
            raise _conflict("stale_message")
        user = rows[0]
        files = (await attachments.raw_for_messages(wl, conversation_id, [user["id"]])).get(user["id"], [])
        if any(not attachments.describe(file)["available"] for file in files):
            raise _conflict("stale_message")
        had_reply = bool(rows[1]["content"]
                         or (await sheets.for_conversation(wl, conversation_id)).get(request.message_id))
        epoch = await models.get_conversation_content_epoch(session_id, wl, conversation_id)
        session = sessions.get(session_id)
        if not session:
            raise _not_open()
        queue = session.turn_queue
        channel = queue.channel
        if not channel:
            raise _not_open()
        owner, outbox = channel
        binding = session.foreground.binding(owner)
        if not binding or (binding.worldline, binding.conversation_id) != (wl, conversation_id):
            raise _conflict("stale_message")
        if slot.sealed or slot.busy():
            raise _conflict("turn_busy")
        identity = normalize_identity_mode(record["identity_mode"])
        target = Replacement(user["id"], request.message_id, epoch, record.get("provider_id"),
                             record.get("model_id"), tuple(file["id"] for file in files),
                             had_reply=had_reply)
        turn = queue.register(ChatTurn(
            str(uuid4()), owner, wl, identity, conversation_id, user["content"], outbox,
            queued=False, revision=binding.generation,
            reasoning_effort=session.reasoning_effort, replacement=target, queue=queue,
        ))
        return {"turn_id": turn.id}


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
