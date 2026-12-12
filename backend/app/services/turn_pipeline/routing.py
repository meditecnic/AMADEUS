from app.services.search import SearchEvidenceError, search_service
from app.services.turn_tool_orchestrator import web_search_query


async def execute_tool_call(name: str, arguments_str: str) -> str:
    if name == "web_search":
        query = web_search_query(arguments_str)
        response = await search_service.search(query)
        if response.failure_code is not None:
            raise SearchEvidenceError(response.failure_code)
        return response.render()
    else:
        return f"Error: Tool {name} not found."


def should_force_search(user_msg: str) -> bool:
    import re
    patterns = [
        # Chinese
        r"天气", r"气温", r"温度", r"降水", r"下雨", r"下雪", r"台风", r"今天.*怎么样",
        r"新闻", r"资讯", r"实时", r"最新", r"search", r"查一下", r"查询", r"查查",
        # Japanese
        r"天気", r"気温", r"降水", r"天候", r"ニュース", r"調べる", r"検索",
        # English
        r"\bweather\b", r"\bforecast\b", r"\btemperature\b", r"\bnews\b",
        r"\bsearch\b", r"\blook up\b", r"\bcurrent events\b",
    ]
    return any(re.search(p, user_msg, re.IGNORECASE) for p in patterns)
