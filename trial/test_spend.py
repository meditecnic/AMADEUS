import asyncio
import contextlib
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
        sent["body"], sent["url"], sent["headers"] = json.loads(request.content or b"null"), str(request.url), request.headers
        if sent.get("breaks"):
            raise sent["breaks"]
        return httpx.Response(sent.get("status", 200), stream=Parts(sent["parts"]))

    async def aanswer(self, request):
        return answer(self, request)

    monkeypatch.setenv("TRIAL_LEDGER", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(spend, "peak", lambda now=None: False)
    monkeypatch.setattr(spend, "which", lambda: "her")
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
    assert line["ledger"]() == {"spent": round(PRICE, 6), "calls": 1, "held": {}, "unbilled": 0.0}


def test_a_plain_client_is_counted_too(line):
    line["parts"] = [json.dumps({"choices": [], "usage": USAGE}).encode()]
    assert httpx.post(URL, json=BODY).json()["usage"] == USAGE
    assert line["ledger"]()["spent"] == round(PRICE, 6)


def test_nothing_leaves_when_the_copy_has_no_budget_or_the_limit_is_lowered(line, monkeypatch):
    for copy, cap in (("live", None), ("live", "50"), ("nobody", None), ("her", "0"), ("her", "0.001")):
        monkeypatch.setattr(spend, "which", lambda copy=copy: copy)
        monkeypatch.delenv("TRIAL_CAP", raising=False) if cap is None else monkeypatch.setenv("TRIAL_CAP", cap)
        with pytest.raises(spend.OverLimit):
            httpx.post(URL, json=BODY)
    assert line["calls"] == 0


def test_a_higher_cap_in_the_environment_does_not_raise_the_limit(monkeypatch):
    monkeypatch.setattr(spend, "which", lambda: "table")
    monkeypatch.setenv("TRIAL_CAP", "50")
    assert spend.limit() == 15


def test_it_stops_before_the_limit_and_never_after(line, monkeypatch):
    line["parts"] = words({"prompt_tokens": 20, "completion_tokens": 40000})
    monkeypatch.setenv("TRIAL_CAP", "2")
    with pytest.raises(spend.OverLimit):
        for _ in range(1000):
            httpx.post(URL, json=BODY)
    assert 1 < line["ledger"]()["spent"] <= 2


@pytest.mark.parametrize("model", ["deepseek-flash", "deepseek-v4-pro"])
@pytest.mark.parametrize(("extra", "written"), [
    ({}, 65536), ({"reasoning_effort": "high"}, 65536), ({"reasoning_effort": "max"}, 131072),
    ({"thinking": {"type": "disabled"}}, 8192), ({"max_tokens": 8000}, 8000), ({"max_completion_tokens": 10}, 65536),
])
def test_the_longest_answer_deepseek_may_give_still_fits(line, tmp_path, monkeypatch, model, extra, written):
    """Dearest case: the price doubles while she answers. The request itself goes out unchanged."""
    body = {**BODY, "model": model, **extra}
    line["parts"] = words({"prompt_tokens": 20, "completion_tokens": written})
    monkeypatch.setenv("TRIAL_CAP", "50")
    went = 0
    with httpx.Client() as client:
        for start in (45, 48, 49, 49.4, 49.7, 49.85, 49.9, 49.95, 49.99):
            (tmp_path / "ledger.json").write_text(json.dumps({"spent": start, "calls": 0, "estimated": 0, "held": {}}), encoding="utf-8")
            clock = iter([False])
            monkeypatch.setattr(spend, "peak", lambda now=None, clock=clock: next(clock, True))
            with contextlib.suppress(spend.OverLimit):
                client.post(URL, json=body)
                went += 1
                assert line["body"] == body
            assert line["ledger"]()["spent"] <= 50
    assert went


def test_a_request_waits_for_others_instead_of_failing(line, monkeypatch):
    """Two fit one after the other, not side by side."""
    monkeypatch.setenv("TRIAL_CAP", "0.9")

    async def go():
        async with httpx.AsyncClient() as client:
            return await asyncio.gather(*(client.post(URL, json=BODY) for _ in range(3)))

    assert [response.status_code for response in asyncio.run(go())] == [200] * 3
    assert line["ledger"]()["calls"] == 3


def test_what_breaks_off_without_a_bill_is_not_free(line):
    line["breaks"] = httpx.ReadTimeout("slow")
    with pytest.raises(httpx.ReadTimeout):
        httpx.post(URL, json=BODY)
    first = line["ledger"]()
    assert first["spent"] == first["unbilled"] > 65536 * 1.2 / 1e6 * spend.YUAN / 2
    line["breaks"] = httpx.ConnectError("never left")
    with pytest.raises(httpx.ConnectError):
        httpx.post(URL, json=BODY)
    assert line["ledger"]()["spent"] == first["spent"]


def test_a_lookup_has_its_price_and_an_unknown_service_is_refused(line):
    line["parts"] = [b"{}"]
    httpx.post("https://api.deepseek.com/v1/tools/search", json={"query": "x"})
    assert line["ledger"]()["spent"] == pytest.approx(0.00075 * spend.YUAN, abs=1e-6)
    for url, body in (("https://api.deepseek.com/v1/tools/tts", {"input": "x"}), (URL, {**BODY, "tools": [{"type": "deepseek_web_search"}]})):
        with pytest.raises(spend.OverLimit):
            httpx.post(url, json=body)
    assert line["calls"] == 1


def test_a_checkout_does_not_bring_back_an_older_count(tmp_path, monkeypatch):
    shared, committed = tmp_path / "shared.json", tmp_path / "ledger.json"
    monkeypatch.setattr(spend, "ledgers", lambda plan=False: [shared, committed])
    with spend.account() as data:
        data["spent"] = 12.0
    committed.write_text(json.dumps({"spent": 3.0, "calls": 1, "estimated": 0, "held": {}}), encoding="utf-8")
    with spend.account() as data:
        assert data["spent"] == 12.0
    shared.unlink()  # A new machine has only the committed copy.
    with spend.account() as data:
        assert data["spent"] == 12.0


def test_an_answer_that_breaks_off_counts_as_the_most_and_an_error_is_free(line):
    line["parts"] = words()[:1]
    httpx.post(URL, json={**BODY, "max_tokens": 16000})
    first = line["ledger"]()
    assert first["spent"] == first["unbilled"] > 16000 * 1.2 / 1e6 * spend.YUAN / 2
    line["status"] = 429
    httpx.post(URL, json=BODY)
    assert line["ledger"]()["spent"] == first["spent"]


def test_what_a_dead_process_had_set_aside_counts_as_spent(line, tmp_path):
    (tmp_path / "ledger.json").write_text(json.dumps({"spent": 0.1, "calls": 1, "estimated": 0, "held": {"gone": [0.05, 1.0]}}), encoding="utf-8")
    httpx.post(URL, json=BODY)
    assert line["ledger"]()["spent"] == pytest.approx(0.15 + PRICE, abs=1e-5)
    assert line["ledger"]()["unbilled"] == pytest.approx(0.05)


def test_other_hosts_are_left_alone(line, monkeypatch):
    monkeypatch.delenv("TRIAL_CAP")
    assert httpx.get("https://example.com/").status_code == 200


@pytest.fixture
def plan(line, tmp_path, monkeypatch):
    """The same line with the plan switched on; `plan["plan"]()` is what was taken from the plan."""
    monkeypatch.setenv("TRIAL_VIA", "plan")
    monkeypatch.setenv("COMMANDCODE_API_KEY", "plan-key")
    book = tmp_path / "ledger-plan.json"
    line["plan"] = lambda: json.loads(book.read_text(encoding="utf-8")) if book.exists() else {"spent": 0, "calls": 0}
    return line


@pytest.mark.parametrize(("asked", "effort"), [
    ({}, "high"), ({"reasoning_effort": "max"}, "max"), ({"thinking": {"type": "disabled"}}, "off"),
    ({"thinking": {"type": "enabled"}, "reasoning_effort": "low"}, "low"),
])
def test_plain_talk_goes_to_the_plan_and_costs_no_money(plan, asked, effort):
    plan["parts"] = words({"prompt_tokens": 9000, "completion_tokens": 200, "prompt_tokens_details": {"cached_tokens": 1000}})
    tools = [{"type": "function", "function": {"name": "look", "parameters": {}}}]
    httpx.post(URL, json={**BODY, "tools": tools, **asked}, headers={"Authorization": "Bearer deepseek-key"})
    assert plan["url"] == "https://api.commandcode.ai/provider/v1/chat/completions"
    assert plan["body"] == {**BODY, "model": "deepseek/deepseek-v4.1-flash-fast", "tools": tools, "reasoning_effort": effort}
    assert plan["headers"]["authorization"] == "Bearer plan-key" and "deepseek-key" not in str(plan["headers"].raw)
    assert plan["headers"]["x-cmd-zdr"] == "1" and plan["headers"]["commandcode-session-id"]
    assert plan["plan"]()["spent"] == pytest.approx((8000 * .16 + 1000 * .016 + 200 * .58) / 1e6, abs=1e-6)
    with pytest.raises(FileNotFoundError):
        plan["ledger"]()


def test_a_client_that_streams_goes_to_the_plan_too(plan):
    async def go():
        async with httpx.AsyncClient() as client, client.stream("POST", URL, json={**BODY, "stream": True}) as response:
            return [text async for text in response.aiter_lines()]

    assert any("はい" in text or "\\u306f" in text for text in asyncio.run(go()))
    assert plan["body"]["stream"] is True and plan["plan"]()["calls"] == 1


def test_what_the_plan_cannot_do_still_goes_to_deepseek_and_into_its_account(plan, monkeypatch):
    monkeypatch.setenv("TRIAL_CAP", "3")
    httpx.post(URL, json={**BODY, "model": "deepseek-v4-pro"})
    httpx.post("https://api.deepseek.com/v1/tools/search", json={"query": "x"})
    assert plan["url"].startswith("https://api.deepseek.com/") and "x-cmd-zdr" not in plan["headers"]
    assert plan["ledger"]()["calls"] == 2 and plan["plan"]()["calls"] == 0


def test_when_the_plan_is_used_up_nothing_is_paid_for_instead(plan, monkeypatch):
    monkeypatch.setenv("TRIAL_PLAN_CAP", "0.01")
    with pytest.raises(spend.OverLimit, match="of the plan"):
        httpx.post(URL, json=BODY)
    monkeypatch.delenv("TRIAL_PLAN_CAP")
    monkeypatch.setattr(spend, "which", lambda: "live")
    with pytest.raises(spend.OverLimit):
        httpx.post(URL, json=BODY)
    assert plan["calls"] == 0


def add(path):
    spend.ledgers = lambda plan=False: [path]
    for _ in range(40):
        with spend.account() as data:
            data["calls"] += 1


def test_processes_do_not_lose_each_others_entries(tmp_path):
    path = tmp_path / "ledger.json"
    workers = [get_context("spawn").Process(target=add, args=(path,)) for _ in range(5)]
    [worker.start() for worker in workers]
    [worker.join() for worker in workers]
    assert json.loads(path.read_text(encoding="utf-8"))["calls"] == 200
