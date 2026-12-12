"""Provider HTTP and chat WebSocket regressions for reasoning embedded in content."""

import asyncio
import json
from threading import Event
from time import monotonic
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.routers import chat_ws
from app.services.deepseek import DeepSeekService
from app.services.provider_adapters import GeminiAdapter, OpenAICompatibleAdapter, OpenAIResponsesAdapter

REPLY = "実験は成功したわ。"
TRANSLATION = "实验成功了。"
PRIVATE = "We need to reason privately before answering."


def _sse(events):
    return httpx.Response(
        200,
        text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
        headers={"content-type": "text/event-stream"},
    )


def _chat_events(chunks):
    return [{"choices": [{"delta": {"content": chunk}}]} for chunk in chunks]


def _completion(content):
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": content, "reasoning_content": PRIVATE}}]},
    )


def _compatible(handler):
    return OpenAICompatibleAdapter(
        provider_id="custom",
        base_url="https://model.example/v1",
        default_model="offline-model",
        message_builder=DeepSeekService().build_persona_messages,
        transport=httpx.MockTransport(handler),
    )


def _adapter(provider, handler, monkeypatch):
    if provider == "compatible":
        return _compatible(handler)
    if provider == "deepseek":
        async def send(_transport, request):
            return await handler(request)

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
        return DeepSeekService()
    adapter_type = {"responses": OpenAIResponsesAdapter, "gemini": GeminiAdapter}[provider]
    return adapter_type(
        message_builder=DeepSeekService().build_persona_messages,
        transport=httpx.MockTransport(handler),
    )


def _turn_frames(ws, stop_at):
    for _ in range(100):
        frame = ws.receive_json()
        yield frame
        if frame["type"] in {stop_at, "turn.completed", "turn.cancelled", "error"}:
            return
    pytest.fail(f"turn did not reach {stop_at}")


@pytest.mark.timeout(12)
@pytest.mark.parametrize(
    "chunks, subtitle, expected",
    [
        pytest.param([f"<think>{PRIVATE}</think>[EMO:neutral] {REPLY}"], TRANSLATION, REPLY, id="paired"),
        pytest.param([" \n<t", f"hink>{PRIVATE}</th", f"ink>[EMO:neutral] {REPLY}"], TRANSLATION, REPLY, id="split"),
        pytest.param([f"[EMO:neutral] {REPLY}"], f"<think>{PRIVATE}</think>{TRANSLATION}", REPLY, id="subtitle"),
        pytest.param(["<th", "ink>タグは推論を囲むのに使うわ。"], TRANSLATION,
                     "<think>タグは推論を囲むのに使うわ。", id="literal-leading"),
        pytest.param(["例えば <th", "ink> を書くと、モデルが推論を始めるの。"], TRANSLATION,
                     "例えば <think> を書くと、モデルが推論を始めるの。", id="literal-inline"),
        pytest.param(["終了タグは</th", "ink>よ。"], TRANSLATION, "終了タグは</think>よ。", id="literal-closing"),
        pytest.param([f"<think>{PRIVATE} Maybe a `code span, then</think>[EMO:neutral] {REPLY}"], TRANSLATION, REPLY,
                     id="odd-backtick"),
        pytest.param(["<think>We may write a `", "snippet, then</th", f"ink>[EMO:neutral] {REPLY}"], TRANSLATION, REPLY,
                     id="odd-backtick-split"),
        pytest.param([f"{PRIVATE}</think>[EMO:neutral] {REPLY}"], TRANSLATION, REPLY, id="close-only"),
        pytest.param([f" {PRIVATE[:12]}", f"{PRIVATE[12:]}</th", "ink>\n", f"[EMO:neutral] {REPLY}"], TRANSLATION, REPLY,
                     id="close-only-split"),
        pytest.param([f"[EMO:neutral] 終了タグは</think>よ。"], TRANSLATION, "終了タグは</think>よ。",
                     id="literal-closing-after-emo"),
        pytest.param(["<think>タグは `</think>` で閉じるの。"], TRANSLATION,
                     "<think>タグは `</think>` で閉じるの。", id="literal-leading-code"),
    ],
)
def test_chat_frames_contain_only_the_answer(app_client, monkeypatch, chunks, subtitle, expected):
    async def handler(request):
        payload = json.loads(request.content)
        if payload.get("stream"):
            return _sse(_chat_events(chunks))
        if payload.get("response_format"):
            return _completion("{}")
        return _completion(subtitle)

    monkeypatch.setattr(chat_ws, "deepseek_service", _compatible(handler))
    synthesize = AsyncMock(return_value=b"fake-offline-audio")
    monkeypatch.setattr(chat_ws.tts_manager, "synthesize_async", synthesize)
    session_id = f"think-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        ws.send_json({"type": "auth", "protocol_version": 2, "client": "desktop", "enable_tts": True})
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "chat.send", "content": "こんにちは"})
        frames = list(_turn_frames(ws, "turn.completed"))

    assert frames[-1]["type"] == "turn.completed"
    segments = [f for f in frames if f["type"] == "segment.ready"]
    assert [(f["ja"], f["zh"]) for f in segments] == [(expected, TRANSLATION)]
    assert PRIVATE not in json.dumps(frames)
    assert [call.args[0] for call in synthesize.await_args_list] == [expected]
    conversation_id = next(f["conversation_id"] for f in frames if f["type"] == "turn.started")
    result = app_client.get(f"/api/conversations/{conversation_id}/messages", params={"session_id": session_id})
    assert result.status_code == 200
    assert [row["content"] for row in result.json() if row["role"] == "assistant"] == [f"[EMO:neutral] {expected}"]


