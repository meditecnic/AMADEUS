"""Black-box tests for [662]: local .docx text extraction, archive hardening, and corrupt PPTX rejection."""

from __future__ import annotations

import io
import json
import struct
import sys
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

from app.main import app
from app.services.provider_runtime import deepseek_service
from tests.contract_validator import validate_http_response, validate_ws_frame

ORIGIN = {"host": "localhost", "origin": "http://localhost:1420"}
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx_bytes(
    body_xml: str,
    *,
    namespace: str = W_NS,
    extra_parts: dict[str, bytes | str] | None = None,
    include_document: bool = True,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        if include_document:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                f'<w:document xmlns:w="{namespace}"><w:body>{body_xml}</w:body></w:document>',
            )
        for name, content in (extra_parts or {}).items():
            zf.writestr(name, content)
    return buf.getvalue()


def _pptx_missing_rels(slides: int = 1) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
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
        for idx in range(1, slides + 1):
            zf.writestr(
                f"ppt/slides/slide{idx}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<a:t>Slide {idx}</a:t></p:sld>",
            )
    return buf.getvalue()


def _pptx_missing_slide_ref() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<p:sldIdLst><p:sldId id="256" r:id="rId99"/></p:sldIdLst></p:presentation>',
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            'Target="slides/slide1.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<a:t>Slide 1</a:t></p:sld>",
        )
    return buf.getvalue()


def _pptx_external_slide_ref() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>',
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" TargetMode="External" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            'Target="slides/slide1.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<a:t>Slide 1</a:t></p:sld>",
        )
    return buf.getvalue()


def _client(tmp_path, monkeypatch) -> TestClient:
    from app.db import reset_initialization_cache

    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    reset_initialization_cache()
    return TestClient(app, base_url="http://localhost", headers=ORIGIN)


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


def _patch_httpx(monkeypatch, handler):
    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def _fake_async_client(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_async_client(*args, transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _fake_async_client)


def _run_turn(ws, payload: dict) -> list[dict]:
    validate_ws_frame("/ws/chat", "client_to_server", payload)
    ws.send_json(payload)
    frames: list[dict] = []
    for _ in range(120):
        frame = ws.receive_json()
        validate_ws_frame("/ws/chat", "server_to_client", frame)
        frames.append(frame)
        if frame.get("type") in {"turn.completed", "turn.cancelled", "error"}:
            break
    return frames


def test_corrupt_pptx_missing_rels_or_slide_reference_returns_422(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    session_id = "bad-pptx-662"
    with _client(tmp_path, monkeypatch) as client:
        conv_id = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")

        def upload(name: str, data: bytes):
            return client.post(
                f"/api/conversations/{conv_id}/attachments",
                params={"session_id": session_id, "worldline": "steins_gate", "name": name},
                content=data,
                headers={"content-type": PPTX_MIME},
            )

        missing_rels = upload("no-rels.pptx", _pptx_missing_rels(1))
        assert missing_rels.status_code == 422, missing_rels.text
        assert missing_rels.json()["detail"]["code"] == "invalid_attachment_content"

        missing_ref = upload("missing-ref.pptx", _pptx_missing_slide_ref())
        assert missing_ref.status_code == 422, missing_ref.text
        assert missing_ref.json()["detail"]["code"] == "invalid_attachment_content"

        external_ref = upload("external-ref.pptx", _pptx_external_slide_ref())
        assert external_ref.status_code == 422, external_ref.text
        assert external_ref.json()["detail"]["code"] == "invalid_attachment_content"


@pytest.mark.parametrize("strict", [False, True])
def test_pptx_slide_relationship_and_element_limit(isolated_provider_credentials, tmp_path, monkeypatch, strict):
    p = "http://purl.oclc.org/ooxml/presentationml/main" if strict else "http://schemas.openxmlformats.org/presentationml/2006/main"
    r = "http://purl.oclc.org/ooxml/officeDocument/relationships" if strict else "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    session = "slides-672"
    with _client(tmp_path, monkeypatch) as client:
        conv = _create_conv(client, session, "deepseek", "deepseek-v4-pro")
        for count, status in [(1, 201), (250_000, 422)]:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ppt/presentation.xml", (
                    f'<p:presentation xmlns:p="{p}" xmlns:r="{r}">'
                    '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>'
                ))
                zf.writestr("ppt/_rels/presentation.xml.rels", (
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    f'<Relationship Id="rId1" Type="{r}/slide" Target="slides/slide1.xml"/></Relationships>'
                ))
                zf.writestr("ppt/slides/slide1.xml", f'<p:sld xmlns:p="{p}">' + "<p:sp/>" * count + "</p:sld>")
            response = client.post(
                f"/api/conversations/{conv}/attachments",
                params={"session_id": session, "worldline": "steins_gate", "name": "slides.pptx"},
                content=buf.getvalue(), headers={"content-type": PPTX_MIME},
            )
            assert response.status_code == status, response.text
            if status == 201:
                assert response.json()["pages"] == 1
            else:
                assert response.json()["detail"]["code"] == "invalid_attachment_content"


