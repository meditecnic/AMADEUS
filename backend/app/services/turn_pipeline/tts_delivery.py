import asyncio
import base64
import re
from contextlib import aclosing

from app.domain.segments import clean_text_for_tts, is_meaningful_sentence
from app.services.tts_queue import tts_manager
from app.services.turn_pipeline.session_state import SessionState


def extract_sentences_from_buffer(buffer: str, is_end: bool = False):
    """
    Split the text buffer into sentences by Japanese punctuation or newlines, 
    preserving the delimiters.
    """
    sentences = []
    delimiters = {'。', '！', '？', '\n'}
    start = 0
    for i, char in enumerate(buffer):
        if char in delimiters:
            sentences.append(buffer[start:i+1])
            start = i + 1
    
    remaining = buffer[start:]
    if is_end and remaining.strip():
        sentences.append(remaining)
        remaining = ""
        
    return sentences, remaining


async def _dispatch_tts_sentences(
    session: SessionState,
    final_text: str,
    final_emotion: str,
    send_queue: asyncio.Queue,
    epoch: int,
) -> str:
    sentence_queue = asyncio.Queue()
    turn = getattr(session, "turn", None)
    full_ja_text_parts = []

    async def tts_send_callback(seq: int, payload):
        await sentence_queue.put({
            "sentence_id": seq,
            "payload": payload
        })

    tts_manager.reset_sequence(session.tts_key, tts_send_callback)

    speaking_status_sent = False

    async def sender_task():
        nonlocal speaking_status_sent
        while True:
            item = await sentence_queue.get()
            if item is None:
                sentence_queue.task_done()
                break

            if isinstance(item, Exception):
                raise item

            sentence_id = item["sentence_id"]
            payload = item.get("payload", {})
            audio_bytes = payload.get("audio")
            error = payload.get("error")
            text = payload.get("text", "")
            emotion = payload.get("emotion", "neutral")
            print(
                f"[DEBUG] sender_task sentence={sentence_id} emotion='{emotion}' "
                f"text_chars={len(text)} client_type='{session.client_type}'",
                flush=True,
            )

            if not speaking_status_sent:
                await send_queue.put((epoch, {
                    "type": "status",
                    "dsk": "speaking",
                    "state": "speaking"
                }))
                speaking_status_sent = True

            if audio_bytes is None:
                reason = "user_disabled" if not session.enable_tts else (error or "service_error")
                await send_queue.put((epoch, {
                    "type": "text_chunk",
                    "sentence_id": sentence_id,
                    "content": text,
                    "emotion": emotion,
                    "audio_degraded": True,
                    "degraded_reason": reason
                }))
                sentence_queue.task_done()
                continue

            audio_base64 = base64.b64encode(audio_bytes).decode('utf-8')

            await send_queue.put((epoch, {
                "type": "text_chunk",
                "sentence_id": sentence_id,
                "content": text,
                "emotion": emotion
            }))

            await send_queue.put((epoch, {
                "type": "audio_chunk",
                "sentence_id": sentence_id,
                "data": audio_base64
            }))
            sentence_queue.task_done()

    t2 = asyncio.create_task(sender_task())

    try:
        sentences, _ = extract_sentences_from_buffer(final_text, is_end=True)
        tts_fragment_buffer = ""
        tts_status_sent = False

        for s in sentences:
            text = s.strip()
            if not text or not is_meaningful_sentence(text):
                continue

            if len(text) < 3:
                if len(tts_fragment_buffer) > 15:
                    forced = tts_fragment_buffer
                    tts_fragment_buffer = text
                    full_ja_text_parts.append(forced)
                    tts_text = clean_text_for_tts(forced)
                    is_action_only = not is_meaningful_sentence(tts_text)
                    if session.enable_tts and not is_action_only and not (turn and turn.hidden):
                        if not tts_status_sent:
                            await send_queue.put((epoch, {
                                "type": "status",
                                "dsk": "speaking",
                                "state": "speaking",
                                "tts": "synthesizing"
                            }))
                            tts_status_sent = True
                        await tts_manager.synthesize_and_queue(session.tts_key, tts_text, final_emotion, sovits_url=session.sovits_url)
                    else:
                        reason = "user_disabled" if not session.enable_tts else "action_only"
                        await tts_manager.queue_silent(session.tts_key, forced, final_emotion, reason)
                    continue
                else:
                    tts_fragment_buffer += text
                    continue

            if tts_fragment_buffer:
                text = tts_fragment_buffer + text
                tts_fragment_buffer = ""

            full_ja_text_parts.append(text)
            tts_text = clean_text_for_tts(text)
            is_action_only = not is_meaningful_sentence(tts_text)

            if session.enable_tts and not is_action_only and not (turn and turn.hidden):
                if not tts_status_sent:
                    await send_queue.put((epoch, {
                        "type": "status",
                        "dsk": "speaking",
                        "state": "speaking",
                        "tts": "synthesizing"
                    }))
                    tts_status_sent = True
                await tts_manager.synthesize_and_queue(session.tts_key, tts_text, final_emotion, sovits_url=session.sovits_url)
            else:
                reason = "user_disabled" if not session.enable_tts else "action_only"
                await tts_manager.queue_silent(session.tts_key, text, final_emotion, reason)

        if tts_fragment_buffer:
            text = tts_fragment_buffer
            tts_fragment_buffer = ""
            full_ja_text_parts.append(text)
            tts_text = clean_text_for_tts(text)
            is_action_only = not is_meaningful_sentence(tts_text)
            clean_len = len(re.sub(r'[\s。！？!?,.、…\-—]', '', tts_text))
            if clean_len < 2:
                await tts_manager.queue_silent(session.tts_key, text, final_emotion, "too_short")
            elif session.enable_tts and not is_action_only and not (turn and turn.hidden):
                if not tts_status_sent:
                    await send_queue.put((epoch, {
                        "type": "status",
                        "dsk": "speaking",
                        "state": "speaking",
                        "tts": "synthesizing"
                    }))
                    tts_status_sent = True
                await tts_manager.synthesize_and_queue(session.tts_key, tts_text, final_emotion, sovits_url=session.sovits_url)
            else:
                reason = "user_disabled" if not session.enable_tts else "action_only"
                await tts_manager.queue_silent(session.tts_key, text, final_emotion, reason)

        await tts_manager.gather_pending(session.tts_key)
        await sentence_queue.put(None)
        await t2

    except Exception as e:
        # Broad on purpose: stop the sender task for any failure, then re-raise.
        t2.cancel()
        await sentence_queue.put(e)
        await asyncio.gather(t2, return_exceptions=True)
        raise e

    return "".join(full_ja_text_parts)


