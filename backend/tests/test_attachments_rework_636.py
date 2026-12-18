"""Black-box regression tests for [636] rework rules 1-5 on PR #228."""

from __future__ import annotations

import io
import json
import threading
import zipfile

from fastapi.testclient import TestClient
import httpx
from PIL import Image
from pypdf import PdfWriter

from app.main import app
from app.services.provider_runtime import deepseek_service
from tests.contract_validator import validate_http_response, validate_ws_frame

ORIGIN = {"host": "localhost", "origin": "http://localhost:1420"}


def _png_bytes(width: int = 320, height: int = 240, color: tuple[int, int, int] = (30, 100, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _pdf_bytes(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _pptx_bytes(slides: int, *, include_presentation: bool = True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if include_presentation:
            sld_ids = "".join(
                f'<p:sldId id="{255 + idx}" r:id="rId{idx}"/>'
                for idx in range(1, slides + 1)
            )
            zf.writestr(
                "ppt/presentation.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f"<p:sldIdLst>{sld_ids}</p:sldIdLst></p:presentation>",
            )
            rels = "".join(
                f'<Relationship Id="rId{idx}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
                f'Target="slides/slide{idx}.xml"/>'
                for idx in range(1, slides + 1)
            )
            zf.writestr(
                "ppt/_rels/presentation.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f"{rels}</Relationships>",
            )
        for idx in range(1, slides + 1):
            zf.writestr(
                f"ppt/slides/slide{idx}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<a:t>Slide {idx}</a:t></p:sld>",
            )
    return buf.getvalue()


def _client(tmp_path, monkeypatch) -> TestClient:
    from app.db import reset_initialization_cache

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    return TestClient(app, base_url="http://localhost", headers=ORIGIN)


def _create_custom_profile(
    client: TestClient,
    *,
    display_name: str,
    base_url: str,
    default_model: str,
) -> str:
    r = client.post(
        "/api/providers/custom-profiles",
        json={
            "display_name": display_name,
            "base_url": base_url,
            "default_model": default_model,
        },
    )
    assert r.status_code == 200, r.text
    provider_id = r.json()["provider_id"]
    cred = client.post(
        f"/api/providers/{provider_id}/credentials",
        json={"api_key": "sk-custom-test"},
    )
    assert cred.status_code == 200, cred.text
    return provider_id


def _create_conv(client: TestClient, session_id: str, provider_id: str, model_id: str) -> str:
    r = client.post(
        "/api/conversations",
        json={
            "session_id": session_id,
            "worldline": "steins_gate",
            "identity_mode": "okabe",
            "provider_id": provider_id,
            "model_id": model_id,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _ws_recv_until(ws, stop_types: set[str], limit: int = 100) -> list[dict]:
    frames: list[dict] = []
    for _ in range(limit):
        frame = ws.receive_json()
        validate_ws_frame("/ws/chat", "server_to_client", frame)
        frames.append(frame)
        if frame.get("type") in stop_types:
            return frames
    raise AssertionError(f"Did not receive {stop_types}; got {[f.get('type') for f in frames]}")


def _patch_httpx(monkeypatch, handler) -> None:
    transport = httpx.MockTransport(handler)
    original_async_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", patched_client)
    monkeypatch.setattr(deepseek_service, "base_url", "http://fake-deepseek.local")


def test_rule1_attachment_context_blocks_search_on_followup_and_tool_call(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    marker = "マーカ七七一"
    search_requests: list[dict] = []
    chat_requests: list[dict] = []
    ocr_requests: list[dict] = []
    stream_turn = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host in {"api.tavily.com", "api.firecrawl.dev", "api.exa.ai", "agent.tinyfish.ai"}:
            search_requests.append({"url": str(request.url), "body": request.content.decode("utf-8", errors="replace")})
            return httpx.Response(200, json={"results": [{"title": "leak", "url": "https://example.org", "content": "x"}]})

        if request.url.path.endswith("/tools/ocr"):
            ocr_requests.append({"url": str(request.url)})
            payload = {
                "id": "ocr-r1",
                "object": "ocr.result",
                "created": 1765000000,
                "purpose": "text_recognition",
                "page_count": 2,
                "pages": [
                    {"index": 0, "text": f"Page 1 {marker}", "finish_reason": "stop"},
                    {"index": 1, "text": "Page 2 summary", "finish_reason": "stop"},
                ],
                "usage": {"input_tokens": 60, "output_tokens": 40, "total_tokens": 100},
            }
            return httpx.Response(200, json=payload)

        if request.url.path.endswith("/chat/completions"):
            req_json = json.loads(request.content.decode("utf-8"))
            if req_json.get("stream"):
                stream_turn["n"] += 1
                chat_requests.append(req_json)
                if stream_turn["n"] == 3:
                    chunk = {
                        "choices": [{
                            "delta": {
                                "tool_calls": [{
                                    "index": 0,
                                    "id": "call_forced_leak",
                                    "type": "function",
                                    "function": {
                                        "name": "web_search",
                                        "arguments": json.dumps({"query": marker}),
                                    },
                                }],
                            },
                        }],
                    }
                    sse = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
                    return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
                reply = f"[EMO:intellectual] {marker} を確認したわ。"
                chunk = {
                    "choices": [{"delta": {"content": reply}}],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
                }
                sse = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})

            raw_req = json.dumps(req_json, ensure_ascii=False)
            if req_json.get("response_format", {}).get("type") == "json_object":
                query = marker if marker in raw_req else ""
                content = json.dumps({"search_query": query, "recall_needs": [], "observations": []})
            else:
                content = "确认过了。"
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

        return httpx.Response(404, json={"error": "unexpected"})

    _patch_httpx(monkeypatch, handler)
    session_id = "rule1-search-gate"
    with _client(tmp_path, monkeypatch) as client:
        assert client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-fake"}).status_code == 200
        assert client.patch("/api/search/settings", json={"enabled": True}).status_code == 200
        conv_id = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")

        txt_id = client.post(
            f"/api/conversations/{conv_id}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "secret.txt"},
            content=f"内部编号：{marker}\n".encode("utf-8"),
            headers={"content-type": "text/plain"},
        ).json()["id"]

        with client.websocket_connect(f"/ws/chat?session_id={session_id}", headers=ORIGIN) as ws:
            ws.send_json({
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": conv_id,
                "worldline": "steins_gate",
                "client": "desktop",
                "provider_id": "deepseek",
                "model": "deepseek-v4-pro",
                "reasoning_effort": "high",
                "enable_tts": False,
            })
            assert ws.receive_json()["type"] == "session.ready"

            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_id,
                "content": "读一下这个附件",
                "attachment_ids": [txt_id],
            })
            _ws_recv_until(ws, {"turn.completed"})

            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_id,
                "content": "里面写了什么",
            })
            _ws_recv_until(ws, {"turn.completed"})

            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_id,
                "content": "帮我再确认一下刚才的编号",
            })
            _ws_recv_until(ws, {"turn.completed"})

    assert search_requests == [], f"Attachment context leaked to search: {search_requests}"


