"""Run the ordinary comparison CLI with an in-memory SSE server and fictional credentials."""

import json
import os
from pathlib import Path
import socket
import sys

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_v02 import main  # noqa: E402

TOKEN = "fictional-only-no-network"
HIDDEN = "invisible-test-marker"


def replay(scenario, argv):
    provider = argv[argv.index("--provider") + 1] if "--provider" in argv else "meta"
    generic = provider == "compatible"
    commandcode = provider == "commandcode"
    env_key = "ORDINARY_API_KEY" if generic else ("COMMANDCODE_API_KEY" if commandcode else "META_API_KEY")
    expected_token = "fictional\nbad-secret" if scenario == "control-char-key" else TOKEN
    os.environ[env_key] = expected_token
    expected_base = (
        "https://ordinary.example/v1" if generic
        else ("https://api.commandcode.ai/provider/v1" if commandcode else "https://api.meta.ai/v1")
    )
    attempts = 0
    body_log = os.environ.get("COMPATIBLE_BODY_LOG")
    disabled_effort = os.environ.get("EXPECTED_DISABLED_EFFORT", "off") if commandcode else "minimal"

    def respond(request):
        nonlocal attempts
        attempts += 1
        assert str(request.url) == expected_base + "/chat/completions"
        assert request.headers["Authorization"] == "Bearer " + expected_token
        if commandcode:
            assert request.headers.get("x-cmd-zdr") == "1"
            assert request.headers.get("CommandCode-Session-Id")
        else:
            assert "x-cmd-zdr" not in request.headers
        assert request.method == "POST"
        body = json.loads(request.content)
        if body_log:
            with open(body_log, "a", encoding="utf-8") as log:
                log.write(json.dumps(body, ensure_ascii=False) + "\n")
        assert body["stream"] and body["stream_options"]["include_usage"]
        assert "thinking" not in body and "tools" not in body and "tool_choice" not in body and HIDDEN not in str(body)
        json_output = body.get("response_format") == {"type": "json_object"}
        if json_output:
            assert body.get("reasoning_effort") == disabled_effort
        elif generic or (commandcode and "--send-effort" not in argv):
            assert "reasoning_effort" not in body
        else:
            assert body["reasoning_effort"] in {"low", "high"}
        if scenario == "must-not-send":
            raise AssertionError("unexpected request")
        if scenario == "reject-effort" and "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"code": "unsupported_parameter", "param": "reasoning_effort"}})
        if scenario == "redirect":
            return httpx.Response(302, headers={"location": "https://elsewhere.invalid"})
        if scenario == "zdr-422":
            return httpx.Response(422, json={"error": {"code": "cmd_zdr_no_providers", "message": f"No ZDR providers for {TOKEN}"}})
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
        if scenario == "guard-blocked":
            try:
                socket.getaddrinfo("guard-probe.invalid", 443)
            except PermissionError as exc:
                raise httpx.ConnectError("blocked") from exc
            raise AssertionError("network guard did not block")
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
        if scenario == "choice-not-dict":
            return httpx.Response(200, text='data: {"choices":["そうね。"]}\ndata: {"usage":' + json.dumps(usage) + "}\ndata: [DONE]\n")
        if scenario in {"sse-error", "sse-error-secret-code"}:
            code = TOKEN if scenario == "sse-error-secret-code" else "upstream_error"
            lines = [
                'data: {"error":{"code":"' + code + '","message":"' + TOKEN + '"}}',
                "data: [DONE]",
            ]
            return httpx.Response(200, text="\n".join(lines) + "\n")
        reply_text = '{"observations": []}' if json_output else ("午班に行くわ。" if scenario in {"dirty-speech", "reject-effort"} else "そうね。")
        packets = [{"choices": [{"delta": {"reasoning_content": HIDDEN}}]},
                   {"choices": [{"delta": {"content": reply_text}, "finish_reason": "stop"}]}]
        if scenario != "missing":
            packets.append({"usage": usage})
        return httpx.Response(200, text="".join("data: " + json.dumps(p) + "\n" for p in packets)
                              + "data: [DONE]\n")

    return main(argv, compatible_transport=httpx.MockTransport(respond))


if __name__ == "__main__":
    raise SystemExit(replay(sys.argv[1], sys.argv[2:]))
