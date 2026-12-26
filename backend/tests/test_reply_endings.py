"""What is left of a reply that stops early: her words stay, and the reply says why it ended.

The provider is faked at the HTTP level, so the turn runs through the real adapter.
"""

import asyncio
import json
import threading
import time
from contextlib import suppress
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from app.services.conversations import conversation_service
from app.services.credentials import credential_store
from app.services.memory_v11 import jobs
from app.services.tts_queue import tts_manager
from pipeline_patch import patch_pipeline

pytestmark = pytest.mark.timeout(15)

KEY = "sk-test-0123456789abcdef"
SAID = ["今日はいい天気ね。", "散歩にでも行けばいいのに。"]
SAID_ZH = "译文译文"
HANG = object()
BREAK = object()


def words(text):
    return {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}


def finish(reason):
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}


def spoken(*rest):
    return [words(f"[EMO:happy] {SAID[0]}"), words(SAID[1]), *rest]


class Stream(httpx.AsyncByteStream):
    def __init__(self, events, done):
        self.events, self.done = events, done

    async def __aiter__(self):
        for index, event in enumerate(self.events):
            if index == len(self.events) - 1:
                self.done.set()
            if event is HANG:
                await asyncio.Event().wait()
            if event is BREAK:
                raise httpx.ReadError("connection reset")
            yield f"data: {event if isinstance(event, str) else json.dumps(event, ensure_ascii=False)}\n\n".encode()


class Provider:
    """Answers each chat request with the next script; the last one is used again."""

    def __init__(self):
        self.scripts = []
        self.requests = []
        # The provider has sent all it had to say.
        self.done = threading.Event()

    def handle(self, request):
        body = json.loads(request.content)
        if not body.get("stream"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "译文"}}]})
        self.requests.append(body["messages"])
        script = self.scripts.pop(0) if len(self.scripts) > 1 else self.scripts[0]
        if isinstance(script, Exception):
            raise script
        if isinstance(script, tuple):
            status, answer = script
            return httpx.Response(status, **({"text": answer} if isinstance(answer, str) else {"json": answer}))
        return httpx.Response(200, stream=Stream(script, self.done))

    def sent(self, role):
        return [message["content"] for message in self.requests[-1] if message["role"] == role]


@pytest.fixture
def provider(monkeypatch):
    fake = Provider()
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **options: real(
        **{**options, "transport": httpx.MockTransport(fake.handle)},
    ))
    patch_pipeline(monkeypatch, "compile_for_session", AsyncMock(return_value="TEST"))
    monkeypatch.setattr(type(conversation_service), "schedule_auto_title", Mock())
    monkeypatch.setattr(jobs, "enqueue_memory_job", AsyncMock())
    credential_store.set("deepseek", KEY)
    yield fake
    credential_store.delete("deepseek")


class Chat:
    def __init__(self, client, ws, session_id, voice=False):
        self.client, self.ws, self.session_id = client, ws, session_id
        self.conversation_id = None
        ws.send_json({"type": "auth", "client": "desktop", "conversation_mode": "draft", "enable_tts": voice})
        assert ws.receive_json()["type"] == "session.ready"

    def send(self, text):
        self.ws.send_json({"type": "chat.send", "content": text})

    def until(self, *types):
        frames = []
        while not frames or frames[-1]["type"] not in types:
            frames.append(self.ws.receive_json())
            self.conversation_id = frames[-1].get("conversation_id") or self.conversation_id
        return frames

    def ask(self, text):
        self.send(text)
        return self.until("turn.completed", "turn.history_saved", "turn.cancelled")

    def rows(self):
        response = self.client.get(
            f"/api/conversations/{self.conversation_id}/messages", params={"session_id": self.session_id},
        )
        assert response.status_code == 200
        return response.json()

    def reply(self, translation, at=-1):
        """The stored reply, once the subtitles that were still on their way have been added to it."""
        for _ in range(100):
            if (row := self.rows()[at])["translation"] == translation:
                break
            time.sleep(0.02)
        return row

    def regenerate(self, message_id):
        response = self.client.post(
            f"/api/conversations/{self.conversation_id}/regenerate", params={"session_id": self.session_id},
            json={"message_id": message_id},
        )
        assert response.status_code == 202, response.text
        return self.until("turn.history_saved", "turn.cancelled")


@pytest.fixture
def chat(app_client, provider):
    session_id = str(uuid4())
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        yield Chat(app_client, ws, session_id)


def test_stopping_keeps_what_she_said(chat, provider):
    provider.scripts = [spoken(HANG), [words("うん。"), finish("stop")]]
    chat.send("今日は何しよう")
    chat.until("segment.ready")
    chat.until("segment.ready")
    chat.ws.send_json({"type": "turn.cancel"})
    saved = chat.until("turn.history_saved")[-1]

    reply = chat.reply(SAID_ZH)
    assert (reply["content"], reply["translation"]) == (f"[EMO:happy] {''.join(SAID)}", SAID_ZH)
    assert reply["ending"] == saved["ending"] == {"reason": "stopped"}

    chat.ask("それで？")
    assert provider.sent("assistant") == [f"[EMO:happy] {''.join(SAID)}"]


