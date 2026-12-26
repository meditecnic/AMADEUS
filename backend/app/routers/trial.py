"""Trial branch only, never for main: the switches of the complete trial copy."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool

from app.services import trial_options

router = APIRouter(prefix="/api/trial/options", tags=["trial"])


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    persona: Literal["grounded", "usual"] | None = None
    old_talk: StrictBool | None = None
    pacing: StrictBool | None = None


@router.get("")
async def read_options():
    return {"available": trial_options.available(), **trial_options.current()}


@router.patch("")
async def change_options(change: Change):
    if not trial_options.available():
        raise HTTPException(status_code=404, detail="not_a_trial_copy")
    return {"available": True, **trial_options.change(**change.model_dump(exclude_none=True))}
