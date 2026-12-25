from __future__ import annotations

import asyncio

import pytest

from app.domain.segments import (
    AudioErrorCode,
    IncrementalJapaneseSegmenter,
    Segment,
    SegmentPipeline,
    TransientSegmentError,
    TurnIdentity,
    is_ignorable_non_speech_segment,
    prepare_tts_text,
)


def test_incremental_segmenter_preserves_cross_token_quotes_and_ellipsis():
    splitter = IncrementalJapaneseSegmenter()

    assert splitter.feed("「そんなこと、あるわけ…") == []
    assert splitter.feed("…ないでしょ？」次は") == [Segment(0, "「そんなこと、あるわけ……ないでしょ？」")]
    assert splitter.feed("実験よ。") == [Segment(1, "次は実験よ。")]
    assert splitter.finish() == []


def test_period_then_ellipsis_merges_into_next_sentence_not_bare_segment():
    """「ね。……続き」 must not emit a standalone 「……」 speech segment."""
    splitter = IncrementalJapaneseSegmenter()
    text = "朝からその呼び方ね。……はあ、面倒なんだから。"
    parts = splitter.feed(text) + splitter.finish()
    texts = [part.text for part in parts]
    assert "……" not in texts
    assert any("朝からその呼び方ね" in part for part in texts)
    assert any("面倒" in part for part in texts)
    joined = "".join(texts)
    assert "朝からその呼び方ね" in joined
    assert "面倒なんだから" in joined


def test_bare_ellipsis_is_ignorable_non_speech():
    assert is_ignorable_non_speech_segment("……")
    assert is_ignorable_non_speech_segment("…")
    assert is_ignorable_non_speech_segment("  。  ")
    assert not is_ignorable_non_speech_segment("朝からその呼び方ね。")


def test_incremental_segmenter_flushes_unpunctuated_tail_once():
    splitter = IncrementalJapaneseSegmenter()
    assert splitter.feed("まだ途中") == []
    assert splitter.finish() == [Segment(0, "まだ途中")]
    assert splitter.finish() == []


def test_short_fragment_merges_before_id_and_keeps_creation_emotion():
    splitter = IncrementalJapaneseSegmenter()

    assert splitter.feed("て。", emotion="embarrassed") == []
    assert splitter.feed("違うんだからね！", emotion="neutral") == [
        Segment(0, "て。違うんだからね！", "embarrassed")
    ]


def test_tts_preparation_classifies_empty_action_and_too_short():
    assert prepare_tts_text("   ").error is AudioErrorCode.EMPTY_TEXT
    assert prepare_tts_text("（ため息）").error is AudioErrorCode.ACTION_ONLY
    assert prepare_tts_text("て。").error is AudioErrorCode.TOO_SHORT
    prepared = prepare_tts_text("（ため息）違うわよ。")
    assert prepared.text == "違うわよ。"
    assert prepared.error is None


@pytest.mark.asyncio
async def test_segment_pipeline_uses_each_segment_emotion_snapshot():
    events = []
    synthesized = []

    async def translate(text):
        return f"zh:{text}"

    async def synthesize(text, emotion):
        synthesized.append((text, emotion))
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
    )
    await pipeline.run([
        Segment(0, "一。", "embarrassed"),
        Segment(1, "二。", "annoyed"),
    ])

    assert synthesized == [("一。", "embarrassed"), ("二。", "annoyed")]
    ready = [event for event in events if event["type"] == "segment.ready"]
    assert [event["emotion"] for event in ready] == ["embarrassed", "annoyed"]


@pytest.mark.asyncio
async def test_segment_pipeline_passes_optional_segment_and_emotion_to_translate():
    events = []
    seen_segments: list[tuple[str, Segment, str]] = []

    async def translate_with_segment(text: str, *, segment: Segment, emotion: str) -> str:
        seen_segments.append((text, segment, emotion))
        return f"{emotion}:{text}"

    async def synthesize(_text: str, _emotion: str) -> bytes:
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=events.append,
        translate=translate_with_segment,
        synthesize=synthesize,
    )
    seg0 = Segment(0, "一。", "embarrassed")
    seg1 = Segment(1, "二。", "intellectual")
    await pipeline.run([seg0, seg1])
    await pipeline.translated()

    assert seen_segments == [("一。", seg0, "embarrassed"), ("二。", seg1, "intellectual")]
    subtitles = [event for event in events if event["type"] == "segment.translated"]
    assert [event["zh"] for event in subtitles] == ["embarrassed:一。", "intellectual:二。"]


