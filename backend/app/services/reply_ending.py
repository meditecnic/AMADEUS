"""Why a reply is not whole, or why there is none (`reply_ending` in the contract): a few kinds a person can act on."""

import json
import re
from dataclasses import dataclass

import httpx

from app.security.key_shapes import KEY_SHAPES

MAX_DETAIL_CHARS = 200


@dataclass(frozen=True, slots=True)
class ReplyEnding:
    reason: str
    detail: str | None = None

    def as_dict(self) -> dict[str, str]:
        return {"reason": self.reason, **({"detail": self.detail} if self.detail else {})}

    def as_json(self) -> str:
        return json.dumps(self.as_dict(), ensure_ascii=False)


class ReplyCutOff(RuntimeError):
    """The answer ended without being whole."""

    def __init__(self, ending: ReplyEnding) -> None:
        super().__init__(ending.reason)
        self.ending = ending


class MissingKeyError(ValueError):
    """Nothing was sent: this provider needs a key and has none."""

    ending = ReplyEnding("no_key")


# finish_reason of the hosts, in lower case. Anything else is an ordinary end.
_NOT_WHOLE = {
    **dict.fromkeys(("length", "max_tokens", "max_output_tokens", "continuation"), "length"),
    **dict.fromkeys((
        "content_filter", "sensitive", "safety", "recitation", "blocklist", "prohibited_content", "spii", "escalation",
    ), "refused"),
    "model_context_window_exceeded": "too_long",
    **dict.fromkeys((
        "aborted", "insufficient_system_resource", "network_error", "error", "other", "malformed_response",
    ), "cut"),
}


def require_whole(finish_reason: str | None) -> None:
    """Raise when a stream that is over did not carry a whole answer. None: it never said that it was over."""
    reason = "cut" if finish_reason is None else _NOT_WHOLE.get(str(finish_reason).lower())
    if reason is not None:
        raise ReplyCutOff(ReplyEnding(reason))


# The words say more than the status: hosts answer 400, 403 or 429 for a dozen different things.
_NO_MONEY = re.compile(
    r"insufficient[ _](?:\w+[ _])?(?:balance|quota|credits?)|balance is (?:in|not )sufficient|exceeded_current_quota"
    r"|credit[ _]balance|spend_limit|billing_not_active|payment_required|arrearage|good standing|overdue"
    r"|余额不足|额度不足|欠费", re.I,
)
_REFUSALS = (
    ("refused", re.compile(
        r"content exists risk|content_?filter|content_policy|high risk|data_?inspection_?failed|inappropriate content"
        r"|sensitive content|requires moderation|flagged|敏感内容", re.I)),
    ("no_images", re.compile(
        r"unknown variant .{0,3}image|image_url\W{0,3}is only supported|not a multimodal model"
        r"|(?:not|n't|no endpoints found that) support\w* (?:the )?(?:image|vision|multi-?modal)"
        r"|(?:image|vision|multi-?modal)[\w ]{0,20} (?:is|are) not (?:supported|enabled)"
        r"|不支持.{0,6}(?:图|视觉|多模态)", re.I)),
    ("too_long", re.compile(
        r"context[ _](?:length|window|size)|(?:prompt|input)(?: tokens?)?(?: length)?(?: is)? too long|input token count"
        r"|model token limit|range of input length|max_model_seq_len|string_too_long|超长", re.I)),
    ("key_rejected", re.compile(r"api[ _-]?key", re.I)),
    ("model_missing", re.compile(r"model[ _]?not[ _]?found|model\b.{0,80}\bdoes(?: not|n't) exist|模型不存在", re.I)),
)


def explain_refusal(status: int, body: str, key: str | None = None) -> tuple[int, ReplyEnding]:
    """The status and the reason behind an error answer. One sent inside a stream has its status in the body."""
    message, code = _message(body)
    if status < 400 and code is not None:
        status = code
    return status, ReplyEnding(_reason(status, body[:8000]), _shown(message, key))


def _reason(status: int, body: str) -> str:
    if status == 402 or _NO_MONEY.search(body):
        return "balance"
    if status == 429:
        return "rate_limited"
    if status == 401:
        return "key_rejected"
    for reason, words in _REFUSALS:
        if words.search(body) and not (status >= 500 and reason in {"key_rejected", "model_missing"}):
            return reason
    if status >= 500:
        return "provider_down"
    return {404: "model_missing", 408: "timeout", 413: "too_long"}.get(status, "provider_error")


def _message(body: str) -> tuple[str, int | None]:
    """What an error answer says, and the status it names."""
    try:
        answer = json.loads(body)
    except ValueError:
        return ("" if body.lstrip().startswith("<") else body), None
    if isinstance(answer, list):
        answer = answer[0] if answer else None
    error = answer.get("error", answer) if isinstance(answer, dict) else answer
    if not isinstance(error, dict):
        return str(error or ""), None
    metadata = error.get("metadata")
    # A router puts the words of the host behind it there, and only "Provider returned error" in front.
    behind = metadata.get("raw") if isinstance(metadata, dict) else None
    said = _message(behind)[0] if isinstance(behind, str) else ""
    code = error.get("code")
    status = code if isinstance(code, int) and 400 <= code < 600 else None
    return said or str(error.get("message") or error.get("detail") or error.get("code") or ""), status


def _shown(message: str, key: str | None) -> str | None:
    text = " ".join(message.split())
    if key:
        text = text.replace(key, "***")
    text = KEY_SHAPES.sub("***", text)
    text = re.sub(r"(?i)\bBearer\s+[^\s\"',;]+", "Bearer ***", text)
    text = re.sub(r"(https?://)(?:[^\s/@\"']*@)?([^\s?#\"'<>]+)[?#][^\s\"'<>]*", r"\1\2", text)
    return (text if len(text) <= MAX_DETAIL_CHARS else text[:MAX_DETAIL_CHARS - 1] + "…") or None


def ending_of(exc: BaseException) -> ReplyEnding:
    """Why a turn that raised this has no whole reply."""
    ending = getattr(exc, "ending", None)
    if isinstance(ending, ReplyEnding):
        return ending
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)):
        return ReplyEnding("unreachable")
    if isinstance(exc, httpx.TimeoutException):
        return ReplyEnding("timeout")
    return ReplyEnding("cut" if isinstance(exc, httpx.TransportError) else "failed")
