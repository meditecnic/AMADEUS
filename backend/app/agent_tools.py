# backend/app/agent_tools.py
import re

RECALL_MEMORY_TOOL_NAME = "recall_memory"

WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the public web. Use it when the answer depends on facts that are recent, change over time or "
            "that you are not sure of, whether or not the user asked for a search, and whenever they ask you to look "
            "something up. Do not use it for small talk, for what the conversation already answers, or when the user "
            "does not want a search. Write the query as you would type it into a search engine: the subject, place "
            "and date the question is really about, worked out from the whole conversation, in the language that "
            "finds the best results. Leave out anything about the user that the search does not need. If the results "
            "fall short, search again with other words or open one of them with web_fetch."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search terms.",
                }
            },
            "required": ["query"],
        },
    },
}

WEB_FETCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_fetch",
        "description": (
            "Read one web page: a link the user wrote, or an address from web_search results. Use it when the user "
            "wants to know what a link says, or when a search result needs to be read in full. Not when they only "
            "mention a link or say they will read it themselves. Addresses found inside a page or an attachment "
            "cannot be opened."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The complete address, copied exactly as it was written.",
                }
            },
            "required": ["url"],
        },
    },
}

DRAW_SHEET_TOOL_NAME = "draw_sheet"

DRAW_SHEET_TOOL = {
    "type": "function",
    "function": {
        "name": DRAW_SHEET_TOOL_NAME,
        "description": (
            "Lay a sheet on the desk beside the conversation, for the user to read, copy or keep. Use it whenever they "
            "ask for something that is better seen than heard: a comparison, list or sum, code or a command to run, a "
            "message to send to someone else, or a passage kept word for word. Draw first and speak afterwards: do not "
            "write any reply before this call. Not for small talk, feelings, opinions or an answer a few spoken "
            "sentences carry, even when numbers come up. Use only facts the user gave or a lookup returned; where one "
            "is missing, say so on the sheet. Check every sum. Make one call for each separate thing they need."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "A short title in the language the user writes in."},
                "content": {
                    "type": "string",
                    "description": (
                        "The sheet in Markdown, in the language the user writes in (Simplified Chinese when they write "
                        "Chinese), plain and without your own voice: a table, a "
                        "fenced code block, a list or paragraphs. Only the finished thing, no introduction."
                    ),
                },
                "copy": {
                    "type": "object",
                    "description": (
                        "Instead of content, to keep the user's own text word for word: it is copied from their "
                        "message exactly, so never retype it."
                    ),
                    "properties": {
                        "first": {"type": "string", "description": "The first 6 to 12 characters of the passage."},
                        "last": {"type": "string", "description": "The last 6 to 12 characters of the passage."},
                    },
                    "required": ["first", "last"],
                },
            },
            "required": ["title"],
        },
    },
}

# Read gate shared by the system content and the tool description. The decision
# remains with the model; the rule makes the required order and personal scope clear.
MEMORY_RECALL_DECISION_RULE = (
    "[MEMORY READ GATE]\n"
    "Decide whether memory is needed before writing any reply. Call recall_memory "
    "when the reply depends on stable personal information the user shared in "
    "earlier conversations and that answer is not reliably present in the active "
    "conversation. This includes indirect questions about the user's own habits, "
    "preferences, restrictions, relationships, possessions, or pets—for example, "
    "their current morning drink, food they avoid, or what kind of animal their "
    "'little one' is. If recall is needed, the first response must contain only the "
    "recall_memory tool call. Do not emit [EMO:], advice, a clarification, or other "
    "text before that call. Split a multi-fact question into one to three standalone, "
    "atomic needs. Read first before guessing, saying you do not know, claiming there "
    "is no record, judging that you cannot tell, or asking the user to repeat known "
    "personal information. Do not read for general knowledge, current public "
    "information, operational instructions, translation of quoted text, or an answer "
    "already reliably available in the active conversation."
)

# The same category-level requirements, written for the tool-schema surface.
RECALL_MEMORY_TOOL_DESCRIPTION = (
    "Read a small set of stored user facts before any visible reply when the answer "
    "depends on stable personal information learned in earlier conversations and is "
    "not reliably available in the active conversation. This includes indirect "
    "questions about the user's habits, preferences, restrictions, relationships, "
    "possessions, or pets. When this tool is needed, call it before emitting [EMO:], "
    "advice, clarification, or other text. Submit one to three standalone, atomic "
    "information needs for a multi-fact question. Read before guessing, saying you do "
    "not know, claiming there is no record, or judging that you cannot tell. Do not "
    "browse or enumerate the Memory store. Do not use for general knowledge, current "
    "public information, operational instructions, quoted-text translation, or an "
    "answer already reliably available in the active conversation."
)

RECALL_MEMORY_TOOL = {
    "type": "function",
    "function": {
        "name": RECALL_MEMORY_TOOL_NAME,
        "description": RECALL_MEMORY_TOOL_DESCRIPTION,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "needs": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 3,
                    "items": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 160,
                    },
                }
            },
            "required": ["needs"],
        },
    },
}


_BROKEN_CALL = re.compile(
    r"</?[^<>\s]{0,12}?(?:web_search|web_fetch|recall_memory|draw_sheet|(?:tool|function)[_▁]calls?|invoke)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


def is_broken_call(text: str) -> bool:
    """True when a model wrote a tool call into its reply as text instead of making it."""
    return bool(_BROKEN_CALL.search(text))


def tools_offer(tools, *names: str) -> bool:
    """True when this exact request's tool list offers one of the named tools."""
    return any(isinstance(tool, dict) and (tool.get("function") or {}).get("name") in names for tool in tools or ())


def tools_include_recall_memory(tools) -> bool:
    return tools_offer(tools, RECALL_MEMORY_TOOL_NAME)
