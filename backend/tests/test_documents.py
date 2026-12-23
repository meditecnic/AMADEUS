"""What a model gets when someone hands over a PDF or a PowerPoint file. It is all read on this machine."""

from __future__ import annotations

import base64
import io
import json

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app.main import app
from app.services.provider_runtime import deepseek_service
from tests.contract_validator import validate_http_response, validate_ws_frame
from tests.document_files import PDF_MIME, PPTX_MIME, Page, pdf_bytes, pptx_bytes, slide_lines

ORIGIN = {"host": "localhost", "origin": "http://localhost:1420"}
SESSION = "documents"
SEES = ("deepseek", "deepseek-flash")
READS_TEXT = ("deepseek", "deepseek-v4-pro")


class Desk:
    """One conversation: hand things over, say something, look at what the model was sent."""

    def __init__(self, client: TestClient, requests: list[httpx.Request], runtime: tuple[str, str]) -> None:
        self.client, self.requests = client, requests
        self.runtime = runtime
        created = client.post("/api/conversations", json={
            "session_id": SESSION, "worldline": "steins_gate", "identity_mode": "okabe",
            "provider_id": runtime[0], "model_id": runtime[1],
        })
        assert created.status_code == 201, created.text
        self.conversation = created.json()["id"]

    def upload(self, name: str, mime: str, data: bytes, status: int = 201) -> dict:
        response = self.client.post(
            f"/api/conversations/{self.conversation}/attachments",
            params={"session_id": SESSION, "worldline": "steins_gate", "name": name},
            content=data, headers={"content-type": mime},
        )
        assert response.status_code == status, response.text
        validate_http_response(
            "POST", "/api/conversations/{conversation_id}/attachments", status, response.json(),
            content_type=response.headers["content-type"],
        )
        return response.json() if status == 201 else response.json()["detail"]

    def refused(self, name: str, mime: str, data: bytes) -> str:
        return self.upload(name, mime, data, 422)["code"]

    def __enter__(self):
        self.socket = self.client.websocket_connect(f"/ws/chat?session_id={SESSION}", headers=ORIGIN)
        self.ws = self.socket.__enter__()
        self.ws.send_json({
            "type": "auth", "conversation_mode": "history", "conversation_id": self.conversation,
            "worldline": "steins_gate", "client": "desktop", "provider_id": self.runtime[0],
            "model": self.runtime[1], "enable_tts": False,
        })
        assert self.ws.receive_json()["type"] == "session.ready"
        return self

    def __exit__(self, *exc):
        return self.socket.__exit__(*exc)

    def _until(self, *kinds: str) -> dict:
        for _ in range(120):
            frame = self.ws.receive_json()
            validate_ws_frame("/ws/chat", "server_to_client", frame)
            if frame["type"] in kinds:
                return frame
        raise AssertionError(f"no {kinds}")

    def switch(self, runtime: tuple[str, str]) -> None:
        self.ws.send_json({
            "type": "session.set_runtime", "request_id": "switch", "provider_id": runtime[0], "model": runtime[1],
            "worldline": "steins_gate", "conversation_id": self.conversation,
        })
        self._until("session.runtime_updated")

    def say(self, text: str, *attachments: dict, ends: str = "turn.completed") -> dict:
        self.ws.send_json({
            "type": "chat.send", "conversation_id": self.conversation, "content": text,
            "attachment_ids": [item["id"] for item in attachments],
        })
        return self._until(ends, "error")

    def sent(self) -> list[dict]:
        bodies = [json.loads(request.content) for request in self.requests]
        return [body for body in bodies if body.get("stream")][-1]["messages"]


def _words(messages: list[dict], role: str = "user") -> str:
    texts = []
    for message in messages:
        if message["role"] != role:
            continue
        content = message["content"]
        texts += [content] if isinstance(content, str) else [part["text"] for part in content if part["type"] == "text"]
    return "\n".join(texts)


def _pictures(messages: list[dict]) -> list[tuple[str, Image.Image]]:
    """Each picture with the words right before it."""
    found = []
    for message in messages:
        if isinstance(message["content"], list):
            for before, part in zip(message["content"], message["content"][1:], strict=False):
                if part["type"] == "image_url":
                    data = base64.b64decode(part["image_url"]["url"].split(";base64,", 1)[1])
                    found.append((before.get("text", ""), Image.open(io.BytesIO(data))))
    return found


@pytest.fixture
def requests(monkeypatch):
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        if body.get("stream"):
            chunk = {"choices": [{"delta": {"content": "[EMO:neutral] ちゃんと読んだわ。"}}],
                     "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}}
            return httpx.Response(200, content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode(),
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "我都读过了。"}}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *args, **kwargs: real(
        *args, **{**kwargs, "transport": httpx.MockTransport(answer)}))
    monkeypatch.setattr(deepseek_service, "base_url", "http://fake-deepseek.local")
    return seen


@pytest.fixture
def open_desk(isolated_provider_credentials, tmp_path, monkeypatch, requests):
    from app.db import reset_initialization_cache

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    with TestClient(app, base_url="http://localhost", headers=ORIGIN) as client:
        yield lambda runtime=READS_TEXT: Desk(client, requests, runtime)


