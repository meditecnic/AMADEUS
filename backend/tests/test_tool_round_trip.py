"""What each provider sent with a tool call goes back to it unchanged, next to the results.

The real adapters talk to a local transport. Their streamed chunks run through the reply reader, and the message it
hands back is sent out again by the same adapter.
"""

import json
from types import SimpleNamespace

import httpx
import pytest

from app.services.provider_adapters import GeminiAdapter, OpenAICompatibleAdapter, OpenAIResponsesAdapter
from app.services.provider_runtime import deepseek_service
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.turn_pipeline.session_state import SessionState
from tool_turns import searched

TOOLS = [{"type": "function", "function": {
    "name": "web_search", "description": "Search.", "parameters": {"type": "object", "properties": {}}}}]


class Wire:
    def __init__(self, events: list[dict]):
        self.events = events
        self.bodies: list[dict] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        events = [*self.events, {"candidates": [{"finishReason": "STOP"}]}]
        text = "".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events) + "data: [DONE]\n\n"
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})


async def _round_trip(kind, model: str, events: list[dict]) -> dict:
    wire = Wire(events)
    options = {"message_builder": deepseek_service.build_persona_messages,
               "transport": httpx.MockTransport(wire.handle)}
    if kind is OpenAICompatibleAdapter:
        options |= {"provider_id": "custom", "base_url": "https://compat.example/v1", "default_model": model}
    adapter = kind(**options)
    snapshot = SimpleNamespace(
        adapter=adapter, provider_id=adapter.provider_id, model_id=model, temperature=None, reasoning_effort=None,
        context_window=None, max_output_tokens=None,
    )
    session = SessionState("round-trip")
    session.api_key = "placeholder-key"
    asked = [{"role": "user", "content": "最近どう？"}]
    message = {}
    _, _, calls, _ = await get_clean_text_stream(
        asked, "", session, tools=TOOLS, provider_snapshot=snapshot, reply_message=message,
    )
    results = [
        {**searched("q", f"result {index}")[1], "tool_call_id": call_id}
        for index, call_id in enumerate(calls)
    ]
    async for _ in adapter.get_chat_stream(
        [*asked, message, *results], api_key="placeholder-key", system_prompt="PERSONA", tools=TOOLS,
        tool_choice="none", model=model,
    ):
        pass
    return wire.bodies[-1]


@pytest.mark.parametrize(("delta", "kept"), [
    ({"reasoning_content": "Look it up."}, {"reasoning_content": "Look it up."}),
    ({"reasoning": "Look it up.", "reasoning_details": [{"type": "reasoning.encrypted", "data": "abc"}]},
     {"reasoning": "Look it up.", "reasoning_details": [{"type": "reasoning.encrypted", "data": "abc"}]}),
])
async def test_a_chat_endpoint_gets_its_reasoning_back(delta, kept):
    call = {"id": "c1", "type": "function", "function": {"name": "web_search", "arguments": '{"query":"q"}'},
            "extra_content": {"google": {"thought_signature": "sig"}}}
    body = await _round_trip(OpenAICompatibleAdapter, "muse-30b", [
        {"choices": [{"delta": delta}]}, {"choices": [{"delta": {"tool_calls": [{"index": 0, **call}]}}]},
    ])

    assert body["messages"][-2] == {"role": "assistant", "content": None, "tool_calls": [call], **kept}
    assert (body["messages"][-1]["role"], body["messages"][-1]["tool_call_id"]) == ("tool", "c1")
    assert body["tool_choice"] == "none"


