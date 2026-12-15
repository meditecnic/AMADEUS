from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.services.capabilities import OptInRefused, capability_manifest, set_opt_in
from app.services.search import search_service
from app.services.speech import speech_service

router = APIRouter()


def _not_open() -> HTTPException:
    return HTTPException(status_code=501, detail={"code": "not_open"})


class OptInUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    capability: Literal["vision", "ocr", "web_search", "web_fetch"]
    enabled: bool


class VoiceInputUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deepseek_asr_fallback: bool | None = None


@router.get("/api/capabilities")
async def get_capabilities(provider_id: str = Query(..., min_length=1), model: str = Query(..., min_length=1)):
    return await capability_manifest(provider_id, model)


@router.patch("/api/capabilities/opt-in")
async def patch_capability_opt_in(update: OptInUpdate):
    try:
        return await set_opt_in(update.provider_id, update.model, update.capability, update.enabled)
    except OptInRefused as refused:
        raise HTTPException(status_code=refused.status, detail={"code": refused.code}) from None


def _voice_input() -> dict:
    return {
        "local_model": speech_service.local_model_state(),
        "deepseek_asr_fallback": {
            "enabled": False,
            "visible": search_service.settings_snapshot()["deepseek_search_fallback"]["visible"],
            "available": False,
            "sends_to": "deepseek",
        },
    }


@router.get("/api/voice/input")
async def get_voice_input():
    return _voice_input()


@router.patch("/api/voice/input")
async def patch_voice_input(update: VoiceInputUpdate):
    raise _not_open()


@router.post("/api/voice/input/model/download", status_code=202)
async def download_voice_input_model():
    raise _not_open()