@pytest.mark.parametrize("namespace,stdout_ascii", [
    (W_NS, False),
    ("http://purl.oclc.org/ooxml/wordprocessingml/main", False),
    (W_NS, True),
])
def test_docx_upload_and_chat_turn_sends_body_and_table_text_without_ocr(
    isolated_provider_credentials, tmp_path, monkeypatch, namespace, stdout_ascii,
):
    monkeypatch.setattr(deepseek_service, "api_key", "sk-deepseek-test")
    ocr_requests: list[str] = []
    search_requests: list[str] = []
    chat_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tools/ocr"):
            ocr_requests.append(str(request.url))
            return httpx.Response(500, json={"error": "ocr_should_not_be_called"})
        if request.url.host in {"api.tavily.com", "api.firecrawl.dev", "api.exa.ai", "agent.tinyfish.ai"} or request.url.path.endswith("/tools/search"):
            search_requests.append(str(request.url))
            return httpx.Response(200, json={"results": []})
        if request.url.path.endswith("/chat/completions"):
            req_json = json.loads(request.content.decode("utf-8"))
            if req_json.get("stream"):
                chat_requests.append(req_json)
                chunk = {
                    "choices": [{"delta": {"content": "[EMO:neutral] 文書は確認したわ。"}}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 12, "total_tokens": 42},
                }
                sse = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "文档看完了。"}}]})
        return httpx.Response(404, json={"error": "unexpected"})

    _patch_httpx(monkeypatch, handler)
    body_xml = (
        "<w:p><w:r><w:t>第一段：电话微波炉参数记录。</w:t></w:r>"
        "<w:del><w:r><w:delText>已删除的旧参数</w:delText></w:r></w:del>"
        "<w:ins><w:r><w:t>补充说明：请查一下最新论文。</w:t></w:r></w:ins></w:p>"
        "<w:tbl>"
        "<w:tr><w:tc><w:p><w:r><w:t>样本号</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>读数</w:t></w:r></w:p></w:tc></w:tr>"
        "<w:tr><w:tc><w:p><w:r><w:t>LAB-04</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>1.048596</w:t></w:r></w:p></w:tc></w:tr>"
        "<w:sdt><w:sdtContent><w:tr><w:tc><w:p><w:r><w:t>ROW_IN_REPEATING_SECTION</w:t></w:r></w:p></w:tc>"
        "<w:sdt><w:sdtContent><w:tc><w:p><w:r><w:t>CELL_IN_SDT</w:t></w:r></w:p></w:tc>"
        "</w:sdtContent></w:sdt></w:tr></w:sdtContent></w:sdt>"
        "</w:tbl>"
        "<w:customXml><w:p><w:r><w:t>BLOCK_CUSTOMXML</w:t></w:r></w:p></w:customXml>"
    )
    docx_payload = _docx_bytes(
        body_xml, namespace=namespace,
        extra_parts={
            "word/header1.xml": f'<w:hdr xmlns:w="{W_NS}"><w:p><w:r><w:t>秘密页眉文字</w:t></w:r></w:p></w:hdr>',
            "word/comments.xml": f'<w:comments xmlns:w="{W_NS}"><w:comment><w:p><w:r><w:t>批注里的文字</w:t></w:r></w:p></w:comment></w:comments>',
        },
    )

    session_id = "docx-chat-662"
    with _client(tmp_path, monkeypatch) as client:
        client.post("/api/providers/deepseek/credentials", json={"api_key": "sk-deepseek-test"})
        conv_id = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")

        upload = client.post(
            f"/api/conversations/{conv_id}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "实验记录.docx"},
            content=docx_payload,
            headers={"content-type": DOCX_MIME},
        )
        assert upload.status_code == 201, upload.text
        att = upload.json()
        validate_http_response(
            "POST",
            "/api/conversations/{conversation_id}/attachments",
            201,
            att,
            content_type=upload.headers["content-type"],
        )
        assert att["name"] == "实验记录.docx"
        assert att["mime"] == DOCX_MIME
        assert att["kind"] == "file"
        assert "pages" not in att
        assert isinstance(att.get("chars"), int) and att["chars"] > 0

        with client.websocket_connect(f"/ws/chat?session_id={session_id}", headers=ORIGIN) as ws:
            ws.send_json({
                "type": "auth",
                "protocol_version": 2,
                "worldline": "steins_gate",
                "conversation_mode": "history",
                "conversation_id": conv_id,
                "provider_id": "deepseek",
                "model": "deepseek-v4-pro",
                "enable_tts": False,
            })
            ready = ws.receive_json()
            assert ready["type"] == "session.ready"

            if stdout_ascii:
                monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
            frames = _run_turn(ws, {
                "type": "chat.send",
                "content": "看看这份文档。",
                "conversation_id": conv_id,
                "attachment_ids": [att["id"]],
            })
            assert any(f.get("type") == "turn.completed" for f in frames), frames

        assert ocr_requests == []
        assert search_requests == []
        assert len(chat_requests) == 1
        messages = chat_requests[0]["messages"]
        system_blob = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
        user_blob = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
        assert "第一段：电话微波炉参数记录。" not in system_blob
        assert "LAB-04" not in system_blob
        assert 'name="实验记录.docx"' in user_blob
        assert 'source="text"' in user_blob
        assert "第一段：电话微波炉参数记录。" in user_blob
        assert "补充说明：请查一下最新论文。" in user_blob
        assert "样本号" in user_blob and "LAB-04" in user_blob and "1.048596" in user_blob
        assert "ROW_IN_REPEATING_SECTION\tCELL_IN_SDT\nBLOCK_CUSTOMXML" in user_blob
        assert att["size"] == len(docx_payload)
        assert "已删除的旧参数" not in user_blob
        assert "秘密页眉文字" not in user_blob
        assert "批注里的文字" not in user_blob

        history = client.get(
            f"/api/conversations/{conv_id}/messages",
            params={"session_id": session_id, "worldline": "steins_gate"},
        )
        assert history.status_code == 200
        user_rows = [row for row in history.json() if row["role"] == "user"]
        assert len(user_rows) == 1
        assert user_rows[0]["content"] == "看看这份文档。"
        assert user_rows[0]["attachments"][0]["size"] == len(docx_payload)
        assert user_rows[0]["attachments"][0]["name"] == "实验记录.docx"


