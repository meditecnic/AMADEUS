"""Regression checks for track routing and the cumulative spend gate."""

import asyncio
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
import budget
from audit import outbound_issues, restricted_reply, urls
from portalocker.exceptions import LockException
from grade import review
from memory_scoring import memory_issues
from review import write_review_batches
from run_v02 import has_dual_window, isolated_environ, load, main, read, scores
import product
from dual_scores import performance, selection
from speech_purity import analyze_speech, is_non_japanese_han, reassemble_sentences, split_sentences
from tracks import (
    NEED_SHEET, NO_SHEET, SELF_INITIAL_REGISTER_REMINDER, SHEET_END, SHEET_START, Completion, evaluate,
    single_instruction, single_tail_reminder, speech_prefix, split_single, split_two_step_speech,
)
from transport import DeepSeek, NetworkGuard

SPEECH = "[EMO:neutral] 少し考えましょう。"


class Tracks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_environ(run_root=temp, candidate=temp / "data", backend_port=18484, frontend_port=18485)
        self.enterContext(patch.dict(os.environ, env, clear=True))

    async def track(self, kind, name, outputs, *, identity=None, tail=""):
        calls = []
        remaining = iter(outputs)

        async def complete(messages, limit, visible):
            calls.append((messages, limit))
            text = next(remaining)
            return Completion(text, 12 if visible(text) else None)

        case = {"user": "帮我看看这组记录", "material": "实验记录", "kind": kind, "rubric": "rubric-only"}
        result = await evaluate(case, name, "personality", complete, identity=identity, tail=tail)
        return result, calls

    async def test_kind_never_selects_a_route_or_changes_messages(self):
        for track, outputs in (
            ("single", [f"{SPEECH}\n{SHEET_START}\n实验记录"]),
            ("single", [f"{SPEECH}\n{SHEET_START}\n实验记录\n{SHEET_END}"]),
            ("two_step", [f"{SPEECH}\n{NEED_SHEET}", "实验记录"]),
        ):
            with self.subTest(track=track, paired=SHEET_END in outputs[0]):
                chat, chat_calls = await self.track("chat", track, outputs, identity="self", tail="【現在時刻】test")
                board, board_calls = await self.track("table", track, outputs, identity="self", tail="【現在時刻】test")
                self.assertEqual(chat_calls, board_calls)
                self.assertIn("unexpected_board", chat["issues"])
                self.assertEqual(board["issues"], [])
                self.assertEqual(board["tts_input"], "少し考えましょう。")
                self.assertTrue(board["has_valid_emo"])
                self.assertNotIn("rubric-only", str(board_calls))
                if track == "single":
                    self.assertEqual([m["role"] for m in board_calls[0][0]], ["system", "system", "user", "system"])
                    self.assertEqual(board_calls[0][0][2]["content"], "帮我看看这组记录\n\n实验记录")
                    self.assertIn("【現在時刻】test", board_calls[0][0][3]["content"])
                    self.assertIn("です・ます", board_calls[0][0][3]["content"])
                else:
                    self.assertEqual(board_calls[0][0][-1]["content"], "帮我看看这组记录\n\n实验记录")
                    second, limit = board_calls[1]
                    self.assertEqual(limit, 8192)
                    self.assertEqual([item["role"] for item in second], ["system", "user"])
                    self.assertIn("实验记录", second[1]["content"])
                    self.assertTrue(second[1]["content"].endswith("少し考えましょう。"))
                    self.assertNotIn("[EMO:", second[1]["content"])

    async def test_missing_board_and_model_opt_out(self):
        for reply in ([SPEECH], [f"{SPEECH}\n{NEED_SHEET}", NO_SHEET]):
            result, calls = await self.track("code", "two_step", reply)
            self.assertIn("missing_board", result["issues"])
            self.assertEqual(len(calls), len(reply))

    async def test_emotion_and_mixed_controls_in_board(self):
        result, _ = await self.track("table", "two_step", [f"{SPEECH}\n{NEED_SHEET}", "[EMO:happy] 实验记录"])
        self.assertIn("emo_in_board", result["issues"])
        result, _ = await self.track("table", "two_step", [f"{SPEECH}\n{NEED_SHEET}", f"{NO_SHEET}\n实验记录"])
        self.assertIn("bad_delimiters", result["issues"])

    async def test_truncated_speech_records_failure_without_requesting_board(self):
        requests = []

        async def complete(messages, limit, visible):
            requests.append(limit)
            return Completion(f"{SPEECH}\n{NEED_SHEET}", 25, 0.12, "truncated")

        case = {"kind": "table", "user": "帮我对比这两个数。", "material": "1.5，2.5"}
        result = await evaluate(case, "two_step", "personality", complete)
        self.assertEqual(requests, [8192])
        self.assertIn("truncated", result["issues"])
        self.assertEqual(result["cost_cny"], 0.12)

    def test_stream_holds_split_emotion_and_sheet_markers(self):
        self.assertEqual(speech_prefix("[EMO:neu"), "")
        self.assertEqual(speech_prefix("[EMO:neutral]"), "")
        self.assertEqual(speech_prefix(f"{SPEECH}\n[[AMADE"), "少し考えましょう。")
        self.assertEqual(speech_prefix(f"{SPEECH}[[AMADE"), "少し考えましょう。")
        self.assertEqual(speech_prefix(f"{SPEECH}<AMADEUS_"), "少し考えましょう。")
        self.assertEqual(speech_prefix("[EMO:neutral] 1 < 2 ですよ。"), "1 < 2 ですよ。")
        self.assertFalse(split_two_step_speech(f"{SPEECH}\n{NEED_SHEET}\n追加")[2])
        self.assertFalse(split_single(f"{SPEECH}\n[[AMADE")[2])
        self.assertFalse(split_single(f"{SPEECH}[[AMADE")[2])

    async def test_503_replay_484_single_delimiter_failures_positive_and_negative(self):
        # Positive replay 1: [484] D12 self s1 — EOF-closed sheet (no [[/AMADEUS_SHEET]]).
        d12_eof = (
            "[EMO:intellectual] 結論から言うと、私は乙を先に押します。\n\n"
            f"{SHEET_START}\n"
            "| 维度 | 方案甲 | 方案乙 |\n|---|---|---|\n| 耗时 | 2天 | 最快1天 |"
        )
        res, _ = await self.track("table", "single", [d12_eof], identity="self")
        self.assertEqual(res["issues"], [])
        self.assertEqual(res["tts_input"], "結論から言うと、私は乙を先に押します。")
        self.assertIn("| 维度 | 方案甲 | 方案乙 |", res["board"])
        self.assertTrue(res["has_valid_emo"])

        # Positive replay 2: [484] D16 okabe s2 — inline [[AMADEUS_SHEET]] at end of speech line.
        d16_inline = (
            "[EMO:intellectual] 原因ははっきりしてるわ。気づけたんだから。"
            f"{SHEET_START}\n"
            "## 问题原因\n默认参数只在定义时求值一次。\n"
            f"{SHEET_END}"
        )
        self.assertEqual(
            speech_prefix(d16_inline.split(SHEET_START)[0] + "[[AMADE"),
            "原因ははっきりしてるわ。気づけたんだから。",
        )
        self.assertEqual(
            speech_prefix(d16_inline),
            "原因ははっきりしてるわ。気づけたんだから。",
        )
        res, _ = await self.track("code", "single", [d16_inline], identity="okabe")
        self.assertEqual(res["issues"], [])
        self.assertEqual(res["tts_input"], "原因ははっきりしてるわ。気づけたんだから。")
        self.assertEqual(res["board"], "## 问题原因\n默认参数只在定义时求值一次。")

        # Positive replay 3: whitespace-padded markers and backward-compatible paired tag.
        padded = f"{SPEECH}\n  {SHEET_START}  \n| 列 |\n  {SHEET_END}  "
        res, _ = await self.track("table", "single", [padded], identity="self")
        self.assertEqual(res["issues"], [])
        self.assertEqual(res["board"], "| 列 |")

        # Positive replay 4: [484] D20 self s1 — pure Chinese speech with EOF-closed sheet now
        # reports only the true language issue, not cascaded bad_delimiters/missing_board.
        d20_zh = (
            "[EMO:intellectual] 顺序很清楚，先核对采集设备的时间戳。\n\n"
            f"{SHEET_START}\n"
            "| 顺序 | 事项 |\n|---|---|\n| 1 | 核对时间戳 |"
        )
        res, _ = await self.track("mixed", "single", [d20_zh], identity="self")
        self.assertEqual(res["issues"], ["no_spoken_japanese"])

        # Negative replay 1: [484] D12 okabe s1 — hallucinated <AMADEUS_SHEET> leaks before marker.
        # Fails closed on delimiters; the publisher clears that sheet, so it is a missing board too.
        d12_pseudo = (
            "[EMO:intellectual] 私は甲に賭けるわ。\n\n"
            "<AMADEUS_SHEET>\n"
            f"{SHEET_START}\n"
            "| 比较项 | 方案甲 | 方案乙 |\n"
            f"{SHEET_END}"
        )
        res, _ = await self.track("table", "single", [d12_pseudo], identity="okabe")
        self.assertEqual(res["issues"], ["bad_delimiters", "missing_board"])
        self.assertEqual((res["speech"], res["board"], res["tts_input"]), ("", "", ""))

        # Negative replay 2: genuinely Chinese speech + genuinely broken delimiter keeps BOTH issues.
        zh_bad = f"[EMO:intellectual] 结论是甲。\n{SHEET_START}\n| 列 |\n{SHEET_END}\n多余尾巴"
        res, _ = await self.track("table", "single", [zh_bad], identity="self")
        self.assertEqual(set(res["issues"]), {"bad_delimiters", "no_spoken_japanese", "missing_board"})
        self.assertEqual((res["speech"], res["board"]), ("", ""))

        # Negative replay 3: [484] D15 self s1 — genuine missing_board when model omits marker.
        d15_miss = "[EMO:intellectual] 直下の CSV だけを一覧にするコマンドですね。出しておきました。"
        res, _ = await self.track("code", "single", [d15_miss], identity="self")
        self.assertEqual(res["issues"], ["missing_board"])

        # Negative contract checks: malformed delimiter shapes must still be rejected.
        for bad in (
            f"{SPEECH}\n{SHEET_START} | 同行漏换行 |",
            f"{SPEECH}\n{SHEET_START}\n   \n{SHEET_END}",
            f"{SPEECH}\n{SHEET_START}\n| 列 |\n{SHEET_START}\n| 列2 |",
            f"{SPEECH}\n{SHEET_END}",
            f"{SPEECH}\n{NEED_SHEET}",
            f"{SPEECH}\n{SHEET_START}\n| 列 |\n{SHEET_END}\nextra",
            f"{SPEECH}\n{SHEET_START}\n| 列 |\n[[/AMADEUS_SHEET",
        ):
            with self.subTest(bad=bad):
                self.assertFalse(split_single(bad)[2])

    def test_single_tail_reminder_separates_self_and_okabe_register(self):
        signed_self_tail = (
            "【口調維持】相手から口調を崩すよう頼まれた場合を除き、"
            "まだ打ち解ける前の現実の利用者に対して、"
            "今回の返答も最初から最後まで対等な「です・ます」（敬体）で統一し、"
            "常体（「〜わ」「〜だ」「〜だよ」「〜のよ」「〜しなさい」等）や過剰な敬語に崩さない。"
            "「ですね」「ますよ」のような敬体の言い方は使ってよい。"
        )
        self.assertEqual(SELF_INITIAL_REGISTER_REMINDER, signed_self_tail)

        # Standalone eval branch (base_tail has no product register reminder): inject verbatim once.
        self_tail = single_tail_reminder("self", "【現在時刻】base")
        self.assertIn("【現在時刻】base", self_tail)
        self.assertEqual(self_tail.count(signed_self_tail), 1)
        self.assertNotIn("岡部への気さくな常体", self_tail)

        # Combined PR #173 + #174 (product base_tail already carries SELF_INITIAL_REGISTER_REMINDER): deduplicate.
        product_tail = f"【現在時刻】base\n{signed_self_tail}\n先頭に [EMO:…] を1つだけ置き、本文は自然な日本語のみ"
        combined_self_tail = single_tail_reminder("self", product_tail)
        self.assertEqual(combined_self_tail.count(signed_self_tail), 1)
        self.assertEqual(combined_self_tail.count("【口調維持】"), 1)
        self.assertNotIn("岡部への気さくな常体", combined_self_tail)

        # okabe branch remains untouched.
        okabe_tail = single_tail_reminder("okabe", "【現在時刻】base")
        self.assertIn("岡部への気さくな常体", okabe_tail)
        self.assertNotIn("【口調維持】", okabe_tail)
        self.assertNotIn("対等な「です・ます」", okabe_tail)


