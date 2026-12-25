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

READ_SHEET_TOOL_NAME = "read_sheet"

READ_SHEET_TOOL = {
    "type": "function",
    "function": {
        "name": READ_SHEET_TOOL_NAME,
        "description": (
            "Read a sheet you drew earlier in this conversation again, when the user speaks of what is on it and you only "
            "have its number and title. Call it before you answer, and before you draw a changed version of it."
        ),
        "parameters": {
            "type": "object",
            "properties": {"no": {"type": "integer", "description": "The number of the sheet."}},
            "required": ["no"],
        },
    },
}

OPEN_ESTIMATE_TOOL_NAME = "open_estimate"
CHANGE_ESTIMATE_TOOL_NAME = "change_estimate"
ESTIMATE_TOOL_NAMES = (OPEN_ESTIMATE_TOOL_NAME, CHANGE_ESTIMATE_TOOL_NAME)

_ESTIMATE_LINES = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "What this figure is, 2 to 12 characters, in the language the user writes (中文 when they write Chinese), not the one you speak."},
            "value": {"type": "number", "description": "Your figure for it. Leave it out where only the user can know."},
            "unit": {
                "type": "string",
                "description": (
                    "Its whole unit, such as 杯/天, 克/杯, 天, 公斤, 平方米, 元/枚, 万人, %. Units are converted for you, so "
                    "never add a line or a factor for a conversion (365, 1000, 60)."
                ),
            },
        },
        "required": ["name", "unit"],
    },
}

OPEN_ESTIMATE_TOOL = {
    "type": "function",
    "function": {
        "name": OPEN_ESTIMATE_TOOL_NAME,
        "description": (
            "Lay out a sheet on which you and the user each guess a number face down, then take the question apart "
            "together and see whose guess is nearer. For a question of how much, how many, how long or how far that nobody "
            "knows offhand and that a few figures would settle: when the user wants to bet, guess or estimate with you, "
            "when the two of you disagree about such an amount, or to lay out a sheet the user opened with only a "
            "question on it. Not when they ask you because they need the figure (how many boxes for a move, how much paint): "
            "tell them. Nor for a sum with all its figures given, a fact to look up, or small talk that only mentions a number. "
            "When they are bored and want something to do with you, name one such question out of their own day, and lay it "
            "out once they take it up. Guess first and honestly, from the gut: my_guess is locked for good and need not match "
            "your lines. Leave at least one line that only the user can know without a value, and stand behind at least one with a figure of your own."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sheet": {"type": "integer", "description": "The number of a sheet the user opened with only a question. Leave out for a new one."},
                "question": {"type": "string", "description": "The question, short and concrete, in the language the user writes, not the one you speak."},
                "unit": {"type": "string", "description": "The unit of the answer, one people can picture, such as 公斤, 小时, 元, 个."},
                "my_guess": {"type": "number", "description": "Your guess at the answer in that unit, before working anything out."},
                "lines": {**_ESTIMATE_LINES, "description": "The two to six figures the answer hangs on."},
                "answer": {
                    "type": "string",
                    "description": "How the lines make the answer: line names exactly as written, + - * / and brackets, such as 一天几杯 * 一杯几克 * 天数. No numbers in it (not 100 for a %, not 365).",
                },
            },
            "required": ["question", "unit", "my_guess", "lines", "answer"],
        },
    },
}

CHANGE_ESTIMATE_TOOL = {
    "type": "function",
    "function": {
        "name": CHANGE_ESTIMATE_TOOL_NAME,
        "description": (
            "Write on an estimate sheet that is already laid out: put your own figure beside one of theirs you do not "
            "believe, add something that was forgotten, or give in on a line. The user sees it at once and decides. Only "
            "when you really think differently: not to repeat what is there, and never to win. A figure the user "
            "measured stands. Your guess cannot be changed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sheet": {"type": "integer", "description": "The number of the sheet."},
                "lines": {**_ESTIMATE_LINES, "description": "Lines you see differently, with your value, or new ones that were forgotten."},
                "answer": {"type": "string", "description": "The whole new formula, only when a line is added or it was put together wrongly. No numbers in it."},
                "agree": {"type": "array", "items": {"type": "string"}, "description": "Disputed lines on which you give in to the user's figure."},
            },
            "required": ["sheet"],
        },
    },
}