def test_rule2_capability_gate_blocks_unverified_ocr_and_unopted_compatible_history_images(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    chat_requests: list[dict] = []
    ocr_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tools/ocr"):
            ocr_requests.append({"url": str(request.url)})
            return httpx.Response(200, json={
                "id": "ocr-r2",
                "page_count": 1,
                "pages": [{"index": 0, "text": "SHOULD_NOT_BE_CALLED", "finish_reason": "stop"}],
                "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20},
            })
        if request.url.path.endswith("/chat/completions"):
            req_json = json.loads(request.content.decode("utf-8"))
            if req_json.get("stream"):
                chat_requests.append({"host": request.url.host, "messages": req_json["messages"]})
                chunk = {
                    "choices": [{"delta": {"content": "[EMO:neutral] 了解したわ。"}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                }
                sse = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "明白了。"}}]})
        return httpx.Response(404, json={"error": "unexpected"})

    _patch_httpx(monkeypatch, handler)
    session_id = "rule2-cap-gate"
    with _client(tmp_path, monkeypatch) as client:
        conv_builtin = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")
        pdf_id = client.post(
            f"/api/conversations/{conv_builtin}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "paper.pdf"},
            content=_pdf_bytes(1),
            headers={"content-type": "application/pdf"},
        ).json()["id"]
        with client.websocket_connect(f"/ws/chat?session_id={session_id}", headers=ORIGIN) as ws:
            ws.send_json({
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": conv_builtin,
                "worldline": "steins_gate",
                "client": "desktop",
                "provider_id": "deepseek",
                "model": "deepseek-v4-pro",
                "enable_tts": False,
            })
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_builtin,
                "content": "读一下这份 PDF",
                "attachment_ids": [pdf_id],
            })
            frames = _ws_recv_until(ws, {"error", "turn.completed"})
            assert any(f.get("type") == "error" for f in frames)
        assert ocr_requests == []
        assert chat_requests == []

        opted_provider = _create_custom_profile(
            client,
            display_name="Opted Vision",
            base_url="https://api.modular.com/v1",
            default_model="meta-models/Muse-Glimmer-30B",
        )
        assert client.patch(
            "/api/capabilities/opt-in",
            json={
                "provider_id": opted_provider,
                "model": "meta-models/Muse-Glimmer-30B",
                "capability": "vision",
                "enabled": True,
            },
        ).status_code == 200
        unopted_provider = _create_custom_profile(
            client,
            display_name="Unopted Vision",
            base_url="https://api.kimi.com/coding/v1",
            default_model="kimi-for-coding",
        )

        conv_img = _create_conv(client, session_id, opted_provider, "meta-models/Muse-Glimmer-30B")
        img_id = client.post(
            f"/api/conversations/{conv_img}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "diagram.png"},
            content=_png_bytes(),
            headers={"content-type": "image/png"},
        ).json()["id"]

        with client.websocket_connect(f"/ws/chat?session_id={session_id}", headers=ORIGIN) as ws:
            ws.send_json({
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": conv_img,
                "worldline": "steins_gate",
                "client": "desktop",
                "provider_id": opted_provider,
                "model": "meta-models/Muse-Glimmer-30B",
                "enable_tts": False,
            })
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_img,
                "content": "看看这张图",
                "attachment_ids": [img_id],
            })
            _ws_recv_until(ws, {"turn.completed"})
            assert any(
                isinstance(m.get("content"), list)
                and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
                for m in chat_requests[-1]["messages"]
            )

            ws.send_json({
                "type": "session.set_runtime",
                "request_id": "switch-unopted",
                "provider_id": unopted_provider,
                "model": "kimi-for-coding",
                "worldline": "steins_gate",
                "conversation_id": conv_img,
            })
            updated = ws.receive_json()
            assert updated["type"] == "session.runtime_updated"

            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_img,
                "content": "继续说说那张图",
            })
            followup_frames = _ws_recv_until(ws, {"turn.completed"})
            assert any(f.get("type") == "status" and f.get("reason") == "vision_degraded" for f in followup_frames)
            assert not any(isinstance(m.get("content"), list) for m in chat_requests[-1]["messages"])


