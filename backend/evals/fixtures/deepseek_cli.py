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


def respond(request):
    assert str(request.url) == "https://api.deepseek.com/chat/completions"
    assert request.headers["Authorization"] == "Bearer " + TOKEN
    body = json.loads(request.content)
    json_output = body.get("response_format") == {"type": "json_object"}
    reply = '{"observations": []}' if json_output else "[EMO:neutral] そうね。"
    packets = [
        {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]},
        {"usage": {"prompt_tokens": 1000, "completion_tokens": body["max_tokens"]}},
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
