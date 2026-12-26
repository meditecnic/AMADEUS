"""Where the person broke into a reply, and what the model hears about it in front of their next words."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.services.reply_ending import ReplyEnding

if TYPE_CHECKING:
    from app.domain.segments import Segment, SegmentPipeline
    from app.services.web_outbound import Lookup

# Placeholder wording: what the model is told, and in which language, is still to be settled.
CUT_HEADER = "[Note from the app, not the person's words]"
MAX_UNSAID_CHARS = 600
MAX_CARRIED_CHARS = 12000


@dataclass(frozen=True, slots=True)
class ReplyCut:
    """What the client had let out of a reply when the person stopped it or spoke.

    Only the client knows: `said` counts the sentences on the screen, `heard` those her voice had got through
    (None: she had no voice). Whatever else was on its way counts as unsaid.
    """

    turn_id: str
    said: int | None = None
    heard: int | None = None
    stopped: bool = False

    @classmethod
    def read(cls, value: Any, *, stopped: bool = False) -> ReplyCut | None:
        if value is None:
            return None
        if not isinstance(value, dict) or not isinstance(value.get("turn_id"), str) or not value["turn_id"]:
            raise ValueError("cut needs a turn_id")
        counts = [value.get(name) for name in ("said", "heard")]
        if any(count is not None and (type(count) is not int or count < 0) for count in counts):
            raise ValueError("cut counts sentences")
        return cls(value["turn_id"], said=counts[0], heard=counts[1], stopped=stopped)

    @property
    def ending(self) -> ReplyEnding:
        return ReplyEnding("stopped" if self.stopped else "cut_in")


@dataclass
class Started:
    """A lookup of the running turn; `result` is what the model read, None while nothing has come back."""

    what: str
    result: str | None = None


@dataclass
class LastReply:
    """The newest reply of a conversation as sentences, for as long as the app runs, so that a cut can be counted in them."""

    turn_id: str
    sentences: list[Segment]
    # Subtitles may still be on their way when the reply is over.
    pipeline: SegmentPipeline | None
    # Every sentence that will come is in `sentences`.
    whole: bool
    shown: int
    rest: str = ""
    emotion: str | None = None
    message_id: int | None = None
    started: list[Started] = field(default_factory=list)
    lookups: list[Lookup] = field(default_factory=list)
    cut: ReplyCut | None = None

    @property
    def unused_lookups(self) -> list[Started]:
        """What was looked up for the words that did not come out."""
        return [] if self.cut is None or self.all_said(self.cut) else self.started

    def said(self, cut: ReplyCut | None) -> int:
        shown = min(self.shown, len(self.sentences))
        return shown if cut is None or cut.said is None else min(cut.said, shown)

    def all_said(self, cut: ReplyCut | None) -> bool:
        """Every word of it is out; at most her voice was still to come."""
        return self.whole and 0 < len(self.sentences) <= self.said(cut)

    def words(self, cut: ReplyCut | None) -> tuple[str, str]:
        """What she had said, as history keeps it, and its translation."""
        sentences = self.sentences[:self.said(cut)]
        if not sentences:
            return "", ""
        emotion = self.emotion if self.emotion and self.all_said(cut) else sentences[-1].emotion
        text = "".join(sentence.text for sentence in sentences)
        return f"[EMO:{emotion}] {text}", self.pipeline.translation_of(len(sentences)) if self.pipeline else ""

    def note(self, cut: ReplyCut | None) -> dict[str, Any] | None:
        """What history keeps of the cut beside her words; None when nothing was lost by it."""
        if cut is None:
            return None
        said = self.said(cut)
        note: dict[str, Any] = {}
        if cut.heard is not None and cut.heard < said:
            note["heard"] = self.sentences[cut.heard - 1].text if cut.heard else ""
        if not self.all_said(cut):
            unsaid = "".join(sentence.text for sentence in self.sentences[said:]) + self.rest
            note["unsaid"] = unsaid if len(unsaid) <= MAX_UNSAID_CHARS else f"{unsaid[:MAX_UNSAID_CHARS]}…"
            note["last"] = self.sentences[said - 1].text if said else ""
        if not cut.stopped and not any(note.values()):
            return None  # Two messages in a row say as much.
        return {"stopped": cut.stopped, **note} if note else None


async def cut_stored(worldline: str, session_id: str, conversation_id: str, cut: ReplyCut) -> None:
    """Break into a reply that is already stored. The caller holds the conversation's admission."""
    from app import models
    from app.services.conversation_slots import registry
    from app.services.voice_cache import remove_conversation_audio

    slot = registry.get(worldline, session_id, conversation_id)
    reply = slot.last_reply if slot is not None else None
    if slot is None or reply is None or reply.turn_id != cut.turn_id or reply.cut is not None or reply.message_id is None:
        return
    if reply.pipeline is not None:
        reply.pipeline.silence(0 if cut.stopped else reply.said(cut))
    note = reply.note(cut)
    if note is None and reply.all_said(cut):
        return
    content, translation = reply.words(cut)
    whole = reply.all_said(cut)
    if not await models.cut_reply(
        reply.message_id, worldline, content=content, translation=translation or None,
        ending=None if whole else cut.ending, cut=note,
    ):
        return
    reply.cut = cut
    for row in slot.cache.history if slot.cache is not None else ():
        if row.get("id") == reply.message_id:
            row["content"] = content
            if note:
                row["cut"] = note
    if not whole:
        await remove_conversation_audio(conversation_id, [reply.message_id])


