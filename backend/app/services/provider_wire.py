"""Request and response differences between compatible chat endpoints."""

from copy import deepcopy
import re


# Adapted from magpie internal/gateway/{grok_schema,deepseek_schema,xai_body,kimi_schema}.go
# at 639629cbf746905c34929546a8e878d9e986ed84.
_PATTERN_TOKEN = re.compile(r"\\.|&&|--|~~|.", re.DOTALL)
_ESCAPED_CHAR = re.compile(r"\\(?:0(?![0-9])|.)", re.DOTALL)
_PRIMITIVE_TYPES = {str: "string", bool: "boolean", int: "integer", float: "number"}


def _rust_regex(pattern: str) -> str:
    in_class = False
    parts = []
    for match in _PATTERN_TOKEN.finditer(pattern):
        token = match.group()
        if in_class and token in {"[", "&&", "--", "~~"}:
            token = token[:-1] + "\\" + token[-1]
        elif token == "[":
            in_class = True
        elif token == "]":
            in_class = False
        parts.append(token)
    return "".join(parts)


def _kimi_type(schema: dict, root: dict):
    enum = schema.get("enum", [schema["const"]] if "const" in schema else [])
    if isinstance(enum, list) and enum:
        types = {_PRIMITIVE_TYPES.get(type(value)) for value in enum if value is not None}
        if types == {"integer", "number"}:
            types = {"number"}
        if len(types) == 1 and None not in types:
            kind = next(iter(types))
            return [kind, "null"] if None in enum else kind
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        target = root
        for name in ref[2:].split("/"):
            if not isinstance(target, dict):
                return None
            target = target.get(name.replace("~1", "/").replace("~0", "~"))
        if isinstance(target, dict):
            if target.get("type"):
                return target["type"]
            if isinstance(target.get("properties"), dict):
                return "object"
    return None


def _shape_schema(schema: dict, root: dict, family: str) -> None:
    kind = schema.get("type")
    if family == "xai" and (kind == "object" or "properties" in schema) and schema.get("required") is None:
        schema["required"] = []
    if family == "kimi" and kind is None and (inferred := _kimi_type(schema, root)):
        schema["type"] = inferred
    pattern = schema.get("pattern")
    if isinstance(pattern, str):
        if family == "xai":
            schema["pattern"] = _rust_regex(pattern)
        elif family == "deepseek":
            schema["pattern"] = _ESCAPED_CHAR.sub(
                lambda match: r"\u0000" if match.group() == r"\0" else match.group(), pattern,
            )

    children = []
    for key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
        if isinstance(group := schema.get(key), dict):
            children.extend(group.values())
    for key in ("anyOf", "allOf", "oneOf", "prefixItems", "items"):
        if isinstance(group := schema.get(key), list):
            children.extend(group)
    children.extend(schema.get(key) for key in (
        "items", "additionalProperties", "not", "if", "then", "else", "contains", "propertyNames",
    ))
    for child in children:
        if isinstance(child, dict):
            _shape_schema(child, root, family)


def shape_chat_tools(tools: list, family: str) -> list:
    if family not in {"kimi", "deepseek", "xai"}:
        return tools
    shaped = deepcopy(tools)
    for item in shaped:
        schema = item.get("function", {}).get("parameters") if isinstance(item, dict) else None
        if isinstance(schema, dict):
            _shape_schema(schema, schema, family)
    return shaped


def chat_replay(delta: dict) -> dict:
    """The reasoning a chat endpoint wants back on the assistant message that called tools."""
    return {name: delta[name] for name in ("reasoning_content", "reasoning", "reasoning_details") if delta.get(name)}


def with_reasoning_content(messages: list[dict]) -> list[dict]:
    """DeepSeek answers 400 to a thinking request with tools when an assistant message lacks the field."""
    return [
        {**message, "reasoning_content": ""}
        if message.get("role") == "assistant" and "reasoning_content" not in message else message
        for message in messages
    ]


def chat_text(content) -> str:
    """Decode text parts and leave reasoning parts on the provider side.

    magpie internal/gateway/chat.go @ 639629c. Plain text passes through to
    the common visible reply path, including its inline-tag handling.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        part["text"] for part in content
        if isinstance(part, dict) and part.get("type") in {"text", "output_text"}
        and not part.get("thought") and isinstance(part.get("text"), str)
    )
