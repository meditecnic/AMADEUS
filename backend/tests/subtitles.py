"""Reading a turn to its end: a subtitle may still come after turn.completed."""


def read_with_subtitles(ws) -> list[dict]:
    frames = []
    while True:
        frames.append(ws.receive_json())
        types = [frame["type"] for frame in frames]
        assert "error" not in types and "turn.cancelled" not in types, frames
        if "turn.completed" in types and types.count("segment.translated") == types.count("segment.ready"):
            return frames


def late_subtitles(frames, read) -> list[dict]:
    """The subtitles a turn still owes when it is over, so that the next frame is an answer to the next request."""
    owed = sum(frame["type"] == "segment.ready" for frame in frames)
    late: list[dict] = []
    while sum(frame["type"] == "segment.translated" for frame in [*frames, *late]) < owed:
        late.append(read())
    return late


def subtitles(frames) -> list[str]:
    return [frame["zh"] for frame in frames if frame["type"] == "segment.translated"]
