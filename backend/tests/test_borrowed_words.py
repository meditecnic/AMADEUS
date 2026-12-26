"""Black-box: what she read in a file or on a page can be found again, and never turns into the person's own life on the way."""

from __future__ import annotations

import json

import pytest

from tests.test_material_memory_669 import (
    LOOK_BACK,
    MATERIAL_MARKERS,
    REGENERATE,
    STOP_MIDWAY,
    _remembered_and_diaries,
    _settle_memory,
    _start,
    _talk,
    _upload,
    fake_network,  # noqa: F401  (fixture)
    model_requests,  # noqa: F401  (fixture)
)

NUMBER = MATERIAL_MARKERS[1]


def _rows(requests, role):
    return [str(row.get("content")) for request in requests for row in request["messages"] if row["role"] == role]


def _said(client, session_id, conversation):
    rows = client.get(f"/api/conversations/{conversation}/messages", params={"session_id": session_id}).json()
    return [row for row in rows if row["role"] == "assistant"]


def _first_read(client, credentials, session_id, source):
    conversation = _start(client, credentials, session_id, search=source == "page")
    first = (("帮我把这份会员卡说明念一遍。", [_upload(client, session_id, conversation)]) if source == "file"
             else ("联网搜一下会员卡积分清零规则", None))
    _talk(client, session_id, conversation, [first, ("好的，知道了。", None)])
    return conversation


@pytest.mark.timeout(60)
@pytest.mark.parametrize(("source", "flow"), [
    ("file", "plain"), ("page", "plain"), ("file", "regenerated"), ("file", "stopped")])
def test_borrowed_words_stay_borrowed_however_often_she_repeats_them(
    app_client, isolated_provider_credentials, fake_network, model_requests, source, flow,  # noqa: F811
):
    """File, then her words; those words a week later, then her words again; and those once more."""
    session_id = f"borrowed-{source}-{flow}"
    _first_read(app_client, isolated_provider_credentials, session_id, source)
    question = f"{LOOK_BACK}，那张会员卡是谁的？" + STOP_MIDWAY * (flow == "stopped")
    later = [_start(app_client, isolated_provider_credentials, session_id) for _ in range(2)]
    for conversation in later:
        _talk(app_client, session_id, conversation, [
            (question, None), *([(REGENERATE, None)] if flow == "regenerated" else []), 
            ("嗯，对，就是这个。", None), ("好的，我知道了。", None)])
        # She can tell them what was on it, and the page shows nothing it cannot explain.
        replies = _said(app_client, session_id, conversation)
        assert NUMBER in replies[0]["content"]
        assert not any("sheets" in reply for reply in replies)
    _settle_memory(app_client)

    remembered, diaries = _remembered_and_diaries(app_client, session_id)
    assert diaries, "each conversation still gets its diary"
    assert NUMBER not in remembered
    assert not any(NUMBER in body for body in diaries)
    assert not any(NUMBER in text for text in _rows(model_requests, "system"))
    background = [request for request in model_requests if not request.get("stream")]
    remembering = [text for text in _rows(background, "user") if "user_text" in text]
    assert remembering and not any(NUMBER in text for text in remembering)
    # Whoever repeats them, every line that carries them says where they may come from.
    found = [line for text in _rows(model_requests, "tool") if text.startswith("OLD CONVERSATIONS")
             for line in text.splitlines() if NUMBER in line]
    assert found and all("borrowed" in line for line in found)


@pytest.mark.timeout(60)
def test_an_address_she_repeated_from_a_page_cannot_be_opened_later(
    app_client, isolated_provider_credentials, fake_network, model_requests, monkeypatch,  # noqa: F811
):
    from tests import test_material_memory_669 as harness

    session_id = "borrowed-address"
    monkeypatch.setattr(harness, "MATERIAL_MARKERS", (harness.PAGE_URL,))
    _first_read(app_client, isolated_provider_credentials, session_id, "page")
    fake_network.clear()
    opened = []

    def reply(raw):
        if harness.PAGE_URL in raw and not opened:
            opened.append(raw)
            return None
        return "[EMO:neutral] 開けなかったわ。"

    conversation = _start(app_client, isolated_provider_credentials, session_id, search=True)
    monkeypatch.setattr(harness, "_reciting_reply", reply)
    original = harness._sse
    monkeypatch.setattr(harness, "_sse", lambda content, calls=None, **options: original(content, calls, **options) if content or calls
                        else original(None, [{"index": 0, "id": "open", "type": "function", "function": {
                            "name": "web_fetch", "arguments": json.dumps({"url": harness.PAGE_URL})}}]))
    _talk(app_client, session_id, conversation, [(f"{LOOK_BACK}，那个网址是什么？", None)])
    assert opened, "the address was in front of her"
    assert fake_network == []