@pytest.mark.asyncio
async def test_segment_pipeline_emits_in_order_despite_out_of_order_completion():
    events = []

    async def translate(text):
        await asyncio.sleep(0.03 if text == "一。" else 0)
        return f"zh:{text}"

    async def synthesize(text, _emotion):
        await asyncio.sleep(0.03 if text == "二。" else 0)
        return f"audio:{text}".encode()

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 7),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
    )
    await pipeline.run([Segment(0, "一。"), Segment(1, "二。"), Segment(2, "三。")])

    ready_ids = [event["segment_id"] for event in events if event["type"] == "segment.ready"]
    audio_ids = [event["segment_id"] for event in events if event["type"] == "segment.audio"]
    assert ready_ids == [0, 1, 2]
    assert audio_ids == [0, 1, 2]
    assert events[0]["type"] == "turn.started"
    assert [event for event in events if event["type"] != "segment.translated"][-1]["type"] == "turn.completed"


@pytest.mark.asyncio
async def test_segment_pipeline_exposes_committed_translation_for_history():
    async def translate(text: str) -> str:
        return f"中:{text}"

    async def synthesize(_text: str, _emotion: str) -> bytes:
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=lambda _event: None,
        translate=translate,
        synthesize=synthesize,
    )
    await pipeline.run([Segment(0, "一。"), Segment(1, "二。")])
    await pipeline.translated()

    assert pipeline.translation_text == "中:一。中:二。"


@pytest.mark.asyncio
async def test_transient_tts_retries_once_and_one_failure_does_not_block_later_segments():
    events = []
    attempts = {}

    async def translate(text):
        return f"zh:{text}"

    async def synthesize(text, _emotion):
        attempts[text] = attempts.get(text, 0) + 1
        if text == "retry。" and attempts[text] == 1:
            raise TransientSegmentError("temporary")
        if text == "fail。":
            raise RuntimeError("broken")
        return text.encode()

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
        tts_retries=1,
    )
    await pipeline.run([Segment(0, "retry。"), Segment(1, "fail。"), Segment(2, "later。")])

    assert attempts["retry。"] == 2
    assert [event["segment_id"] for event in events if event["type"] == "segment.audio_error"] == [1]
    assert [event["segment_id"] for event in events if event["type"] == "segment.audio"] == [0, 2]
    assert [event for event in events if event["type"] != "segment.translated"][-1]["type"] == "turn.completed"


@pytest.mark.asyncio
async def test_translation_retries_transient_failure_and_keeps_error_code_stable():
    events = []
    attempts = 0

    async def translate(_text):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TransientSegmentError("upstream temporarily unavailable")
        return "translated"

    async def synthesize(_text, _emotion):
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
        translation_retries=1,
        translation_timeout=0.1,
    )
    await pipeline.run([Segment(0, "sentence")])

    await pipeline.translated()
    subtitle = next(event for event in events if event["type"] == "segment.translated")
    assert attempts == 2
    assert subtitle["zh"] == "translated"
    assert "translation_error" not in subtitle


@pytest.mark.asyncio
async def test_translation_retries_retryable_provider_status():
    events = []
    attempts = 0

    class ProviderError(RuntimeError):
        status_code = 503

    async def translate(_text):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ProviderError("upstream unavailable")
        return "recovered"

    async def synthesize(_text, _emotion):
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
        translation_retries=1,
        translation_timeout=0.1,
    )
    await pipeline.run([Segment(0, "sentence")])

    await pipeline.translated()
    subtitle = next(event for event in events if event["type"] == "segment.translated")
    assert attempts == 2
    assert subtitle["zh"] == "recovered"


@pytest.mark.asyncio
async def test_translation_timeout_degrades_without_exposing_provider_exception():
    events = []

    async def translate(_text):
        await asyncio.sleep(1)
        return "late"

    async def synthesize(_text, _emotion):
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
        translation_retries=0,
        translation_timeout=0.01,
    )
    await pipeline.run([Segment(0, "sentence")])

    await pipeline.translated()
    subtitle = next(event for event in events if event["type"] == "segment.translated")
    assert subtitle["zh"] == ""
    assert subtitle["translation_error"] == "translation_timeout"
    assert pipeline.has_translation_errors is True
    assert "late" not in subtitle.values()
    assert any(event["type"] == "segment.audio" for event in events)


@pytest.mark.asyncio
async def test_voice_stop_keeps_text_but_invalidates_audio_results():
    events = []
    tts_started = asyncio.Event()

    async def translate(text):
        return f"zh:{text}"

    async def synthesize(text, _emotion):
        tts_started.set()
        await asyncio.sleep(60)
        return b"late"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 2),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
    )
    running = asyncio.create_task(pipeline.run([Segment(0, "止めて。")]))
    await tts_started.wait()
    await pipeline.stop_voice()
    await running

    assert any(event["type"] == "segment.ready" for event in events)
    assert not any(event["type"] == "segment.audio" for event in events)
    assert any(
        event["type"] == "segment.audio_error" and event["reason"] == "voice_stopped"
        for event in events
    )
    assert [event for event in events if event["type"] != "segment.translated"][-1]["type"] == "turn.completed"


