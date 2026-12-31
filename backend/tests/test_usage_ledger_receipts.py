from contextlib import closing
from decimal import Decimal
import json
import sqlite3

import httpx
import pytest

from app import db
from app.agent_tools import DRAW_SHEET_TOOL, RECALL_MEMORY_TOOL
from app.services import model_usage as accounting
from app.services.deepseek import DeepSeekService
from app.services.provider_adapters import (
    GeminiAdapter,
    OpenAICompatibleAdapter,
    OpenAIResponsesAdapter,
)
from app.services.provider_registry import ProviderSnapshot
from app.services.sheets import SHOWN_AGAIN_HEADER
from app.services.turn_pipeline.attachments_context import ATTACHMENT_DATA_MARKER
from app.services.turn_pipeline.generation import get_clean_text_stream
from app.services.turn_pipeline.session_state import SessionState
from app.services.usage_report import model_catalog, usage_report
from test_model_usage import rows, usage_store  # noqa: F401


def _make_adapter(kind: str, handler, monkeypatch):
    transport = httpx.MockTransport(handler)
    builder = lambda history, *args: history
    if kind == "compatible":
        return OpenAICompatibleAdapter(
            provider_id="openai",
            base_url="https://example.invalid",
            default_model="gpt-6-luna",
            message_builder=builder,
            transport=transport,
        )
    if kind == "responses":
        return OpenAIResponsesAdapter(message_builder=builder, transport=transport)
    if kind == "gemini":
        return GeminiAdapter(message_builder=builder, transport=transport)
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    return DeepSeekService()


@pytest.mark.asyncio
async def test_catalog_price_mutation_does_not_alter_historical_cost(usage_store, monkeypatch):
    base_price = {
        "input": 2.0,
        "output": 10.0,
        "cached_input": 0.5,
        "currency": "USD",
        "as_of": "2026-11-06",
    }
    current_price = dict(base_price)
    monkeypatch.setattr(model_catalog, "pricing_for", lambda p, m: dict(current_price) if m == "gpt-6-luna" else None)

    def handler(_request):
        return httpx.Response(
            200,
            json={
                "output_text": '{"ok":true}',
                "usage": {
                    "input_tokens": 1_000_000,
                    "output_tokens": 100_000,
                    "input_tokens_details": {"cached_tokens": 200_000},
                },
            },
        )

    adapter = OpenAIResponsesAdapter(message_builder=lambda h, *a: h, transport=httpx.MockTransport(handler))
    accounting.set_chat_context("steins_gate", "conv-snap-1", turn_id="turn-snap-1")
    assert await adapter.complete_json([], api_key="test-key", model="gpt-6-luna") == {"ok": True}

    first_row, = rows(usage_store)
    expected_first = Decimal("2.7")  # 0.8M * 2 + 0.1M * 10 + 0.2M * 0.5
    assert first_row["price_version"] == f"v{model_catalog.version}:2026-11-06"
    assert first_row["currency"] == "USD"
    assert Decimal(first_row["estimated_cost_snapshot"]) == expected_first
    unit_snap = json.loads(first_row["unit_price_snapshot_json"])
    assert unit_snap["input"] == 2.0 and unit_snap["output"] == 10.0 and unit_snap["cached_input"] == 0.5

    before = usage_report("all", None, 0)
    assert before["totals_by_currency"] == {"USD": pytest.approx(2.7)}

    # Mutate catalog prices 2x after recording.
    current_price["input"] = 4.0
    current_price["output"] = 20.0
    current_price["cached_input"] = 1.0
    current_price["as_of"] = "2026-12-01"

    after_mutation = usage_report("all", None, 0)
    assert after_mutation["totals_by_currency"] == {"USD": pytest.approx(2.7)}
    assert after_mutation["groups"][0]["estimated_cost"] == pytest.approx(2.7)

    # A new call recorded after the 2x mutation uses the new 2x price; total becomes 1x + 2x = 3x.
    assert await adapter.complete_json([], api_key="test-key", model="gpt-6-luna") == {"ok": True}
    after_second = usage_report("all", None, 0)
    assert after_second["totals_by_currency"] == {"USD": pytest.approx(8.1)}

    # Even if catalog pricing is later removed completely, historical snapshot totals stay intact.
    monkeypatch.setattr(model_catalog, "pricing_for", lambda p, m: None)
    after_removal = usage_report("all", None, 0)
    assert after_removal["totals_by_currency"] == {"USD": pytest.approx(8.1)}
    assert after_removal["unpriced_models"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["compatible", "responses", "gemini", "deepseek"])
