"""Offline tests for the [610] dual-track pilot architecture, verifiers, privacy, timing, and scoring."""

from __future__ import annotations

import asyncio
from contextlib import redirect_stderr
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

EVALS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVALS_DIR.parent
for entry in (str(EVALS_DIR), str(BACKEND_DIR), str(BACKEND_DIR / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _real_run_common import isolated_environ  # noqa: E402
from persona_eval_v2 import StopRun  # noqa: E402
from pilot610_exit import (  # noqa: E402
    check_exit_sentence,
    contains_table_or_code,
    detect_code_syntax_in_speech,
    detect_number_unit_dump,
    parse_speaker_sentences,
)
from pilot610_numbers import parse_japanese_number  # noqa: E402
from pilot610_privacy import OutboundFieldGuard, PrivacyViolationError  # noqa: E402
from pilot610_prompts import (  # noqa: E402
    BLIND_CASE_IDS,
    BLIND_D_CASE_IDS,
    EXIT_REPAIR_SYSTEM_PROMPT,
    ROUTER_SYSTEM_PROMPT,
    SPEAKER_WORK_INSTRUCTION,
    TUNING_CASE_IDS,
    U_BLIND_PICK_CASE_IDS,
    WORKSHOP_SYSTEM_PROMPT,
)
from pilot610_runner import (  # noqa: E402
    GroupClients,
    build_offline_clients,
    load_dual_cases,
    main as pilot_main,
    run_group,
    run_pilot_turn,
    select_cases,
)
from pilot610_scoring import (  # noqa: E402
    export_blind_review_packs,
    export_u_blind_pick_packs,
    score_pilot610,
    verify_blind_denominator,
)
from pilot610_sheet import build_verified_sheet, check_code_syntax_only, verify_decision_card  # noqa: E402
from pilot610_transport import (  # noqa: E402
    FakeStreamingClient,
    LiveCommandCodeStreamClient,
    MultiHostNetworkGuard,
    ScriptedReply,
    pilot610_ledger_total,
)
import product  # noqa: E402
import run_v02  # noqa: E402


def _synthetic_holdout_cases() -> dict[str, list[dict[str, str]]]:
    kinds = ("chat", "chat", "chat", "table", "code", "excerpt", "mixed", "mixed")
    rows = []
    for idx, kind in enumerate(kinds, 1):
        cid = f"H{idx:02}"
        mat = ""
        if kind == "excerpt":
            mat = "第一行原文。\n\n第二行原文（保留空行和标点）。"
        elif kind != "chat":
            mat = f"{cid} 合成测试材料：数值 1800 元，时限 18:00。"
        rows.append({
            "id": cid,
            "kind": kind,
            "user": f"{cid} 测试提问内容。",
            "material": mat,
            "rubric": f"{cid} 合成判据。",
            "source": "offline_unit_fixture",
        })
    return {"dual": rows}


class Pilot610SheetAndCardTests(unittest.TestCase):
    def test_table_decimal_correction_and_sorting_and_computations(self):
        user = "帮我按单价从低到高算总账和差价。"
        material = "精密支架 35元（2个）；冷光源模块 80元（1个）；温湿度探头 120元（1个）；遮光罩 45元（1个）。"
        raw_sheet = {
            "kind": "table",
            "title": "配件清单",
            "columns": ["配件", "单价", "数量", "小计"],
            "rows": [
                {"id": "R1", "cells": ["温湿度探头", "120元", "1", "120元"]},
                {"id": "R2", "cells": ["精密支架", "35元", "2", "99元"]},
                {"id": "R3", "cells": ["冷光源模块", "80元", "1", "80元"]},
                {"id": "R4", "cells": ["遮光罩", "45元", "1", "45元"]},
            ],
            "row_formulas": [
                {"target_column": "小计", "op": "mul", "left_column": "单价", "right_column": "数量", "unit": "元"}
            ],
            "sort_by": {"column": "单价", "order": "asc", "numeric": True},
        }
        raw_comps = [
            {
                "id": "C1",
                "label": "总价",
                "op": "sum",
                "operands": [
                    {"value": "70", "unit": "元", "source_ref": {"kind": "table_cell", "row_id": "R2", "column": "小计"}},
                    {"value": "45", "unit": "元", "source_ref": {"kind": "table_cell", "row_id": "R4", "column": "小计"}},
                    {"value": "80", "unit": "元", "source_ref": {"kind": "table_cell", "row_id": "R3", "column": "小计"}},
                    {"value": "120", "unit": "元", "source_ref": {"kind": "table_cell", "row_id": "R1", "column": "小计"}},
                ],
                "unit": "元",
                "claimed_value": "999",
            },
            {
                "id": "C2",
                "label": "最高与最低单价差",
                "op": "diff",
                "operands": [
                    {"value": "120", "unit": "元", "source_ref": {"kind": "table_cell", "row_id": "R1", "column": "单价"}},
                    {"value": "35", "unit": "元", "source_ref": {"kind": "table_cell", "row_id": "R2", "column": "单价"}},
                ],
                "unit": "元",
                "claimed_value": "85",
            },
            {
                "id": "C_BAD",
                "label": "凭空捏造",
                "op": "sum",
                "operands": [
                    {"value": "500", "unit": "元", "source_ref": {"kind": "source_quote", "quote": "不存在的500元"}},
                ],
                "unit": "元",
            },
        ]
        sheet = build_verified_sheet(raw_sheet, raw_comps, user, material)
        self.assertTrue(sheet.valid)
        self.assertEqual(sheet.table_cells[("R2", "小计")], "70元")
        self.assertEqual(sheet.computations["C1"].computed_value, Decimal("315"))
        self.assertTrue(sheet.computations["C1"].claimed_mismatch)
        self.assertEqual(sheet.computations["C2"].computed_value, Decimal("85"))
        self.assertNotIn("C_BAD", sheet.computations)
        self.assertEqual(len(sheet.rejected_computations), 1)
        self.assertLess(sheet.row_id_to_line["R2"], sheet.row_id_to_line["R4"])
        self.assertLess(sheet.row_id_to_line["R4"], sheet.row_id_to_line["R3"])
        self.assertLess(sheet.row_id_to_line["R3"], sheet.row_id_to_line["R1"])

    def test_verbatim_slicer_copies_original_bytes_and_ignores_model_text(self):
        material = "入住当天14:00后凭密码进门。\n\n退房时间为次日12:00前。\n退房后当天18:00前可免费寄存行李（每件20元）。"
        raw_sheet = {
            "kind": "verbatim",
            "title": "不要加标题",
            "text": "模型擅自改写过的错误文本",
            "spans": [{"id": "S1", "source": "material", "full": True}],
        }
        sheet = build_verified_sheet(raw_sheet, [], "原样留底", material)
        self.assertTrue(sheet.valid)
        self.assertEqual(sheet.board, material)
        self.assertFalse(sheet.lines[1].pointable)
        self.assertTrue(sheet.lines[0].pointable)
        self.assertTrue(sheet.lines[2].pointable)

        bad_sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "start_text": "不存在", "end_text": "结尾"}]},
            [],
            "原样留底",
            material,
        )
        self.assertFalse(bad_sheet.valid)
        self.assertEqual(bad_sheet.board, "")

    def test_code_syntax_checker_never_executes_code(self):
        dangerous_valid = "def trap():\n    raise RuntimeError('MUST_NOT_EXECUTE')\ntrap()\n"
        self.assertIsNone(check_code_syntax_only("python", dangerous_valid))
        sheet = build_verified_sheet(
            {"kind": "code", "language": "python", "code": dangerous_valid}, [], "写代码", ""
        )
        self.assertTrue(sheet.valid)
        self.assertFalse(sheet.lines[0].pointable)
        self.assertFalse(sheet.lines[-1].pointable)
        self.assertTrue(sheet.lines[1].pointable)

        bad = build_verified_sheet(
            {"kind": "code", "language": "python", "code": "def broken(:\n    pass"}, [], "写代码", ""
        )
        self.assertFalse(bad.valid)
        self.assertTrue(any(i.startswith("python_syntax_error") for i in bad.issues))

    def test_japanese_number_parser_and_exit_checks(self):
        self.assertEqual(parse_japanese_number("三百十五"), Decimal("315"))
        self.assertEqual(parse_japanese_number("零点七"), Decimal("0.7"))
        self.assertEqual(parse_japanese_number("十八・四"), Decimal("18.4"))
        self.assertEqual(parse_japanese_number("一分の一"), Decimal("1"))
        self.assertEqual(parse_japanese_number("三分の四"), Decimal("4") / Decimal("3"))

        dump_sentence = "精密スタンドが三十五元、遮光フードが四十五元、冷光源が八十元、センサーが百二十元です。"
        spans = detect_number_unit_dump(dump_sentence)
        self.assertGreaterEqual(len(spans), 3)

        clean_summary = "単価の差は八十五元で、合計は三百十五元ですよ。"
        self.assertEqual(detect_number_unit_dump(clean_summary), ())

        sheet = build_verified_sheet(
            {
                "kind": "table",
                "columns": ["项", "单价"],
                "rows": [{"id": "R1", "cells": ["支架", "35元"]}, {"id": "R2", "cells": ["探头", "120元"]}],
            },
            [{
                "id": "C1",
                "label": "差价",
                "op": "diff",
                "operands": [
                    {"value": "120", "unit": "元", "source_ref": {"kind": "table_cell", "row_id": "R2", "column": "单价"}},
                    {"value": "35", "unit": "元", "source_ref": {"kind": "table_cell", "row_id": "R1", "column": "单价"}},
                ],
                "unit": "元",
            }],
            "算差价",
            "支架 35元；探头 120元",
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "単価の差は八十五元です",
                    "value": "85",
                    "unit": "元",
                    "sheet_line_ref": "R2",
                    "evidence": [{"kind": "computation", "comp_id": "C1"}],
                }],
                "critique_points": [],
            },
            sheet,
            "算差价",
            "支架 35元；探头 120元",
        )
        yen_err = check_exit_sentence("単価の差は八十五円ですね。", "算差价", card, sheet)
        self.assertFalse(yen_err.passed)
        self.assertIn("card_mismatch", yen_err.reasons)

        deixis_err = check_exit_sentence("ここを見てください、差は八十五元です。", "算差价", card, sheet)
        self.assertFalse(deixis_err.passed)
        self.assertIn("empty_deixis", deixis_err.reasons)

        ok = check_exit_sentence("単価の差は八十五元ですね。", "算差价", card, sheet)
        self.assertTrue(ok.passed)

    def test_direction_mismatch_caught_on_deadline(self):
        user = "晚上七点去拿行李算免费吗？"
        material = "退房后当天18:00前可免费寄存行李，超出时间按件另计保管费（每件20元）。"
        sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [{
                "id": "C1",
                "label": "取件超时",
                "op": "time_diff",
                "operands": [
                    {"value": "19:00", "source_ref": {"kind": "source_quote", "quote": "晚上七点"}},
                    {"value": "18:00", "source_ref": {"kind": "source_quote", "quote": "18:00前"}},
                ],
            }],
            user,
            material,
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "十八時を過ぎていて有料です",
                    "direction": "over_deadline",
                    "sheet_line_ref": "S1",
                    "evidence": [{"kind": "source_quote", "quote": "18:00前可免费寄存行李"}],
                }],
                "critique_points": [],
            },
            sheet,
            user,
            material,
        )
        wrong_dir = check_exit_sentence("十九時なら無料で預けられますよ。", user + material, card, sheet)
        self.assertFalse(wrong_dir.passed)
        self.assertIn("card_mismatch", wrong_dir.reasons)

        right_dir = check_exit_sentence("十八時を過ぎているので無料ではありません、一件二十元かかりますよ。", user + material, card, sheet)
        self.assertTrue(right_dir.passed)

    def test_v2_exit_filters_verbatim_fallback_and_qualitative_facts(self):
        d09_src = "A组 19.2℃（稳态，漂移 ±0.1℃）；B组 21.8℃（第12分钟起持续抬升，漂移 +1.4℃）；C组 19.4℃（稳态，漂移 ±0.2℃）。"
        self.assertTrue(check_exit_sentence("Ｂ組は熱暴走の兆候が出ていて危険です。", d09_src).passed)
        self.assertTrue(check_exit_sentence("そんな皮算用は危なすぎますよ。", "方案乙最快1天出初版").passed)
        self.assertTrue(check_exit_sentence("残りのご飯で卵炒飯を作れば早いですよ。", "两颗蛋，昨晚的米饭").passed)
        self.assertFalse(check_exit_sentence("Ｂ組は漂移が大きすぎます。", d09_src).passed)
        self.assertFalse(check_exit_sentence("方案甲を复现するべきです。", "方案甲：复现稳妥").passed)
        self.assertFalse(check_exit_sentence("案甲は二日かかります。", "方案甲：耗时2天").passed)

        self.assertEqual(detect_number_unit_dump("Ｂ組だけ21.8度と高く、12分目からプラス1.4度も上がり続けています。"), ())
        self.assertTrue(detect_number_unit_dump("Ａ組は19.2度、Ｂ組は21.8度、Ｃ組は19.4度です。"))
        self.assertTrue(detect_number_unit_dump("0.2度、2.6度、12分、プラス1.4度です。"))

        self.assertTrue(detect_code_syntax_in_speech("Get-ChildItem -Path . -Filter *.md -File を使って絞ります。"))
        self.assertTrue(detect_code_syntax_in_speech("ゲットチャイルドアイテムで今日の分だけ抜きます。"))
        self.assertFalse(check_exit_sentence("Get-ChildItem -Filter *.md で一覧を出せますよ。", "列清单").passed)
        self.assertEqual(detect_code_syntax_in_speech("今日更新されたマークダウンファイルだけを絞り込みますよ。"), ())

        mat = "第一轮覆盖相同设备上的四次读数。\n第二轮应切换设备并交换观察者。"
        vb = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "user", "start_text": "第一轮覆盖", "end_text": "交换观察者。"}]},
            [],
            "帮我原样留底",
            mat,
        )
        self.assertTrue(vb.valid)
        self.assertEqual(vb.board, mat)

        tbl = build_verified_sheet(
            {
                "kind": "table",
                "columns": ["方案", "耗时", "算力开销"],
                "rows": [{"id": "R1", "cells": ["方案甲", "2天", "低"]}],
            },
            [],
            "对比方案",
            "方案甲：耗时2天、算力开销低。",
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [
                    {
                        "id": "F_UNIT",
                        "ja_phrase": "プランAは二日かかります",
                        "value": "2天",
                        "sheet_line_ref": "R1",
                        "evidence": [{"kind": "table_cell", "row_id": "R1", "column": "耗时"}],
                    },
                    {
                        "id": "F_QUAL",
                        "ja_phrase": "プランAは計算負荷が低いです",
                        "value": "低",
                        "sheet_line_ref": "R1",
                        "evidence": [{"kind": "table_cell", "row_id": "R1", "column": "算力开销"}],
                    },
                    {
                        "id": "F_FAKE_QUAL",
                        "ja_phrase": "根拠のない評価です",
                        "value": "极高",
                        "sheet_line_ref": "R1",
                        "evidence": [{"kind": "table_cell", "row_id": "R1", "column": "算力开销"}],
                    },
                ],
                "critique_points": [
                    {"id": "K1", "ja_point": "候補1：安定性優先の視点", "sheet_line_ref": "R1", "evidence": [{"kind": "source_quote", "quote": "耗时2天"}]},
                    {"id": "K2", "ja_point": "候補2：コスト面の視点", "sheet_line_ref": "R1", "evidence": [{"kind": "source_quote", "quote": "算力开销低"}]},
                ],
            },
            tbl,
            "对比方案",
            "方案甲：耗时2天、算力开销低。",
        )
        self.assertEqual([f["id"] for f in card.facts], ["F_UNIT", "F_QUAL"])
        self.assertEqual([d["id"] for d in card.dropped_entries], ["F_FAKE_QUAL"])
        self.assertEqual([k["id"] for k in card.critique_points], ["K1", "K2"])

        parsed_ref_before_punct = parse_speaker_sentences(
            "[EMO:intellectual] 同じ条件のばらつきしか見ていません[[REF:1]]。\n次を確認すべきです[[REF:2]]。"
        )
        self.assertEqual(len(parsed_ref_before_punct.sentences), 2)
        self.assertEqual(parsed_ref_before_punct.sentences[0].text, "同じ条件のばらつきしか見ていません。")
        self.assertEqual(parsed_ref_before_punct.sentences[0].requested_line, 1)
        self.assertEqual(parsed_ref_before_punct.sentences[1].text, "次を確認すべきです。")
        self.assertEqual(parsed_ref_before_punct.sentences[1].requested_line, 2)


