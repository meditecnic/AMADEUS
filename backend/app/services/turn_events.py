"""Put a streamed reply's tool calls back together."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolCallAssembler:
    """Stream-local index/id/alias map. One call per index, or per id when the stream sends no index."""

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
            if call.get("extra_content"):
                slot["extra_content"] = {**slot.get("extra_content", {}), **call["extra_content"]}
        return self.calls

    def _resolve_id(self, call: dict[str, Any], offset: int, seq: int) -> str:
        try:
            index, numbered = int(call["index"]), True
        except (KeyError, TypeError, ValueError):
            index, numbered = offset, False
        names = [str(call[key]).strip() for key in ("id", "call_id", "item_id") if str(call.get(key) or "").strip()]
        known = next((self.aliases[name] for name in names if name in self.aliases), None)
        stable = self.index_to_id.get(index) if numbered or not names else known
        # Some endpoints number every call 0: a named call under an id not seen yet is another one.
        if stable is None or (names and known is None and (call.get("function") or {}).get("name")):
            stable = names[0] if names else f"turn-{seq}-{offset}"
            if stable in self.calls:
                # Two calls under one id would be answered as one.
                stable = f"{stable}-{len(self.calls)}"
            self.index_to_id[index] = stable
        for name in names:
            self.aliases.setdefault(name, stable)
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