# Read gate shared by the system content and the tool description. The decision
# remains with the model; the rule makes the required order and personal scope clear.
MEMORY_RECALL_DECISION_RULE = (
    "[MEMORY READ GATE]\n"
    "Decide before writing any reply whether you have to look back. Call recall_memory only when the reply needs "
    "something from an earlier conversation that is not in front of you: the user asks or hints at what either of you "
    "said, did, promised or joked about before, or asks about their own life (habits, tastes, people, pets, things) "
    "and the answer is neither among what you remember about them nor in this conversation. Then the first response "
    "contains only the call: no [EMO:], advice, clarification or other text before it. Look before saying that you do "
    "not remember, that there is no record or that you cannot tell, and before asking them to repeat it. "
    "Looking back keeps them waiting for your voice, so do not do it for greetings, small talk, feelings, news they "
    "are telling you now, work on a task, code or a text, general knowledge, translation, or anything already here."
)

# Only while a plan whose day has passed is among the recent things in the prompt.
FOLLOW_UP_RULE = (
    "[FOLLOW-UP GATE]\n"
    "One of the recent things above is a plan of the user whose day has passed, and you do not know how it went. Ask "
    "about it only when the message leaves room for it: a greeting, small talk, being bored, or the user bringing it "
    "up. When the message is a question, a task, code, a text to translate or write, something that weighs on them, or "
    "a wish to be left alone, reply to that and stop there: do not mention the plan and do not add the question at the "
    "end. Never ask twice in one conversation."
)

# The same category-level requirements, written for the tool-schema surface.
RECALL_MEMORY_TOOL_DESCRIPTION = (
    "Look back through your earlier conversations with the user: returns the lines you both really said, with their "
    "dates, and other facts you noted about the user. Use it when the reply needs something said, done, promised or "
    "joked about before, or something about the user's own life, that is not in front of you. Call it before [EMO:] or "
    "any other text, and before saying you do not remember. Not for greetings, small talk, feelings, what the user is "
    "telling you now, work on a task, general knowledge, or an answer already in this conversation. If the first look "
    "finds nothing, one more with other words or a day is enough."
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
                    "description": "What you want to know: one to three standalone sentences, one thing each.",
                    "minItems": 1,
                    "maxItems": 3,
                    "items": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 160,
                    },
                },
                "words": {
                    "type": "array",
                    "description": (
                        "Short words that must have been in those lines, matched letter for letter: names, things, "
                        "places, numbers, not whole sentences. The user's lines are in the language they write in, "
                        "yours are in Japanese with a Chinese translation, so give each thing in the user's language "
                        "and in Japanese, and add other names it may have gone by (小黑, クロ, 猫). Shorter finds more: 车 "
                        "also finds 自行车 and 火车, 火车 finds only itself. May be left empty when you give a day."
                    ),
                    "maxItems": 10,
                    "items": {"type": "string", "minLength": 1, "maxLength": 40},
                },
                "from": {
                    "type": "string",
                    "description": "Only from this local day on, as YYYY-MM-DD, when the user speaks of a time.",
                },
                "to": {
                    "type": "string",
                    "description": "Only up to and including this local day, as YYYY-MM-DD. Same as from for one day.",
                },
            },
            "required": ["needs", "words"],
        },
    },
}


_BROKEN_CALL = re.compile(
    r"</?[^<>\s]{0,12}?(?:web_search|web_fetch|recall_memory|draw_sheet|read_sheet|open_estimate|change_estimate|(?:tool|function)[_▁]calls?|invoke)(?![A-Za-z0-9_])",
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