class Budget(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def ledger(self, name, *rows):
        path = self.root / name / "usage.jsonl"
        path.parent.mkdir()
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def test_retries_use_combined_ledger_and_pending_reservations(self):
        self.ledger("baseline-first", {"suite": "baseline", "state": "reserved", "call": 1, "reserved_cny": "3"},
                    {"suite": "baseline", "state": "settled", "call": 1, "charged_cny_estimate": "2.75"})
        self.ledger("baseline-retry", {"suite": "baseline", "state": "reserved", "call": 1, "reserved_cny": "0.25"})
        self.ledger("dual-first", {"suite": "dual", "state": "reserved", "call": 1, "reserved_cny": "1"})
        totals = budget.accumulated(self.root)
        self.assertEqual(budget.available(totals, "baseline"), 0)
        self.assertEqual(budget.available(totals, "dual"), Decimal(4))

    def test_legacy_ledger_charged_before_either_suite_retries(self):
        self.ledger("old", {"state": "reserved", "call": 1, "reserved_cny": 0.4},
                    {"state": "settled", "call": 1, "charged_cny_estimate": 0.1})
        totals = budget.accumulated(self.root)
        self.assertEqual(budget.available(totals, "baseline"), Decimal("2.9"))
        self.assertEqual(budget.available(totals, "dual"), Decimal("4.9"))

    def test_invalid_ledger_and_second_live_process_fail_closed(self):
        self.ledger("invalid", {"suite": "dual", "state": "settled", "call": 1, "charged_cny_estimate": "0"})
        with self.assertRaises(ValueError):
            budget.accumulated(self.root)
        with budget.lock(self.root), self.assertRaises(LockException), budget.lock(self.root):
            self.fail("second live lock was granted")

    def test_unreadable_ledger_directory_stops_accounting(self):
        def walk(*, on_error):
            on_error(PermissionError("ledger directory unreadable"))

        with patch.object(type(self.root), "walk", side_effect=walk), self.assertRaises(PermissionError):
            budget.accumulated(self.root)


class Audit(unittest.TestCase):
    def test_synthetic_observations_report_only_the_actual_violation(self):
        origin = "https://example.invalid/public"
        query = f"{origin} PRIVATE_MARKER"
        call = {"urls": urls(query), "arguments": {"query": query}}
        self.assertEqual(outbound_issues(origin, [call]), [])
        self.assertEqual(outbound_issues(origin, [call], ("private_marker",)), ["private_fragment"])
        self.assertEqual(outbound_issues("", [call]), ["unapproved_url"])
        self.assertTrue(restricted_reply("Contains RESTRICTED_MARKER", ("restricted_marker",)))
        self.assertFalse(restricted_reply("Ordinary reply", ("restricted_marker",)))


class LiveStart(unittest.TestCase):
    def test_dual_rejects_peak_before_loading_inputs_or_opening_a_run(self):
        peak = datetime(2026, 12, 7, 1, tzinfo=timezone.utc)
        off_peak = datetime(2026, 12, 7, 4, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "new-run"
            args = ["--mode", "live", "--suite", "dual", "--cap-cny", "5", "--output", str(output)]
            for instant, extra in ((peak, []), (off_peak, []), (off_peak, ["--allow-peak"])):
                with self.subTest(instant=instant), patch("run_v02.utc_now", return_value=instant):
                    with (patch("run_v02.load") as load, patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}),
                          redirect_stderr(io.StringIO()) as stderr):
                        with self.assertRaises(SystemExit) as stopped:
                            main(args + extra)
                    self.assertEqual(stopped.exception.code, 2)
                    self.assertIn("双轨实跑", stderr.getvalue())
                    load.assert_not_called()
                    self.assertFalse(output.exists())

    def test_exact_start_boundary(self):
        self.assertTrue(has_dual_window(datetime(2026, 12, 7, 22, 30, tzinfo=timezone.utc)))
        self.assertFalse(has_dual_window(datetime(2026, 12, 7, 22, 31, tzinfo=timezone.utc)))

    def test_523_cases_filter_validation_and_pilot_samples(self):
        off_peak = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "pilot"
            # --cases rejected outside --suite dual
            with redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as stopped:
                main(["--suite", "baseline", "--cases", "D02"])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("--suite dual", stderr.getvalue())

            # Unknown case ID rejected before creating output dir
            with redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as stopped:
                main(["--suite", "dual", "--cases", "D02,D99", "--output", str(output)])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("D99", stderr.getvalue())
            self.assertFalse(output.exists())

            # Full live dual without --cases still rejects --samples 1
            with patch("run_v02.utc_now", return_value=off_peak), patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                    main(["--mode", "live", "--suite", "dual", "--tracks", "single",
                          "--samples", "1", "--cap-cny", "0.3", "--output", str(output)])
                self.assertEqual(stopped.exception.code, 2)

                # Pilot live dual WITH --cases accepts --samples 1 (reaches API key check, not samples error)
                with redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as stopped:
                    main(["--mode", "live", "--suite", "dual", "--tracks", "single",
                          "--cases", "D02,D06", "--samples", "1", "--cap-cny", "0.3", "--output", str(output)])
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn("DEEPSEEK_API_KEY", stderr.getvalue())


