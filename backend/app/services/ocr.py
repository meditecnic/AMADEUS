"""DeepSeek OCR API client (/v1/tools/ocr) with local plaintext caching and per-page usage."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx

from app.services import attachments, credentials
from app.services.model_headers import model_headers
from app.services.model_usage import record_ocr_usage
from app.services.provider_runtime import deepseek_service


class OcrError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class OcrResult:
    text: str
    page_count: int
    input_tokens: int | None = None
    output_tokens: int | None = None


def _ocr_endpoint() -> str:
    base = (deepseek_service.base_url or "https://api.deepseek.com").rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/tools/ocr"
    return f"{base}/v1/tools/ocr"


def _resolve_deepseek_key(fallback_key: str | None = None) -> str:
    for candidate in (credentials.credential_store.get("deepseek"), deepseek_service.api_key, fallback_key):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


async def recognize_document(
    *,
    filename: str,
    mime: str,
    data: bytes,
    api_key: str | None = None,
    purpose: str = "text_recognition",
) -> OcrResult:
    key = _resolve_deepseek_key(api_key)
    if not key:
        raise OcrError("missing_deepseek_credential", "解析文档需要配置 DeepSeek API Key。")

    headers = {
        **model_headers(),
        "Authorization": f"Bearer {key}",
    }
    timeout = httpx.Timeout(connect=15.0, read=120.0, write=30.0, pool=5.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                _ocr_endpoint(),
                headers=headers,
                data={"purpose": purpose},
                files={"file": (filename, data, mime)},
            )
    except httpx.HTTPError as exc:
        raise OcrError("ocr_request_failed", "文档识别服务暂时不可用，请稍后再试。") from exc

    if response.status_code != 200:
        raise OcrError("ocr_request_failed", f"文档识别失败（HTTP {response.status_code}）。")

    try:
        payload = response.json()
    except ValueError as exc:
        raise OcrError("ocr_invalid_response", "文档识别返回了无法解析的结果。") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("pages"), list):
        raise OcrError("ocr_invalid_response", "文档识别返回了无效的数据结构。")

    pages = [item for item in payload["pages"] if isinstance(item, dict)]
    pages.sort(key=lambda item: int(item.get("index", 0)))
    raw_count = payload.get("page_count")
    page_count = int(raw_count) if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count >= 0 else len(pages)

    sections: list[str] = []
    for item in pages:
        text = str(item.get("text") or "").strip()
        if text:
            sections.append(text)
    raw_usage = payload.get("usage")
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    return OcrResult(
        text="\n\n".join(sections),
        page_count=page_count,
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
    )


async def extract_attachment_text(
    *,
    worldline: str,
    conversation_id: str,
    row: dict,
    fallback_deepseek_key: str | None = None,
) -> str | None:
    """Return cached local OCR plaintext or call DeepSeek OCR once and persist locally."""
    cached = await asyncio.to_thread(attachments.read_ocr_text, row)
    if cached is not None:
        return cached
    raw = await asyncio.to_thread(attachments.read_bytes, row["file_path"])
    if raw is None:
        return None
    result = await recognize_document(
        filename=str(row["name"]),
        mime=str(row["mime"]),
        data=raw,
        api_key=fallback_deepseek_key,
    )
    await record_ocr_usage(
        worldline=worldline,
        conversation_id=conversation_id,
        pages=result.page_count,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
    )
    if result.page_count > attachments.MAX_DOCUMENT_PAGES:
        raise OcrError(
            "attachment_too_many_pages",
            f"文档页数超过上限（最多 {attachments.MAX_DOCUMENT_PAGES} 页）。",
        )
    await attachments.save_ocr_text(
        worldline,
        str(row["id"]),
        str(row["file_path"]),
        result.text,
        pages=result.page_count,
    )
    return result.text