@pytest.mark.timeout(12)
@pytest.mark.parametrize("provider", ["deepseek", "compatible"])
@pytest.mark.parametrize("interrupted", [False, True], ids=["complete", "interrupted"])
def test_plain_chat_first_sentence_arrives_before_the_rest(app_client, monkeypatch, provider, interrupted):
    release = Event()
    arrival = []

    class GatedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            first, = _chat_events([f"[EMO:neutral] {REPLY}"])
            arrival.append(monotonic())
            yield f"data: {json.dumps(first)}\n\n".encode()
            if not await asyncio.to_thread(release.wait, 2.5) or interrupted:
                raise httpx.ReadError("offline stream interrupted")
            second, = _chat_events(["次の実験も進めるわ。"])
            yield f"data: {json.dumps(second)}\n\ndata: [DONE]\n\n".encode()

    async def handler(request):
        payload = json.loads(request.content)
        if payload.get("stream"):
            return httpx.Response(200, stream=GatedStream())
        return _completion("{}" if payload.get("response_format") else TRANSLATION)

    monkeypatch.setattr(chat_ws, "deepseek_service", _adapter(provider, handler, monkeypatch))
    synthesize = AsyncMock(return_value=b"fake-offline-audio")
    monkeypatch.setattr(chat_ws.tts_manager, "synthesize_async", synthesize)
    with app_client.websocket_connect(f"/ws/chat?session_id=think-{uuid4()}") as ws:
        ws.send_json({"type": "auth", "protocol_version": 2, "client": "desktop", "enable_tts": True})
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "chat.send", "content": "こんにちは"})
        try:
            early = list(_turn_frames(ws, "segment.ready"))
            assert early[-1]["type"] == "segment.ready"
            latency = monotonic() - arrival[0]
            print(f"{provider} {interrupted=}: first segment.ready at {latency:.3f}s")
            assert early[-1]["ja"] == REPLY
            assert latency < 2.5
            audio = list(_turn_frames(ws, "segment.audio"))[-1]
            assert audio["type"] == "segment.audio" and audio["segment_id"] == 0
            # Let the upstream finish or raise only after text and audio are on the wire.
            release.set()
            later = list(_turn_frames(ws, "turn.completed"))
        finally:
            release.set()

    assert later[-1]["type"] == ("turn.cancelled" if interrupted else "turn.completed")
    assert synthesize.await_args_list[0].args[0] == REPLY
    assert [f["ja"] for f in later if f["type"] == "segment.ready"] == (
        [] if interrupted else ["次の実験も進めるわ。"]
    )


@pytest.mark.parametrize("provider", ["compatible", "deepseek", "responses", "gemini"])
async def test_adapter_filters_deltas_before_yielding(provider, monkeypatch):
    chunks = ["<thi", f"nk>{PRIVATE}</thi", f"nk>{REPLY}"] if provider == "compatible" else [
        "例は <think> です。", REPLY,
    ]
    if provider == "responses":
        events = [{"type": "response.output_text.delta", "delta": text} for text in chunks]
        events.insert(0, {"type": "response.reasoning_summary_text.delta", "delta": PRIVATE})
    elif provider == "gemini":
        events = [{"candidates": [{"content": {"parts": [{"text": text}]}}]} for text in chunks]
        events.insert(0, {"candidates": [{"content": {"parts": [{"text": PRIVATE, "thought": True}]}}]})
    else:
        events = _chat_events(chunks)
        events.insert(0, {"choices": [{"delta": {"reasoning_content": PRIVATE}}]})

    async def handler(_request):
        return _sse(events)

    adapter = _adapter(provider, handler, monkeypatch)
    output = [chunk async for chunk in adapter.get_chat_stream([], api_key="offline")]
    expected = [REPLY] if provider == "compatible" else chunks
    assert [chunk["content"] for chunk in output if chunk.get("content")] == expected
    assert PRIVATE not in json.dumps(output)


