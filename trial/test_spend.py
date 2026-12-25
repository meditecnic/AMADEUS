import asyncio
import json
from multiprocessing import get_context

import httpx
import pytest

import spend

USAGE = {"prompt_tokens": 9000, "completion_tokens": 200, "prompt_cache_hit_tokens": 1000}
URL = "https://api.deepseek.com/chat/completions"


class Parts(httpx.AsyncByteStream, httpx.SyncByteStream):
    def __init__(self, parts):
        self.parts = parts

    def __iter__(self):
        yield from self.parts

    async def __aiter__(self):
        for part in self.parts:
            yield part


def words(usage=USAGE):
    text = "".join(f"data: {json.dumps(d)}\n\n" for d in ({"choices": [{"delta": {"content": "はい"}}]}, {"choices": [], "usage": usage}))
    raw = text.encode() + b"data: [DONE]\n\n"
    return [raw[:70], raw[70:]]


@pytest.fixture
def line(tmp_path, monkeypatch):
    """DeepSeek is played: what leaves is written down, the answer is `sent["parts"]`."""
    sent = {"calls": 0, "parts": words()}

    def answer(self, request):
        sent["calls"] += 1
        return httpx.Response(sent.get("status", 200), stream=Parts(sent["parts"]))

    async def aanswer(self, request):
        return answer(self, request)

    monkeypatch.setattr(spend, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(spend, "peak", lambda now=None: False)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", answer)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", aanswer)
    monkeypatch.setenv("TRIAL_CAP", "1")
    spend.install()
    sent["ledger"] = lambda: json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    return sent


BODY = {"model": "deepseek-flash", "messages": [{"role": "user", "content": "你好"}]}
PRICE = (8000 * .30 + 1000 * .006 + 200 * 1.2) / 1e6 * spend.YUAN / 2


def test_a_streamed_answer_costs_what_its_bill_says(line):
    async def go():
        async with httpx.AsyncClient() as client, client.stream("POST", URL, json=BODY) as response:
            return [text async for text in response.aiter_lines()]

    assert any("はい" in text or "\\u306f" in text for text in asyncio.run(go()))
    assert line["ledger"]() == {"spent": round(PRICE, 6), "calls": 1, "estimated": 0, "held": {}}


def test_a_plain_client_is_counted_too(line):
    line["parts"] = [json.dumps({"choices": [], "usage": USAGE}).encode()]
    assert httpx.post(URL, json=BODY).json()["usage"] == USAGE
    assert line["ledger"]()["spent"] == round(PRICE, 6)


def test_nothing_leaves_without_a_limit_or_over_it(line, monkeypatch):
    for cap in (None, "0", "0.001"):
        monkeypatch.delenv("TRIAL_CAP", raising=False) if cap is None else monkeypatch.setenv("TRIAL_CAP", cap)
        with pytest.raises(spend.OverLimit):
            httpx.post(URL, json=BODY)
    assert line["calls"] == 0


def test_it_stops_before_the_limit_and_never_after(line, monkeypatch):
    monkeypatch.setenv("TRIAL_CAP", "0.1")
    with pytest.raises(spend.OverLimit):
        for _ in range(1000):
            httpx.post(URL, json=BODY)
    assert 0 < line["ledger"]()["spent"] <= 0.1


def test_an_answer_that_breaks_off_is_estimated_and_an_error_is_free(line):
    line["parts"] = words()[:1]
    httpx.post(URL, json=BODY)
    first = line["ledger"]()
    assert first["spent"] > 0 and first["estimated"] == 1
    line["status"] = 429
    httpx.post(URL, json=BODY)
    assert line["ledger"]()["spent"] == first["spent"]


def test_what_a_dead_process_had_set_aside_counts_as_spent(line, tmp_path):
    (tmp_path / "ledger.json").write_text(json.dumps({"spent": 0.1, "calls": 1, "estimated": 0, "held": {"gone": [0.05, 1.0]}}), encoding="utf-8")
    httpx.post(URL, json=BODY)
    assert line["ledger"]()["spent"] == pytest.approx(0.15 + PRICE, abs=1e-5)


def test_other_hosts_are_left_alone(line, monkeypatch):
    monkeypatch.delenv("TRIAL_CAP")
    assert httpx.get("https://example.com/").status_code == 200


def add(path):
    spend.LEDGER = path
    for _ in range(40):
        with spend.account() as data:
            data["calls"] += 1


def test_processes_do_not_lose_each_others_entries(tmp_path):
    path = tmp_path / "ledger.json"
    workers = [get_context("spawn").Process(target=add, args=(path,)) for _ in range(5)]
    [worker.start() for worker in workers]
    [worker.join() for worker in workers]
    assert json.loads(path.read_text(encoding="utf-8"))["calls"] == 200