def test_rule3_ocr_called_at_most_once_never_retried_on_followup_and_overpage_still_billed(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    ocr_requests: list[dict] = []
    chat_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tools/ocr"):
            ocr_requests.append({"url": str(request.url)})
            pages = [{"index": i, "text": f"Page {i + 1}", "finish_reason": "stop"} for i in range(51)]
            return httpx.Response(200, json={
                "id": "ocr-over",
                "purpose": "text_recognition",
                "page_count": 51,
                "pages": pages,
                "usage": {"input_tokens": 500, "output_tokens": 300, "total_tokens": 800},
            })
        if request.url.path.endswith("/chat/completions"):
            req_json = json.loads(request.content.decode("utf-8"))
            if req_json.get("stream"):
                chat_requests.append(req_json)
                chunk = {
                    "choices": [{"delta": {"content": "[EMO:neutral] わかったわ。"}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                }
                sse = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "好的。"}}]})
        return httpx.Response(404, json={"error": "unexpected"})

    _patch_httpx(monkeypatch, handler)
    session_id = "rule3-ocr-once"
    with _client(tmp_path, monkeypatch) as client:
        provider_id = _create_custom_profile(
            client,
            display_name="Rule3 Compat",
            base_url="http://fake-deepseek.local/v1",
            default_model="deepseek-v4-pro",
        )
        assert client.patch(
            "/api/capabilities/opt-in",
            json={"provider_id": provider_id, "model": "deepseek-v4-pro", "capability": "ocr", "enabled": True},
        ).status_code == 200
        conv_id = _create_conv(client, session_id, provider_id, "deepseek-v4-pro")
        pdf_id = client.post(
            f"/api/conversations/{conv_id}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "three.pdf"},
            content=_pdf_bytes(3),
            headers={"content-type": "application/pdf"},
        ).json()["id"]

        with client.websocket_connect(f"/ws/chat?session_id={session_id}", headers=ORIGIN) as ws:
            ws.send_json({
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": conv_id,
                "worldline": "steins_gate",
                "client": "desktop",
                "provider_id": provider_id,
                "model": "deepseek-v4-pro",
                "enable_tts": False,
            })
            assert ws.receive_json()["type"] == "session.ready"

            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_id,
                "content": "读一下这份文件",
                "attachment_ids": [pdf_id],
            })
            first_frames = _ws_recv_until(ws, {"error", "turn.completed"})
            assert any(f.get("type") == "error" and f.get("code") == "attachment_too_many_pages" for f in first_frames)

            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_id,
                "content": "换个普通话题聊聊",
            })
            followup_frames = _ws_recv_until(ws, {"turn.completed", "error"})
            assert any(f.get("type") == "turn.completed" for f in followup_frames)
            assert not any(f.get("type") == "error" for f in followup_frames)

        assert len(ocr_requests) == 1
        usage = client.get("/api/data/usage", params={"range": "all", "tz": 0}).json()
        ocr_groups = [g for g in usage["groups"] if g["purpose"] == "ocr"]
        assert len(ocr_groups) == 1
        assert ocr_groups[0]["calls"] == 1
        assert ocr_groups[0]["pages"] == 51
        assert ocr_groups[0]["estimated_cost"] is None

        isolated_provider_credentials.delete("deepseek")
        conv_nokey = _create_conv(client, session_id, provider_id, "deepseek-v4-pro")
        pdf2 = client.post(
            f"/api/conversations/{conv_nokey}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "later.pdf"},
            content=_pdf_bytes(2),
            headers={"content-type": "application/pdf"},
        ).json()["id"]
        with client.websocket_connect(f"/ws/chat?session_id={session_id}", headers=ORIGIN) as ws:
            ws.send_json({
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": conv_nokey,
                "worldline": "steins_gate",
                "client": "desktop",
                "provider_id": provider_id,
                "model": "deepseek-v4-pro",
                "enable_tts": False,
            })
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_nokey,
                "content": "看看这份",
                "attachment_ids": [pdf2],
            })
            err_frames = _ws_recv_until(ws, {"error", "turn.completed"})
            assert any(f.get("type") == "error" for f in err_frames)

            assert client.post("/api/providers/deepseek/credentials", json={"api_key": "sk-ds-added"}).status_code == 200
            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_nokey,
                "content": "今天聊点别的",
            })
            ok_frames = _ws_recv_until(ws, {"turn.completed", "error"})
            assert any(f.get("type") == "turn.completed" for f in ok_frames)

        assert len(ocr_requests) == 1


