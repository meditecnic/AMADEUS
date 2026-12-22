from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.security.local_transport import sovits_tts_url
from app.services import data_relocation, data_startup, voice_output
from app.services.voice_output import VoiceOutputError

router = APIRouter(prefix="/api/voice/output", tags=["voice-output"])


class FolderImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_path: str = Field(min_length=1, max_length=4096)


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sovits_url: str | None = None


def _refused(error: VoiceOutputError) -> HTTPException:
    return HTTPException(error.status, detail={"code": error.code, **error.detail})


def _service_address(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    url = value.strip().rstrip("/")
    try:
        sovits_tts_url(url)
    except ValueError:
        raise HTTPException(422, detail={"code": "address_rejected"}) from None
    return url


@router.get("")
async def get_voice_output(sovits_url: str | None = None):
    return await voice_output.status(_service_address(sovits_url))


@router.post("/import")
async def import_voice(body: FolderImport):
    if not data_startup.available():
        raise HTTPException(409, detail={"code": "data_unavailable"})
    try:
        result = await data_relocation.run_in_thread(voice_output.import_folder, body.source_path)
    except VoiceOutputError as error:
        raise _refused(error) from None
    except OSError:
        raise HTTPException(500, detail={"code": "import_failed"}) from None
    voice_output.use_imported_voice()
    return result


@router.post("/sample")
async def speak_sample(body: Sample):
    try:
        audio = await voice_output.sample(_service_address(body.sovits_url))
    except VoiceOutputError as error:
        raise _refused(error) from None
    return Response(audio, media_type="audio/wav")
