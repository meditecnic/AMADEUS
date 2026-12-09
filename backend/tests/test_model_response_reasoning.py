"""Provider HTTP and chat WebSocket regressions for reasoning embedded in content."""

import json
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


@pytest.mark.timeout(12)
@pytest.mark.parametrize(
    "chunks, subtitle",
    [
        pytest.param([f"<think>{PRIVATE}</think>[EMO:neutral] {REPLY}"], TRANSLATION, id="paired"),
        pytest.param(["<th", f"ink>{PRIVATE}</th", f"ink>[EMO:neutral] {REPLY}"], TRANSLATION, id="split"),
        pytest.param([PRIVATE[:12], PRIVATE[12:], "</th", f"ink>[EMO:neutral] {REPLY}"], TRANSLATION, id="close-only"),
        pytest.param([f"[EMO:neutral] {REPLY}"], f"<think>{PRIVATE}</think>{TRANSLATION}", id="subtitle"),
    ],
)
def test_chat_frames_contain_only_the_answer(app_client, monkeypatch, chunks, subtitle):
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
        frames = []
        for _ in range(100):
            frame = ws.receive_json()
            frames.append(frame)
            if frame["type"] in {"turn.completed", "turn.cancelled", "error"}:
                break

    assert frames[-1]["type"] == "turn.completed"
    segments = [f for f in frames if f["type"] == "segment.ready"]
    assert [(f["ja"], f["zh"]) for f in segments] == [(REPLY, TRANSLATION)]
    for frame in frames:
        payload = json.dumps(frame, ensure_ascii=False)
        assert PRIVATE not in payload
        assert "<think>" not in payload and "</think>" not in payload
    assert [call.args[0] for call in synthesize.await_args_list] == [REPLY]
    conversation_id = next(f["conversation_id"] for f in frames if f["type"] == "turn.started")
    result = app_client.get(f"/api/conversations/{conversation_id}/messages", params={"session_id": session_id})
    assert result.status_code == 200
    assert [row["content"] for row in result.json() if row["role"] == "assistant"] == [f"[EMO:neutral] {REPLY}"]


@pytest.mark.parametrize("provider", ["compatible", "deepseek", "responses", "gemini"])
async def test_adapter_filters_deltas_before_yielding(provider, monkeypatch):
    chunks = ["<thi", f"nk>{PRIVATE}</thi", f"nk>{REPLY}", "<th"]
    if provider == "responses":
        events = [{"type": "response.output_text.delta", "delta": text} for text in chunks]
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
    assert [chunk["content"] for chunk in output if chunk.get("content")] == [REPLY]
    assert PRIVATE not in json.dumps(output)


@pytest.mark.parametrize(
    "parts, expected",
    [
        pytest.param([f"<think>{PRIVATE}\n"], "", id="unclosed"),
        pytest.param([PRIVATE, "</thi"], "", id="truncated-close-only"),
        pytest.param([f"<think>{PRIVATE}</think>", "HTML の `<th", "ink>abc</think>` は例。"], "HTML の `<think>abc</think>` は例。", id="literal-code"),
        pytest.param(
            [f"<think>{PRIVATE}</think>HTML の「<th", "ink>」と「</think>」は例。"],
            "HTML の「<think>」と「</think>」は例。",
            id="literal-quoted",
        ),
        pytest.param([f"<think>{PRIVATE}</think>{REPLY}<think>more</think>続けるわ。"], REPLY + "続けるわ。", id="multiple"),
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
    text = f"{PRIVATE}</think>\n{output}"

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
    events = _chat_events([PRIVATE])
    events.append({"choices": [{"delta": {"tool_calls": [call]}}]})
    events.extend(_chat_events(["</think>", REPLY]))

    async def handler(_request):
        return _sse(events)

    adapter = _compatible(handler)
    output = [chunk async for chunk in adapter.get_chat_stream([], api_key="offline")]
    assert [chunk["tool_calls"] for chunk in output if chunk.get("tool_calls")] == [[call]]
    assert "".join(chunk["content"] for chunk in output if chunk.get("content")) == REPLY
