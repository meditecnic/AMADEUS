"""Run the ordinary comparison CLI with an in-memory SSE server and fictional credentials."""

import json
import os
from pathlib import Path
import sys

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_v02 import main  # noqa: E402

TOKEN = "fictional-only-no-network"
HIDDEN = "invisible-test-marker"


def replay(scenario, argv):
    generic = "--provider" in argv and argv[argv.index("--provider") + 1] == "compatible"
    env_key = "ORDINARY_API_KEY" if generic else "META_API_KEY"
    expected_token = "fictional\nbad-secret" if scenario == "control-char-key" else TOKEN
    os.environ[env_key] = expected_token
    attempts = 0

    def respond(request):
        nonlocal attempts
        attempts += 1
        assert str(request.url) == ("https://ordinary.example/v1" if generic else "https://api.meta.ai/v1") + "/chat/completions"
        assert request.headers["Authorization"] == "Bearer " + expected_token
        assert request.method == "POST"
        body = json.loads(request.content)
        assert body["stream"] and body["stream_options"]["include_usage"]
        assert "thinking" not in body and HIDDEN not in str(body)
        if generic:
            assert "reasoning_effort" not in body
        else:
            assert body["reasoning_effort"] == "high"
        if scenario == "must-not-send":
            raise AssertionError("unexpected request")
        if scenario == "redirect":
            return httpx.Response(302, headers={"location": "https://elsewhere.invalid"})
        if scenario == "stream-eof":
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"途中"}}]}\n')
        if scenario == "secret-in-error":
            raise ValueError(f"boom {TOKEN}")
        if scenario == "httpx-bearer-error":
            raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}'")
        if scenario == "retry-429-then-ok" and attempts <= 2:
            return httpx.Response(429, headers={"Retry-After": "0.02"})
        if scenario == "retry-503-max-ok" and attempts <= 3:
            return httpx.Response(503, headers={"Retry-After": "0"})
        if scenario == "retry-503-exhausted" and attempts <= 4:
            return httpx.Response(503, headers={"Retry-After": "0"})
        if scenario == "retry-connect-then-ok" and attempts <= 2:
            raise httpx.ConnectError("connection refused")
        if scenario == "no-retry-midstream" and attempts == 1:
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"途中"}}]}\n')
        usage = {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5,
                 "completion_tokens_details": {"reasoning_tokens": 2, "audio_tokens": 0},
                 "prompt_tokens_details": {"cached_tokens": 1}, "example_ratio": 0.5,
                 "irrelevant": TOKEN, "flag": True, TOKEN: 1}
        if scenario == "wrong-total":
            usage["total_tokens"] = 6
        if scenario == "wrong-reasoning":
            usage["completion_tokens_details"]["reasoning_tokens"] = 4
        if scenario == "meta-sse-quirks":
            lines = [
                'data:{"choices":[{"delta":null,"finish_reason":null}]}',
                'data: {"choices":[{"delta":{"reasoning_content":"' + HIDDEN + '","content":null}}]}',
                'data: {"choices":[{"delta":{"content":[{"type":"text","text":"そうね。"}]}}]}',
                'data: {"choices":[{"delta":null,"finish_reason":"stop"}],"usage":' + json.dumps(usage) + "}",
                "data:[DONE]",
            ]
            return httpx.Response(200, text="\n".join(lines) + "\n")
        if scenario == "sse-error":
            lines = [
                'data: {"error":{"code":"upstream_error","message":"' + TOKEN + '"}}',
                "data: [DONE]",
            ]
            return httpx.Response(200, text="\n".join(lines) + "\n")
        packets = [{"choices": [{"delta": {"reasoning_content": HIDDEN}}]},
                   {"choices": [{"delta": {"content": "そうね。"}, "finish_reason": "stop"}]}]
        if scenario != "missing":
            packets.append({"usage": usage})
        return httpx.Response(200, text="".join("data: " + json.dumps(p) + "\n" for p in packets)
                              + "data: [DONE]\n")

    return main(argv, compatible_transport=httpx.MockTransport(respond))


if __name__ == "__main__":
    raise SystemExit(replay(sys.argv[1], sys.argv[2:]))