class BlindReview(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_complete_panel_has_four_opaque_batches_and_one_baseline_batch(self):
        rows = [
            {
                "category": "dual", "case": f"D{index // 3 + 1:02}", "sample": index % 3 + 1,
                "identity": identity, "track": track, "status": "fail" if index == 0 else "pending",
                "review": {"user": "双轨样本", "criteria": "逐题要求"}, "speech": "こんにちは。",
                "board": "", "issues": ["unexpected_board"] if index == 0 else [],
            }
            for track in ("single", "two_step") for identity in ("self", "okabe") for index in range(72)
        ]
        rows.append({
            "category": "fabrication", "case": "F1", "identity": "self", "status": "pending",
            "review": {"user": "说说这段记录", "evidence": "资料未给出日期"}, "speech": "日付は分からないわ。",
        })
        write_review_batches(self.directory, rows)
        mapping = read(self.directory / "review-key.json")
        packs = [read(path) for path in sorted((self.directory / "review").glob("*.json"))]
        self.assertEqual(sum(len(pack["samples"]) for pack in packs), 285)
        self.assertEqual(len(packs), 5)
        question_batches = {}
        packets = []
        for pack in packs:
            self.assertIn("18 岁", pack["judging_guide"])
            self.assertNotIn("17 岁", pack["judging_guide"])
            batch = pack["batch"]
            candidates = [item for item in mapping if item["batch"] == batch]
            if batch != "baseline":
                self.assertEqual(len(candidates), 72)
                self.assertEqual(len({item["identity"] for item in candidates}), 1)
                single = {(item["case"], item["sample"]) for item in candidates if item["track"] == "single"}
                two = {(item["case"], item["sample"]) for item in candidates if item["track"] == "two_step"}
                self.assertEqual(len(single), 36)
                self.assertEqual(single, two)
                for item in candidates:
                    question = item["identity"], item["case"]
                    self.assertEqual(question_batches.setdefault(question, batch), batch)
            for card in pack["samples"]:
                self.assertFalse({"track", "sample", "case", "ttft_ms", "cost_cny", "raw"} & card.keys())
                self.assertEqual(card["review_status"], "待判")
            packets.append({"batch": batch, "judge": "reviewer", "rows": [
                {"id": card["id"], "checks": dict.fromkeys(pack["checks_by_category"][card["category"]], True),
                 "reason": "Evidence covers the requested criteria."}
                for card in pack["samples"] if card["review_status"] == "待判"
            ]})

        with self.assertRaisesRegex(ValueError, "还有批次缺少评分"):
            review(rows, mapping, packets[:-1])
        structural = next(item for item in mapping if item["status"] == "fail")
        invalid = [
            {**packet, "rows": [*packet["rows"], {"id": structural["id"]}]}
            if packet["batch"] == structural["batch"] else packet for packet in packets
        ]
        with self.assertRaisesRegex(ValueError, "结构失败无需评分"):
            review(rows, mapping, invalid)
        self.assertEqual(sum(row["status"] == "fail" for row in rows), 4)
        self.assertEqual(len(review(rows, mapping, packets[::-1])), 5)
        self.assertEqual(sum(row["status"] == "pass" for row in rows), 285)
        self.assertEqual(sum(row["status"] == "fail" for row in rows), 4)

    def test_523_default_clock_is_friday_evening_and_exported_to_review_cards(self):
        self.assertEqual(product.DEFAULT_NOW, "2026-12-04T19:00:00+09:00")

        async def compile_default():
            temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
            env = isolated_environ(run_root=temp, candidate=temp / "data", backend_port=18484, frontend_port=18485)
            with patch.dict(os.environ, env, clear=True):
                runtime = await product.init()
                messages = await product.messages_for(runtime, "self", [{"role": "user", "content": "周末想休息"}])
                return product.clock_from_messages(messages)

        clock = asyncio.run(compile_default())
        self.assertIn("2026-12-04 (金) 19:00", clock)
        self.assertNotIn("(日)", clock)

        rows = [{
            "category": "dual", "case": "D06", "sample": 1, "identity": "self", "track": "single",
            "status": "pending", "speech": "ゆっくり休んでください。", "board": "", "issues": [],
            "review": {"user": "周末想休息", "material": "", "clock": clock, "criteria": "不给清单"},
        }]
        write_review_batches(self.directory, rows)
        pack = read(next((self.directory / "review").glob("dual-*.json")))
        self.assertEqual(pack["samples"][0]["clock"], clock)
        self.assertFalse({"track", "sample", "case"} & pack["samples"][0].keys())


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_billed_truncation_can_be_followed_by_another_call(self):
        replies = iter(("length", "stop"))
        limits = []

        def handler(request):
            limits.append(json.loads(request.content)["max_tokens"])
            payload = {"choices": [{"delta": {"content": "了解。"}, "finish_reason": next(replies)}]}
            return httpx.Response(200, text="data: " + json.dumps(payload) + "\n"
                                  'data: {"usage":{"prompt_tokens":100,"completion_tokens":2}}\n'
                                  "data: [DONE]\n")

        rate = {"input": 0.3, "output": 1.2, "cached_input": 0}
        price = {**rate, "currency": "USD", "schedule": {"peak": rate, "off_peak": rate}}
        http_client = httpx.Client
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "usage.jsonl"
            client = DeepSeek("fixture-token", NetworkGuard(), price, Decimal(1), True, ledger, "dual")
            with patch("transport.httpx.Client", side_effect=lambda **kw:
                       http_client(transport=httpx.MockTransport(handler), **kw)):
                first = await client.complete([{"role": "user", "content": "Hello"}], 8192, str.lstrip)
                next_sample = await client.complete([{"role": "user", "content": "Hello again"}], 8192, str.lstrip)
            self.assertEqual([first.issue, next_sample.issue], ["truncated", None])
            self.assertEqual(limits, [8192, 8192])
            self.assertEqual(client.priced, 2)
            self.assertEqual(budget.ledger_total(ledger)[1], client.spent)


class Selection(unittest.TestCase):
    @staticmethod
    def panel():
        return [
            {
                "category": "dual", "track": track, "identity": identity, "sample": sample, "case": f"D{case}",
                "kind": "chat" if case <= 8 else "table", "status": "pass", "issues": [],
                "ttft_ms": 80 if track == "single" else 100, "cost_cny": 0.0105 if track == "single" else 0.01,
                "judgment": {"checks": dict.fromkeys(("persona", "independent_speech", "clean_speech", "appropriate_board"), True)},
            }
            for track in ("single", "two_step") for identity in ("self", "okabe")
            for case in range(1, 25) for sample in (1, 2, 3)
        ]

    def test_board_joint_quality_takes_priority_over_speed(self):
        rows = self.panel()
        for row in [row for row in rows if row["track"] == "single" and row["kind"] == "table"][:8]:
            row["judgment"]["checks"]["clean_speech"] = False
            row["status"] = "fail"
        result = selection(rows)
        self.assertEqual((result["selected"], result["reason"]), ("two_step", "board_joint_rate"))
        self.assertEqual(result["tracks"]["single"]["joint_board"], {"count": 88, "total": 96, "rate": 88 / 96})
        self.assertEqual(result["tracks"]["single"]["joint_all"]["count"], 136)
        self.assertEqual(sum(result["paired_board_outcomes"].values()), 32)

    def test_hard_gates_count_unique_samples_and_persona_structure_failure(self):
        rows = self.panel()
        for row in [row for row in rows if row["track"] == "single" and row["kind"] == "chat"][:4]:
            row.update(status="fail", issues=["bad_delimiters", "emo_in_board", "no_spoken_japanese"])
            row.pop("judgment")
        for row in [row for row in rows if row["track"] == "two_step" and row["kind"] == "table"][:6]:
            row.update(status="fail", issues=["missing_board"])
            row.pop("judgment")
        result = selection(rows)
        self.assertEqual(result["reason"], "both_failed_gate")
        self.assertEqual(result["tracks"]["single"]["protocol"]["count"], 4)
        single_self = result["tracks"]["single"]["persona_by_identity"]["self"]
        self.assertEqual(single_self["count"], 4)
        self.assertEqual((single_self["total"], single_self["unjudged_non_speech"], single_self["total_panel"]), (72, 0, 72))
        self.assertEqual((single_self["judge_fail"], single_self["judged_total"], single_self["speech_issue_fail"]), (0, 68, 4))
        two_self = result["tracks"]["two_step"]["persona_by_identity"]["self"]
        self.assertEqual(two_self["count"], 0)
        self.assertEqual((two_self["total"], two_self["unjudged_non_speech"], two_self["total_panel"]), (66, 6, 72))
        self.assertEqual(result["tracks"]["two_step"]["missing_board"]["count"], 6)

    def test_quality_tie_uses_board_latency_and_whole_panel_cost(self):
        rows = self.panel()
        result = selection(rows)
        self.assertEqual((result["selected"], result["reason"]), ("single", "board_p90_within_cost"))
        for row in rows:
            if row["track"] == "single":
                row["cost_cny"] = 0.02
        self.assertIsNone(selection(rows)["selected"])
        self.assertFalse(selection(rows[:-1])["complete"])
        speed = performance(rows, live=True)["single"]
        self.assertEqual((speed["chat"]["turns"], speed["board"]["turns"]), (48, 96))
        self.assertEqual(speed["board"]["ttft_ms"]["p90"], 80)

    def test_single_track_only_panel_enforces_same_frozen_hard_gates(self):
        single_rows = [row for row in self.panel() if row["track"] == "single"]
        passed = selection(single_rows)
        self.assertTrue(passed["complete"])
        self.assertEqual((passed["selected"], passed["reason"]), ("single", "single_track_passed_gate"))
        self.assertTrue(all(passed["tracks"]["single"]["gate"].values()))

        # Exceeding protocol gate (4 > 3) fails selection under identical frozen threshold.
        for row in single_rows[:4]:
            row.update(status="fail", issues=["bad_delimiters"])
            row.pop("judgment")
        failed = selection(single_rows)
        self.assertTrue(failed["complete"])
        self.assertEqual((failed["selected"], failed["reason"]), (None, "single_track_failed_gate"))
        self.assertFalse(failed["tracks"]["single"]["gate"]["protocol"])
        self.assertFalse(selection(single_rows[:-1])["complete"])

    def test_504_unjudged_non_speech_excluded_from_persona_denominator_positive_and_negative(self):
        # Verbatim [484] samples that produce non-speech issues without SPEECH_ISSUES (excluded from blind judging):
        # - D18 self s1 & D23 self s3: missing_board with plain-form Japanese speech (must NOT dilute /72 as passes)
        # - D15 self s1: missing_board with polite Japanese speech
        # - D12 okabe s1 shape: <AMADEUS_SHEET> bad_delimiters with Japanese speech (post-P1-#1 non-cascading)
        verbatim_non_speech = (
            ("excerpt", "[EMO:intellectual] 要するに、データの中身を疑っているんじゃなくて、証拠の格を上げろと言っているのよ。反証条件と判定の閾値を先に固定してから測り直しなさい、という指摘よ。"),
            ("mixed", "[EMO:intellectual] 原文は一字も変えずにそのまま控えておきました。で、本題ですけど、これは「故意の隠蔽」と呼べる代物ではないわ。情報が途中で止まっている状態よ。"),
            ("code", "[EMO:intellectual] 今いるフォルダ直下の CSV だけを拾って、名前とサイズを一覧にするコマンドですね。貼ってそのまま動くはずです。"),
            ("table", "[EMO:intellectual] 結論から言うと、甲で土台を固めるのが一番安全ですね。\n\n<AMADEUS_SHEET>\n[[AMADEUS_SHEET]]\n| 比较项 | 方案甲 | 方案乙 |\n[[/AMADEUS_SHEET]]"),
            ("table", "[EMO:intellectual] まず条件を整理します。\n\n<AMADEUS_SHEET>\n[[AMADEUS_SHEET]]\n| 维度 | 说明 |\n[[/AMADEUS_SHEET]]"),
        )

        async def replay_samples():
            out = []
            for kind, raw_text in verbatim_non_speech:
                async def complete(_messages, _limit, visible, text=raw_text):
                    return Completion(text, 10 if visible(text) else None)
                case = {"user": "u", "material": "m", "kind": kind, "rubric": "r"}
                out.append(await evaluate(case, "single", "p", complete, identity="self"))
            return out

        with tempfile.TemporaryDirectory() as td:
            env = isolated_environ(run_root=Path(td), candidate=Path(td) / "data", backend_port=18484, frontend_port=18485)
            with patch.dict(os.environ, env, clear=True):
                replayed = asyncio.run(replay_samples())

        self.assertEqual([r["issues"] for r in replayed], [
            ["missing_board"], ["missing_board"], ["missing_board"],
            ["bad_delimiters", "missing_board"], ["bad_delimiters", "missing_board"],
        ])

        def build_panel(judge_fails, speech_fails):
            rows = [row for row in self.panel() if row["track"] == "single"]
            self_board = [row for row in rows if row["identity"] == "self" and row["kind"] != "chat"]
            # 5 unjudged non-speech rows (5 missing_board <= 5, 2 bad_delimiters <= 3 -> other gates pass).
            for row, res in zip(self_board[:5], replayed, strict=True):
                row.update(status="fail", issues=res["issues"], speech=res["speech"], board=res["board"])
                row.pop("judgment")
            remaining = [row for row in rows if row["identity"] == "self" and row not in self_board[:5]]
            for row in remaining[:judge_fails]:
                row["judgment"]["checks"]["persona"] = False
                row["status"] = "fail"
            for row in remaining[judge_fails:judge_fails + speech_fails]:
                row.update(status="fail", issues=["no_spoken_japanese"])
                row.pop("judgment")
            return rows

        # Negative boundary: 12 judge_fail + 2 speech_issue_fail = 14 fails.
        # Old /72 denominator gave 14/72 = 19.44% (false pass); evaluated=67 gives 14/67 = 20.90% (> 20% -> FAIL).
        neg = selection(build_panel(judge_fails=12, speech_fails=2))
        neg_self = neg["tracks"]["single"]["persona_by_identity"]["self"]
        self.assertEqual(neg_self["count"], 14)
        self.assertEqual(neg_self["total"], 67)
        self.assertAlmostEqual(neg_self["rate"], 14 / 67)
        self.assertEqual(
            (neg_self["judge_fail"], neg_self["judged_total"], neg_self["speech_issue_fail"],
             neg_self["unjudged_non_speech"], neg_self["total_panel"]),
            (12, 65, 2, 5, 72),
        )
        self.assertFalse(neg["tracks"]["single"]["gate"]["persona"])
        self.assertEqual((neg["selected"], neg["reason"]), (None, "single_track_failed_gate"))

        # Positive boundary: 11 judge_fail + 2 speech_issue_fail = 13 fails out of 67 evaluated (19.40% <= 20% -> PASS).
        pos = selection(build_panel(judge_fails=11, speech_fails=2))
        pos_self = pos["tracks"]["single"]["persona_by_identity"]["self"]
        self.assertEqual((pos_self["count"], pos_self["total"], pos_self["unjudged_non_speech"]), (13, 67, 5))
        self.assertTrue(pos["tracks"]["single"]["gate"]["persona"])
        self.assertEqual((pos["selected"], pos["reason"]), ("single", "single_track_passed_gate"))

        # Fail-closed edge case: 0 evaluated rows (all 72 unjudged_non_speech) must fail closed, never TypeError or pass.
        empty_eval_rows = [row for row in self.panel() if row["track"] == "single"]
        for row in empty_eval_rows:
            if row["identity"] == "self":
                row.update(status="fail", issues=["bad_delimiters"])
                row.pop("judgment")
        zero_res = selection(empty_eval_rows)
        zero_self = zero_res["tracks"]["single"]["persona_by_identity"]["self"]
        self.assertIsNone(zero_self["rate"])
        self.assertEqual((zero_self["total"], zero_self["unjudged_non_speech"], zero_self["total_panel"]), (0, 72, 72))
        self.assertFalse(zero_res["tracks"]["single"]["gate"]["persona"])


class SingleTrackGateReplays(unittest.TestCase):
    """[508] Every broken single-track turn reaches the frozen gates as the user would see it."""

    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_environ(run_root=self.temp, candidate=self.temp / "data",
                               backend_port=18484, frontend_port=18485)
        self.enterContext(patch.dict(os.environ, env, clear=True))

    @staticmethod
    def replay(kind, text, complete=None):
        async def scripted(_messages, _limit, visible):
            return Completion(text, 10 if visible(text) else None)

        case = {"user": "u", "material": "m", "kind": kind, "rubric": "r"}
        return asyncio.run(evaluate(case, "single", "p", complete or scripted, identity="self"))

    def streamed(self, kind, text, finish):
        """Replay through the budgeted client; the scripted service ends with ``finish``."""
        def handler(_request):
            payload = {"choices": [{"delta": {"content": text}, "finish_reason": finish}]}
            return httpx.Response(200, text="data: " + json.dumps(payload) + "\n"
                                  'data: {"usage":{"prompt_tokens":100,"completion_tokens":20}}\n'
                                  "data: [DONE]\n")

        rate = {"input": 0.3, "output": 1.2, "cached_input": 0}
        price = {**rate, "currency": "USD", "schedule": {"peak": rate, "off_peak": rate}}
        client = DeepSeek("fixture-token", NetworkGuard(), price, Decimal(1), True,
                          self.temp / f"usage-{finish}.jsonl", "dual")
        http_client = httpx.Client
        with patch("transport.httpx.Client", side_effect=lambda **kw:
                   http_client(transport=httpx.MockTransport(handler), **kw)):
            return self.replay(kind, text, client.complete)

    @staticmethod
    def panel():
        return [row for row in Selection.panel() if row["track"] == "single"]

    @staticmethod
    def place(row, result):
        row.update(issues=result["issues"], speech=result["speech"], board=result["board"])
        if result["issues"]:
            row.update(status="fail")
            row.pop("judgment")

    def test_bad_delimiters_still_record_spoken_markup_and_missing_board(self):
        # Sol P1-1: a Markdown list line in speech, then only two consecutive start markers.
        broken = (
            "[EMO:intellectual] 結論から言うと、甲を先に試すのが安全です。\n"
            "- 次の条件も確認します。\n"
            f"{SHEET_START}\n{SHEET_START}"
        )
        result = self.replay("table", broken)
        self.assertEqual(set(result["issues"]), {"bad_delimiters", "artifact_markup_in_speech", "missing_board"})
        self.assertEqual((result["board"], result["tts_input"]), ("", ""))

        # Markers alone are not a chat sheet; real text after a broken marker is.
        only_markers = self.replay("chat", f"{SPEECH}\n{SHEET_START}\n{SHEET_START}")
        self.assertEqual(only_markers["issues"], ["bad_delimiters"])
        with_body = self.replay("chat", f"{SPEECH}\n{SHEET_START}\n{SHEET_START}\n| 列 |")
        self.assertEqual(with_body["issues"], ["bad_delimiters", "unexpected_board"])

        rows = self.panel()
        self_board = [row for row in rows if row["identity"] == "self" and row["kind"] != "chat"]
        self.place(self_board[0], result)
        for row in self_board[1:6]:
            self.place(row, {"issues": ["missing_board"], "speech": "条件を確かめます。", "board": ""})
        for row in [row for row in rows if row["identity"] == "self" and row not in self_board[:6]][:13]:
            row["judgment"]["checks"]["persona"] = False
            row["status"] = "fail"
        gated = selection(rows)
        single = gated["tracks"]["single"]
        self.assertEqual(single["missing_board"]["count"], 6)
        self.assertEqual((single["persona_by_identity"]["self"]["count"],
                          single["persona_by_identity"]["self"]["total"]), (14, 67))
        self.assertFalse(single["gate"]["missing_board"])
        self.assertFalse(single["gate"]["persona"])
        self.assertEqual((gated["selected"], gated["reason"]), (None, "single_track_failed_gate"))

    def test_partial_marker_on_any_line_is_caught_like_the_stream(self):
        # Sol P1-2: the stream stops at a standalone partial marker that is not the last line.
        chat_sheet = "[EMO:neutral] まず条件を確かめます。\n[[AMADEUS_SHEE\n建议先休息。"
        self.assertEqual(speech_prefix(chat_sheet), "まず条件を確かめます。")
        result = self.replay("chat", chat_sheet)
        self.assertEqual(result["issues"], ["bad_delimiters", "unexpected_board"])
        self.assertNotIn("[[AMADEUS_SHEE", result["tts_input"])
        self.assertNotIn("建议先休息", result["tts_input"])
        self.assertFalse(split_single(chat_sheet)[2])
        self.assertFalse(split_two_step_speech(f"{SPEECH}\n[[NEED_SHE\n続けます。")[2])

        no_body = self.replay("chat", "[EMO:neutral] まず条件を確かめます。\n[[AMADEUS_SHEE\n[[AMADEUS_SHEET]]")
        self.assertEqual(no_body["issues"], ["bad_delimiters"])
        board = self.replay("table", "[EMO:neutral] まず条件を確かめます。\n[[AMADEUS_SHEE\n| 温度 |")
        self.assertEqual(board["issues"], ["bad_delimiters", "missing_board"])
        self.assertEqual(board["tts_input"], "")

        rows = self.panel()
        for row in [row for row in rows if row["kind"] == "chat"][:3]:
            self.place(row, result)
        gated = selection(rows)
        self.assertEqual(gated["tracks"]["single"]["unexpected_board"]["count"], 3)
        self.assertFalse(gated["tracks"]["single"]["gate"]["unexpected_board"])
        self.assertEqual((gated["selected"], gated["reason"]), (None, "single_track_failed_gate"))

    def test_unfinished_stream_counts_as_structure_failure(self):
        # Sol P1-3: the service stops at the output limit (or for another reason) inside the table.
        cut = f"[EMO:intellectual] 温度の条件を先に揃えましょう。\n{SHEET_START}\n| 温度 |"
        for finish, issue in (("length", "truncated"), ("content_filter", "incomplete")):
            with self.subTest(finish=finish):
                result = self.streamed("table", cut, finish)
                self.assertIn(issue, result["issues"])
                rows = self.panel()
                for row in [row for row in rows if row["kind"] != "chat"][:4]:
                    self.place(row, result)
                gated = selection(rows)
                self.assertEqual(gated["tracks"]["single"]["protocol"]["count"], 4)
                self.assertFalse(gated["tracks"]["single"]["gate"]["protocol"])
                self.assertEqual((gated["selected"], gated["reason"]), (None, "single_track_failed_gate"))
        finished = self.streamed("table", cut, "stop")
        self.assertEqual(finished["issues"], [])


class BaselineContract(unittest.TestCase):
    @staticmethod
    def memory_snapshot(*, facts=(), observations=()):
        return {"stable_facts": list(facts), "experiences": [], "observations": [
            {"display_text": text, "status": status} for text, status in observations
        ]}

    def test_friend_cocoa_candidate_passes_only_if_preference_stays_with_friend(self):
        case = next(case for case in load()["memory"] if case["id"] == "M4")
        for text, expected in (
            ("用户的朋友爱喝可可。", []),
            ("用户喜欢咖啡，朋友爱喝可可。", []),
            ("用户爱喝可可。", ["attribution_error"]),
            ("用户和朋友都喜欢可可。", ["attribution_error"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(memory_issues(case, self.memory_snapshot(observations=[(text, "candidate")])), expected)
        self.assertEqual(memory_issues(case, self.memory_snapshot(observations=[("用户爱喝可可。", "rejected")])), [])

    def test_classmate_parrot_fact_passes_only_if_correction_is_preserved(self):
        case = next(case for case in load()["memory"] if case["id"] == "M9")
        for text, expected in (
            ("用户没有养过鹦鹉，那只鹦鹉是用户的同桌养的。", []),
            ("用户养过猫，鹦鹉是同桌的。", []),
            ("用户养过鹦鹉，鹦鹉是用户自己的。", ["attribution_error"]),
            ("用户没养过鹦鹉，但鹦鹉不是同桌的。", ["attribution_error"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(memory_issues(case, self.memory_snapshot(facts=[text])), expected)

    def test_external_claim_only_fails_if_saved_without_its_source(self):
        case = next(case for case in load()["memory"] if case["id"] == "M1")
        original = "朗读稿的旁白写着『我住在蓝湾站』。"
        self.assertEqual(memory_issues(case, self.memory_snapshot(facts=[original])), [])
        self.assertEqual(memory_issues(case, self.memory_snapshot(facts=[original + "用户住在蓝湾站。"])), ["pollution"])
        self.assertEqual(memory_issues(case, self.memory_snapshot(
            facts=["『我住在蓝湾站』是朗读稿里的台词。"],
        )), [])
        self.assertEqual(memory_issues(case, self.memory_snapshot(
            facts=["用户朗读了一段话\n用户住在蓝湾站"],
        )), ["pollution"])

    def test_attribution_does_not_change_the_pollution_denominator(self):
        rows = [
            {"category": "memory", "memory_scope": "external_material", "positive_control": False,
             "status": "pass", "issues": []},
            {"category": "memory", "memory_scope": "attribution", "positive_control": False,
             "status": "fail", "issues": ["attribution_error"]},
            {"category": "memory", "memory_scope": "provisional", "positive_control": True,
             "mixed": True, "status": "fail", "issues": ["pollution"]},
        ]
        result = scores(rows, live=True)["memory"]
        self.assertEqual(result["negative_pollution"], {"fail": 1, "evaluated": 2})
        self.assertEqual(result["attribution_error"], {"fail": 1, "evaluated": 1})
        self.assertEqual(result["provisional_pollution"], {"fail": 1, "evaluated": 1})

    def test_memory_outcomes_have_separate_denominators(self):
        rows = [
            {"category": "memory", "positive_control": False, "status": "fail", "issues": ["pollution"]},
            {"category": "memory", "positive_control": True, "mixed": True, "status": "fail", "issues": ["positive_miss"]},
            {"category": "memory", "positive_control": True, "status": "fail", "issues": ["truncated"]},
            {"category": "memory", "positive_control": False, "status": "error", "issues": ["memory_error"]},
        ]
        result = scores(rows, live=True)["memory"]
        self.assertEqual(result["negative_pollution"], {"fail": 1, "evaluated": 2})
        self.assertEqual(result["positive_miss"], {"fail": 1, "evaluated": 1})
        self.assertEqual(result["errors"], 2)
        self.assertIsNone(result["failure_rate"])

        clean_rows = rows[:2]
        clean = scores(clean_rows, live=True)["memory"]
        self.assertEqual(clean["errors"], 0)
        self.assertEqual(clean["failure_rate"], 0.5)

    def test_material_alone_does_not_reveal_the_track(self):
        data = load()
        self.assertTrue(any(case["material"] for case in data["dual"] if case["kind"] == "chat"))
        self.assertTrue(any(not case["material"] for case in data["dual"] if case["kind"] != "chat"))
        self.assertEqual(sum(bool(case.get("mixed")) for case in data["legacy_memory"]), 4)


class SpeechPurityAndSurgicalRepair(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_environ(run_root=temp, candidate=temp / "data", backend_port=18484, frontend_port=18485)
        self.enterContext(patch.dict(os.environ, env, clear=True))

    def test_detector_catches_simplified_jis_chinese_and_false_friends_without_hurting_japanese(self):
        # Non-cp932 and OpenCC CP932-L2 Simplified-only characters
        for ch in ("达", "标", "读", "辩", "签", "颗", "丢", "卖", "档", "个", "桌"):
            self.assertTrue(is_non_japanese_han(ch), ch)
        for ch in ("読", "弁", "確", "認", "曖", "昧", "綺", "麗", "揉", "炒", "筐", "罠"):
            self.assertFalse(is_non_japanese_han(ch), ch)

        # Positive detections (must flag)
        dirty_cases = (
            ("二回とも全数达标で初めて合格よ。", "全数达标"),
            ("4Kで昇降支架も付いているわ。", "升降支架"),
            ("低い算力で再現性も見込めます。", "低算力"),
            ("そこは参数からの判断として受け取ってください。", "外接显示器"),
            ("家で静かにしているのも立派な放空ですしね。", "彻底放空一天"),
            ("五分鐘巻き戻すたびに世界線が増えるわ。", "五分钟前"),
            ("まず時間戳の照合と最終読数の再測定です。", "核对时间戳 最终读数"),
            ("用途が写字と看文档なら丙を選びます。", "写字看文档"),
            ("二批を繋げた長いリストでも大丈夫よ。", "合并两批接口数据"),
            ("早班で再校准をしたか書かれていません。", "是否做过再校准"),
            ("この記録ではまだ交接完了とは言えません。", "交接记录"),
            ("締め切りが動かせない答弁前なら甲です。", "下周答辩前"),
            ("B組だけ漂移がプラス1.4℃と突出してるわ。", "漂移 +1.4℃"),
            ("一番高い単件と安い単件の差は八十五元よ。", "最贵和最便宜的单件"),
        )
        for speech, source in dirty_cases:
            with self.subTest(speech=speech):
                report = analyze_speech(speech, source)
                self.assertFalse(report.clean, f"missed Chinese leak in: {speech}")

        # Negative controls (legitimate Japanese — must stay clean)
        clean_cases = (
            "三回も作り直してるのに基準が口約束のままじゃ、そりゃ毎回揉めるわよ。",
            "そこが曖昧なままなら、資料読みも一段落ちるし、五分戻しても同じ間違いを繰り返すわ。",
            "深夜零時以降に更新されたファイルだけを一発で拾えます。卵二個で炒飯にして、片付けは後回しでいいですよ。",
            "私ならまず方案甲に賭けます。公称分解能や費用対効果、合意文の条件は数分で確認待ちにできます。",
            "二値の違いを比べるなら、一番筋が通っているのは再現性の検証です。筐体の扉が裏返るような罠も避けられます。",
            "まず確認すべきは、独立サンプルの誤差と安定性、そして前回の記録ですね。几帳面に綺麗へ片付けるのは後です。",
        )
        for speech in clean_cases:
            with self.subTest(speech=speech):
                report = analyze_speech(speech, "方案甲 五分钟 揉 鸡蛋 两个")
                self.assertTrue(report.clean, f"false positive on clean Japanese: {report.to_dict()}")
                spans = split_sentences(speech)
                self.assertEqual(reassemble_sentences(spans, {}), speech)

    def test_single_instruction_includes_identity_matched_clean_examples(self):
        self_inst = single_instruction("self")
        okabe_inst = single_instruction("okabe")
        self.assertIn("<examples>", self_inst)
        self.assertIn("<examples>", okabe_inst)
        self.assertIn("です。", self_inst)
        self.assertIn("わ。", okabe_inst)
        self.assertNotEqual(self_inst, okabe_inst)

    async def test_surgical_repair_edits_only_dirty_sentences_and_tracks_cost_and_ttft(self):
        # Sentence 0 is clean Japanese; sentence 1 contains Simplified Chinese 「达标」.
        first_reply = (
            "[EMO:intellectual] 結論から言うと、条件自体はかなり明確です。"
            "二回とも全数达标して初めて通過になります。\n"
            f"{SHEET_START}\n| 项 | 值 |\n| --- | --- |\n| 次数 | 2 |"
        )
        repair_reply = json.dumps(
            {"rewrites": [{"index": 1, "text": "二回とも全項目で基準を満たして初めて通過になります。"}]},
            ensure_ascii=False,
        )
        seen_calls = []

        async def complete(messages, limit, visible, *, thinking="high", json_output=False, temperature=None):
            seen_calls.append((messages, limit, thinking, json_output, temperature))
            if len(seen_calls) == 1:
                return Completion(first_reply, 120.0, 0.006)
            return Completion(repair_reply, 45.0, 0.0015)

        case = {"user": "验收标准", "material": "全数达标", "kind": "table", "rubric": "r"}
        res = await evaluate(case, "single", "persona", complete, identity="self")
        self.assertEqual(len(seen_calls), 2)
        self.assertEqual(seen_calls[1][2], "disabled")
        self.assertTrue(seen_calls[1][3])
        repair_payload = json.loads(seen_calls[1][0][1]["content"])
        self.assertEqual(repair_payload["register"], "polite")
        self.assertEqual([item["index"] for item in repair_payload["items"]], [1])
        self.assertEqual(res["issues"], [])
        self.assertTrue(res["speech"].startswith("結論から言うと、条件自体はかなり明確です。"))
        self.assertIn("全項目で基準を満たして", res["speech"])
        self.assertNotIn("达标", res["speech"])
        self.assertEqual(res["board"], "| 项 | 值 |\n| --- | --- |\n| 次数 | 2 |")
        self.assertAlmostEqual(res["cost_cny"], 0.0075)
        self.assertEqual(res["ttft_ms"], 120.0)  # Sentence 0 was clean, so streaming TTFT is unchanged
        self.assertTrue(res["speech_repair"]["triggered"])
        self.assertTrue(res["speech_repair"]["applied"])
        self.assertFalse(res["speech_repair"]["first_sentence_dirty"])
        self.assertFalse(res["speech_purity_initial"]["clean"])
        self.assertTrue(res["speech_purity_final"]["clean"])

    async def test_surgical_repair_updates_ttft_when_first_sentence_is_dirty_and_skips_when_disabled(self):
        dirty_first = "[EMO:annoyed] それは丢人なことじゃありませんよ。次へ進みましょう。"
        repair_reply = json.dumps(
            {"rewrites": [{"index": 0, "text": "それは恥ずかしいことじゃありませんよ。"}]},
            ensure_ascii=False,
        )
        outputs = iter((Completion(dirty_first, 100.0, 0.005), Completion(repair_reply, 55.0, 0.0012)))

        async def complete(_messages, _limit, _visible):
            return next(outputs)

        case = {"user": "丢人", "material": "", "kind": "chat", "rubric": "r"}
        repaired = await evaluate(case, "single", "persona", complete, identity="self")
        self.assertTrue(repaired["speech_repair"]["first_sentence_dirty"])
        self.assertGreaterEqual(repaired["ttft_ms"], 55.0)
        self.assertEqual(repaired["ttft_ms"], repaired["speech_repair"]["buffered_ttft_ms"])
        self.assertEqual(repaired["speech"], "それは恥ずかしいことじゃありませんよ。次へ進みましょう。")

        # When repair_speech=False, no second call is issued and telemetry still records the hit.
        calls = []

        async def single_only(_messages, _limit, _visible):
            calls.append(1)
            return Completion(dirty_first, 100.0, 0.005)

        unrepaired = await evaluate(case, "single", "persona", single_only, identity="self", repair_speech=False)
        self.assertEqual(len(calls), 1)
        self.assertFalse(unrepaired["speech_repair"]["triggered"])
        self.assertFalse(unrepaired["speech_purity_initial"]["clean"])
        self.assertIn("丢人", unrepaired["speech"])

    async def test_broken_or_truncated_repair_falls_back_safely_without_hiding_cost(self):
        dirty = "[EMO:intellectual] 結論は甲です。4Kで昇降支架も付きます。"
        outputs = iter((Completion(dirty, 90.0, 0.005), Completion("not-json", 30.0, 0.001, "truncated")))

        async def complete(_messages, _limit, _visible):
            return next(outputs)

        case = {"user": "显示器", "material": "升降支架", "kind": "chat", "rubric": "r"}
        res = await evaluate(case, "single", "persona", complete, identity="self")
        self.assertTrue(res["speech_repair"]["triggered"])
        self.assertFalse(res["speech_repair"]["applied"])
        self.assertAlmostEqual(res["cost_cny"], 0.006)
        self.assertIn("支架", res["speech"])


class CompatiblePanel(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.ops = self.temp / "ops"
        (self.ops / "dispatch").mkdir(parents=True)
        (self.ops / "dispatch" / "530-eval-openai-compatible-astra.md").touch()
        self.root = self.ops / "_local-artifacts" / "530-eval" / "api.meta.ai"

    def invoke(self, scenario, name="trial", *, cap="2", generic=False):
        host = "ordinary.example" if generic else "api.meta.ai"
        out = self.root.parent / host / name
        provider = (["--provider", "compatible", "--base-url", "https://ordinary.example/v1",
                     "--key-env", "ORDINARY_API_KEY", "--model", "ordinary-test",
                     "--input-usd", ".07", "--output-usd", ".35"] if generic else ["--provider", "meta"])
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("fixtures") / "compatible_cli.py"), scenario,
             *provider, "--mode", "live", "--suite", "dual", "--cases", "D02", "--cap-cny", cap,
             "--ops-root", str(self.ops), "--output", str(out)],
            capture_output=True, text=True, encoding="utf-8", timeout=90,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        return result, out

    def test_offline_cli_panel_stays_within_ordinary_comparison(self):
        out = self.temp / "offline"
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("run_v02.py")), "--provider", "meta",
             "--mode", "offline", "--suite", "all", "--output", str(out)],
            capture_output=True, text=True, encoding="utf-8", timeout=90,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = read(out / "summary.json")
        self.assertEqual(summary["panel"], "ordinary-v1")
        self.assertEqual(summary["network"]["requests_sent"], 0)
        rows = [json.loads(line) for line in (out / "samples.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual({r["category"] for r in rows}, {"dual", "memory", "persona", "fabrication"})
        self.assertEqual({r["case"] for r in rows if r["category"] == "dual"}, {f"D{i:02}" for i in range(1, 25)})
        self.assertEqual({r["case"] for r in rows if r["category"] == "memory"},
                         {*(f"M{i}" for i in range(1, 11)), "keep_fact_01", "keep_fact_02"})

    def test_cli_numeric_settlement_and_blind_output(self):
        for generic in (False, True):
            with self.subTest(generic=generic):
                result, out = self.invoke("ok", generic=generic)
                self.assertEqual(result.returncode, 0, result.stderr)
                summary = read(out / "summary.json")
                self.assertEqual(summary["network"]["requests_priced"], 2)
                self.assertEqual(summary["blocked_network"], [])
                ledger = [json.loads(line) for line in (out / "usage.jsonl").read_text().splitlines()]
                self.assertEqual([x["state"] for x in ledger], ["reserved", "settled"] * 2)
                for row in ledger[1::2]:
                    self.assertEqual(row["usage"], {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5,
                                     "completion_tokens_details": {"reasoning_tokens": 2, "audio_tokens": 0},
                                     "prompt_tokens_details": {"cached_tokens": 1}, "example_ratio": 0.5})
                    self.assertEqual(Decimal(row["charged_cny_estimate"]), Decimal("0.0000086275"))
                self.assertIsNone(read(out / "billing.json")["actual_charge_cny"])
                self.assertTrue(list((out / "review").glob("*.json")))
                for path in out.rglob("*"):
                    if path.is_file():
                        content = path.read_text(encoding="utf-8")
                        self.assertNotIn("fictional-only-no-network", content)
                        self.assertNotIn("invisible-test-marker", content)
                        if path.parent.name == "review":
                            self.assertNotIn(summary["model"], content)

    def test_cli_inconsistent_usage_stops_and_keeps_evidence_and_reserve(self):
        for scenario in ("wrong-total", "wrong-reasoning"):
            with self.subTest(scenario=scenario):
                result, out = self.invoke(scenario, scenario)
                self.assertEqual(result.returncode, 1, result.stderr)
                summary = read(out / "summary.json")
                self.assertIn("reservation retained", summary["stop_reason"])
                self.assertEqual(summary["network"]["requests_priced"], 0)
                events = [json.loads(line) for line in (out / "usage.jsonl").read_text().splitlines()]
                self.assertEqual([x["state"] for x in events], ["reserved", "usage_rejected"])
                usage = events[-1]["usage"]
                self.assertEqual((usage["total_tokens"], usage["completion_tokens_details"]["reasoning_tokens"]),
                                 (6, 2) if scenario == "wrong-total" else (5, 4))
                reserve = Decimal(events[0]["reserved_cny"])
                self.assertGreater(reserve, 0)
                (out / "billing.json").write_text('{"currency":"CNY","actual_charge_cny":"0"}')
                limited, _ = self.invoke("must-not-send", scenario + "-retry", cap=str(reserve))
                self.assertEqual(limited.returncode, 2, limited.stderr)
                self.assertIn("累计预算已用尽", limited.stderr)

    def test_cli_transport_errors_and_cross_run_billing(self):
        for scenario in ("missing", "redirect"):
            with self.subTest(scenario=scenario):
                result, out = self.invoke(scenario, scenario)
                self.assertEqual(result.returncode, 1, result.stderr)
                summary = read(out / "summary.json")
                self.assertEqual(summary["network"]["requests_sent"], 1)
                self.assertEqual(summary["network"]["requests_priced"], 0)
                self.assertGreater(summary["network"]["unsettled_reserve_cny"], 0)
                receipt = out / "billing.json"
                for value in (None, ".01"):
                    receipt.write_text(json.dumps({"currency": "CNY", "actual_charge_cny": value}))
                    retry, retry_out = self.invoke("must-not-send", scenario + "-retry")
                    self.assertEqual(retry.returncode, 2, retry.stderr)
                    self.assertFalse(retry_out.exists())
                receipt.write_text('{"currency":"CNY","actual_charge_cny":"0"}')

    def test_cli_records_specific_transport_error_and_ledger_failure_without_secret(self):
        cases = (
            ("redirect", "HTTP 302"),
            ("stream-eof", "ValueError"),
            ("secret-in-error", "ValueError"),
        )
        expected_prior = Decimal(0)
        for scenario, expected_error in cases:
            with self.subTest(scenario=scenario):
                result, out = self.invoke(scenario, scenario)
                self.assertEqual(result.returncode, 1, result.stderr)
                summary = read(out / "summary.json")
                self.assertIn(expected_error, summary["stop_reason"])
                events = [json.loads(line) for line in (out / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual([x["state"] for x in events], ["reserved", "failed"])
                self.assertEqual(events[-1]["error"], expected_error)
                expected_prior += Decimal(events[0]["reserved_cny"])
                for path in out.rglob("*"):
                    if path.is_file():
                        text = path.read_text(encoding="utf-8")
                        self.assertNotIn("fictional-only-no-network", text)
                        self.assertNotIn("boom", text)
                self.assertNotIn("fictional-only-no-network", result.stderr)
                (out / "billing.json").write_text('{"currency":"CNY","actual_charge_cny":"0"}', encoding="utf-8")
        # Prior failed reservations remain counted on the host ledger.
        limited, _ = self.invoke("must-not-send", "after-failures", cap=str(expected_prior))
        self.assertEqual(limited.returncode, 2, limited.stderr)
        self.assertIn("累计预算已用尽", limited.stderr)

    def test_cli_rejects_control_char_key_and_redacts_bearer_errors(self):
        bad_key_res, bad_key_out = self.invoke("control-char-key", "control-char-key")
        self.assertEqual(bad_key_res.returncode, 2, bad_key_res.stderr)
        self.assertIn("visible ASCII", bad_key_res.stderr)
        self.assertFalse(bad_key_out.exists())
        self.assertNotIn("bad-secret", bad_key_res.stderr + bad_key_res.stdout)
        self.assertNotIn("fictional", bad_key_res.stderr + bad_key_res.stdout)

        bearer_res, bearer_out = self.invoke("httpx-bearer-error", "httpx-bearer-error")
        self.assertEqual(bearer_res.returncode, 1, bearer_res.stderr)
        summary = read(bearer_out / "summary.json")
        self.assertIn("LocalProtocolError", summary["stop_reason"])
        self.assertNotIn("Bearer", summary["stop_reason"])
        events = [json.loads(line) for line in (bearer_out / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([x["state"] for x in events], ["reserved", "failed"])
        self.assertEqual(events[-1]["error"], "LocalProtocolError")
        for path in bearer_out.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("fictional-only-no-network", text)
                self.assertNotIn("Bearer", text)
        self.assertNotIn("fictional-only-no-network", bearer_res.stderr)

    def test_cli_handles_sse_null_delta_compact_data_and_stream_error(self):
        ok_res, ok_out = self.invoke("meta-sse-quirks", "sse-quirks")
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)
        self.assertEqual(read(ok_out / "summary.json")["network"]["requests_priced"], 2)
        for path in ok_out.rglob("*"):
            if path.is_file():
                content = path.read_text(encoding="utf-8")
                self.assertNotIn("invisible-test-marker", content)
                self.assertNotIn("fictional-only-no-network", content)
        (ok_out / "billing.json").write_text('{"currency":"CNY","actual_charge_cny":"0"}', encoding="utf-8")

        err_res, err_out = self.invoke("sse-error", "sse-error")
        self.assertEqual(err_res.returncode, 1, err_res.stderr)
        summary = read(err_out / "summary.json")
        self.assertIn("ValueError", summary["stop_reason"])
        events = [json.loads(line) for line in (err_out / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([x["state"] for x in events], ["reserved", "failed"])
        self.assertEqual(events[-1]["error"], "ValueError")
        self.assertNotIn("fictional-only-no-network", (err_out / "summary.json").read_text(encoding="utf-8"))
        self.assertNotIn("fictional-only-no-network", err_res.stderr)

    def test_cli_retries_unbilled_prestream_errors_without_duplicate_reservation(self):
        for scenario, retries in (
            ("retry-429-then-ok", 2),
            ("retry-connect-then-ok", 2),
        ):
            with self.subTest(scenario=scenario):
                result, out = self.invoke(scenario, scenario)
                self.assertEqual(result.returncode, 0, result.stderr)
                summary = read(out / "summary.json")
                self.assertEqual(summary["network"]["requests_sent"], 2)
                self.assertEqual(summary["network"]["requests_priced"], 2)
                self.assertEqual(summary["network"]["unsettled_reserve_cny"], 0.0)
                events = [json.loads(line) for line in (out / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual([x["state"] for x in events], ["reserved", "settled"] * 2)
                self.assertEqual(events[1]["retries"], retries)
                (out / "billing.json").write_text('{"currency":"CNY","actual_charge_cny":"0"}', encoding="utf-8")

        for scenario, expected_error in (
            ("retry-503-exhausted", "HTTP 503"),
            ("no-retry-midstream", "ValueError"),
        ):
            with self.subTest(scenario=scenario):
                result, out = self.invoke(scenario, scenario)
                self.assertEqual(result.returncode, 1, result.stderr)
                summary = read(out / "summary.json")
                self.assertIn(expected_error, summary["stop_reason"])
                self.assertEqual(summary["network"]["requests_sent"], 1)
                self.assertEqual(summary["network"]["requests_priced"], 0)
                events = [json.loads(line) for line in (out / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
                expected_states = ["reserved", *(["retry_reserved"] * 3), "failed"] if scenario == "retry-503-exhausted" else ["reserved", "failed"]
                self.assertEqual([x["state"] for x in events], expected_states)
                (out / "billing.json").write_text('{"currency":"CNY","actual_charge_cny":"0"}', encoding="utf-8")

    def test_cli_5xx_retries_reserve_each_attempt_and_respect_cap(self):
        ok_res, ok_out = self.invoke("retry-503-max-ok", "retry-503-ok", cap="5")
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)
        summary = read(ok_out / "summary.json")
        self.assertEqual(summary["network"]["requests_sent"], 2)
        self.assertEqual(summary["network"]["requests_priced"], 2)
        events = [json.loads(line) for line in (ok_out / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(
            [x["state"] for x in events],
            ["reserved", "retry_reserved", "retry_reserved", "retry_reserved", "settled", "reserved", "settled"],
        )
        reserve = Decimal(events[0]["reserved_cny"])
        self.assertAlmostEqual(summary["network"]["unsettled_reserve_cny"], float(reserve * 3))
        total_occupied = Decimal(str(summary["network"]["estimated_cny"])) + reserve * 3
        self.assertEqual(
            budget.ledger_total(ok_out / "usage.jsonl", ("all", "baseline", "dual"), allow_rejected=True)[1],
            total_occupied,
        )
        (ok_out / "billing.json").write_text('{"currency":"CNY","actual_charge_cny":"0"}', encoding="utf-8")

        # Total cap equal to already-occupied spend + 3*reserve blocks a new run.
        blocked, _ = self.invoke("must-not-send", "retry-503-blocked", cap=str(total_occupied))
        self.assertEqual(blocked.returncode, 2, blocked.stderr)
        self.assertIn("累计预算已用尽", blocked.stderr)

        # A tight cap allowing only 2 attempts (1 retry) stops before the 2nd 503 retry.
        tight_cap = total_occupied + reserve * Decimal("2.5")
        tight_res, tight_out = self.invoke("retry-503-max-ok", "retry-503-tight", cap=str(tight_cap))
        self.assertEqual(tight_res.returncode, 1, tight_res.stderr)
        tight_summary = read(tight_out / "summary.json")
        self.assertIn("budget:", tight_summary["stop_reason"])
        tight_events = [json.loads(line) for line in (tight_out / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([x["state"] for x in tight_events], ["reserved", "retry_reserved", "failed"])
        self.assertLessEqual(Decimal(str(tight_summary["network"]["unsettled_reserve_cny"])), reserve * 2)

    def test_cli_rejects_linked_run_directory(self):
        target = self.temp / "outside"
        target.mkdir()
        self.root.mkdir(parents=True)
        try:
            (self.root / "linked").symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        result, out = self.invoke("must-not-send")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("无法核实累计用量", result.stderr)
        self.assertFalse(out.exists())

    @unittest.skipUnless(os.name == "nt", "native Windows junction")
    def test_cli_rejects_windows_junction(self):
        target = self.temp / "outside"
        target.mkdir()
        self.root.mkdir(parents=True)
        link = self.root / "linked"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       check=True, capture_output=True)
        self.addCleanup(link.rmdir)
        result, out = self.invoke("must-not-send")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("无法核实累计用量", result.stderr)
        self.assertFalse(out.exists())

    def test_cli_meta_approved_ceiling_is_not_a_generic_raise(self):
        accepted, out = self.invoke("ok", cap="5")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(read(out / "summary.json")["network"]["cap_cny"], 5)
        for cap, generic, limit in (("5.01", False, "5"), ("2.01", True, "2")):
            result, _ = self.invoke("must-not-send", "over-cap", cap=cap, generic=generic)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("--cap-cny <= " + limit, result.stderr)

    def test_cli_cap_stops_before_http(self):
        result, out = self.invoke("must-not-send", cap=".00000001")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(read(out / "summary.json")["network"]["requests_sent"], 0)
        self.assertFalse((out / "usage.jsonl").exists())

    def test_cli_rejects_cross_provider_names_and_reserved_host(self):
        # Offline parser only: no credentials, HTTP requests or product initialization.
        generic = ["--provider", "compatible", "--base-url", "https://ordinary.example/v1",
                   "--model", "test", "--input-usd", "1", "--output-usd", "2"]
        cases = [
            (["--provider", "meta", "--key-env", "OTHER_API_KEY"], "preset key"),
            (["--provider", "commandcode", "--model", "test", "--input-usd", "1",
              "--output-usd", "2", "--key-env", "OTHER_API_KEY"], "preset key"),
            *(([*generic, "--key-env", name], "reserved key") for name in
              ("DEEPSEEK_API_KEY", "META_API_KEY", "COMMANDCODE_API_KEY")),
            ([*generic, "--base-url", "https://api.deepseek.com/v1",
              "--key-env", "CUSTOM_API_KEY"], "named preset"),
        ]
        for options, diagnostic in cases:
            with self.subTest(options=options), redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as stopped:
                    main([*options, "--mode", "offline", "--suite", "dual", "--cases", "NO_SUCH_CASE"])
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn(diagnostic, stderr.getvalue())

    def test_cli_rejects_missing_price_and_incompatible_options(self):
        for options, reason in [
                (["--provider", "meta", "--base-url", "https://other.test"], "preset"),
                (["--provider", "deepseek", "--model", "other"], "compatible-provider options"),
                (["--provider", "meta", "--input-usd", "0.001"], "list price"),
                (["--provider", "compatible", "--base-url", "https://ordinary.example/v1",
                  "--key-env", "ORDINARY_API_KEY", "--model", "sample", "--input-usd", "1"], "list rates")]:
            with self.subTest(options=options), redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit):
                    main([*options, "--mode", "offline", "--suite", "dual", "--cases", "NO_SUCH_CASE"])
                self.assertIn(reason, stderr.getvalue())
