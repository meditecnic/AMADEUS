"""Run the v0.2 eval CLI against an in-memory DeepSeek SSE server and a fixed clock."""

from datetime import datetime
import json
import os
from pathlib import Path
import sys

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_v02  # noqa: E402
import transport  # noqa: E402

TOKEN = "fictional-only-no-network"
REALISTIC = os.environ.get("EVAL_MOCK_REALISTIC") == "1"
LOG = os.environ.get("EVAL_MOCK_LOG")
BLANK_TRANSLATION = os.environ.get("EVAL_MOCK_BLANK_TRANSLATION") == "1"


def classify(body):
    system = str(body["messages"][0].get("content") or "")
    if body.get("response_format") == {"type": "json_object"}:
        return "router" if "Classify retrieval" in system else "json"
    if "字幕翻訳者" in system:
        return "translation"
    return "reply" if body.get("thinking", {}).get("type") == "enabled" else "reply_unthought"


def respond(request):
    assert str(request.url) == "https://api.deepseek.com/chat/completions"
    assert request.headers["Authorization"] == "Bearer " + TOKEN
    body = json.loads(request.content)
    kind = classify(body)
    reply = {
        "router": '{"search_query":"","recall_needs":[],"read_links":true}',
        "json": '{"observations": []}',
        "translation": "这是译文。",
    }.get(kind, "[EMO:neutral] そうね。")
    if kind == "translation" and BLANK_TRANSLATION:
        reply = ""
    prompt = len(request.content) // 3
    completion = body["max_tokens"]
    if REALISTIC:
        completion = min(body["max_tokens"], {"reply": 2000, "router": 40, "json": 60, "translation": 120}.get(kind, 150))
    if LOG:
        with open(LOG, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"kind": kind, "bytes": len(request.content), "prompt_tokens": prompt,
                                     "completion_tokens": completion, "thinking": body.get("thinking"),
                                     "effort": body.get("reasoning_effort"), "max_tokens": body["max_tokens"],
                                     "reply": reply}) + "\n")
    packets = [
        {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]},
        {"usage": {"prompt_tokens": prompt if REALISTIC else 1000, "completion_tokens": completion}},
    ]
    return httpx.Response(200, text="".join("data: " + json.dumps(p) + "\n" for p in packets) + "data: [DONE]\n")


def main(argv):
    os.environ["DEEPSEEK_API_KEY"] = TOKEN
    instant = datetime.fromisoformat(os.environ["EVAL_FIXED_NOW"])
    run_v02.utc_now = transport.utc_now = lambda: instant
    client = httpx.Client
    transport.httpx.Client = lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)
    return run_v02.main(argv)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
