"""Reading a turn to its end: a subtitle may still come after turn.completed."""


def read_with_subtitles(ws) -> list[dict]:
    frames = []
    while True:
        frames.append(ws.receive_json())
        types = [frame["type"] for frame in frames]
        assert "error" not in types and "turn.cancelled" not in types, frames
        if "turn.completed" in types and types.count("segment.translated") == types.count("segment.ready"):
            return frames


def subtitles(frames) -> list[str]:
    return [frame["zh"] for frame in frames if frame["type"] == "segment.translated"]