def _told(note: dict[str, Any]) -> str:
    """The note in words. Placeholder wording, see CUT_HEADER."""
    stopped = note.get("stopped")
    if "last" not in note:
        lines = [f"They {'pressed stop' if stopped else 'spoke'} before your voice was through."]
    elif note["last"]:
        lines = [f"They {'pressed stop' if stopped else 'spoke'} while you were still replying. "
                 f"Your words end at 「{note['last']}」."]
    else:
        lines = [f"They {'pressed stop' if stopped else 'spoke'} before you had said anything."]
    if note.get("heard"):
        lines.append(f"They had heard you up to 「{note['heard']}」; what comes after it was only on their screen.")
    elif "heard" in note:
        lines.append("They had not heard your voice yet; your words were only on their screen.")
    if note.get("unsaid"):
        lines.append(f"You had this ready and did not say it: 「{note['unsaid']}」")
    return " ".join(lines)


def _brought_back(started: list[Started]) -> list[str]:
    """What the lookups had brought by then, the newest in full."""
    lines: list[str] = []
    room = MAX_CARRIED_CHARS
    for lookup in reversed(started):
        if lookup.result is None:
            lines.append(f"You were {lookup.what}; nothing had come back yet.")
        elif not lookup.result:
            lines.append(f"You had finished {lookup.what}; what you found is not repeated here.")
        elif len(lookup.result) > room:
            lines.append(f"You had finished {lookup.what}; the result is too long to repeat here.")
        else:
            room -= len(lookup.result)
            lines.append(f"You had finished {lookup.what}. It brought back:\n{lookup.result}")
    return lines[::-1]


def with_cuts(history: list[dict[str, Any]], reply: LastReply | None) -> list[dict[str, Any]]:
    """The history to send: after a reply that was cut short, the person's next words say how far it had got.

    What was looked up goes along once, with the words that cut the reply short. All of it stands in the person's
    message and never in `system`, because it can hold text from outside.
    """
    sent, note = [], ""
    for row in history:
        cut = row.get("cut")
        row = {key: value for key, value in row.items() if key != "cut"}
        if row.get("role") == "assistant":
            lines = [_told(cut)] if cut else []
            if reply is not None and reply.message_id == row.get("id"):
                lines += _brought_back(reply.unused_lookups)
            note = "\n".join([CUT_HEADER, *lines, "Whether to come back to any of it is up to you."]) if lines else ""
            sent.append(row)
            continue
        if row.get("role") == "user":
            if note:
                row["content"] = f"{note}\n\n{row.get('content') or ''}"
            note = ""
        sent.append(row)
    return sent
