"""Provider HTTP and chat WebSocket regressions for reasoning embedded in content."""

import asyncio
import json
from threading import Event
from time import monotonic
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from pipeline_patch import patch_pipeline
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


def _compatible(handler, model="offline-model"):
    return OpenAICompatibleAdapter(
        provider_id="custom",
        base_url="https://model.example/v1",
        default_model=model,
        message_builder=DeepSeekService().build_persona_messages,
        transport=httpx.MockTransport(handler),
    )


def _adapter(provider, handler, monkeypatch):
    if provider == "compatible":
        return _compatible(handler)
    if provider == "minimax":
        return _AsModel(_compatible(handler), MINIMAX)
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


MINIMAX = "MiniMax-M2"
SECRET_CODE = "<think>例は `x </think> 例`。"


class _Broken(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for event in _chat_events(self.chunks):
            yield f"data: {json.dumps(event)}\n\n".encode()
        raise httpx.ReadError("offline stream interrupted")


class _AsModel:

    def __init__(self, adapter, model):
        self._adapter = adapter
        self._model = model

    def __getattr__(self, name):
        return getattr(self._adapter, name)

    def get_chat_stream(self, **kwargs):
        return self._adapter.get_chat_stream(**{**kwargs, "model": self._model})


def _whole_turn(app_client, monkeypatch, chunks, *, model=None, subtitle=TRANSLATION):
    async def handler(request):
        payload = json.loads(request.content)
        if payload.get("stream"):
            return _sse(_chat_events(chunks))
        if payload.get("response_format"):
            return _completion("{}")
        return _completion(subtitle)

    provider = _compatible(handler)
    patch_pipeline(monkeypatch, "deepseek_service", _AsModel(provider, model) if model else provider)
    synthesize = AsyncMock(return_value=b"fake-offline-audio")
    monkeypatch.setattr(chat_ws.tts_manager, "synthesize_async", synthesize)
    session_id = f"think-{uuid4()}"
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        ws.send_json({"type": "auth", "protocol_version": 2, "client": "desktop", "enable_tts": True})
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "chat.send", "content": "こんにちは"})
        frames = list(_turn_frames(ws, "turn.completed"))
    conversation_id = next(f["conversation_id"] for f in frames if f["type"] == "turn.started")
    result = app_client.get(f"/api/conversations/{conversation_id}/messages", params={"session_id": session_id})
    assert result.status_code == 200
    history = [row["content"] for row in result.json() if row["role"] == "assistant"]
    assert PRIVATE not in json.dumps(frames) + "".join(history)
    return frames, [call.args[0] for call in synthesize.await_args_list], history


def _one_answer(frames, spoken, history, expected):
    assert frames[-1]["type"] == "turn.completed"
    segments = [f for f in frames if f["type"] == "segment.ready"]
    assert [(f["ja"], f["zh"]) for f in segments] == [(expected, TRANSLATION)]
    assert spoken == [expected]
    assert history == [f"[EMO:neutral] {expected}"]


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
        pytest.param([f"{SECRET_CODE}{PRIVATE} 奇数の ` を含む。</think>[EMO:neutral] {REPLY}"], TRANSLATION, REPLY,
                     id="odd-backtick-after-code-example"),
        pytest.param([f"[EMO:neutral] 終了タグは</think>よ。"], TRANSLATION, "終了タグは</think>よ。",
                     id="literal-closing-after-emo"),
        pytest.param(["<think>タグは `</think>` で閉じるの。"], TRANSLATION,
                     "<think>タグは `</think>` で閉じるの。", id="literal-leading-code"),
    ],
)
def test_chat_frames_contain_only_the_answer(app_client, monkeypatch, chunks, subtitle, expected):
    _one_answer(*_whole_turn(app_client, monkeypatch, chunks, subtitle=subtitle), expected)


@pytest.mark.timeout(12)
@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param([f"{PRIVATE}</think>[EMO:neutral] {REPLY}"], id="close-only"),
        pytest.param([f" {PRIVATE[:12]}", f"{PRIVATE[12:]}</th", "ink>\n", f"[EMO:neutral] {REPLY}"], id="close-only-split"),
        pytest.param([f"{PRIVATE} a `tick</think>[EMO:neutral] {REPLY}"], id="close-only-odd-backtick"),
        pytest.param([f"<think>{PRIVATE}</think>[EMO:neutral] {REPLY}"], id="opener-present"),
    ],
)
def test_chat_frames_drop_reasoning_when_the_template_omits_the_opener(app_client, monkeypatch, chunks):
    _one_answer(*_whole_turn(app_client, monkeypatch, chunks, model=MINIMAX), REPLY)


@pytest.mark.timeout(12)
def test_chat_frames_keep_the_answer_when_thinking_quotes_the_closer(app_client, monkeypatch):
    chunks = [f"{PRIVATE} 終了の例は </think> よ。", f"</think>[EMO:neutral] {REPLY}"]
    frames, spoken, history = _whole_turn(app_client, monkeypatch, chunks, model=MINIMAX)
    assert frames[-1]["type"] == "turn.completed"
    assert spoken == [f"よ。</think> {REPLY}"]
    assert history == [f"[EMO:neutral] よ。</think> {REPLY}"]