@pytest.mark.parametrize(
    "parts, expected",
    [
        pytest.param(["<th", "ink>タグ。"], "<think>タグ。", id="unclosed"),
        pytest.param(["タグの終わりは", "</thi"], "タグの終わりは</thi", id="truncated-close-only"),
        pytest.param([f"<think>{PRIVATE}</think>", "HTML の `<th", "ink>abc</think>` は例。"], "HTML の `<think>abc</think>` は例。", id="literal-code"),
        pytest.param(
            [f"<think>{PRIVATE}</think>HTML の「<th", "ink>」と「</think>」は例。"],
            "HTML の「<think>」と「</think>」は例。",
            id="literal-quoted",
        ),
        pytest.param([f"<think>{PRIVATE}<think>nested</think>more</think>{REPLY}"], REPLY, id="nested"),
        pytest.param([f"<think>{PRIVATE}</think>{REPLY}<think>例</think>"], REPLY + "<think>例</think>", id="literal-after-prefix"),
        pytest.param([f"<think>{PRIVATE} a `tick</think>{REPLY}"], REPLY, id="odd-backtick"),
        pytest.param([f"<think>{PRIVATE} a `tick</think>{REPLY} と `x` を書く"], REPLY + " と `x` を書く", id="odd-backtick-answer-code"),
        pytest.param([f"{PRIVATE}</think>[EMO:neutral] {REPLY}"], f"[EMO:neutral] {REPLY}", id="close-only"),
        pytest.param([f"{PRIVATE} a `tick</think>[EMO:neutral] {REPLY}"], f"[EMO:neutral] {REPLY}", id="close-only-odd-backtick"),
        pytest.param(["終了タグは</think>よ。"], "終了タグは</think>よ。", id="close-only-literal"),
        pytest.param(['終了タグは"</think>"と書くの。', "[EMO:neutral] 次"], '終了タグは"</think>"と書くの。[EMO:neutral] 次', id="close-only-quoted"),
        pytest.param([f"[EMO:neutral] 終了は</think>。"], "[EMO:neutral] 終了は</think>。", id="close-after-emo-literal"),
    ],
)
async def test_stream_preserves_literal_examples(parts, expected):
    async def handler(_request):
        return _sse(_chat_events(parts))

    output = [chunk async for chunk in _compatible(handler).get_chat_stream([], api_key="offline")]
    assert "".join(chunk["content"] for chunk in output if chunk.get("content")) == expected


@pytest.mark.parametrize("provider", ["compatible", "deepseek", "responses", "gemini"])
@pytest.mark.parametrize("task", ["summary", "structured"])
async def test_nonstream_summary_and_structured_results(provider, task, monkeypatch):
    literal = {"fact": "<think>HTML</think>"}
    output = json.dumps(literal) if task == "structured" else REPLY
    text = f"<think>{PRIVATE}</think>\n{output}"

    async def handler(_request):
        if provider == "responses":
            return httpx.Response(200, json={"output": [
                {"type": "reasoning", "content": [{"text": PRIVATE}]},
                {"type": "message", "content": [{"text": text}]},
            ]})
        if provider == "gemini":
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [
                {"text": PRIVATE, "thought": True}, {"text": text},
            ]}}]})
        return _completion(text)

    adapter = _adapter(provider, handler, monkeypatch)
    history = [{"role": "user", "content": "こんにちは"}]
    if task == "structured":
        assert await adapter.complete_json(history, api_key="offline") == literal
    else:
        assert await adapter.compress_history(history, api_key="offline") == REPLY


async def test_tool_call_survives_when_the_prefix_is_reasoning():
    call = {"index": 0, "id": "offline-call", "function": {"name": "recall_memory", "arguments": "{}"}}
    events = _chat_events([f"<think>{PRIVATE}"])
    events.append({"choices": [{"delta": {"tool_calls": [call]}}]})
    events.extend(_chat_events(["</think>", REPLY]))

    async def handler(_request):
        return _sse(events)

    adapter = _compatible(handler)
    output = [chunk async for chunk in adapter.get_chat_stream([], api_key="offline")]
    assert [chunk["tool_calls"] for chunk in output if chunk.get("tool_calls")] == [[call]]
    assert "".join(chunk["content"] for chunk in output if chunk.get("content")) == REPLY


@pytest.mark.parametrize(
    "text",
    ["<think>タグは推論を囲む。", "例は <think> タグ。", "終了タグは </think>。", "「<think>タグ」と書く。"],
)
async def test_nonstream_literal_tags_survive(text):
    async def handler(_request):
        return _completion(text)

    adapter = _compatible(handler)
    assert await adapter.translate_to_zh(REPLY, api_key="offline") == text