async def test_openai_gets_its_reasoning_items_back():
    reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "abc"}
    call = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "web_search",
            "arguments": '{"query":"q"}'}
    body = await _round_trip(OpenAIResponsesAdapter, "gpt-6-luna", [
        {"type": "response.output_item.done", "output_index": 0, "item": reasoning},
        {"type": "response.output_item.added", "output_index": 1, "item": {**call, "arguments": ""}},
        {"type": "response.function_call_arguments.delta", "output_index": 1, "item_id": "fc_1",
         "delta": call["arguments"]},
        {"type": "response.output_item.done", "output_index": 1, "item": call},
    ])

    assert body["input"][-3:-1] == [reasoning, call]
    answer = body["input"][-1]
    assert (answer["type"], answer["call_id"]) == ("function_call_output", "call_1")
    assert answer["output"].endswith("result 0")
    assert "result 0" not in body["instructions"]


async def test_gemini_gets_its_signed_parts_back_and_all_results_in_one_message():
    parts = [
        {"functionCall": {"name": "web_search", "args": {"query": "a"}}, "thoughtSignature": "sig"},
        {"functionCall": {"name": "web_search", "args": {"query": "b"}, "id": "given"}},
    ]
    body = await _round_trip(GeminiAdapter, "gemini-4-hydrogen", [
        {"candidates": [{"content": {"parts": [part]}}]} for part in parts
    ])

    assert body["contents"][-2] == {"role": "model", "parts": parts}
    assert body["contents"][-1]["role"] == "user"
    answers = [part["functionResponse"] for part in body["contents"][-1]["parts"]]
    assert [answer.get("id") for answer in answers] == [None, "given"]
    assert [answer["response"]["result"][-8:] for answer in answers] == ["result 0", "result 1"]
    assert body["toolConfig"] == {"functionCallingConfig": {"mode": "NONE"}}
    assert "result 0" not in json.dumps(body["systemInstruction"])
    [declared] = body["tools"][0]["functionDeclarations"]
    # `parameters` knows only an OpenAPI subset: additionalProperties there makes Gemini refuse the whole request.
    assert "parameters" not in declared
    assert declared["parametersJsonSchema"] == TOOLS[0]["function"]["parameters"]


def _delta(call_id, query, **fields) -> dict:
    return {**({"id": call_id} if call_id else {}), "type": "function",
            "function": {"name": "web_search", "arguments": json.dumps({"query": query})}, **fields}


@pytest.mark.parametrize("chunks", [
    pytest.param([[_delta("same", "a", index=0), _delta("same", "b", index=1)]], id="one_id_for_both"),
    pytest.param([[_delta("c1", "a")], [_delta("c2", "b")]], id="no_index"),
    pytest.param([[_delta("c1", "a", index=0)], [_delta("c2", "b", index=0)]], id="same_index"),
])
async def test_calls_made_together_stay_apart(chunks):
    body = await _round_trip(OpenAICompatibleAdapter, "muse-30b", [
        {"choices": [{"delta": {"tool_calls": calls}}]} for calls in chunks])

    called, *answers = body["messages"][-3:]
    assert [json.loads(call["function"]["arguments"])["query"] for call in called["tool_calls"]] == ["a", "b"]
    ids = [call["id"] for call in called["tool_calls"]]
    assert len(set(ids)) == 2 and ids == [answer["tool_call_id"] for answer in answers]


@pytest.mark.parametrize("numbered", [{"index": 0}, {}])
async def test_a_call_sent_in_pieces_is_one_call_and_keeps_a_late_signature(numbered):
    signature = {"google": {"thought_signature": "sig"}}
    pieces = [
        {"id": "c1", "type": "function", "function": {"name": "web_search", "arguments": '{"query":'}},
        {"function": {"arguments": '"q"}'}},
        {"extra_content": signature},
    ]
    body = await _round_trip(OpenAICompatibleAdapter, "muse-30b", [
        {"choices": [{"delta": {"tool_calls": [{**numbered, **piece}]}}]} for piece in pieces])

    [call] = body["messages"][-2]["tool_calls"]
    assert call == {"id": "c1", "type": "function", "extra_content": signature,
                    "function": {"name": "web_search", "arguments": '{"query":"q"}'}}
