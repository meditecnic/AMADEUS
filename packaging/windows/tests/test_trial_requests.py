"""The limit on requests that a trial may make on a ChatGPT plan. OpenAI is played: nothing leaves the computer."""
import asyncio
import json
from multiprocessing import get_context
from pathlib import Path
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend"))

from app.services import trial_requests  # noqa: E402

URL = "https://api.openai.com/v1/responses"


@pytest.fixture
def plan(tmp_path, monkeypatch):
    """What reached OpenAI is in `plan`; the answer is an exception when `plan.fails` is set."""
    class Reached(list):
        fails = False
        count = staticmethod(lambda: json.loads(trial_requests.book().read_text(encoding="utf-8")))

    reached = Reached()

    def answer(self, request):
        reached.append(request.url.path)
        if reached.fails:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"data": []})

    async def aanswer(self, request):
        return answer(self, request)

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("AMADEUS_TRIAL_REQUESTS", raising=False)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", answer)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", aanswer)
    trial_requests.install()
    return reached


def test_the_two_hundred_and_first_request_never_leaves(plan):
    async def go():
        async with httpx.AsyncClient() as client:
            return [(await client.post(URL, json={})).status_code for _ in range(203)]

    assert asyncio.run(go()) == [200] * 200 + [429] * 3
    assert len(plan) == plan.count()["sent"] == 200


def test_a_request_that_fails_counts_and_is_written_down_before_it_leaves(plan):
    plan.fails = True
    with pytest.raises(httpx.ReadTimeout):
        httpx.post(URL, json={})
    assert plan.count()["sent"] == 1


def test_the_limit_can_be_lowered_and_never_raised(plan, monkeypatch):
    monkeypatch.setenv("AMADEUS_TRIAL_REQUESTS", "2")
    assert [httpx.post(URL).status_code for _ in range(3)] == [200, 200, 429]
    monkeypatch.setenv("AMADEUS_TRIAL_REQUESTS", "5000")
    assert trial_requests.limit() == 200


def test_the_model_list_and_other_services_are_free(plan):
    httpx.get("https://api.openai.com/v1/models")
    httpx.post("https://auth.openai.com/api/accounts/oauth/token")
    assert len(plan) == 2 and not trial_requests.book().exists()


def test_a_count_that_cannot_be_read_stops_everything(plan):
    trial_requests.book().write_text("{", encoding="utf-8")
    assert httpx.post(URL).status_code == 429
    assert not plan


def test_what_the_product_sends_by_itself_counts_under_its_purpose(plan, monkeypatch, tmp_path):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path / "data"))
    from app.services.model_usage import usage_scope
    adapters = pytest.importorskip("app.services.provider_adapters", reason="needs the whole backend", exc_type=ImportError)
    adapter = adapters.OpenAIResponsesAdapter(message_builder=lambda history, *_: history)

    async def go():
        with usage_scope(source="translation"):
            await adapter.translate_to_zh("ええ。", api_key="synthetic-only")
        with usage_scope(source="memory"):
            with pytest.raises(ValueError):
                await adapter.complete_json([{"role": "user", "content": "x"}], api_key="synthetic-only")

    asyncio.run(go())
    assert plan.count() == {"sent": 2, "for": {"translation": 1, "memory": 1}}


def take_forty(folder):
    import os

    os.environ["LOCALAPPDATA"] = folder
    for _ in range(40):
        trial_requests.take()


def test_processes_share_one_count_and_cannot_pass_the_limit_together(plan, tmp_path):
    workers = [get_context("spawn").Process(target=take_forty, args=(str(tmp_path),)) for _ in range(6)]
    [worker.start() for worker in workers]
    [worker.join() for worker in workers]
    assert plan.count()["sent"] == 200


def test_a_request_paid_for_with_an_api_key_is_not_counted(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    paid = httpx.Request("POST", "https://api.openai.com/v1/responses", headers={"authorization": "Bearer sk-made-up"})
    planned = httpx.Request("POST", "https://api.openai.com/v1/responses", headers={"authorization": "Bearer made-up"})
    assert trial_requests.refusal(paid) is None and not trial_requests.book().exists()
    assert trial_requests.refusal(planned) is None and trial_requests.take(0)["sent"] == 1
