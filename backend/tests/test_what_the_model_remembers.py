"""What was said and shown earlier still reaches the model while its window has room (over /ws/chat)."""

import json

import httpx
import pytest

from tests.test_attachments_word_and_pptx import ORIGIN, _client, _create_conv, _patch_httpx, _run_turn

SESSION = "remembers"


def _chat(requests: list):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("stream"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "明白了。"}}]})
        requests.append(json.dumps(body["messages"], ensure_ascii=False))
        chunk = {"choices": [{"delta": {"content": "[EMO:neutral] 了解したわ。"}}]}
        return httpx.Response(200, text=f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n",
                              headers={"content-type": "text/event-stream"})
    return handler


def _talk(client, provider: str, model: str, conversation: str, lines) -> None:
    with client.websocket_connect(f"/ws/chat?session_id={SESSION}", headers=ORIGIN) as ws:
        ws.send_json({"type": "auth", "conversation_mode": "history", "conversation_id": conversation,
                      "worldline": "steins_gate", "client": "desktop", "provider_id": provider, "model": model,
                      "enable_tts": False})
        assert ws.receive_json()["type"] == "session.ready"
        for content, files in lines:
            _run_turn(ws, {"type": "chat.send", "conversation_id": conversation, "content": content,
                           **({"attachment_ids": files} if files else {})})


@pytest.mark.parametrize(("address", "model"), [
    (None, "deepseek-flash"),
    # Its catalog entry lists an output limit as large as the window.
    ("https://api.moonshot.ai/v1", "kimi-k3"),
])
def test_a_long_document_is_still_there_for_the_next_question(
        isolated_provider_credentials, tmp_path, monkeypatch, address, model):
    requests: list[str] = []
    _patch_httpx(monkeypatch, _chat(requests))
    text = "".join(f"第{i}行：实验记录，温度二十三度，读数稳定，备注无异常。\n" for i in range(1500)) + "暗号是紫色长颈鹿。"
    with _client(tmp_path, monkeypatch) as client:
        provider = "deepseek"
        if address:
            provider = client.post("/api/providers/custom-profiles", json={
                "display_name": "Endpoint", "base_url": address, "default_model": model}).json()["provider_id"]
            assert client.post(f"/api/providers/{provider}/credentials", json={"api_key": "sk-test"}).status_code == 200
        conversation = _create_conv(client, SESSION, provider, model)
        uploaded = client.post(
            f"/api/conversations/{conversation}/attachments",
            params={"session_id": SESSION, "worldline": "steins_gate", "name": "log.txt"},
            content=text.encode(), headers={"content-type": "text/plain"})
        assert uploaded.status_code == 201, uploaded.text
        _talk(client, provider, model, conversation,
              [("读一下这份记录", [uploaded.json()["id"]]), ("里面的暗号是什么", None)])
    assert len(requests) == 2 and "紫色长颈鹿" in requests[-1]