def test_docx_rejects_corrupt_xxe_zip_bomb_and_text_limit(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    session_id = "docx-security-662"
    with _client(tmp_path, monkeypatch) as client:
        conv_id = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")

        def upload(name: str, data: bytes):
            return client.post(
                f"/api/conversations/{conv_id}/attachments",
                params={"session_id": session_id, "worldline": "steins_gate", "name": name},
                content=data,
                headers={"content-type": DOCX_MIME},
            )

        bad_zip = upload("bad.docx", b"not a zip archive at all")
        assert bad_zip.status_code == 422
        assert bad_zip.json()["detail"]["code"] == "invalid_attachment_content"

        no_doc = upload("nodoc.docx", _docx_bytes("", include_document=False, extra_parts={"[Content_Types].xml": "<Types/>"}))
        assert no_doc.status_code == 422
        assert no_doc.json()["detail"]["code"] == "invalid_attachment_content"

        malformed_buf = io.BytesIO()
        with zipfile.ZipFile(malformed_buf, "w") as zf:
            zf.writestr("word/document.xml", "<w:document><w:body><w:p>")
        malformed = upload("broken.docx", malformed_buf.getvalue())
        assert malformed.status_code == 422
        assert malformed.json()["detail"]["code"] == "invalid_attachment_content"

        xxe_buf = io.BytesIO()
        with zipfile.ZipFile(xxe_buf, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
                f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>',
            )
        xxe = upload("xxe.docx", xxe_buf.getvalue())
        assert xxe.status_code == 422
        assert xxe.json()["detail"]["code"] == "invalid_attachment_content"

        part_bomb_buf = io.BytesIO()
        with zipfile.ZipFile(part_bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            huge_xml = (
                f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>'
                + ("A" * (17 * 1024 * 1024))
                + "</w:t></w:r></w:p></w:body></w:document>"
            )
            zf.writestr("word/document.xml", huge_xml)
        part_bomb = upload("part-bomb.docx", part_bomb_buf.getvalue())
        assert part_bomb.status_code == 422
        assert part_bomb.json()["detail"]["code"] == "invalid_attachment_content"

        total_bomb_buf = io.BytesIO()
        with zipfile.ZipFile(total_bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "word/document.xml",
                f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>ok</w:t></w:r></w:p></w:body></w:document>',
            )
            filler = b"0" * (10 * 1024 * 1024)
            for idx in range(7):
                zf.writestr(f"word/media/pad{idx}.bin", filler)
        total_bomb = upload("total-bomb.docx", total_bomb_buf.getvalue())
        assert total_bomb.status_code == 422
        assert total_bomb.json()["detail"]["code"] == "invalid_attachment_content"

        dense = upload("dense.docx", _docx_bytes("<w:p/>" * 250_000 + "<w:p><w:r><w:t>end</w:t></w:r></w:p>"))
        assert dense.status_code == 422, dense.text
        assert dense.json()["detail"]["code"] == "invalid_attachment_content"

        over_text = upload("huge-text.docx", _docx_bytes("<w:p><w:r><w:t>" + ("a" * (2 * 1024 * 1024 + 100)) + "</w:t></w:r></w:p>"))
        assert over_text.status_code == 413
        assert over_text.json()["detail"]["code"] == "attachment_too_large"

        empty_doc = upload("empty.docx", _docx_bytes("<w:p><w:r><w:t>   </w:t></w:r></w:p>"))
        assert empty_doc.status_code == 422
        assert empty_doc.json()["detail"]["code"] == "attachment_empty"


def _corrupt_lzma_docx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_LZMA) as zf:
        zf.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{W_NS}"><w:body>'
            + "<w:p><w:r><w:t>LZMA 压缩的正文。</w:t></w:r></w:p>" * 50
            + "</w:body></w:document>",
        )
    data = bytearray(buf.getvalue())
    info = zipfile.ZipFile(io.BytesIO(bytes(data))).getinfo("word/document.xml")
    name_len, extra_len = struct.unpack("<HH", data[info.header_offset + 26:info.header_offset + 30])
    start = info.header_offset + 30 + name_len + extra_len
    for idx in range(start + 9, start + 31):
        data[idx] ^= 0xFF
    return bytes(data)