SENTENCES = ["実験は成功したわ。", "次の実験も進めるわ。", "今日はここまでにしましょう。"]


@pytest.mark.timeout(12)
def test_chat_turn_without_an_emotion_tag_keeps_every_sentence(app_client, monkeypatch):
    frames, spoken, history = _whole_turn(app_client, monkeypatch, SENTENCES)
    assert frames[-1]["type"] == "turn.completed"
    assert [f["ja"] for f in frames if f["type"] == "segment.ready"] == SENTENCES
    assert spoken == SENTENCES
    assert history == ["[EMO:neutral] " + "".join(SENTENCES)]


@pytest.mark.timeout(12)
@pytest.mark.parametrize(
    "chunks, expected",
    [
        pytest.param(["<think> は `例 </th", "ink> ここまで` と", "書くの。"], "<think> は `例 </think> ここまで` と書くの。",
                     id="closer-in-code-after-opener"),
        pytest.param(["「終了例 </think>[EMO:neutral] 答え」は例文よ。"], "「終了例 </think> 答え」は例文よ。",
                     id="closer-and-tag-in-quotes"),
        pytest.param(["例は `prefix </think>[EMO:neutral] 本文` と書くの。"], "例は `prefix </think> 本文` と書くの。",
                     id="closer-and-tag-in-code"),
    ],
)
def test_chat_turn_keeps_text_that_quotes_the_closer(app_client, monkeypatch, chunks, expected):
    frames, spoken, history = _whole_turn(app_client, monkeypatch, chunks)
    assert frames[-1]["type"] == "turn.completed"
    assert [f["ja"] for f in frames if f["type"] == "segment.ready"] == [expected]
    assert spoken == [expected]
    assert history == [f"[EMO:neutral] {expected}"]


@pytest.mark.timeout(12)
@pytest.mark.parametrize("provider, lead", [
    *[(provider, lead) for provider in ("deepseek", "compatible") for lead in ("[EMO:neutral] ", "")],
    ("minimax", "[EMO:neutral] "),
], ids=lambda value: value.strip() or "untagged" if value != "[EMO:neutral] " else "tagged")
@pytest.mark.parametrize("interrupted", [False, True], ids=["complete", "interrupted"])
def test_plain_chat_first_sentence_arrives_before_the_rest(app_client, monkeypatch, provider, interrupted, lead):
    release = Event()
    arrival = []

    class GatedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            first, = _chat_events([f"{lead}{REPLY}"])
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

    patch_pipeline(monkeypatch, "deepseek_service", _adapter(provider, handler, monkeypatch))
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
            if interrupted:
                # The failed turn ends once its interruption notice is stored.
                later.append(ws.receive_json())
        finally:
            release.set()

    if interrupted:
        assert [f.get("code", f["type"]) for f in later[-2:]] == ["turn_failed", "turn.history_saved"]
    else:
        assert later[-1]["type"] == "turn.completed"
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
        pytest.param(
            [f"<think>{PRIVATE} a `tick</think>{REPLY} と `x` を書く"],
            f"<think>{PRIVATE} a `tick</think>{REPLY} と `x` を書く",
            id="ambiguous-backtick-keeps-everything",
        ),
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


async def _streamed(parts, model, *, broken=False):
    async def handler(_request):
        return httpx.Response(200, stream=_Broken(parts)) if broken else _sse(_chat_events(parts))

    content = []
    async for chunk in _compatible(handler, model).get_chat_stream([], api_key="offline"):
        content.append(chunk.get("content") or "")
    return "".join(content)


@pytest.mark.parametrize("model", [MINIMAX, "minimaxai/minimax-m2.1:free", "Qwen3-235B-A22B-Thinking-2507"])
@pytest.mark.parametrize(
    "parts",
    [
        pytest.param([f"{PRIVATE}</think>[EMO:neutral] {REPLY}"], id="close-only"),
        pytest.param([PRIVATE, " a `tick</th", f"ink>[EMO:neutral] {REPLY}"], id="close-only-odd-backtick"),
        pytest.param([f"<think>{PRIVATE}</think>[EMO:neutral] {REPLY}"], id="opener-present"),
    ],
)
async def test_stream_drops_reasoning_for_templates_that_open_it_in_the_prompt(parts, model):
    assert await _streamed(parts, model) == f"[EMO:neutral] {REPLY}"


@pytest.mark.parametrize("model", ["offline-model", "MiniMax-M2.5", "minimax-m2-her", "Qwen3-235B-A22B-Instruct-2507"])
async def test_stream_leaves_a_bare_closer_alone_for_other_models(model):
    parts = [f"{PRIVATE}</think>[EMO:neutral] {REPLY}"]
    assert await _streamed(parts, model) == parts[0]


async def test_unfinished_reasoning_is_released_on_a_normal_end_but_not_on_an_error():
    assert await _streamed([PRIVATE], MINIMAX) == PRIVATE

    async def handler(_request):
        return httpx.Response(200, stream=_Broken([PRIVATE]))

    released = []
    with pytest.raises(httpx.ReadError):
        async for chunk in _compatible(handler, MINIMAX).get_chat_stream([], api_key="offline"):
            released.append(chunk)
    assert not released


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
