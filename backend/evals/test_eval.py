"""Regression checks for track routing and the cumulative spend gate."""

import json
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import budget
from audit import outbound_issues, restricted_reply, urls
from portalocker.exceptions import LockException
from run_v02 import isolated_environ
from tracks import (
    NEED_SHEET, NO_SHEET, SHEET_END, SHEET_START, Completion, evaluate,
    speech_prefix, split_single, split_two_step_speech,
)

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
                if track == "two_step":
                    second, limit = board_calls[1]
                    self.assertEqual(limit, 1200)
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