def test_any_model_reads_a_pdf_page_by_page_and_only_its_own_service_is_asked(open_desk, requests):
    with open_desk() as desk:
        paper = desk.upload("report.pdf", PDF_MIME, pdf_bytes("Drift fell to 0.42\nafter cooling", "Second run agreed"))
        assert (paper["pages"], paper["chars"]) == (2, 49)
        desk.say("总结一下", paper)
        first = desk.sent()
        assert "[第 1 页]\nDrift fell to 0.42\nafter cooling\n\n[第 2 页]\nSecond run agreed" in _words(first)
        assert "Drift fell" not in _words(first, "system")
        assert _pictures(first) == []
        desk.say("第二页说了什么")
        assert "Second run agreed" in _words(desk.sent())
    assert {request.url.path for request in requests} == {"/chat/completions"}


def test_a_model_that_sees_gets_pictures_of_the_pages_whose_text_is_not_everything(open_desk):
    with open_desk(SEES) as desk:
        paper = desk.upload("mixed.pdf", PDF_MIME, pdf_bytes(
            "Plain words", Page("Figure 1", chart=True), Page(scan=True), "More words",
        ))
        desk.say("图里画的是什么", paper)
        pictures = _pictures(desk.sent())
        assert [label for label, _ in pictures] == ["[mixed.pdf 第 2 页]", "[mixed.pdf 第 3 页]"]
        assert all(image.format == "JPEG" and max(image.size) == 1536 for _, image in pictures)
        assert "看不到" not in _words(desk.sent())
        desk.say("再说详细点")
        assert len(_pictures(desk.sent())) == 2


def test_a_model_that_reads_only_text_is_told_which_pages_it_misses(open_desk):
    with open_desk() as desk:
        paper = desk.upload("mixed.pdf", PDF_MIME, pdf_bytes("Plain words", Page("Figure 1", chart=True), Page(scan=True)))
        desk.say("总结一下", paper)
        sent = desk.sent()
        assert "Figure 1" in _words(sent)
        assert "[第 2、3 页还有图片或扫描内容，没有附上，看不到]" in _words(sent)
        assert _pictures(sent) == []


def test_a_scan_waits_for_a_model_that_sees(open_desk, requests):
    with open_desk() as desk:
        scan = desk.upload("contract.pdf", PDF_MIME, pdf_bytes(Page(scan=True), Page(scan=True)))
        assert (scan["pages"], scan["chars"]) == (2, 0)
        refused = desk.say("写了什么", scan, ends="turn.history_saved")
        assert refused["type"] == "turn.history_saved"
        assert refused["ending"] == {"reason": "no_images"}
        assert requests == []

        desk.switch(SEES)
        desk.say("现在呢")
        assert [label for label, _ in _pictures(desk.sent())] == ["[contract.pdf 第 1 页]", "[contract.pdf 第 2 页]"]

        desk.switch(READS_TEXT)
        desk.say("接着聊")
        assert _pictures(desk.sent()) == []
        assert "[文档附件（扫描件，当前模型看不了图片，内容未发送）：contract.pdf]" in _words(desk.sent())


def test_one_request_carries_at_most_thirty_page_pictures_and_names_the_rest(open_desk):
    with open_desk(SEES) as desk:
        scan = desk.upload("long.pdf", PDF_MIME, pdf_bytes(*[Page(scan=True)] * 32))
        desk.say("写了什么", scan)
        assert len(_pictures(desk.sent())) == 30
        assert "[第 31、32 页还有图片或扫描内容，没有附上，看不到]" in _words(desk.sent())


def test_a_powerpoint_file_is_read_slide_by_slide(open_desk):
    table = ("<p:graphicFrame><a:graphic><a:graphicData><a:tbl>"
             + "".join("<a:tr>" + "".join(f"<a:tc><a:txBody>{slide_lines(cell)}</a:txBody></a:tc>" for cell in row) + "</a:tr>"
                       for row in (("时刻", "读数"), ("23:10", "1.0485")))
             + "</a:tbl></a:graphicData></a:graphic></p:graphicFrame>")
    with open_desk(SEES) as desk:
        deck = desk.upload("deck.pptx", PPTX_MIME, pptx_bytes(
            f"<p:sp><p:txBody>{slide_lines('年度报告')}</p:txBody></p:sp>{table}",
            f"<p:sp><p:txBody>{slide_lines('现场照片')}</p:txBody></p:sp><p:pic/>",
        ))
        assert deck["pages"] == 2
        desk.say("总结一下", deck)
        words = _words(desk.sent())
        assert "[第 1 页]\n年度报告\n时刻\t读数\n23:10\t1.0485\n\n[第 2 页]\n现场照片" in words
        assert "[第 2 页还有图片或扫描内容，没有附上，看不到]" in words


def test_a_document_that_cannot_be_read_is_refused_with_its_reason(open_desk):
    desk = open_desk()
    assert desk.refused("locked.pdf", PDF_MIME, pdf_bytes("Secret", encrypted=True)) == "attachment_encrypted"
    assert desk.refused("photos.pptx", PPTX_MIME, pptx_bytes("<p:pic/>")) == "attachment_no_text"
    assert desk.refused("blank.pdf", PDF_MIME, pdf_bytes("", "")) == "attachment_empty"
    assert desk.refused("torn.pdf", PDF_MIME, b"%PDF-1.7") == "invalid_attachment_content"
    assert desk.refused("notes.pdf", PDF_MIME, b"just text") == "invalid_attachment_content"
    assert desk.refused("book.pdf", PDF_MIME, pdf_bytes(*["Page"] * 201)) == "attachment_too_many_pages"
    assert desk.refused("deck.pptx", PPTX_MIME, pptx_bytes(*[slide_lines("页")] * 201)) == "attachment_too_many_pages"
    assert desk.upload("long.pdf", PDF_MIME, pdf_bytes(*["Page"] * 200))["pages"] == 200
