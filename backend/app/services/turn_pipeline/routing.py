from app.services.search import SearchEvidenceError, search_service
from app.services.turn_tool_orchestrator import web_search_query


class WebEvidence(str):
    def __new__(cls, response):
        evidence = super().__new__(cls, response.render())
        evidence.response = response
        return evidence


async def execute_tool_call(name: str, arguments_str: str) -> str:
    if name == "web_search":
        response = await search_service.search(web_search_query(arguments_str))
    elif name == "web_fetch":
        response = await search_service.fetch(web_search_query(arguments_str))
    else:
        return f"Error: Tool {name} not found."
    if response.failure_code is not None:
        raise SearchEvidenceError(response.failure_code, reason=response.degraded_reason, hint=response.hint)
    return WebEvidence(response)


def should_force_search(user_msg: str) -> bool:
    import re
    patterns = [
        # Chinese
        r"天气", r"气温", r"温度", r"降水", r"下雨", r"下雪", r"台风", r"今天.*怎么样",
        r"新闻", r"资讯", r"实时", r"最新", r"search", r"查一下", r"查询", r"查查",
        r"搜一下", r"搜一搜", r"搜搜", r"搜下", r"搜索",
        # Japanese
        r"天気", r"気温", r"降水", r"天候", r"ニュース", r"調べる", r"検索",
        # English
        r"\bweather\b", r"\bforecast\b", r"\btemperature\b", r"\bnews\b",
        r"\bsearch\b", r"\blook up\b", r"\bcurrent events\b",
    ]
    return any(re.search(p, user_msg, re.IGNORECASE) for p in patterns)