async def _dispatch_streaming_voice_tts(session: SessionState, final_text: str, emotion: str, send_queue: asyncio.Queue, epoch: int) -> str:
    sentences, _ = extract_sentences_from_buffer(final_text, is_end=True)
    delivered = []
    for sentence_id, text in enumerate(sentences or [final_text]):
        text = text.strip()
        if not text:
            continue
        delivered.append(text)
        cleaned = clean_text_for_tts(text)
        if not session.enable_tts or not is_meaningful_sentence(cleaned):
            reason = "user_disabled" if not session.enable_tts else "action_only"
            await send_queue.put((epoch, {"type": "text_chunk", "sentence_id": sentence_id, "content": text, "emotion": emotion, "audio_degraded": True, "degraded_reason": reason}))
            continue
        await send_queue.put((epoch, {"type": "text_chunk", "sentence_id": sentence_id, "content": text, "emotion": emotion}))
        stream = tts_manager.stream_pcm(cleaned, emotion, sovits_url=session.sovits_url)
        session.active_streams.add(stream)
        format_sent = False
        try:
            async with aclosing(stream) as chunks:
                async for audio_format, pcm in chunks:
                    if not format_sent and audio_format is not None:
                        await send_queue.put((epoch, {"type": "voice_audio_format", "channels": audio_format.channels, "sample_rate": audio_format.sample_rate, "sample_width": audio_format.sample_width}))
                        format_sent = True
                    await send_queue.put((epoch, {"type": "voice_audio_pcm", "data": pcm}))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Broad on purpose: any TTS stream failure degrades this sentence
            # only; the turn continues with the next one.
            print(f"[Voice TTS Error] ({type(exc).__name__})")
            await send_queue.put((epoch, {"type": "voice.audio_degraded", "sentence_id": sentence_id, "reason": "service_error"}))
        finally:
            session.active_streams.discard(stream)
    return "".join(delivered)


async def run_tts_pipeline(session: SessionState, text: str, emotion: str, send_queue: asyncio.Queue, epoch: int):
    session.is_busy = True
    try:
        await send_queue.put((epoch, {"type": "status", "dsk": "speaking", "state": "speaking", "tts": "synthesizing"}))
        await _dispatch_tts_sentences(session, text, emotion, send_queue, epoch)
        await send_queue.put((epoch, {"type": "translation", "content": ""}))
        await send_queue.put((epoch, {"type": "status", "dsk": "idle", "state": "done", "tts": "idle"}))
    except asyncio.CancelledError:
        tts_manager.cancel_pending(session.tts_key)
        raise
    except Exception as e:
        # Broad on purpose: debug-only pipeline; report any failure to the client.
        print(f"[TTS Debug Error] ({type(e).__name__})")
        await send_queue.put((epoch, {"type": "error", "message": "TTS debug error"}))
    finally:
        session.is_busy = False


async def stop_turn_voice(session: SessionState) -> None:
    session.voice_stopped_turn_id = session.active_turn_id
    if session.active_segment_pipeline is not None:
        await session.active_segment_pipeline.stop_voice()
    tts_manager.cancel_pending(session.tts_key)
