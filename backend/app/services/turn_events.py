"""Put a streamed reply's tool calls back together."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolCallAssembler:
    """Stream-local index/id/alias map. One call per index or aliased id."""

    calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    index_to_id: dict[int, str] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)

    def ingest(self, incoming: list[dict[str, Any]] | None, *, seq: int) -> dict[str, dict[str, Any]]:
        if not incoming:
            return self.calls
        for offset, call in enumerate(incoming):
            stable = self._resolve_id(call, offset, seq)
            function = call.get("function") or {}
            slot = self.calls.get(stable)
            if slot is None:
                self.calls[stable] = {
                    "id": stable,
                    "type": call.get("type") or "function",
                    "function": {
                        "name": function.get("name") or "",
                        "arguments": function.get("arguments") or "",
                    },
                    **({"extra_content": call["extra_content"]} if call.get("extra_content") else {}),
                }
                continue
            if function.get("name"):
                slot["function"]["name"] = function["name"]
            if function.get("arguments"):
                slot["function"]["arguments"] += function["arguments"]
            if call.get("type"):
                slot["type"] = call["type"]
        return self.calls

    def _resolve_id(self, call: dict[str, Any], offset: int, seq: int) -> str:
        raw_index = call.get("index")
        try:
            index = int(offset if raw_index is None else raw_index)
        except (TypeError, ValueError):
            index = offset
        names = []
        for key in ("id", "call_id", "item_id"):
            value = call.get(key)
            if value is not None and str(value).strip() != "":
                names.append(str(value).strip())
        if index in self.index_to_id:
            stable = self.index_to_id[index]
            for name in names:
                self.aliases[name] = stable
            return stable
        for name in names:
            mapped = self.aliases.get(name) or (name if name in self.calls else None)
            if mapped:
                self.index_to_id[index] = mapped
                for extra in names:
                    self.aliases[extra] = mapped
                return mapped
        stable = names[0] if names else f"turn-{seq}-{offset}"
        self.index_to_id[index] = stable
        for name in names:
            self.aliases[name] = stable
        return stable


def coalesce_gemini_parts(parts: list[dict[str, Any]], *, stream_seq: int) -> dict[str, Any]:
    """One upstream Gemini event becomes one downstream chunk."""
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    for offset, part in enumerate(parts):
        if not isinstance(part, dict):
            continue
        if part.get("text") and not part.get("thought"):
            texts.append(str(part["text"]))
        call = part.get("functionCall")
        if isinstance(call, dict):
            calls.append(
                {
                    # Every event starts its parts at 0 again.
                    "index": stream_seq * 1000 + offset,
                    "id": call.get("id") or f"gemini-{stream_seq}-{offset}-{call.get('name') or 'fn'}",
                    "type": "function",
                    "function": {
                        "name": call.get("name"),
                        "arguments": json.dumps(call.get("args", {}), ensure_ascii=False),
                    },
                }
            )
    return {
        "content": "".join(texts) if texts else None,
        "tool_calls": calls or None,
    }