async def test_zero_token_silent_success_is_flagged_and_not_billed_zero(kind, usage_store, monkeypatch):
    def handler(_request):
        if kind == "gemini":
            payload = {
                "candidates": [{"content": {"parts": [{"text": '{"ok":true}'}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 0, "candidatesTokenCount": 0},
            }
        elif kind == "responses":
            payload = {
                "output_text": '{"ok":true}',
                "usage": {"input_tokens": 0, "output_tokens": 0},
            }
        else:
            payload = {
                "choices": [{"message": {"content": '{"ok":true}'}}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0},
            }
        return httpx.Response(200, json=payload)

    adapter = _make_adapter(kind, handler, monkeypatch)
    model_id = {
        "compatible": "gpt-6-luna",
        "responses": "gpt-6-luna",
        "gemini": "gemini-4-hydrogen",
        "deepseek": "deepseek-flash",
    }[kind]
    accounting.set_chat_context("steins_gate", "conv-zero", turn_id="turn-zero")
    assert await adapter.complete_json([], api_key="test-key", model=model_id) == {"ok": True}

    record, = rows(usage_store)
    assert record["reported"] == 0
    assert record["input_tokens"] is None
    assert record["output_tokens"] is None
    assert record["estimated_cost_snapshot"] is None
    assert json.loads(record["anomaly_flags"]) == ["zero_tokens_on_ok"]

    report = usage_report("all", None, 0)
    assert report["unreported_calls"] == 1
    assert report["totals_by_currency"] == {}
    group, = report["groups"]
    assert group["unreported_calls"] == 1
    assert group["unestimated_calls"] == 1
    assert group["estimated_cost"] is None


@pytest.mark.asyncio
async def test_real_purposes_preserved_in_db_and_usage_report(usage_store):
    purposes = [
        "compression",
        "old_chats",
        "look_back",
        "memory",
        "sheets",
        "board",
        "translation",
        "title",
        "diary",
        "one_page",
    ]
    accounting.set_chat_context("steins_gate", "conv-purposes", turn_id="turn-p1")
    async with accounting.usage_call("openai", "gpt-6-luna") as usage:
        usage.started = True
        usage.observe({"usage": {"input_tokens": 500, "output_tokens": 100}})

    for purpose in purposes:
        with accounting.usage_scope(source=purpose, worldline="steins_gate", conversation_id="conv-purposes"):
            assert accounting.in_background() is True
            async with accounting.usage_call("openai", "gpt-6-luna") as usage:
                usage.started = True
                usage.observe({"usage": {"input_tokens": 200, "output_tokens": 50}})

    all_rows = rows(usage_store)
    assert len(all_rows) == 1 + len(purposes)
    assert all_rows[0]["category"] == "chat"
    assert all_rows[0]["purpose"] == "chat"
    assert all_rows[0]["source"] == "chat"
    for row, purpose in zip(all_rows[1:], purposes):
        assert row["category"] == "background"
        assert row["source"] == purpose
        assert row["purpose"] == purpose

    report = usage_report("all", None, 0)
    report_purposes = {g["purpose"] for g in report["groups"]}
    assert report_purposes == {"chat", *purposes}
    assert "background" not in report_purposes


@pytest.mark.asyncio
async def test_missing_provider_fields_stay_null_never_zero(usage_store):
    accounting.set_chat_context("steins_gate", "conv-nulls")
    async with accounting.usage_call("openai", "gpt-6-luna") as usage:
        usage.started = True
        usage.observe({"usage": {"prompt_tokens": 120, "completion_tokens": 30}})

    record, = rows(usage_store)
    assert record["input_tokens"] == 120
    assert record["output_tokens"] == 30
    assert record["thinking_tokens"] is None
    assert record["cached_tokens"] is None
    assert record["cache_write_tokens"] is None
    assert record["context_window"] is None
    assert record["estimated_input_tokens"] is None
    assert record["tool_definition_tokens"] is None
    assert record["history_tokens"] is None
    assert record["memory_tokens"] is None
    assert record["sheet_tokens"] is None
    assert record["attachment_tokens"] is None
    assert record["compressed_before_send"] is None
    assert record["dropped_history_messages"] is None
    assert record["anomaly_flags"] is None
    assert record["attempt_no"] == 1


@pytest.mark.asyncio
async def test_thinking_cache_write_and_cached_discount_pricing(usage_store):
    accounting.set_chat_context("steins_gate", "conv-tokens")

    # 1) Gemini: candidatesTokenCount=100_000, thoughtsTokenCount=50_000, cachedContentTokenCount=200_000
    #    gemini-4-hydrogen: input=1.5, output=7.5, cached_input=0.075 (USD per 1M)
    #    billable input = 800_000 * 1.5/1M = 1.2
    #    cached input   = 200_000 * 0.075/1M = 0.015
    #    billable output = (100_000 + 50_000) * 7.5/1M = 1.125
    #    total = 2.34 USD
    async with accounting.usage_call("gemini", "gemini-4-hydrogen") as usage:
        usage.started = True
        usage.observe({
            "usageMetadata": {
                "promptTokenCount": 1_000_000,
                "candidatesTokenCount": 100_000,
                "thoughtsTokenCount": 50_000,
                "cachedContentTokenCount": 200_000,
            }
        })

    # 2) OpenAI Responses: reasoning_tokens is a subset of output_tokens (must NOT be double-billed)
    #    plus cache_creation_input_tokens captured in cache_write_tokens.
    #    gpt-6-luna: input=0.1, output=0.5, cached_input=0.01 (max_input_tokens=272000)
    #    input=100_000 (cached=40_000 -> uncached=60_000), output=20_000 (includes 12_000 reasoning)
    #    cost = (60_000*0.1 + 40_000*0.01 + 20_000*0.5)/1M = (6000 + 400 + 10000)/1M = 0.0164 USD
    async with accounting.usage_call("openai", "gpt-6-luna") as usage:
        usage.started = True
        usage.observe({
            "usage": {
                "input_tokens": 100_000,
                "output_tokens": 20_000,
                "input_tokens_details": {
                    "cached_tokens": 40_000,
                    "cache_creation_input_tokens": 15_000,
                },
                "output_tokens_details": {
                    "reasoning_tokens": 12_000,
                },
            }
        })

    # 3) Anthropic/OpenAI-compatible top-level cache_creation_input_tokens & cache_read_input_tokens
    async with accounting.usage_call("custom", "claude-test") as usage:
        usage.started = True
        usage.observe({
            "usage": {
                "input_tokens": 500,
                "output_tokens": 80,
                "cache_read_input_tokens": 300,
                "cache_creation_input_tokens": 120,
            }
        })

    gem, oai, anth = rows(usage_store)
    assert (gem["input_tokens"], gem["output_tokens"], gem["thinking_tokens"], gem["cached_tokens"], gem["cache_write_tokens"]) == (
        1_000_000, 100_000, 50_000, 200_000, None,
    )
    assert Decimal(gem["estimated_cost_snapshot"]) == Decimal("2.34")

    assert (oai["input_tokens"], oai["output_tokens"], oai["thinking_tokens"], oai["cached_tokens"], oai["cache_write_tokens"]) == (
        100_000, 20_000, 12_000, 40_000, 15_000,
    )
    assert Decimal(oai["estimated_cost_snapshot"]) == Decimal("0.0164")

    assert (anth["input_tokens"], anth["output_tokens"], anth["thinking_tokens"], anth["cached_tokens"], anth["cache_write_tokens"]) == (
        500, 80, None, 300, 120,
    )


@pytest.mark.asyncio
async def test_turn_pipeline_threads_content_free_receipt_metadata(usage_store):
    secret_user_text = "SECRET_USER_PAYLOAD_DO_NOT_STORE"
    secret_reply_text = "SECRET_REPLY_PAYLOAD_DO_NOT_STORE"
    secret_sheet_text = "SECRET_SHEET_BODY_DO_NOT_STORE"
    secret_attachment_text = "SECRET_ATTACHMENT_BODY_DO_NOT_STORE"
    secret_memory_text = "SECRET_MEMORY_SUMMARY_DO_NOT_STORE"

    def handler(_request):
        events = [
            {"choices": [{"delta": {"content": f"[neutral]こんにちは。{secret_reply_text}"}}]},
            {"choices": [], "usage": {"prompt_tokens": 320, "completion_tokens": 45}},
        ]
        body = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events) + "data: [DONE]\n\n"
        return httpx.Response(200, text=body)

    adapter = OpenAICompatibleAdapter(
        provider_id="openai",
        base_url="https://example.invalid",
        default_model="gpt-6-luna",
        message_builder=lambda history, summary, system: [
            {"role": "system", "content": (system or "") + (summary or "")},
            *history,
        ],
        transport=httpx.MockTransport(handler),
    )
    snapshot = ProviderSnapshot(
        provider_id="openai",
        model_id="gpt-6-luna",
        capabilities=frozenset(),
        adapter=adapter,
        credential_required=True,
        base_url_configurable=False,
        context_window=128_000,
        max_output_tokens=4096,
    )
    session = SessionState("sess-receipt")
    session.conversation_id = "conv-receipt"
    session.active_turn_id = "turn-receipt-42"
    session.api_key = "test-secret-api-key"
    session.system_prompt = "You are Kurisu."
    accounting.set_chat_context("steins_gate", "conv-receipt", turn_id="turn-receipt-42")

    history = [
        {
            "role": "user",
            "content": (
                f"{SHOWN_AGAIN_HEADER}\n<sheet no=\"1\" title=\"Notes\">\n{secret_sheet_text}\n</sheet>\n\n"
                f"{secret_user_text}\n\n{ATTACHMENT_DATA_MARKER}\n{secret_attachment_text}"
            ),
        },
    ]
    await get_clean_text_stream(
        active_history=history,
        memory_summary=secret_memory_text,
        session=session,
        tools=[RECALL_MEMORY_TOOL, DRAW_SHEET_TOOL],
        provider_snapshot=snapshot,
    )

    record, = rows(usage_store)
    assert record["turn_id"] == "turn-receipt-42"
    assert record["attempt_no"] == 1
    assert record["context_window"] == 128_000
    assert record["estimated_input_tokens"] > 0
    assert record["tool_definition_tokens"] > 0
    assert record["history_tokens"] > 0
    assert record["memory_tokens"] > 0
    assert record["sheet_tokens"] > 0
    assert record["attachment_tokens"] > 0
    assert record["compressed_before_send"] == 1
    assert record["dropped_history_messages"] == 0

    serialized = json.dumps(record, ensure_ascii=False)
    for forbidden in (
        secret_user_text,
        secret_reply_text,
        secret_sheet_text,
        secret_attachment_text,
        secret_memory_text,
        "test-secret-api-key",
    ):
        assert forbidden not in serialized


def test_legacy_model_usage_table_migrates_safely_without_data_loss(tmp_path, monkeypatch):
    monkeypatch.setenv("AMADEUS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AMADEUS_DB_PATH", raising=False)
    db.reset_initialization_cache()
    control_path = tmp_path / "control.sqlite3"
    legacy_ddl = """
    CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    INSERT INTO schema_meta(key, value) VALUES('schema_version', '20');
    CREATE TABLE model_usage (
        id INTEGER PRIMARY KEY,
        time_utc TEXT NOT NULL,
        worldline TEXT CHECK(worldline IN ('steins_gate','beta')),
        conversation_id TEXT,
        category TEXT NOT NULL CHECK(category IN ('chat','background')),
        source TEXT NOT NULL,
        provider_id TEXT NOT NULL,
        model_id TEXT NOT NULL,
        input_tokens INTEGER,
        output_tokens INTEGER,
        cached_tokens INTEGER,
        reported INTEGER NOT NULL CHECK(reported IN (0,1)),
        purpose TEXT NOT NULL DEFAULT 'chat'
            CHECK(purpose IN ('chat','background','search','fetch','ocr','asr')),
        billing_tier TEXT NOT NULL DEFAULT 'unknown' CHECK(billing_tier IN ('free_pool','paid','unknown')),
        pages INTEGER,
        duration_seconds REAL
    );
    INSERT INTO model_usage
        (time_utc, worldline, conversation_id, category, source, provider_id, model_id,
         input_tokens, output_tokens, cached_tokens, reported, purpose, billing_tier)
    VALUES
        ('2026-11-02T01:00:00+00:00', 'steins_gate', 'conv-legacy', 'chat', 'chat',
         'deepseek', 'deepseek-flash', 1000, 500, 100, 1, 'chat', 'unknown');
    """
    with closing(sqlite3.connect(control_path)) as conn:
        conn.executescript(legacy_ddl)
        conn.commit()

    db._initialize_sync(str(control_path), db.CONTROL_SCHEMA, "control", "steins_gate")

    with closing(sqlite3.connect(control_path)) as conn:
        conn.row_factory = sqlite3.Row
        cols = {row[1] for row in conn.execute("PRAGMA table_info(model_usage)")}
        assert set(db.MODEL_USAGE_RECEIPT_COLUMNS).issubset(cols)
        existing = [dict(r) for r in conn.execute("SELECT * FROM model_usage")]
        assert len(existing) == 1
        assert existing[0]["conversation_id"] == "conv-legacy"
        assert existing[0]["input_tokens"] == 1000
        assert existing[0]["price_version"] is None
        # Real purposes must now be accepted without CHECK constraint failure.
        conn.execute(
            """INSERT INTO model_usage
            (time_utc, category, source, provider_id, model_id, input_tokens, output_tokens, reported, purpose)
            VALUES ('2026-11-02T02:00:00+00:00', 'background', 'compression', 'deepseek', 'deepseek-flash', 500, 100, 1, 'compression')"""
        )
        conn.commit()
    db.reset_initialization_cache()