def test_stopping_the_voice_of_a_reply_that_is_all_there_leaves_it_whole(app_client, provider, monkeypatch):
    async def never_ready(*_args, **_options):
        await asyncio.Event().wait()

    monkeypatch.setattr(type(tts_manager), "synthesize_async", never_ready)
    provider.scripts = [spoken(finish("stop"), "[DONE]")]
    session_id = str(uuid4())
    with app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        chat = Chat(app_client, ws, session_id, voice=True)
        chat.send("今日は何しよう")
        chat.until("segment.ready")
        chat.until("segment.ready")
        assert provider.done.wait(5)
        time.sleep(0.05)
        chat.ws.send_json({"type": "turn.cancel"})
        assert "ending" not in chat.until("turn.history_saved")[-1]

        reply = chat.rows()[-1]
        assert reply["content"] == f"[EMO:happy] {''.join(SAID)}"
        assert "ending" not in reply


def test_a_stop_before_the_first_word_leaves_no_line_of_hers(chat, provider):
    provider.scripts = [[HANG], [words("うん。"), finish("stop")]]
    chat.send("今日は何しよう")
    while not provider.requests:
        time.sleep(0.01)
    chat.ws.send_json({"type": "turn.cancel"})
    chat.until("turn.history_saved")

    reply = chat.rows()[-1]
    assert (reply["role"], reply["content"], reply["translation"]) == ("assistant", "", None)
    assert reply["ending"] == {"reason": "stopped"}

    chat.ask("それで？")
    assert provider.sent("assistant") == []
    # Some hosts refuse two user messages in a row.
    assert [message["role"] for message in provider.requests[-1]].count("user") == 1
    assert "今日は何しよう" in provider.sent("user")[0] and "それで？" in provider.sent("user")[0]


@pytest.mark.parametrize("rest, ending", [
    ([finish("length"), "[DONE]"], {"reason": "length"}),
    ([finish("content_filter"), "[DONE]"], {"reason": "refused"}),
    ([finish("insufficient_system_resource"), "[DONE]"], {"reason": "cut"}),
    ([], {"reason": "cut"}),
    ([BREAK], {"reason": "cut"}),
    ([{"error": {"code": 429, "message": "Rate limit exceeded"}, "choices": [{"delta": {}, "finish_reason": "error"}]}],
     {"reason": "rate_limited", "detail": "Rate limit exceeded"}),
], ids=["limit", "filter", "aborted", "no end", "connection", "error event"])
def test_a_reply_that_breaks_off_keeps_its_words_and_says_so(chat, provider, rest, ending):
    provider.scripts = [spoken(*rest)]
    frames = chat.ask("今日は何しよう")

    assert "".join(frame["ja"] for frame in frames if frame["type"] == "segment.ready") == "".join(SAID)
    assert not [frame for frame in frames if frame["type"] == "error"]
    assert (frames[-1]["type"], frames[-1].get("ending")) == ("turn.completed", ending)
    reply = chat.reply(SAID_ZH)
    assert (reply["content"], reply["translation"]) == (f"[EMO:happy] {''.join(SAID)}", SAID_ZH)
    assert reply["ending"] == ending


def test_a_whole_reply_has_no_ending(chat, provider):
    provider.scripts = [spoken(finish("stop"), "[DONE]")]
    assert "ending" not in chat.ask("今日は何しよう")[-1]
    assert "ending" not in chat.rows()[-1]


def test_a_failure_after_a_lookup_keeps_the_words_before_it(chat, provider):
    call = {"choices": [{"index": 0, "finish_reason": None, "delta": {"tool_calls": [{
        "index": 0, "id": "c1", "type": "function", "function": {"name": "no_such_tool", "arguments": "{}"},
    }]}}]}
    provider.scripts = [[words(f"[EMO:neutral] {SAID[0]}"), call, finish("tool_calls")],
                        (402, {"error": {"message": "Insufficient Balance"}})]
    frames = chat.ask("今日は何しよう")
    assert frames[-1]["ending"] == {"reason": "balance", "detail": "Insufficient Balance"}
    assert chat.rows()[-1]["content"] == f"[EMO:neutral] {SAID[0]}"


