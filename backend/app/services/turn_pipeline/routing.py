import json

from app.services.search import SearchEvidenceError, SearchResponse, search_service


class WebEvidence(str):
    response: SearchResponse

    def __new__(cls, response: SearchResponse):
        evidence = super().__new__(cls, response.render())
        evidence.response = response
        return evidence


async def execute_tool_call(name: str, arguments_str: str) -> str:
    arguments = json.loads(arguments_str)
    if name == "web_search":
        response = await search_service.search(arguments["query"])
    elif name == "web_fetch":
        response = await search_service.fetch(arguments["url"])
    else:
        return f"Error: Tool {name} not found."
    if response.failure_code is not None:
        raise SearchEvidenceError(response.failure_code, reason=response.degraded_reason, hint=response.hint)
    return WebEvidence(response)
