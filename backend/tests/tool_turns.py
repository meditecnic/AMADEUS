"""The messages of one finished lookup, as a turn sends them to the model."""

from app.services.turn_tool_orchestrator import web_result_text


def tool_exchange(name: str, arguments: str, result: str, call_id: str = "call-1") -> list[dict]:
    return [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}]},
        {"role": "tool", "tool_call_id": call_id, "name": name, "content": result},
    ]


def searched(query: str, body: str) -> list[dict]:
    return tool_exchange("web_search", "{}", web_result_text(query, body))