@pytest.mark.parametrize("answer, reason", [
    ((402, {"error": {"message": "Insufficient Balance", "code": "invalid_request_error"}}), "balance"),
    ((429, {"error": {"message": "You exceeded your current quota.", "code": "insufficient_quota"}}), "balance"),
    ((429, {"error": {"code": "1113", "message": "您的账户已欠费，请充值后重试"}}), "balance"),
    ((400, {"error": {"code": "Arrearage", "message": "Access denied, please make sure your account is in good standing."}}), "balance"),
    ((401, {"error": {"message": "Authentication Fails"}}), "key_rejected"),
    ((400, [{"error": {"code": 400, "message": "API key not valid. Please pass a valid API key."}}]), "key_rejected"),
    ((400, {"error": {"message": "This model's maximum context length is 131072 tokens."}}), "too_long"),
    ((400, {"error": {"code": "1261", "message": "Prompt 超长"}}), "too_long"),
    ((400, {"error": {"message": "<400> InternalError.Algo.InvalidParameter: Range of input length should be [1, 202752]"}}), "too_long"),
    ((413, {"error": {"message": "Request too large for model"}}), "too_long"),
    ((400, {"error": {"message": "Content Exists Risk"}}), "refused"),
    ((400, {"error": {"type": "content_filter", "message": "The request was rejected because it was considered high risk"}}), "refused"),
    ((400, {"error": {"code": "data_inspection_failed", "message": "Input data may contain inappropriate content."}}), "refused"),
    ((400, {"error": {"message": "messages[1]: unknown variant `image_url`, expected `text`"}}), "no_images"),
    ((404, {"error": {"message": "No endpoints found that support image input"}}), "no_images"),
    ((429, {"error": {"message": "Rate limit reached for requests"}}), "rate_limited"),
    ((404, {"error": {"message": "The model `x` does not exist"}}), "model_missing"),
    ((503, "<html><body>Service Unavailable</body></html>"), "provider_down"),
    ((400, {"error": {"message": "temperature must be 1"}}), "provider_error"),
    (httpx.ConnectError("name resolution failed"), "unreachable"),
    (httpx.ReadTimeout("no answer"), "timeout"),
    ([finish("stop"), "[DONE]"], "empty"),
    ([finish("length"), "[DONE]"], "length"),
])
def test_a_reply_that_never_came_says_which_kind_of_trouble_it_was(chat, provider, answer, reason):
    provider.scripts = [answer]
    frames = chat.ask("今日は何しよう")

    # The app says it, she does not.
    assert not [frame for frame in frames if frame["type"] in {"segment.ready", "error"}]
    assert (frames[-1]["type"], frames[-1]["ending"]["reason"]) == ("turn.history_saved", reason)
    reply = chat.rows()[-1]
    assert (reply["role"], reply["content"]) == ("assistant", "")
    assert reply["ending"] == frames[-1]["ending"]


def test_the_providers_own_words_come_along_short_and_without_secrets(chat, provider):
    said = (f"Bad request for {KEY} (also sk-other-0123456789abcdef), see "
            "https://example.com/help?key=topsecret&user=me for details. ")
    provider.scripts = [(400, {"error": {"message": said + "x" * 500}})]
    detail = chat.ask("今日は何しよう")[-1]["ending"]["detail"]
    assert detail.startswith("Bad request for")
    assert "https://example.com/help" in detail
    assert len(detail) <= 200
    for secret in (KEY, "sk-other", "topsecret", "user=me"):
        assert secret not in detail


def test_trying_again_replaces_the_reply_that_never_came(chat, provider):
    provider.scripts = [(402, {"error": {"message": "Insufficient Balance"}})]
    chat.ask("今日は何しよう")
    empty = chat.rows()[-1]

    # Still no luck, for another reason: the line says the newer one.
    provider.scripts = [(500, {"error": {"message": "oops"}})]
    failed = chat.regenerate(empty["id"])[-1]
    assert (failed["type"], failed["ending"]["reason"]) == ("turn.cancelled", "provider_down")
    assert [row["ending"]["reason"] for row in chat.rows() if row["role"] == "assistant"] == ["provider_down"]

    provider.scripts = [spoken(finish("length"))]
    assert chat.regenerate(empty["id"])[-1]["type"] == "turn.history_saved"
    replies = [row for row in chat.rows() if row["role"] == "assistant"]
    assert [(row["content"], row["ending"]) for row in replies] == [
        (f"[EMO:happy] {''.join(SAID)}", {"reason": "length"}),
    ]


def test_a_failed_second_try_leaves_the_reply_that_was_there(chat, provider):
    provider.scripts = [spoken(finish("stop"))]
    chat.ask("今日は何しよう")
    whole = chat.reply(SAID_ZH)
    for script in ((402, {"error": {"message": "Insufficient Balance"}}), [words("[EMO:sad] 途中まで。")]):
        provider.scripts = [script]
        ended = chat.regenerate(whole["id"])[-1]
        assert (ended["type"], ended["reason"]) == ("turn.cancelled", "failed")
        assert ended["ending"]["reason"] in {"balance", "cut"}
        assert chat.rows()[-1] == whole


def test_closing_the_app_mid_reply_keeps_what_she_said(app_client, provider):
    provider.scripts = [spoken(HANG)]
    session_id = str(uuid4())
    # Starlette may propagate its cancelled WebSocket scope on context exit.
    with suppress(Exception), app_client.websocket_connect(f"/ws/chat?session_id={session_id}") as ws:
        chat = Chat(app_client, ws, session_id)
        chat.send("今日は何しよう")
        chat.until("segment.ready")
        chat.until("segment.ready")
    reply = chat.rows()[-1]
    assert reply["content"] == f"[EMO:happy] {''.join(SAID)}"
    assert reply["ending"] == {"reason": "interrupted"}