@pytest.mark.asyncio
async def test_turn_cancel_drops_late_events_and_never_completes():
    events = []
    started = asyncio.Event()

    async def translate(text):
        started.set()
        await asyncio.sleep(0.02)
        return "late translation"

    async def synthesize(text, _emotion):
        await asyncio.sleep(60)
        return b"late audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 3),
        emit=events.append,
        translate=translate,
        synthesize=synthesize,
    )
    running = asyncio.create_task(pipeline.run([Segment(0, "キャンセル。")]))
    await started.wait()
    await pipeline.cancel()
    await running

    assert [event["type"] for event in events] == ["turn.started", "segment.ready", "turn.cancelled"]


@pytest.mark.asyncio
async def test_batch_translation_fires_first_segment_immediately_and_batches_rest():
    events: list[dict] = []
    single_calls: list[str] = []
    batch_calls: list[list[int]] = []
    first_ready_seen = asyncio.Event()

    async def emit(event: dict) -> None:
        events.append(event)
        if event.get("type") == "segment.ready" and event.get("segment_id") == 0:
            first_ready_seen.set()

    async def translate(text: str) -> str:
        single_calls.append(text)
        return f"single:{text}"

    async def translate_batch(segments: list[Segment]) -> dict[int, str]:
        batch_calls.append([s.id for s in segments])
        return {s.id: f"batch:{s.text}" for s in segments}

    async def synthesize(_text: str, _emotion: str) -> bytes:
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=emit,
        translate=translate,
        translate_batch=translate_batch,
        batch_window=5.0,
        synthesize=synthesize,
    )
    await pipeline.start()
    pipeline.submit(Segment(0, "一。"))
    # First sentence must commit without waiting for subsequent segments or batch_window.
    await asyncio.wait_for(first_ready_seen.wait(), timeout=0.5)
    pipeline.submit(Segment(1, "二。"))
    pipeline.submit(Segment(2, "三。"))
    await pipeline.finish(segment_count=3)
    await pipeline.translated()

    assert single_calls == ["一。"]
    assert batch_calls == [[1, 2]]
    subtitles = [e for e in events if e["type"] == "segment.translated"]
    assert [e["zh"] for e in subtitles] == ["single:一。", "batch:二。", "batch:三。"]


@pytest.mark.asyncio
async def test_batch_translation_isolates_missing_item_and_batch_failure():
    # 1. Partial batch response: valid items keep batch result, only missing item falls back.
    events: list[dict] = []
    single_calls: list[str] = []

    async def translate_partial(text: str) -> str:
        single_calls.append(text)
        if text == "二。":
            raise RuntimeError("boom")
        return f"single:{text}"

    async def batch_missing_one(segments: list[Segment]) -> dict[int, str]:
        return {s.id: f"batch:{s.text}" for s in segments if s.id != 2}

    async def synthesize(_text: str, _emotion: str) -> bytes:
        return b"audio"

    pipeline = SegmentPipeline(
        TurnIdentity("conversation", "turn", 1),
        emit=events.append,
        translate=translate_partial,
        translate_batch=batch_missing_one,
        translation_retries=0,
        synthesize=synthesize,
    )
    await pipeline.run([Segment(0, "零。"), Segment(1, "一。"), Segment(2, "二。"), Segment(3, "三。")])

    await pipeline.translated()
    subtitles = [e for e in events if e["type"] == "segment.translated"]
    assert sorted((e["segment_id"], e["zh"], e.get("translation_error")) for e in subtitles) == [
        (0, "single:零。", None),
        (1, "batch:一。", None),
        (2, "", "translation_unavailable"),
        (3, "batch:三。", None),
    ]
    assert single_calls == ["零。", "二。"]

    # 2. Whole batch failure: falls back independently per segment so one failing sentence does not break others.
    events2: list[dict] = []

    async def batch_raises(_segments: list[Segment]) -> dict[int, str]:
        raise ConnectionError("batch_down")

    pipeline2 = SegmentPipeline(
        TurnIdentity("conversation", "turn", 2),
        emit=events2.append,
        translate=translate_partial,
        translate_batch=batch_raises,
        translation_retries=0,
        synthesize=synthesize,
    )
    await pipeline2.run([Segment(0, "零。"), Segment(1, "一。"), Segment(2, "二。"), Segment(3, "三。")])

    await pipeline2.translated()
    subtitles2 = [e for e in events2 if e["type"] == "segment.translated"]
    assert sorted((e["segment_id"], e["zh"], e.get("translation_error")) for e in subtitles2) == [
        (0, "single:零。", None),
        (1, "single:一。", None),
        (2, "", "translation_unavailable"),
        (3, "single:三。", None),
    ]
