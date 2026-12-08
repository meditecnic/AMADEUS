"""Regression checks for track routing and the cumulative spend gate."""

import io
import json
import os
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
from dual_scores import performance, selection
from tracks import (
    NEED_SHEET, NO_SHEET, SHEET_END, SHEET_START, Completion, evaluate,
    speech_prefix, split_single, split_two_step_speech,
)
from transport import DeepSeek, NetworkGuard

SPEECH = "[EMO:neutral] 少し考えましょう。"


class Tracks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_environ(run_root=temp, candidate=temp / "data", backend_port=18484, frontend_port=18485)
        self.enterContext(patch.dict(os.environ, env, clear=True))

    async def track(self, kind, name, outputs):
        calls = []
        remaining = iter(outputs)

        async def complete(messages, limit, visible):
            calls.append((messages, limit))
            text = next(remaining)
            return Completion(text, 12 if visible(text) else None)

        case = {"user": "帮我看看这组记录", "material": "实验记录", "kind": kind, "rubric": "rubric-only"}
        result = await evaluate(case, name, "personality", complete)
        return result, calls

    async def test_kind_never_selects_a_route_or_changes_messages(self):
        for track, outputs in (
            ("single", [f"{SPEECH}\n{SHEET_START}\n实验记录\n{SHEET_END}"]),
            ("two_step", [f"{SPEECH}\n{NEED_SHEET}", "实验记录"]),
        ):
            with self.subTest(track=track):
                chat, chat_calls = await self.track("chat", track, outputs)
                board, board_calls = await self.track("table", track, outputs)
                self.assertEqual(chat_calls, board_calls)
                self.assertIn("unexpected_board", chat["issues"])
                self.assertEqual(board["issues"], [])
                self.assertEqual(board["tts_input"], "少し考えましょう。")
                self.assertTrue(board["has_valid_emo"])
                self.assertNotIn("rubric-only", str(board_calls))
                self.assertEqual(board_calls[0][0][-1]["content"], "帮我看看这组记录\n\n实验记录")
                if track == "two_step":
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
        self.assertFalse(split_two_step_speech(f"{SPEECH}\n{NEED_SHEET}\n追加")[2])
        self.assertFalse(split_single(f"{SPEECH}\n[[AMADE")[2])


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
        self.assertEqual(result["tracks"]["single"]["persona_by_identity"]["self"]["count"], 4)
        self.assertEqual(result["tracks"]["two_step"]["persona_by_identity"]["self"]["count"], 0)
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

    def test_material_alone_does_not_reveal_the_track(self):
        data = load()
        self.assertTrue(any(case["material"] for case in data["dual"] if case["kind"] == "chat"))
        self.assertTrue(any(not case["material"] for case in data["dual"] if case["kind"] != "chat"))
        self.assertEqual(sum(bool(case.get("mixed")) for case in data["legacy_memory"]), 4)