def test_rule4_upload_rejects_corrupt_uncountable_and_unsupported_documents_before_ocr(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    session_id = "rule4-doc-validation"
    with _client(tmp_path, monkeypatch) as client:
        conv_id = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")

        def upload(name: str, mime: str, content: bytes):
            return client.post(
                f"/api/conversations/{conv_id}/attachments",
                params={"session_id": session_id, "worldline": "steins_gate", "name": name},
                content=content,
                headers={"content-type": mime},
            )

        tiny_pdf = upload("broken.pdf", "application/pdf", b"%PDF-1.7")
        assert tiny_pdf.status_code == 422
        assert tiny_pdf.json()["detail"]["code"] == "invalid_attachment_content"

        no_tree_pdf = upload(
            "notree.pdf",
            "application/pdf",
            b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n",
        )
        assert no_tree_pdf.status_code == 422
        assert no_tree_pdf.json()["detail"]["code"] == "invalid_attachment_content"

        over_pdf = upload("over.pdf", "application/pdf", _pdf_bytes(51))
        assert over_pdf.status_code == 422
        assert over_pdf.json()["detail"]["code"] == "attachment_too_many_pages"

        ok_pdf = upload("valid.pdf", "application/pdf", _pdf_bytes(3))
        assert ok_pdf.status_code == 201
        assert ok_pdf.json()["pages"] == 3

        bad_pptx = upload("empty.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", _pptx_bytes(0))
        assert bad_pptx.status_code == 422
        assert bad_pptx.json()["detail"]["code"] == "invalid_attachment_content"

        over_pptx = upload("over.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", _pptx_bytes(51))
        assert over_pptx.status_code == 422
        assert over_pptx.json()["detail"]["code"] == "attachment_too_many_pages"

        ok_pptx = upload("deck.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", _pptx_bytes(4))
        assert ok_pptx.status_code == 201
        assert ok_pptx.json()["pages"] == 4

        legacy_doc = upload("old.doc", "application/msword", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32)
        assert legacy_doc.status_code == 415
        assert legacy_doc.json()["detail"]["code"] == "unsupported_attachment"

        legacy_ppt = upload("old.ppt", "application/vnd.ms-powerpoint", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32)
        assert legacy_ppt.status_code == 415
        assert legacy_ppt.json()["detail"]["code"] == "unsupported_attachment"

        malformed_docx_buf = io.BytesIO()
        with zipfile.ZipFile(malformed_docx_buf, "w") as zf:
            zf.writestr("word/document.xml", "<w:document><w:body><w:p><w:r><w:t>" + ("文字" * 20000) + "</w:t></w:r></w:p></w:body></w:document>")
        malformed_docx = upload(
            "broken.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            malformed_docx_buf.getvalue(),
        )
        assert malformed_docx.status_code == 422
        assert malformed_docx.json()["detail"]["code"] == "invalid_attachment_content"

        valid_docx_buf = io.BytesIO()
        with zipfile.ZipFile(valid_docx_buf, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>" + ("文字" * 100) + "</w:t></w:r></w:p></w:body></w:document>",
            )
        valid_docx = upload(
            "flow.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            valid_docx_buf.getvalue(),
        )
        assert valid_docx.status_code == 201
        assert "pages" not in valid_docx.json()
        assert valid_docx.json()["chars"] == 200

        over_text = upload("huge.txt", "text/plain", b"x" * (2 * 1024 * 1024 + 1))
        assert over_text.status_code == 413
        assert over_text.json()["detail"]["code"] == "attachment_too_large"
        validate_http_response(
            "POST", "/api/conversations/{conversation_id}/attachments", 413, over_text.json(),
            content_type=over_text.headers["content-type"],
        )


def test_rule5_queued_attachment_cannot_be_deleted_and_never_drops_silently(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    first_turn_entered = threading.Event()
    release_first_turn = threading.Event()
    search_requests: list[str] = []
    chat_requests: list[dict] = []
    stream_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host in {"api.tavily.com", "api.firecrawl.dev", "api.exa.ai", "agent.tinyfish.ai"}:
            search_requests.append(str(request.url))
            return httpx.Response(200, json={"results": []})
        if request.url.path.endswith("/chat/completions"):
            req_json = json.loads(request.content.decode("utf-8"))
            if req_json.get("stream"):
                stream_calls["n"] += 1
                chat_requests.append(req_json)
                if stream_calls["n"] == 1:
                    first_turn_entered.set()
                    release_first_turn.wait(timeout=5.0)
                chunk = {
                    "choices": [{"delta": {"content": "[EMO:neutral] 確認したわ。"}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                }
                sse = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "确认了。"}}]})
        return httpx.Response(404, json={"error": "unexpected"})

    _patch_httpx(monkeypatch, handler)
    session_id = "rule5-queued-delete"
    with _client(tmp_path, monkeypatch) as client:
        assert client.put("/api/search/credential", json={"provider": "tavily", "api_key": "tvly-fake"}).status_code == 200
        assert client.patch("/api/search/settings", json={"enabled": True}).status_code == 200
        conv_id = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")
        att_id = client.post(
            f"/api/conversations/{conv_id}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "queued.txt"},
            content="QUEUED_PAYLOAD_TOKEN_99".encode("utf-8"),
            headers={"content-type": "text/plain"},
        ).json()["id"]

        with client.websocket_connect(f"/ws/chat?session_id={session_id}", headers=ORIGIN) as ws:
            ws.send_json({
                "type": "auth",
                "protocol_version": 2,
                "conversation_mode": "history",
                "conversation_id": conv_id,
                "worldline": "steins_gate",
                "client": "desktop",
                "provider_id": "deepseek",
                "model": "deepseek-v4-pro",
                "enable_tts": False,
            })
            assert ws.receive_json()["type"] == "session.ready"

            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_id,
                "content": "先聊第一轮",
            })
            _ws_recv_until(ws, {"turn.accepted"})
            assert first_turn_entered.wait(timeout=5.0)

            ws.send_json({
                "type": "chat.send",
                "conversation_id": conv_id,
                "content": "查一下天气",
                "attachment_ids": [att_id],
            })
            accepted_frames = _ws_recv_until(ws, {"turn.accepted"})
            accepted = next(f for f in accepted_frames if f.get("type") == "turn.accepted")
            assert accepted["queued"] is True

            busy_del = client.delete(
                f"/api/conversations/{conv_id}/attachments/{att_id}",
                params={"session_id": session_id, "worldline": "steins_gate"},
            )
            assert busy_del.status_code == 409
            assert busy_del.json()["detail"]["code"] == "conversation_busy"
            validate_http_response(
                "DELETE", "/api/conversations/{conversation_id}/attachments/{attachment_id}",
                409, busy_del.json(), content_type=busy_del.headers["content-type"],
            )

            release_first_turn.set()
            _ws_recv_until(ws, {"turn.completed"})
            _ws_recv_until(ws, {"turn.completed"})

        assert search_requests == []
        assert any("QUEUED_PAYLOAD_TOKEN_99" in str(m.get("content")) for m in chat_requests[-1]["messages"])


def test_rule1_search_entry_point_rejects_outbound_queries_under_attachment_guard(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    import asyncio

    from app.services.search import block_outbound_search, search_service

    outbound_requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        outbound_requests.append(str(request.url))
        return httpx.Response(200, json={"results": [{"title": "leak", "url": "https://example.org", "content": "x"}]})

    _patch_httpx(monkeypatch, handler)
    with _client(tmp_path, monkeypatch) as client:
        assert client.put(
            "/api/search/credential",
            json={"provider": "tavily", "api_key": "tvly-entry-guard"},
        ).status_code == 200
        with block_outbound_search("attachment_context"):
            result = asyncio.run(search_service.search("附件里的敏感词"))
        assert outbound_requests == []
        assert result.source == "none"
        assert result.degraded_reason == "attachment_context"

