"""Speech emotion waiting for the user to send the transcript it came with."""

from __future__ import annotations

from collections import OrderedDict
from typing import NamedTuple
from uuid import uuid4

PREVIEWS_PER_SESSION = 16


class VoicePreview(NamedTuple):
    worldline: str
    emotion: str
    confidence: float


class VoicePreviews:
    def __init__(self) -> None:
        self._by_session: dict[str, OrderedDict[str, VoicePreview]] = {}

    def issue(self, session_id: str, worldline: str, emotion: str, confidence: float) -> str:
        previews = self._by_session.setdefault(session_id, OrderedDict())
        preview_id = uuid4().hex
        previews[preview_id] = VoicePreview(worldline, emotion, confidence)
        while len(previews) > PREVIEWS_PER_SESSION:
            previews.popitem(last=False)
        return preview_id

    def take(self, session_id: str, preview_id: object) -> VoicePreview | None:
        """Return and forget a preview; it confirms at most one send."""
        if not isinstance(preview_id, str):
            return None
        previews = self._by_session.get(session_id)
        return previews.pop(preview_id, None) if previews else None


voice_previews = VoicePreviews()