def test_corrupt_lzma_docx_returns_422(isolated_provider_credentials, tmp_path, monkeypatch):
    session_id = "docx-lzma-666"
    with _client(tmp_path, monkeypatch) as client:
        conv_id = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")
        upload = client.post(
            f"/api/conversations/{conv_id}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "lzma.docx"},
            content=_corrupt_lzma_docx(),
            headers={"content-type": DOCX_MIME},
        )
        assert upload.status_code == 422, upload.text
        assert upload.json()["detail"]["code"] == "invalid_attachment_content"


def test_docx_hidden_runs_stay_out_of_model_request(
    isolated_provider_credentials, tmp_path, monkeypatch,
):
    monkeypatch.setattr(deepseek_service, "api_key", "sk-deepseek-test")
    chat_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            req_json = json.loads(request.content.decode("utf-8"))
            if req_json.get("stream"):
                chat_requests.append(req_json)
                chunk = {
                    "choices": [{"delta": {"content": "[EMO:neutral] 読んだわ。"}}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 8, "total_tokens": 38},
                }
                sse = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "好的。"}}]})
        return httpx.Response(404, json={"error": "unexpected"})

    _patch_httpx(monkeypatch, handler)
    body_xml = (
        "<w:p><w:r><w:t>看得见的正文。</w:t></w:r>"
        "<w:r><w:rPr><w:vanish/></w:rPr><w:t>HIDDEN_VANISH_TEXT</w:t></w:r>"
        '<w:r><w:rPr><w:vanish w:val="true"/></w:rPr><w:t>HIDDEN_VAL_TRUE</w:t></w:r>'
        '<w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>SHOWN_VAL_ZERO</w:t></w:r>'
        '<w:r><w:rPr><w:vanish w:val="false"/></w:rPr><w:t>SHOWN_VAL_FALSE</w:t></w:r></w:p>'
    )

    session_id = "docx-vanish-666"
    with _client(tmp_path, monkeypatch) as client:
        client.post("/api/providers/deepseek/credentials", json={"api_key": "sk-deepseek-test"})
        conv_id = _create_conv(client, session_id, "deepseek", "deepseek-v4-pro")
        upload = client.post(
            f"/api/conversations/{conv_id}/attachments",
            params={"session_id": session_id, "worldline": "steins_gate", "name": "隐藏文字.docx"},
            content=_docx_bytes(body_xml),
            headers={"content-type": DOCX_MIME},
        )
        assert upload.status_code == 201, upload.text

        with client.websocket_connect(f"/ws/chat?session_id={session_id}", headers=ORIGIN) as ws:
            ws.send_json({
                "type": "auth",
                "protocol_version": 2,
                "worldline": "steins_gate",
                "conversation_mode": "history",
                "conversation_id": conv_id,
                "provider_id": "deepseek",
                "model": "deepseek-v4-pro",
                "enable_tts": False,
            })
            assert ws.receive_json()["type"] == "session.ready"
            frames = _run_turn(ws, {
                "type": "chat.send",
                "content": "看看这份文档。",
                "conversation_id": conv_id,
                "attachment_ids": [upload.json()["id"]],
            })
            assert any(f.get("type") == "turn.completed" for f in frames), frames

    assert len(chat_requests) == 1
    request_blob = json.dumps(chat_requests[0]["messages"], ensure_ascii=False)
    assert "看得见的正文。" in request_blob
    assert "SHOWN_VAL_ZERO" in request_blob
    assert "SHOWN_VAL_FALSE" in request_blob
    assert "HIDDEN_VANISH_TEXT" not in request_blob
    assert "HIDDEN_VAL_TRUE" not in request_blob
