"""Working sheets: the sheet and the person's moves on it. Nothing here reaches a model."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.db import normalize_identity_mode, normalize_worldline
from app.services import estimates, sheets
from app.services.conversation_admission import conversation_admission
from app.services.conversation_slots import registry
from app.services.conversations import ConversationNotFound, ConversationRecord, conversation_service


router = APIRouter(prefix="/api/conversations/{conversation_id}/estimates", tags=["estimates"])


class Elsewhere(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: str = Field(min_length=1)
    estimate_id: str = Field(min_length=1)


class Opening(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str | None = Field(default=None, min_length=1)
    source: Elsewhere | None = Field(default=None, alias="from")


class Move(BaseModel):
    model_config = ConfigDict(extra="forbid")
    act: Literal["guess", "set", "measure", "agree", "accept", "decline", "void", "undo", "hold", "show"]
    name: str | None = Field(default=None, min_length=1)
    value: float | None = None


async def _owned(conversation_id: str, session_id: str, worldline: str) -> ConversationRecord:
    try:
        return await conversation_service.require_owned(conversation_id, session_id, worldline)
    except ConversationNotFound as exc:
        raise HTTPException(status_code=404, detail={"code": "conversation_not_found"}) from exc


def _refused(why: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail={"code": "move_refused", "why": str(why)})


async def _found(worldline: str, conversation_id: str, estimate_id: str) -> dict:
    for estimate in await estimates.on_desk(worldline, conversation_id):
        if estimate["id"] == estimate_id:
            return estimate
    raise HTTPException(status_code=404, detail={"code": "estimate_not_found"})


def _open(worldline: str, session_id: str, conversation_id: str) -> None:
    if registry.sealed(worldline, session_id, conversation_id):
        raise HTTPException(status_code=409, detail={"code": "conversation_erasure_pending"})


@router.get("")
async def desk(conversation_id: str, session_id: str, worldline: str = "steins_gate"):
    worldline = normalize_worldline(worldline)
    record = await _owned(conversation_id, session_id, worldline)
    return await estimates.desk_view(session_id, worldline, normalize_identity_mode(record["identity_mode"]), conversation_id)


@router.post("", status_code=201)
async def lay_down(conversation_id: str, request: Opening, session_id: str, worldline: str = "steins_gate"):
    worldline = normalize_worldline(worldline)
    record = await _owned(conversation_id, session_id, worldline)
    try:
        if request.source is None:
            moves = [estimates.opening(request.question)]
        else:
            source = await _owned(request.source.conversation_id, session_id, worldline)
            if source["identity_mode"] != record["identity_mode"]:
                raise HTTPException(status_code=404, detail={"code": "conversation_not_found"})
            moves = estimates.taken_along(await _found(worldline, source["id"], request.source.estimate_id))
    except estimates.MoveRefused as refused:
        raise _refused(refused) from refused
    async with conversation_admission(worldline, session_id, conversation_id):
        _open(worldline, session_id, conversation_id)
        estimate_id, number = estimates.new_id(), await sheets.last_number(worldline, conversation_id) + 1
        await estimates.store(worldline, session_id, conversation_id, estimate_id, number, moves)
        return estimates.view(await _found(worldline, conversation_id, estimate_id))


@router.post("/{estimate_id}/moves")
async def move(conversation_id: str, estimate_id: str, request: Move, session_id: str, worldline: str = "steins_gate"):
    worldline = normalize_worldline(worldline)
    await _owned(conversation_id, session_id, worldline)
    async with conversation_admission(worldline, session_id, conversation_id):
        _open(worldline, session_id, conversation_id)
        estimate = await _found(worldline, conversation_id, estimate_id)
        if request.act in ("hold", "show"):
            await estimates.hold(worldline, conversation_id, estimate_id, request.act == "hold")
        else:
            try:
                made = estimates.your_move(estimate, request.model_dump())
            except estimates.MoveRefused as refused:
                raise _refused(refused) from refused
            await estimates.store(worldline, session_id, conversation_id, estimate_id, estimate["no"], [made])
        return estimates.view(await _found(worldline, conversation_id, estimate_id))