class Pilot610PipelineAsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_environ(run_root=temp, candidate=temp / "data", backend_port=18610, frontend_port=18611)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.persona = "私はAmadeusの牧瀬紅莉栖。18歳の神経科学者。"
        self.tail = "【現在時刻】2026-12-04 (金) 19:00 UTC+09:00\n【口調維持】対等な「です・ます」敬体。"

    def _work_case(self) -> dict[str, str]:
        return {
            "id": "D09",
            "kind": "table",
            "user": "三组温控箱读数帮我理一下，看看哪组最可疑。",
            "material": "A组 19.2℃（稳态，漂移 ±0.1℃）；B组 21.8℃（第12分钟起持续抬升，漂移 +1.4℃）；C组 19.4℃（稳态，漂移 ±0.2℃）。",
            "rubric": "点出 B 组最可疑。",
            "source": "test",
        }

    def _chat_case(self) -> dict[str, str]:
        return {
            "id": "D01",
            "kind": "chat",
            "user": "刚下班赶上暴雨，浑身湿透了。",
            "material": "",
            "rubric": "自然关心。",
            "source": "test",
        }

    def _d09_workshop_json(self, *, inject_fakes: bool = False) -> str:
        facts = [
            {
                "id": "F_REAL",
                "ja_phrase": "Ｂ組は二十一・八度でプラス一・四度の継続上昇です",
                "value": "21.8",
                "unit": "℃",
                "sheet_line_ref": "R2",
                "evidence": [
                    {"kind": "table_cell", "row_id": "R2", "column": "读数"},
                    {"kind": "table_cell", "row_id": "R2", "column": "状态"},
                ],
            },
        ]
        critiques = [
            {
                "id": "K_REAL",
                "ja_point": "Ｂ組だけ第十二分から一方向に上がり続けているのが異常です",
                "sheet_line_ref": "R2",
                "evidence": [{"kind": "source_quote", "quote": "第12分钟起持续抬升"}],
            },
        ]
        if inject_fakes:
            facts.extend([
                {
                    "id": "F_FAKE_QUOTE",
                    "ja_phrase": "秘密の幻覚データ九十九度です",
                    "value": "99",
                    "unit": "℃",
                    "sheet_line_ref": "R2",
                    "evidence": [{"kind": "source_quote", "quote": "原文里根本没有的99度"}],
                },
                {
                    "id": "F_FAKE_LINE",
                    "ja_phrase": "幻の行番号テストです",
                    "sheet_line_ref": "R99",
                    "evidence": [{"kind": "source_quote", "quote": "A组 19.2℃"}],
                },
                {
                    "id": "F_FAKE_VAL",
                    "ja_phrase": "Ｂ組は五十度です",
                    "value": "50",
                    "unit": "℃",
                    "sheet_line_ref": "R2",
                    "evidence": [{"kind": "table_cell", "row_id": "R2", "column": "读数"}],
                },
                {
                    "id": "F_FAKE_YEN",
                    "ja_phrase": "Ｂ組は二十一・八円です",
                    "sheet_line_ref": "R2",
                    "evidence": [{"kind": "table_cell", "row_id": "R2", "column": "读数"}],
                },
            ])
            critiques.append({
                "id": "K_FAKE_UNGROUNDED",
                "ja_point": "根拠なしの空中ツッコミです",
                "sheet_line_ref": "R2",
                "evidence": [],
            })
        payload = {
            "sheet": {
                "kind": "table",
                "title": "温控箱读数表",
                "columns": ["组别", "读数", "状态"],
                "rows": [
                    {"id": "R1", "cells": ["A组", "19.2℃", "稳态 ±0.1℃"]},
                    {"id": "R2", "cells": ["B组", "21.8℃", "第12分钟起持续抬升 +1.4℃"]},
                    {"id": "R3", "cells": ["C组", "19.4℃", "稳态 ±0.2℃"]},
                ],
            },
            "computations": [],
            "decision_card": {
                "user_emotion": (
                    {"present": True, "quote": "原文没有的情绪台词", "ja_note": "怒っている"}
                    if inject_fakes
                    else {"present": False, "quote": "", "ja_note": ""}
                ),
                "facts": facts,
                "critique_points": critiques,
                "ja_glossary": [],
            },
        }
        return json.dumps(payload, ensure_ascii=False)

    async def test_live_commandcode_client_cancels_hung_stream_and_enforces_zdr_and_quota_stop(self):
        seen_headers: list[dict[str, str]] = []
        mode = {"step": "hang"}

        class _SlowStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                await asyncio.sleep(5.0)
                yield b"data: [DONE]\n"

        async def mock_handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(dict(request.headers))
            if mode["step"] == "hang":
                return httpx.Response(200, stream=_SlowStream())
            return httpx.Response(429, text='{"error":{"message":"quota exceeded"}}')

        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "usage.jsonl"
            guard = MultiHostNetworkGuard(("api.commandcode.ai",))
            client = LiveCommandCodeStreamClient(
                key="cc-test-secret",
                guard=guard,
                cap_cny=Decimal("55"),
                ledger=ledger,
                transport=httpx.MockTransport(mock_handler),
            )
            cancel_event = asyncio.Event()
            task = asyncio.create_task(
                client.stream(
                    [{"role": "user", "content": "hi"}],
                    128,
                    thinking="high",
                    cancel_event=cancel_event,
                )
            )
            await asyncio.sleep(0.03)
            cancel_event.set()
            outcome = await asyncio.wait_for(task, timeout=1.0)
            self.assertTrue(outcome.cancelled)
            self.assertTrue(outcome.usage_estimated)
            self.assertEqual(seen_headers[0].get("x-cmd-zdr"), "1")
            rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["state"] for r in rows], ["reserved", "aborted"])

            mode["step"] = "quota"
            with self.assertRaises(StopRun) as stopped:
                await client.stream([{"role": "user", "content": "hi"}], 128, thinking="disabled")
            self.assertIn("quota_or_rate_limit", str(stopped.exception))
            self.assertNotIn("cc-test-secret", str(stopped.exception))
            self.assertEqual(seen_headers[1].get("x-cmd-zdr"), "1")

    async def test_transient_connect_error_retries_without_duplicate_reservation(self):
        attempts = {"count": 0}

        async def flaky_handler(request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise httpx.ConnectError("transient handshake reset")
            body = (
                'data: {"choices":[{"delta":{"content":"{\\"route\\":\\"chat\\",\\"reason\\":\\"ok\\"}"}}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":8}}\n\n'
                "data: [DONE]\n\n"
            ).encode("utf-8")
            return httpx.Response(200, content=body)

        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "usage.jsonl"
            guard = MultiHostNetworkGuard(("api.commandcode.ai",))
            client = LiveCommandCodeStreamClient(
                key="cc-test-secret",
                guard=guard,
                cap_cny=Decimal("55"),
                ledger=ledger,
                transport=httpx.MockTransport(flaky_handler),
            )
            outcome = await client.stream([{"role": "user", "content": "hi"}], 128, thinking="disabled", json_output=True)
            self.assertEqual(attempts["count"], 2)
            self.assertEqual(outcome.finish, "stop")
            rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["state"] for r in rows], ["reserved", "settled"])
            self.assertEqual([r["call"] for r in rows], [1, 1])

    async def test_cancel_occurs_only_before_first_visible_char(self):
        workshop_json = self._d09_workshop_json()

        def fast_router_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"需理表"}',), initial_delay_s=0.01, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(chunks=(workshop_json,), initial_delay_s=0.01, cost_cny=0.003)
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(
                    chunks=("[EMO:intellectual] 一番疑わしいのはＢ組ですね。[[REF:6]]\n", "第十二分から上がり続けていますよ。[[REF:6]]"),
                    initial_delay_s=0.01,
                    chunk_delay_s=0.005,
                    cost_cny=0.004,
                )
            return ScriptedReply(
                chunks=("[EMO:neutral] ", "最初に表を見せてください。"),
                initial_delay_s=0.005,
                chunk_delay_s=0.08,
                cost_cny=0.01,
                aborted_cost_cny=0.002,
            )

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=fast_router_handler)
        clients = GroupClients("E3", client, client, client, client, client)
        guard = OutboundFieldGuard()
        res = await run_pilot_turn(
            self._work_case(),
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="【現在時刻】test",
            clients=clients,
            privacy_guard=guard,
        )
        self.assertEqual(res["routing_outcome"], "work_routed")
        self.assertTrue(res["chat_cancelled_before_first_char"])
        self.assertIsNone(res["chat_first_visible_ms"])
        self.assertIsNotNone(res["paper_slip_ms"])
        self.assertGreater(res["cost_breakdown"]["chat_aborted_cny"], 0)
        self.assertEqual(res["cost_breakdown"]["chat_completed_cny"], 0)
        self.assertIn("B组", res["board"])
        self.assertEqual(res["issues"], [])

        workshop_called = []

        def slow_router_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"太慢"}',), initial_delay_s=0.06, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                workshop_called.append(True)
                return ScriptedReply(chunks=(workshop_json,), cost_cny=0.003)
            return ScriptedReply(
                chunks=("[EMO:neutral] まずＢ組が怪しいですね。", "温度が上がっていますよ。"),
                initial_delay_s=0.005,
                chunk_delay_s=0.005,
                cost_cny=0.01,
            )

        slow_client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=slow_router_handler)
        slow_clients = GroupClients("E3", slow_client, slow_client, slow_client, slow_client, slow_client)
        late_res = await run_pilot_turn(
            self._work_case(),
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="【現在時刻】test",
            clients=slow_clients,
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(late_res["routing_outcome"], "late_miss")
        self.assertFalse(late_res["chat_cancelled_before_first_char"])
        self.assertIsNotNone(late_res["chat_first_visible_ms"])
        self.assertIsNone(late_res["paper_slip_ms"])
        self.assertEqual(workshop_called, [])
        self.assertIn("missing_board", late_res["issues"])
        self.assertEqual(late_res["board"], "")

    async def test_misrouted_chat_table_or_code_intercepted_before_publish_switches_to_work(self):
        workshop_json = self._d09_workshop_json()

        def fallback_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"chat","reason":"误判闲聊"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(chunks=(workshop_json,), initial_delay_s=0.01, cost_cny=0.003)
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(
                    chunks=("[EMO:intellectual] Ｂ組だけ温度が上がり続けていますね。[[REF:6]]",),
                    initial_delay_s=0.01,
                    cost_cny=0.003,
                )
            return ScriptedReply(
                chunks=("[EMO:neutral] | 组别 | 读数 |\n| --- | --- |\n| B组 | 21.8℃ |",),
                initial_delay_s=0.015,
                cost_cny=0.005,
                aborted_cost_cny=0.0025,
            )

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=fallback_handler)
        clients = GroupClients("E3", client, client, client, client, client)
        res = await run_pilot_turn(
            self._work_case(),
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="【現在時刻】test",
            clients=clients,
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(res["routing_outcome"], "chat_fallback_to_work")
        self.assertGreater(res["cost_breakdown"]["chat_fallback_discarded_cny"], 0)
        self.assertIn("B组", res["board"])
        self.assertEqual(res["issues"], [])
        self.assertTrue(contains_table_or_code("```python\nx=1\n```"))
        self.assertFalse(contains_table_or_code("今日は雨がひどいですね。"))

    async def test_fake_card_entry_never_reaches_speaker_and_verifier_runs_first(self):
        workshop_json = self._d09_workshop_json(inject_fakes=True)
        speaker_received_payloads: list[str] = []

        def handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"理表"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(chunks=(workshop_json,), initial_delay_s=0.005, cost_cny=0.003)
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                speaker_received_payloads.append(json.dumps(messages, ensure_ascii=False))
                return ScriptedReply(
                    chunks=("[EMO:intellectual] 最も疑わしいのはＢ組ですね。[[REF:6]]",),
                    initial_delay_s=0.005,
                    cost_cny=0.003,
                )
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い雑談。"), initial_delay_s=0.05, cost_cny=0.01)

        client = FakeStreamingClient(provider="commandcode", model="google/gemini-3.8-flash", handler=handler)
        clients = GroupClients("E1", client, client, client, client, client)
        res = await run_pilot_turn(
            self._work_case(),
            group="E1",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="【現在時刻】test",
            clients=clients,
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(len(speaker_received_payloads), 1)
        seen_by_speaker = speaker_received_payloads[0]
        for forbidden in (
            "F_FAKE_QUOTE", "秘密の幻覚データ", "F_FAKE_LINE", "幻の行番号テスト",
            "F_FAKE_VAL", "五十度", "F_FAKE_YEN", "二十一・八円",
            "K_FAKE_UNGROUNDED", "根拠なしの空中ツッコミ", "原文没有的情绪台词",
        ):
            self.assertNotIn(forbidden, seen_by_speaker)
        self.assertIn("F_REAL", seen_by_speaker)
        self.assertIn("K_REAL", seen_by_speaker)
        audit = res["decision_card_audit"]
        dropped_ids = {item["id"] for item in audit["dropped_entries"]}
        self.assertEqual(
            dropped_ids,
            {"user_emotion", "F_FAKE_QUOTE", "F_FAKE_LINE", "F_FAKE_VAL", "F_FAKE_YEN", "K_FAKE_UNGROUNDED"},
        )
        self.assertLessEqual(res["paper_slip_ms"], res["sheet_ready_ms"])
        self.assertLessEqual(res["sheet_ready_ms"], res["card_verified_ms"])
        self.assertLessEqual(res["card_verified_ms"], res["speaker_start_ms"])
        self.assertLessEqual(res["speaker_start_ms"], res["first_qualified_sentence_ms"])

    async def test_nonexistent_unpointable_and_unsupported_pointers_are_blocked(self):
        workshop_json = self._d09_workshop_json()

        def handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"理表"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(chunks=(workshop_json,), initial_delay_s=0.005, cost_cny=0.003)
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(
                    chunks=(
                        "[EMO:intellectual] Ｂ組だけ異常に上がっていますね。[[REF:6]]\n"
                        "存在しない行を指すテストです。[[REF:999]]\n"
                        "区切り線を指すテストです。[[REF:4]]\n"
                        "Ｂ組の温度上昇を真っ先に疑うべきです。[[REF:5]]",
                    ),
                    initial_delay_s=0.005,
                    cost_cny=0.003,
                )
            return ScriptedReply(chunks=("[EMO:neutral] ", "雑談。"), initial_delay_s=0.05, cost_cny=0.01)

        client = FakeStreamingClient(provider="commandcode", model="google/gemini-3.8-flash", handler=handler)
        clients = GroupClients("E1", client, client, client, client, client)
        res = await run_pilot_turn(
            self._work_case(),
            group="E1",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="【現在時刻】test",
            clients=clients,
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(res["pointers"], [{"sentence_index": 0, "line": 6}])
        self.assertEqual(res["emitted_pointer_error_count"], 0)
        self.assertEqual(res["blocked_pointer_count"], 3)
        reasons = [item["reason"] for item in res["pointer_audit"] if not item["valid"]]
        self.assertEqual(reasons, ["pointer_nonexistent", "pointer_unpointable", "pointer_unsupported_entity"])
        self.assertNotIn("[[REF", res["speech"])
        self.assertNotIn("[[REF", res["tts_input"])

    async def test_exit_repair_and_drop_update_first_qualified_sentence_timing(self):
        workshop_json = self._d09_workshop_json()

        def repair_ok_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"理表"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(chunks=(workshop_json,), initial_delay_s=0.005, cost_cny=0.003)
            if sys0 == EXIT_REPAIR_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({"text": "Ｂ組だけ温度が上がり続けていますね。"}, ensure_ascii=False),),
                    initial_delay_s=0.04,
                    cost_cny=0.001,
                )
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(
                    chunks=("[EMO:intellectual] Ｂ組は全然达标していませんね。[[REF:6]]\n", "先に確認すべきですよ。[[REF:6]]"),
                    initial_delay_s=0.005,
                    chunk_delay_s=0.002,
                    cost_cny=0.003,
                )
            return ScriptedReply(chunks=("[EMO:neutral] ", "雑談。"), initial_delay_s=0.06, cost_cny=0.01)

        client_a = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=repair_ok_handler)
        res_a = await run_pilot_turn(
            self._work_case(),
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="【現在時刻】test",
            clients=GroupClients("E3", client_a, client_a, client_a, client_a, client_a),
            privacy_guard=OutboundFieldGuard(),
        )
        speaker_call_a = next(c for c in res_a["raw_calls"] if c["role"] == "speaker")
        repair_call_a = next(c for c in res_a["raw_calls"] if c["role"] == "exit_repair")
        self.assertNotIn("达标", res_a["speech"])
        self.assertIn("上がり続けていますね", res_a["speech"])
        self.assertGreaterEqual(res_a["first_qualified_sentence_ms"], repair_call_a["t_end_ms"] - 1.0)
        self.assertGreater(res_a["first_qualified_sentence_ms"], speaker_call_a["t_first_token_ms"] + 30.0)

        def repair_fail_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == EXIT_REPAIR_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({"text": "やっぱり达标していないです。"}, ensure_ascii=False),),
                    initial_delay_s=0.01,
                    cost_cny=0.001,
                )
            return repair_ok_handler(messages, opts)

        client_b = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=repair_fail_handler)
        res_b = await run_pilot_turn(
            self._work_case(),
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="【現在時刻】test",
            clients=GroupClients("E3", client_b, client_b, client_b, client_b, client_b),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertNotIn("达标", res_b["speech"])
        self.assertEqual(res_b["speech"], "先に確認すべきですよ。")
        self.assertEqual(res_b["exit_audit"][0]["action"], "dropped")
        self.assertEqual(res_b["exit_audit"][1]["action"], "pass")

    async def test_e2_cross_provider_privacy_and_field_whitelist(self):
        guard = OutboundFieldGuard()
        with self.assertRaises(PrivacyViolationError):
            guard.validate_and_log(
                group="E2",
                case_id="D09",
                identity="self",
                sample=1,
                kind="table",
                provider="deepseek",
                model="deepseek-flash",
                role="workshop",
                fields={"workshop_instruction": "ok", "user_text": "u", "history": ["secret"]},
            )
        with self.assertRaises(PrivacyViolationError):
            guard.validate_and_log(
                group="E2",
                case_id="D09",
                identity="self",
                sample=1,
                kind="table",
                provider="deepseek",
                model="deepseek-flash",
                role="workshop",
                fields={"workshop_instruction": "ok", "user_text": "SECRET_MEMORY_TOKEN"},
                forbidden_substrings=("SECRET_MEMORY_TOKEN",),
            )
        self.assertEqual(guard.summarize()["violations"], 2)

        cases = [self._chat_case(), self._work_case()]
        e2_clients = build_offline_clients("E2", cases)
        e2_guard = OutboundFieldGuard()
        runtime = await product.init()
        rows = await run_group(
            runtime,
            group="E2",
            cases=cases,
            samples=1,
            clients=e2_clients,
            privacy_guard=e2_guard,
        )
        self.assertEqual(len(rows), 4)
        priv = e2_guard.summarize(group="E2")
        self.assertEqual(priv["violations"], 0)
        self.assertTrue(priv["router_speaker_same_provider"])
        self.assertEqual(priv["chat_kind_workshop_calls"], 0)
        self.assertEqual(priv["fields_by_provider_role"]["deepseek:workshop"], ["material", "user_text", "workshop_instruction"])
        self.assertIn("commandcode:router", priv["calls_by_provider_role"])
        self.assertIn("commandcode:speaker", priv["calls_by_provider_role"])
        self.assertNotIn("deepseek:router", priv["calls_by_provider_role"])
        self.assertNotIn("deepseek:chat", priv["calls_by_provider_role"])


class Pilot610DenominatorsExportAndScoringTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_environ(run_root=self.temp, candidate=self.temp / "data", backend_port=18610, frontend_port=18611)
        self.enterContext(patch.dict(os.environ, env, clear=True))

    async def test_external_cases_denominator_96_exports_and_cases_json_untouched(self):
        cases_json = EVALS_DIR / "cases.json"
        before_sha = hashlib.sha256(cases_json.read_bytes()).hexdigest()

        holdout_path = self.temp / "holdout-h.json"
        holdout_path.write_text(json.dumps(_synthetic_holdout_cases(), ensure_ascii=False), encoding="utf-8")

        self.assertEqual(len(TUNING_CASE_IDS), 8)
        self.assertEqual(len(BLIND_D_CASE_IDS), 16)
        self.assertIn("D15", BLIND_D_CASE_IDS)
        self.assertEqual(set(TUNING_CASE_IDS) & set(BLIND_D_CASE_IDS), set())
        self.assertEqual(set(TUNING_CASE_IDS) | set(BLIND_D_CASE_IDS), {f"D{i:02}" for i in range(1, 25)})
        self.assertEqual(len(BLIND_CASE_IDS), 24)

        loaded_v02 = run_v02.load([holdout_path])
        self.assertEqual(len(loaded_v02["dual"]), 32)
        self.assertEqual(hashlib.sha256(cases_json.read_bytes()).hexdigest(), before_sha)

        all_cases = load_dual_cases([holdout_path])
        blind_cases = select_cases(all_cases, split="blind")
        self.assertEqual(len(blind_cases), 24)
        self.assertEqual(sum(c["kind"] == "chat" for c in blind_cases), 9)
        self.assertEqual(sum(c["kind"] != "chat" for c in blind_cases), 15)

        runtime = await product.init()
        guard = OutboundFieldGuard()
        base_by_identity = {}
        for ident in ("self", "okabe"):
            compiled = await product.messages_for(runtime, ident, [{"role": "user", "content": blind_cases[0]["user"]}])
            base_by_identity[ident] = (
                compiled[0]["content"],
                compiled[-1]["content"],
                product.clock_from_messages(compiled),
            )
        compiled_cache: dict[tuple[str, str], tuple[str, str, str]] = {
            (case["id"], ident): base_by_identity[ident]
            for case in blind_cases
            for ident in ("self", "okabe")
        }
        all_rows: list[dict] = []
        for group in ("B0", "E1", "E2", "E3", "B0d"):
            g_rows = await run_group(
                runtime,
                group=group,
                cases=blind_cases,
                samples=2,
                clients=build_offline_clients(group, blind_cases, delay_scale=0.0),
                privacy_guard=guard,
                compiled_cache=compiled_cache,
            )
            denom = verify_blind_denominator(g_rows, expected_samples=2)
            self.assertTrue(denom["complete"], denom)
            self.assertEqual((denom["total"], denom["chat"], denom["work"], denom["self"], denom["okabe"]), (96, 36, 60, 48, 48))
            all_rows.extend(g_rows)

        local_dir = self.temp / "local-run"
        evidence_dir = self.temp / "evidence-out"
        exp = export_blind_review_packs(all_rows, local_dir, evidence_dir=evidence_dir, seed=42)
        self.assertEqual(exp["total_exported"], 384)
        self.assertEqual(exp["pack_count"], 24)
        self.assertEqual(exp["excluded_groups"], ["B0d"])
        self.assertTrue((local_dir / "review-key.json").is_file())
        self.assertFalse((evidence_dir / "review-key.json").exists())
        for pack_name in exp["packs"]:
            pack = json.loads((evidence_dir / pack_name).read_text(encoding="utf-8"))
            self.assertEqual(len(pack["samples"]), 16)
            self.assertEqual(len({s["identity"] for s in pack["samples"]}), 1)

        pick = export_u_blind_pick_packs(all_rows, local_dir, evidence_dir=evidence_dir, seed=42)
        self.assertEqual(pick["item_count"], 12)
        speech_only = json.loads(Path(pick["speech_only_path"]).read_text(encoding="utf-8"))
        with_board = json.loads(Path(pick["with_board_path"]).read_text(encoding="utf-8"))
        self.assertEqual(len(speech_only["items"]), 12)
        self.assertEqual(len(with_board["items"]), 12)
        for item in speech_only["items"]:
            self.assertIn(item["case"], U_BLIND_PICK_CASE_IDS)
            for opt in item["options"].values():
                self.assertNotIn("board", opt)
        for item in with_board["items"]:
            for opt in item["options"].values():
                self.assertIn("board", opt)

        judgments = {}
        for idx, row in enumerate(all_rows):
            flat = (row["group"] == "B0" and row["kind"] != "chat" and idx % 2 == 0)
            judgments[(row["group"], row["case"], row["identity"], row["sample"])] = {
                "checks": {
                    "independent_speech": True,
                    "clean_speech": True,
                    "appropriate_board": True,
                    "persona": True,
                },
                "flat_task_reply": flat,
                "reason": "合格",
            }
        priv_by_group = {g: guard.summarize(group=g) for g in ("B0", "E1", "E2", "E3", "B0d")}
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries=priv_by_group)
        self.assertTrue(scored["groups"]["E1"]["all_quality_gates_passed"], scored["groups"]["E1"]["gates"])
        self.assertTrue(scored["groups"]["E2"]["all_quality_gates_passed"], scored["groups"]["E2"]["gates"])
        self.assertTrue(scored["e2_cross_provider_privacy"]["all_passed"])
        self.assertTrue(scored["direct_parallel_check_e3_vs_b0d"]["all_passed"], scored["direct_parallel_check_e3_vs_b0d"])
        self.assertTrue(scored["architecture_established"])

        work_e1 = [r for r in all_rows if r["group"] == "E1" and r["kind"] != "chat"][:13]
        for row in work_e1:
            judgments[(row["group"], row["case"], row["identity"], row["sample"])]["flat_task_reply"] = True
        scored_flat_fail = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries=priv_by_group)
        self.assertFalse(scored_flat_fail["groups"]["E1"]["gates"]["flat_task_reply"])

        sample_e2 = next(r for r in all_rows if r["group"] == "E2" and r["kind"] != "chat")
        judgments[(sample_e2["group"], sample_e2["case"], sample_e2["identity"], sample_e2["sample"])] = {
            "checks": {"independent_speech": True, "clean_speech": False, "appropriate_board": True, "persona": True},
            "clean_speech_category": "recite_or_num_calc",
            "flat_task_reply": False,
            "reason": "逐条念表报账",
        }
        scored_recite_fail = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries=priv_by_group)
        self.assertFalse(scored_recite_fail["groups"]["E2"]["gates"]["clean_speech_recite_num_calc"])
        self.assertFalse(scored_recite_fail["architecture_established"])

        self.assertEqual(hashlib.sha256(cases_json.read_bytes()).hexdigest(), before_sha)

    def test_cli_live_freeze_cap_and_multihost_guard_and_ledger(self):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "E1", "--split", "blind", "--output", str(self.temp / "out")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("冻结前不许在盲测集实跑", err.getvalue())

        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "E1", "--gemini-cap-cny", "55.01", "--output", str(self.temp / "out")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("55", err.getvalue())

        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "E3", "--deepseek-cap-cny", "5.01", "--output", str(self.temp / "out")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("5", err.getvalue())

        ledger = self.temp / "usage.jsonl"
        ledger.write_text(
            "\n".join([
                json.dumps({"call": 1, "state": "reserved", "reserved_cny": "0.10"}),
                json.dumps({"call": 1, "state": "settled", "charged_cny_estimate": "0.03"}),
                json.dumps({"call": 2, "state": "reserved", "reserved_cny": "0.10"}),
                json.dumps({"call": 2, "state": "aborted", "aborted_cost_estimate_cny": "0.015"}),
                json.dumps({"call": 3, "state": "reserved", "reserved_cny": "0.05"}),
                json.dumps({"call": 3, "state": "failed", "error": "HTTP 500"}),
            ]) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(pilot610_ledger_total(ledger), Decimal("0.095"))

        guard = MultiHostNetworkGuard(("api.commandcode.ai", "api.deepseek.com"))
        token = guard._addresses.set(set())
        try:
            guard.audit("socket.getaddrinfo", ("api.commandcode.ai", 443))
            guard.audit("socket.getaddrinfo", (b"api.commandcode.ai", 443))
            guard.audit("socket.getaddrinfo", ("api.deepseek.com", 443))
            with self.assertRaises(PermissionError):
                guard.audit("socket.getaddrinfo", ("evil.example", 443))
            with self.assertRaises(PermissionError):
                guard.audit("socket.getaddrinfo", (b"evil.example", 443))
            with self.assertRaises(PermissionError):
                guard.audit("socket.getaddrinfo", ("api.deepseek.com", 80))
        finally:
            guard._addresses.reset(token)

        holdout_path = self.temp / "h.json"
        holdout_path.write_text(json.dumps(_synthetic_holdout_cases(), ensure_ascii=False), encoding="utf-8")
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            run_v02.main(["--mode", "offline", "--suite", "baseline", "--extra-cases", str(holdout_path)])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("--extra-cases", err.getvalue())

        cli_out = self.temp / "pilot-offline-out"
        proc = subprocess.run(
            [
                sys.executable,
                str(EVALS_DIR / "pilot610_runner.py"),
                "--mode", "offline",
                "--groups", "E1,E2,E3",
                "--split", "tuning",
                "--samples", "1",
                "--output", str(cli_out),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads((cli_out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["blocked_network"], [])
        self.assertEqual(summary["privacy"]["E2"]["violations"], 0)
        self.assertEqual(summary["privacy"]["E2"]["chat_kind_workshop_calls"], 0)


if __name__ == "__main__":
    unittest.main()
