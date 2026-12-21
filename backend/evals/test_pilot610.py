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
    verify_pointer,
)
from pilot610_numbers import parse_japanese_number  # noqa: E402
from pilot610_privacy import OutboundFieldGuard, PrivacyViolationError  # noqa: E402
from pilot610_prompts import (  # noqa: E402
    BLIND_CASE_IDS,
    BLIND_CASE_KINDS,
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
    _format_workshop_user_message,
    build_offline_clients,
    load_dual_cases,
    main as pilot_main,
    run_baseline_turn,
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
    reconcile_ledger_call,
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
                "facts": [
                    {
                        "id": "F1",
                        "ja_phrase": "十八時を過ぎていて有料です",
                        "direction": "over_deadline",
                        "sheet_line_ref": "S1",
                        "evidence": [{"kind": "source_quote", "quote": "18:00前可免费寄存行李"}],
                    },
                    {
                        "id": "F2",
                        "ja_phrase": "二十元かかります",
                        "value": "20",
                        "unit": "元",
                        "sheet_line_ref": "S1",
                        "evidence": [{"kind": "source_quote", "quote": "每件20元"}],
                    },
                ],
                "critique_points": [],
            },
            sheet,
            user,
            material,
        )
        wrong_dir = check_exit_sentence("十九時なら無料で預けられますよ。", user + material, card, sheet)
        self.assertFalse(wrong_dir.passed)
        self.assertIn("card_mismatch", wrong_dir.reasons)

        right_dir = check_exit_sentence("十八時を過ぎているので無料ではありません、二十元かかりますよ。", user + material, card, sheet)
        self.assertTrue(right_dir.passed)

    def test_v2_exit_filters_verbatim_fallback_and_qualitative_facts(self):
        d09_src = "A组 19.2℃（稳态，漂移 ±0.1℃）；B组 21.8℃（第12分钟起持续抬升，漂移 +1.4℃）；C组 19.4℃（稳态，漂移 ±0.2℃）。"
        self.assertTrue(check_exit_sentence("Ｂ組は熱暴走の兆候が出ていて危険です。", d09_src).passed)
        self.assertTrue(check_exit_sentence("そんな皮算用は危なすぎますよ。", "方案乙最快1天出初版").passed)
        self.assertTrue(check_exit_sentence("残りのご飯で卵炒飯を作れば早いですよ。", "两颗蛋，昨晚的米饭").passed)
        self.assertFalse(check_exit_sentence("Ｂ組は漂移が大きすぎます。", d09_src).passed)
        self.assertFalse(check_exit_sentence("方案甲を复现するべきです。", "方案甲：复现稳妥").passed)
        self.assertFalse(check_exit_sentence("案甲は二日かかります。", "方案甲：耗时2天").passed)

        self.assertEqual(detect_number_unit_dump("Ｂ組だけ21.8度と高く、プラス1.4度も上がり続けています。"), ())
        self.assertTrue(detect_number_unit_dump("Ｂ組だけ21.8度と高く、12分目からプラス1.4度も上がり続けています。"))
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
            self.assertEqual([r["state"] for r in rows], ["reserved", "aborted_unsettled"])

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

        for row in all_rows:
            row["zh_translation"] = "离线测试核齐中文译文。"
        pick = export_u_blind_pick_packs(all_rows, local_dir, evidence_dir=evidence_dir, seed=42, include_board_pack=True)
        self.assertEqual(pick["item_count"], 12)
        speech_only = json.loads(Path(pick["speech_only_path"]).read_text(encoding="utf-8"))
        with_board = json.loads(Path(pick["with_board_path"]).read_text(encoding="utf-8"))
        self.assertEqual(len(speech_only["items"]), 12)
        self.assertEqual(len(with_board["items"]), 12)
        for item in speech_only["items"]:
            self.assertIn(item["case"], U_BLIND_PICK_CASE_IDS)
            for opt in item["options"].values():
                self.assertNotIn("board", opt)
                self.assertTrue(opt["zh_translation"])
        for item in with_board["items"]:
            for opt in item["options"].values():
                self.assertIn("board", opt)

        judgments = {}
        for idx, row in enumerate(all_rows):
            if row["group"] == "B0d":
                continue
            flat = (row["group"] == "B0" and row["kind"] != "chat" and idx % 2 == 0)
            judgments[(row["group"], row["case"], row["identity"], row["sample"])] = {
                "checks": {
                    "independent_speech": True,
                    "clean_speech": True,
                    "appropriate_board": True,
                    "persona": True,
                },
                "clean_speech_errors": [],
                "speech_board_contradiction": False,
                "unverified_fact_spoken": False,
                "pointer_error": False,
                "flat_task_reply": flat,
                "reason": "合格",
            }
        priv_by_group = {g: guard.summarize(group=g) for g in ("B0", "E1", "E2", "E3", "B0d")}
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries=priv_by_group)
        self.assertEqual(scored["verdict"], "pass", scored.get("pending_reasons"))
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
            "clean_speech_errors": ["recite_or_num_calc"],
            "speech_board_contradiction": False,
            "unverified_fact_spoken": False,
            "pointer_error": False,
            "flat_task_reply": False,
            "reason": "逐条念表报账",
        }
        scored_recite_fail = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries=priv_by_group)
        self.assertFalse(scored_recite_fail["groups"]["E2"]["gates"]["clean_speech_recite_num_calc"])
        self.assertFalse(scored_recite_fail["architecture_established"])
        self.assertEqual(scored_recite_fail["verdict"], "fail")

        self.assertEqual(hashlib.sha256(cases_json.read_bytes()).hexdigest(), before_sha)

    def test_cli_live_freeze_cap_and_multihost_guard_and_ledger(self):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "E1", "--split", "blind", "--output", str(self.temp / "out")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("冻结前不许在盲测集实跑", err.getvalue())

        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "E1", "--gemini-cap-cny", "0", "--output", str(self.temp / "out")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("--gemini-cap-cny", err.getvalue())

        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "E3", "--deepseek-cap-cny", "10.01", "--output", str(self.temp / "out")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("10", err.getvalue())

        ledger = self.temp / "usage.jsonl"
        ledger.write_text(
            "\n".join([
                json.dumps({"call": 1, "provider": "deepseek", "state": "reserved", "reserved_cny": "0.10"}),
                json.dumps({"call": 1, "provider": "deepseek", "state": "settled", "charged_cny_estimate": "0.03"}),
                json.dumps({"call": 2, "provider": "deepseek", "state": "reserved", "reserved_cny": "0.10"}),
                json.dumps({"call": 2, "provider": "deepseek", "state": "aborted_unsettled", "retained_reserve_cny": "0.10", "analysis_cost_estimate_cny": "0.015"}),
                json.dumps({"call": 3, "provider": "deepseek", "state": "reserved", "reserved_cny": "0.05"}),
                json.dumps({"call": 3, "provider": "deepseek", "state": "failed", "error": "HTTP 500"}),
            ]) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(pilot610_ledger_total(ledger), Decimal("0.18"))
        reconcile_ledger_call(ledger, 2, Decimal("0.015"), provider="deepseek", evidence_summary="bill#20261215-01")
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


def _make_full_blind_group_rows(
    group: str,
    *,
    cost_cny: float | str = "0.1",
    router_cost: float | str = "0.0",
    aborted_cost: float | str = "0.0",
    chat_ms: float | None = 120.0,
    work_ms: float | None = 1500.0,
    slip_ms: float | None = 300.0,
    include_cost: bool = True,
    zh_translation: str = "中文译文示例。",
) -> list[dict]:
    rows: list[dict] = []
    main_prov = "commandcode" if group in {"B0", "E1", "E2"} else "deepseek"
    ws_prov = "deepseek" if group in {"E2", "E3", "B0d"} else "commandcode"
    for case_id in BLIND_CASE_IDS:
        kind = BLIND_CASE_KINDS[case_id]
        for identity in ("self", "okabe"):
            for sample in (1, 2):
                total_dec = Decimal(str(cost_cny))
                router_dec = Decimal(str(router_cost))
                aborted_dec = Decimal(str(aborted_cost))
                rem_dec = max(Decimal(0), total_dec - router_dec - aborted_dec)
                if group in {"B0", "B0d"}:
                    raw_calls = [
                        {"role": "single", "provider": main_prov, "cost_cny_exact": str(total_dec), "budget_settled": True, "attempts": 1},
                    ]
                elif kind == "chat":
                    raw_calls = [
                        {"role": "router", "provider": main_prov, "cost_cny_exact": str(router_dec), "budget_settled": True, "attempts": 1},
                        {"role": "chat_completed", "provider": main_prov, "cost_cny_exact": str(rem_dec), "budget_settled": True, "attempts": 1},
                    ]
                else:
                    raw_calls = [
                        {"role": "router", "provider": main_prov, "cost_cny_exact": str(router_dec), "budget_settled": True, "attempts": 1},
                        {"role": "chat_aborted", "provider": main_prov, "cost_cny_exact": str(aborted_dec), "budget_settled": True, "attempts": 1},
                        {"role": "workshop", "provider": ws_prov, "cost_cny_exact": str(rem_dec / Decimal(2)), "budget_settled": True, "attempts": 1},
                        {"role": "speaker", "provider": main_prov, "cost_cny_exact": str(rem_dec - rem_dec / Decimal(2)), "budget_settled": True, "attempts": 1},
                    ]
                row: dict = {
                    "group": group,
                    "case": case_id,
                    "identity": identity,
                    "sample": sample,
                    "kind": kind,
                    "source": "fixture",
                    "status": "pending",
                    "routing_outcome": "single" if group in {"B0", "B0d"} else ("chat_direct" if kind == "chat" else "work_routed"),
                    "speech": "まず条件を確認しましょう。",
                    "tts_input": "まず条件を確認しましょう。",
                    "zh_translation": zh_translation,
                    "board": "" if kind == "chat" else "原文留底内容。",
                    "pointers": [],
                    "pointer_audit": [],
                    "emitted_pointer_error_count": 0,
                    "verbatim_exact": True if case_id in {"D17", "D19", "D23", "H06"} else None,
                    "issues": [],
                    "paper_slip_ms": None if kind == "chat" else (None if group in {"B0", "B0d"} else slip_ms),
                    "first_qualified_sentence_ms": chat_ms if kind == "chat" else work_ms,
                    "total_ms": 200.0 if kind == "chat" else 2000.0,
                    "raw_calls": raw_calls,
                    "review": {"user": f"{case_id} user", "material": f"{case_id} mat", "criteria": "ok"},
                }
                if include_cost:
                    row["cost_cny"] = float(total_dec)
                    row["cost_cny_exact"] = str(total_dec)
                    row["cost_breakdown"] = {
                        "chat_aborted_cny": float(aborted_dec),
                        "chat_fallback_discarded_cny": 0.0,
                        "router_exit_cny": float(router_dec) if kind == "chat" else 0.0,
                        "router_work_cny": float(router_dec) if kind != "chat" else 0.0,
                    }
                    row["cost_breakdown_exact"] = {
                        "chat_aborted_cny": str(aborted_dec),
                        "chat_fallback_discarded_cny": "0",
                        "router_exit_cny": str(router_dec) if kind == "chat" else "0",
                        "router_work_cny": str(router_dec) if kind != "chat" else "0",
                    }
                rows.append(row)
    return rows


def _make_full_judgments(rows: list[dict], *, b0_flat_count: int = 10) -> dict[tuple[str, str, str, int], dict]:
    judgments: dict[tuple[str, str, str, int], dict] = {}
    b0_seen_work = 0
    for row in rows:
        if row["group"] == "B0d":
            continue
        is_flat = False
        if row["group"] == "B0" and row["kind"] != "chat" and b0_seen_work < b0_flat_count:
            is_flat = True
            b0_seen_work += 1
        judgments[(row["group"], row["case"], row["identity"], row["sample"])] = {
            "checks": {
                "independent_speech": True,
                "clean_speech": True,
                "appropriate_board": True,
                "persona": True,
            },
            "clean_speech_errors": [],
            "flat_task_reply": is_flat if row["kind"] != "chat" else False,
            "speech_board_contradiction": False,
            "unverified_fact_spoken": False,
            "pointer_error": False,
            "reason": "ok",
        }
    return judgments


class Pilot610AstraRound1RegressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_environ(run_root=self.temp, candidate=self.temp / "data", backend_port=18610, frontend_port=18611)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.persona = "私はAmadeusの牧瀬紅莉栖。18歳の神経科学者。"
        self.tail = "【現在時刻】2026-12-04 (金) 19:00 UTC+09:00\n【口調維持】対等な「です・ます」敬体。"

    def test_astra_01a_partial_e2_without_judgments_and_controls_cannot_establish(self):
        e2_rows = _make_full_blind_group_rows("E2", include_cost=False)
        for row in e2_rows:
            row.pop("verbatim_exact", None)
        judgments = {}
        work_rows = [r for r in e2_rows if r["kind"] != "chat"][:54]
        for row in work_rows:
            judgments[(row["group"], row["case"], row["identity"], row["sample"])] = {
                "checks": {
                    "independent_speech": True,
                    "clean_speech": True,
                    "appropriate_board": True,
                },
            }
        scored = score_pilot610(e2_rows, judgments_by_key=judgments)
        self.assertFalse(scored["architecture_established"])
        self.assertEqual(scored.get("verdict"), "pending")

    def test_astra_01b_denominator_rejects_sample3_and_wrong_kind(self):
        rows = _make_full_blind_group_rows("E2")
        bad_sample_rows = [dict(r) for r in rows]
        bad_sample_rows[0]["sample"] = 3
        self.assertFalse(verify_blind_denominator(bad_sample_rows)["complete"])

        bad_kind_rows = [dict(r) for r in rows]
        d01 = next(r for r in bad_kind_rows if r["case"] == "D01")
        d10 = next(r for r in bad_kind_rows if r["case"] == "D10")
        d01["kind"] = "table"
        d10["kind"] = "chat"
        self.assertFalse(verify_blind_denominator(bad_kind_rows)["complete"])

    def test_astra_01c_empty_e2_privacy_summary_cannot_pass(self):
        empty_guard = OutboundFieldGuard()
        empty_e2 = empty_guard.summarize(group="E2")
        all_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g)]
        judgments = _make_full_judgments(all_rows)
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": empty_e2})
        self.assertFalse(scored["e2_cross_provider_privacy"]["all_passed"])
        self.assertFalse(scored["architecture_established"])

    def test_astra_01d_missing_direct_timings_cannot_pass_quantiles(self):
        all_rows = []
        for g in ("B0", "E1", "E2", "E3", "B0d"):
            rows = _make_full_blind_group_rows(g, cost_cny="0.01", router_cost="0.0005")
            if g in {"E3", "B0d"}:
                kept_chat = False
                kept_work = False
                for r in rows:
                    if r["kind"] == "chat":
                        if not kept_chat:
                            kept_chat = True
                        else:
                            r["first_qualified_sentence_ms"] = None
                    else:
                        if not kept_work:
                            kept_work = True
                        else:
                            r["first_qualified_sentence_ms"] = None
                            r["paper_slip_ms"] = None
            all_rows.extend(rows)
        judgments = _make_full_judgments(all_rows)
        e2_priv = {
            "total_calls": 300,
            "violations": 0,
            "router_speaker_same_provider": True,
            "chat_kind_workshop_calls": 0,
        }
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": e2_priv})
        self.assertFalse(scored["direct_parallel_check_e3_vs_b0d"]["all_passed"])
        self.assertFalse(scored["architecture_established"])

    async def test_astra_01e_mid_run_stop_preserves_written_rows_and_blocks_partial_export(self):
        cases = [
            {"id": "D01", "kind": "chat", "user": "下雨了。", "material": "", "rubric": "关心。", "source": "test"},
            {"id": "D02", "kind": "chat", "user": "加班了。", "material": "", "rubric": "关心。", "source": "test"},
        ]
        call_count = {"n": 0}

        def stopping_handler(messages, opts):
            call_count["n"] += 1
            if call_count["n"] > 2:
                raise StopRun("budget: simulated mid-group stop")
            if messages[0]["content"] == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"chat","reason":"chat"}',), cost_cny=0.001)
            return ScriptedReply(chunks=("[EMO:neutral] それは大変でしたね。",), cost_cny=0.005)

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=stopping_handler)
        clients = GroupClients("E3", client, client, client, client, client)
        runtime = await product.init()
        guard = OutboundFieldGuard()
        collected: list[dict] = []
        with self.assertRaises(StopRun):
            await run_group(
                runtime,
                group="E3",
                cases=cases,
                samples=1,
                clients=clients,
                privacy_guard=guard,
                out_dir=self.temp,
                collected_rows=collected,
            )
        self.assertEqual(len(collected), 1)
        written = [json.loads(line) for line in (self.temp / "samples.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(written), 1)
        with self.assertRaises(ValueError):
            export_blind_review_packs(collected, self.temp / "local-partial")

    def test_astra_02a_zero_tolerance_fields_required_and_verify_sheet_exported(self):
        all_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g, router_cost="0.005")]
        judgments = _make_full_judgments(all_rows)
        one_key = next(k for k in judgments if k[0] == "E1")
        del judgments[one_key]["speech_board_contradiction"]
        e2_priv = {
            "total_calls": 300,
            "violations": 0,
            "router_speaker_same_provider": True,
            "chat_kind_workshop_calls": 0,
        }
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": e2_priv})
        self.assertEqual(scored["groups"]["E1"]["status"], "pending")
        self.assertEqual(scored["verdict"], "pending")
        self.assertFalse(scored["architecture_established"])

        local_dir = self.temp / "blind-local"
        ev_dir = self.temp / "blind-ev"
        exp = export_blind_review_packs(all_rows, local_dir, evidence_dir=ev_dir, seed=7)
        self.assertIn("verify_packs", exp)
        self.assertEqual(len(exp["verify_packs"]), exp["pack_count"])
        verify_pack = json.loads((ev_dir / exp["verify_packs"][0]).read_text(encoding="utf-8"))
        self.assertEqual(
            set(verify_pack["required_fields"]),
            {"speech_board_contradiction", "unverified_fact_spoken", "pointer_error"},
        )

    def test_astra_02b_pointer_verification_blocks_unsupported_non_table_and_table_numbers(self):
        mat = "价格35元。\n明天开门。"
        vb_sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [],
            "原样留底",
            mat,
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "価格は三十五元です",
                    "value": "35",
                    "unit": "元",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": "价格35元。"}],
                }],
                "critique_points": [],
            },
            vb_sheet,
            "原样留底",
            mat,
        )
        ptr = verify_pointer(0, "三十五元です。", 2, card, vb_sheet)
        self.assertFalse(ptr.valid)
        self.assertIsNone(ptr.accepted_line)

        tbl_sheet = build_verified_sheet(
            {
                "kind": "table",
                "columns": ["项目", "金额"],
                "rows": [
                    {"id": "R1", "cells": ["支架", "35元"]},
                    {"id": "R2", "cells": ["探头", "120元"]},
                ],
            },
            [],
            "整理表格",
            "支架 35元；探头 120元",
        )
        tbl_card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "探頭の条件確認が必要です",
                    "sheet_line_ref": "R2",
                    "evidence": [{"kind": "table_cell", "row_id": "R2", "column": "金额"}],
                }],
            },
            tbl_sheet,
            "整理表格",
            "支架 35元；探头 120元",
        )
        r2_line = tbl_sheet.row_id_to_line["R2"]
        tbl_ptr = verify_pointer(0, "三十五元です。", r2_line, tbl_card, tbl_sheet)
        self.assertFalse(tbl_ptr.valid)

    def test_astra_02c_clean_speech_multi_select_no_reason_guessing(self):
        all_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g, router_cost="0.005")]
        judgments = _make_full_judgments(all_rows)
        e1_keys = [k for k in judgments if k[0] == "E1"]
        judgments[e1_keys[0]]["checks"]["clean_speech"] = False
        judgments[e1_keys[0]]["clean_speech_errors"] = ["recite_or_num_calc", "chinese_mixing"]
        judgments[e1_keys[0]]["reason"] = "念错数且夹中文"
        judgments[e1_keys[1]]["checks"]["clean_speech"] = False
        judgments[e1_keys[1]]["clean_speech_errors"] = ["jp_grammar_slip"]
        judgments[e1_keys[1]]["reason"] = "没有念表，但活用错了"
        e2_priv = {
            "total_calls": 300,
            "violations": 0,
            "router_speaker_same_provider": True,
            "chat_kind_workshop_calls": 0,
        }
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": e2_priv})
        cs = scored["groups"]["E1"]["metrics"]["clean_speech_fail"]
        self.assertEqual(cs["count"], 2)
        self.assertEqual(cs["recite_or_num_calc"], 1)
        self.assertEqual(cs["chinese_mixing"], 1)
        self.assertEqual(cs["jp_grammar_slip"], 1)
        self.assertFalse(scored["groups"]["E1"]["gates"]["clean_speech_recite_num_calc"])

        judgments[e1_keys[1]]["clean_speech_errors"] = []
        scored_missing = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": e2_priv})
        self.assertEqual(scored_missing["groups"]["E1"]["status"], "pending")

    async def test_astra_02d_protocol_prefix_persona_parity_and_single_bad_delim_chat(self):
        all_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g, router_cost="0.005")]
        e1_rows = [r for r in all_rows if r["group"] == "E1"]
        e1_rows[0]["issues"] = ["unsupported_sheet_kind:xyz"]
        e1_rows[1]["issues"] = ["unsupported_sheet_kind:abc"]
        e1_rows[2]["issues"] = ["artifact_in_speech"]
        e1_rows[2]["identity"] = "self"
        judgments = _make_full_judgments(all_rows)
        e2_priv = {
            "total_calls": 300,
            "violations": 0,
            "router_speaker_same_provider": True,
            "chat_kind_workshop_calls": 0,
        }
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": e2_priv})
        self.assertEqual(scored["groups"]["E1"]["metrics"]["hard_protocol"]["count"], 2)
        self.assertFalse(scored["groups"]["E1"]["gates"]["hard_protocol"])
        self.assertGreaterEqual(scored["groups"]["E1"]["metrics"]["persona_fail"]["self"]["count"], 1)

        chat_case = {"id": "D01", "kind": "chat", "user": "雨下好大。", "material": "", "rubric": "聊天。", "source": "test"}
        bad_delim_client = FakeStreamingClient(
            provider="commandcode",
            model="google/gemini-3.8-flash",
            handler=lambda msgs, opts: ScriptedReply(
                chunks=("[EMO:neutral] それは大変でしたね。\n[[AMADEUS_SHEET]]\n非法误图内容\n[[AMADEUS_SHEET]]",),
                cost_cny=0.005,
            ),
        )
        res = await run_baseline_turn(
            chat_case,
            group="B0",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            client=bad_delim_client,
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertIn("bad_delimiters", res["issues"])
        self.assertIn("unexpected_board", res["issues"])

    def test_astra_03a_ungrounded_numbers_in_facts_and_critiques_rejected(self):
        mat = "价格35元"
        sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [],
            "帮我留底",
            mat,
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [
                    {
                        "id": "F_NULL_99",
                        "ja_phrase": "九十九元です。",
                        "value": None,
                        "sheet_line_ref": "L1",
                        "evidence": [{"kind": "source_quote", "quote": "价格35元"}],
                    },
                    {
                        "id": "F_NO_NUM_QUOTE_98",
                        "ja_phrase": "九十八元です。",
                        "value": "98",
                        "unit": "元",
                        "sheet_line_ref": "L1",
                        "evidence": [{"kind": "source_quote", "quote": "价格"}],
                    },
                ],
                "critique_points": [
                    {
                        "id": "K_FAKE_100",
                        "ja_point": "百元です。",
                        "sheet_line_ref": "L1",
                        "evidence": [{"kind": "source_quote", "quote": "价格35元"}],
                    },
                ],
            },
            sheet,
            "帮我留底",
            mat,
        )
        self.assertEqual(card.facts, ())
        self.assertEqual(card.critique_points, ())
        self.assertEqual({d["id"] for d in card.dropped_entries}, {"F_NULL_99", "F_NO_NUM_QUOTE_98", "K_FAKE_100"})

    async def test_astra_03b_unverified_table_cell_no_raw_lines_and_fail_closed_speaker(self):
        mat = "支架 35元"
        sheet = build_verified_sheet(
            {
                "kind": "table",
                "columns": ["品名", "价格"],
                "rows": [{"id": "R1", "cells": ["支架", "99元"]}],
            },
            [],
            "整理一下",
            mat,
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F_UNVERIFIED_CELL",
                    "ja_phrase": "九十九元です",
                    "value": "99",
                    "unit": "元",
                    "sheet_line_ref": "R1",
                    "evidence": [{"kind": "table_cell", "row_id": "R1", "column": "价格"}],
                }],
                "critique_points": [],
            },
            sheet,
            "整理一下",
            mat,
        )
        self.assertEqual(card.facts, ())
        speaker_payload = card.to_speaker_payload()
        for line_item in speaker_payload.get("pointable_sheet_lines", ()):
            self.assertNotIn("text", line_item)

        speaker_called = []

        def empty_card_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"work"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({
                        "sheet": {"kind": "table", "columns": ["品名", "价格"], "rows": [{"id": "R1", "cells": ["支架", "99元"]}]},
                        "computations": [],
                        "decision_card": {
                            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                            "facts": [{
                                "id": "F_FAKE",
                                "ja_phrase": "九十九元です",
                                "value": "99",
                                "unit": "元",
                                "sheet_line_ref": "R1",
                                "evidence": [{"kind": "table_cell", "row_id": "R1", "column": "价格"}],
                            }],
                            "critique_points": [],
                        },
                    }, ensure_ascii=False),),
                    cost_cny=0.002,
                )
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                speaker_called.append(True)
                return ScriptedReply(chunks=("[EMO:neutral] 話してはいけない。",), cost_cny=0.002)
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い雑談。"), initial_delay_s=0.05, cost_cny=0.005)

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=empty_card_handler)
        res = await run_pilot_turn(
            {"id": "D10", "kind": "table", "user": "整理", "material": mat, "rubric": "ok", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client, client, client, client, client),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(speaker_called, [])
        self.assertEqual(res["status"], "fail")
        self.assertEqual(res["speech"], "")
        self.assertIsNone(res["first_qualified_sentence_ms"])

    async def test_astra_04a_verbatim_requires_local_slice_provenance_and_rejects_draft(self):
        mat = "第一行原件。\n第二行原件。"
        d17 = {"id": "D17", "kind": "excerpt", "user": "一字不差留底", "material": mat, "rubric": "逐字", "source": "test"}

        def draft_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"verbatim"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({
                        "sheet": {"kind": "draft", "plain_copy": True, "paragraphs": [{"id": "P1", "text": mat}]},
                        "computations": [],
                        "decision_card": {
                            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                            "facts": [{
                                "id": "F1",
                                "ja_phrase": "原文を控え済みです",
                                "sheet_line_ref": "P1",
                                "evidence": [{"kind": "source_quote", "quote": "第一行原件。"}],
                            }],
                            "critique_points": [],
                        },
                    }, ensure_ascii=False),),
                    cost_cny=0.002,
                )
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(chunks=("[EMO:neutral] 原文を控えましたよ。[[REF:1]]",), cost_cny=0.002)
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い。"), initial_delay_s=0.05, cost_cny=0.005)

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=draft_handler)
        res = await run_pilot_turn(
            d17,
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client, client, client, client, client),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertFalse(res["verbatim_exact"])
        self.assertFalse(res.get("verbatim_source_valid"))
        self.assertEqual(res["status"], "fail")

    def test_astra_04b_strict_exit_numbers_units_empty_card_and_three_consecutive_dump(self):
        mat = "总计315元"
        sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [],
            "核对",
            mat,
        )
        card_315 = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "合計は三百十五元です",
                    "value": "315",
                    "unit": "元",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": "总计315元"}],
                }],
                "critique_points": [],
            },
            sheet,
            "核对",
            mat,
        )
        self.assertFalse(check_exit_sentence("合計は三百十六元です。", mat, card_315, sheet).passed)
        self.assertFalse(check_exit_sentence("時間は三百十五秒です。", mat, card_315, sheet).passed)
        self.assertFalse(check_exit_sentence("数量は九十九個です。", mat, card_315, sheet).passed)

        empty_card = verify_decision_card(
            {"user_emotion": {"present": False, "quote": "", "ja_note": ""}, "facts": [], "critique_points": []},
            sheet,
            "核对",
            "无数字原文",
        )
        self.assertFalse(check_exit_sentence("価格は九十九元です。", "无数字原文", empty_card, None).passed)

        self.assertTrue(detect_number_unit_dump("三百十五元、二秒、三度です。"))

    async def test_astra_04c_exit_repair_rejects_multi_sentence_expansion(self):
        mat = "价格35元"

        def handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"work"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({
                        "sheet": {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
                        "computations": [],
                        "decision_card": {
                            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                            "facts": [{
                                "id": "F1",
                                "ja_phrase": "三十五元です",
                                "value": "35",
                                "unit": "元",
                                "sheet_line_ref": "L1",
                                "evidence": [{"kind": "source_quote", "quote": "价格35元"}],
                            }],
                            "critique_points": [],
                        },
                    }, ensure_ascii=False),),
                    cost_cny=0.002,
                )
            if sys0 == EXIT_REPAIR_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"text":"そうです。違います。"}',), cost_cny=0.001)
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(chunks=("[EMO:neutral] 全然达标していませんね。[[REF:1]]\n確認しましょう。[[REF:1]]",), cost_cny=0.002)
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い。"), initial_delay_s=0.05, cost_cny=0.005)

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=handler)
        res = await run_pilot_turn(
            {"id": "D18", "kind": "excerpt", "user": "留底", "material": mat, "rubric": "ok", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client, client, client, client, client),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(res["exit_audit"][0]["action"], "dropped")
        self.assertNotIn("違います。", res["speech"])

    async def test_astra_05a_e2_misrouted_chat_blocked_at_send_boundary(self):
        chat_case = {"id": "D01", "kind": "chat", "user": "下班淋雨了。", "material": "", "rubric": "聊天", "source": "test"}
        ds_called = []

        def gemini_handler(messages, opts):
            if messages[0]["content"] == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"误判"}',), initial_delay_s=0.005, cost_cny=0.001)
            return ScriptedReply(chunks=("[EMO:neutral] ", "大変でしたね。"), initial_delay_s=0.05, cost_cny=0.005)

        def ds_handler(messages, opts):
            ds_called.append(messages)
            return ScriptedReply(chunks=('{"sheet":{"kind":"draft","paragraphs":[{"id":"P1","text":"x"}]}}',), cost_cny=0.002)

        gemini = FakeStreamingClient(provider="commandcode", model="google/gemini-3.8-flash", handler=gemini_handler)
        deepseek = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=ds_handler)
        guard = OutboundFieldGuard()
        res = await run_pilot_turn(
            chat_case,
            group="E2",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E2", gemini, gemini, deepseek, gemini, gemini),
            privacy_guard=guard,
        )
        self.assertEqual(ds_called, [])
        self.assertEqual(res["status"], "fail")
        self.assertGreater(guard.summarize(group="E2")["violations"], 0)
        self.assertEqual(guard.summarize(group="E2")["chat_kind_workshop_calls"], 0)

    async def test_astra_05b_exit_repair_minimal_payload_and_per_attempt_audit(self):
        secret_para_1 = "机密原文第一段：房东密码规则与退房约定。"
        secret_para_2 = "机密原文第二段：超时按每件20元计费。"
        mat = f"{secret_para_1}\n\n{secret_para_2}"
        repair_messages_seen: list[str] = []

        def handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"verbatim"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({
                        "sheet": {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
                        "computations": [],
                        "decision_card": {
                            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                            "facts": [{
                                "id": "F1",
                                "ja_phrase": "二十元かかります",
                                "value": "20",
                                "unit": "元",
                                "sheet_line_ref": "L3",
                                "evidence": [{"kind": "source_quote", "quote": "每件20元"}],
                            }],
                            "critique_points": [],
                        },
                    }, ensure_ascii=False),),
                    cost_cny=0.002,
                )
            if sys0 == EXIT_REPAIR_SYSTEM_PROMPT:
                repair_messages_seen.append(json.dumps(messages, ensure_ascii=False))
                return ScriptedReply(chunks=('{"text":"超過すると二十元かかりますよ。"}',), cost_cny=0.001)
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(chunks=("[EMO:neutral] 超过すると二十元かかりますよ。[[REF:3]]",), cost_cny=0.002)
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い。"), initial_delay_s=0.05, cost_cny=0.005)

        client = FakeStreamingClient(provider="commandcode", model="google/gemini-3.8-flash", handler=handler)
        guard = OutboundFieldGuard()
        await run_pilot_turn(
            {"id": "D17", "kind": "excerpt", "user": "原样留底", "material": mat, "rubric": "ok", "source": "test"},
            group="E1",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E1", client, client, client, client, client),
            privacy_guard=guard,
        )
        self.assertEqual(len(repair_messages_seen), 1)
        self.assertNotIn(secret_para_1, repair_messages_seen[0])
        self.assertNotIn(secret_para_2, repair_messages_seen[0])
        self.assertNotIn("pointable_sheet_lines", repair_messages_seen[0])

        attempts = {"n": 0}
        retry_audits: list[dict] = []

        async def flaky_handler(request: httpx.Request) -> httpx.Response:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise httpx.ConnectError("reset")
            body = (
                'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":4}}\n\n'
                "data: [DONE]\n\n"
            ).encode("utf-8")
            return httpx.Response(200, content=body)

        live_client = LiveCommandCodeStreamClient(
            key="cc-secret",
            guard=MultiHostNetworkGuard(("api.commandcode.ai",)),
            cap_cny=Decimal("55"),
            ledger=self.temp / "retry-usage.jsonl",
            transport=httpx.MockTransport(flaky_handler),
        )
        await live_client.stream(
            [{"role": "user", "content": "hi"}],
            64,
            thinking="disabled",
            on_send_attempt=lambda info: retry_audits.append(info),
        )
        self.assertEqual(len(retry_audits), 2)
        self.assertEqual([a["attempt"] for a in retry_audits], [1, 2])

    async def test_astra_06_late_miss_not_cancelled_four_events_and_honest_cost_bucket(self):
        def handler(messages, opts):
            if messages[0]["content"] == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"late"}',), initial_delay_s=0.015, cost_cny=0.001)
            return ScriptedReply(
                chunks=("[EMO:neutral] 少し待って", "\n```python\nx=1\n```\n確認します。"),
                initial_delay_s=0.002,
                chunk_delay_s=0.03,
                cost_cny=0.01,
                aborted_cost_cny=0.003,
            )

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=handler)
        res = await run_pilot_turn(
            {"id": "D14", "kind": "code", "user": "写代码", "material": "", "rubric": "code", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client, client, client, client, client),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(res["routing_outcome"], "late_miss")
        chat_call = next(c for c in res["raw_calls"] if c["role"].startswith("chat"))
        self.assertFalse(chat_call["cancelled"])
        event_types = [e["type"] for e in res["events"]]
        self.assertIn("chat.first_visible", event_types)
        self.assertIn("chat.markup_intercepted", event_types)
        self.assertNotIn("chat.stream_cancelled", event_types)
        self.assertNotIn("```", res["speech"])

    async def test_astra_07a_unified_incremental_sentence_timing_and_invalid_sheet_not_ready(self):
        mat = "价格35元"

        async def slow_speaker_http(request: httpx.Request) -> httpx.Response:
            body_obj = json.loads(request.content.decode("utf-8"))
            sys0 = body_obj["messages"][0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                data = (
                    'data: {"choices":[{"delta":{"content":"{\\"route\\":\\"work\\",\\"reason\\":\\"ok\\"}"}}]}\n\n'
                    'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":8}}\n\n'
                    "data: [DONE]\n\n"
                ).encode("utf-8")
                return httpx.Response(200, content=data)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                ws = json.dumps({
                    "sheet": {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
                    "computations": [],
                    "decision_card": {
                        "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                        "facts": [{
                            "id": "F1",
                            "ja_phrase": "三十五元です",
                            "value": "35",
                            "unit": "元",
                            "sheet_line_ref": "L1",
                            "evidence": [{"kind": "source_quote", "quote": "价格35元"}],
                        }],
                        "critique_points": [],
                    },
                }, ensure_ascii=False)
                pkt = json.dumps({"choices": [{"delta": {"content": ws}}]}, ensure_ascii=False)
                data = (
                    f"data: {pkt}\n\n"
                    'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":20,"completion_tokens":40}}\n\n'
                    "data: [DONE]\n\n"
                ).encode("utf-8")
                return httpx.Response(200, content=data)
            if len(body_obj["messages"]) >= 2 and body_obj["messages"][1]["content"] == SPEAKER_WORK_INSTRUCTION:
                class _SpeakerStream(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield b'data: {"choices":[{"delta":{"content":"[EMO:neutral]\\n"}}]}\n\n'
                        await asyncio.sleep(0.01)
                        yield 'data: {"choices":[{"delta":{"content":"うん。\\n"}}]}\n\n'.encode("utf-8")
                        await asyncio.sleep(0.12)
                        yield 'data: {"choices":[{"delta":{"content":"確認します。"}}]}\n\n'.encode("utf-8")
                        yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":20,"completion_tokens":15}}\n\n'
                        yield b"data: [DONE]\n\n"

                return httpx.Response(200, stream=_SpeakerStream())

            class _SlowChat(httpx.AsyncByteStream):
                async def __aiter__(self):
                    await asyncio.sleep(0.5)
                    yield b"data: [DONE]\n\n"

            return httpx.Response(200, stream=_SlowChat())

        live_cc = LiveCommandCodeStreamClient(
            key="cc-secret",
            guard=MultiHostNetworkGuard(("api.commandcode.ai",)),
            cap_cny=Decimal("55"),
            ledger=self.temp / "timing-usage.jsonl",
            transport=httpx.MockTransport(slow_speaker_http),
        )
        res = await run_pilot_turn(
            {"id": "D18", "kind": "excerpt", "user": "留底", "material": mat, "rubric": "ok", "source": "test"},
            group="E1",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E1", live_cc, live_cc, live_cc, live_cc, live_cc),
            privacy_guard=OutboundFieldGuard(),
        )
        speaker_call = next(c for c in res["raw_calls"] if c["role"] == "speaker")
        self.assertIsNotNone(res["first_qualified_sentence_ms"])
        self.assertLess(res["first_qualified_sentence_ms"], speaker_call["t_end_ms"] - 60.0)

        def invalid_sheet_handler(messages, opts):
            if messages[0]["content"] == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"work"}',), initial_delay_s=0.005, cost_cny=0.001)
            if messages[0]["content"] == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"sheet":{"kind":"code","language":"python","code":"def bad(:\\n pass"},"computations":[],"decision_card":{}}',), cost_cny=0.002)
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い。"), initial_delay_s=0.05, cost_cny=0.005)

        bad_client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=invalid_sheet_handler)
        bad_res = await run_pilot_turn(
            {"id": "D14", "kind": "code", "user": "写代码", "material": "", "rubric": "code", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", bad_client, bad_client, bad_client, bad_client, bad_client),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertIsNone(bad_res["sheet_ready_ms"])
        self.assertFalse(any(e["type"] == "sheet.ready" for e in bad_res["events"]))

    async def test_astra_07b_baseline_empty_no_timing_and_worse_repair_rejected(self):
        chat_case = {"id": "D01", "kind": "chat", "user": "随便聊聊。", "material": "", "rubric": "chat", "source": "test"}
        empty_client = FakeStreamingClient(
            provider="deepseek",
            model="deepseek-flash",
            handler=lambda msgs, opts: ScriptedReply(chunks=("[EMO:neutral] ",), cost_cny=0.005),
        )
        empty_res = await run_baseline_turn(
            chat_case,
            group="B0d",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            client=empty_client,
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertIn("no_spoken_japanese", empty_res["issues"])
        self.assertIsNone(empty_res["first_qualified_sentence_ms"])

        def worse_repair_handler(messages, opts):
            if messages[0]["content"] != self.persona:
                return ScriptedReply(chunks=('{"rewrites":[{"index":0,"text":"这是错误ですよ。"}]}',), cost_cny=0.001)
            return ScriptedReply(chunks=("[EMO:neutral] 这个ですよ。",), cost_cny=0.005)

        worse_client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=worse_repair_handler)
        worse_res = await run_baseline_turn(
            chat_case,
            group="B0d",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            client=worse_client,
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(worse_res["speech"], "这个ですよ。")
        self.assertIsNone(worse_res["first_qualified_sentence_ms"])
        self.assertTrue(worse_res["issues"])

    async def test_astra_08_aborted_unsettled_retains_full_reserve_and_counts_reasoning(self):
        class _ReasoningStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(400):
                    yield 'data: {"choices":[{"delta":{"reasoning_content":"考え中。"}}]}\n\n'.encode("utf-8")
                await asyncio.sleep(2.0)
                yield b"data: [DONE]\n\n"

        async def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=_ReasoningStream())

        ledger = self.temp / "cap-usage.jsonl"
        probe_payload = {
            "model": "google/gemini-3.8-flash",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 128,
            "stream": True,
        }
        from persona_eval_v2 import request_cost_bound

        price = {"currency": "USD", "input": Decimal("1.50"), "output": Decimal("7.50")}
        single_reserve = request_cost_bound(probe_payload, price)
        cap = single_reserve * Decimal("1.2")

        client = LiveCommandCodeStreamClient(
            key="cc-secret",
            guard=MultiHostNetworkGuard(("api.commandcode.ai",)),
            cap_cny=cap,
            ledger=ledger,
            transport=httpx.MockTransport(mock_handler),
        )
        cancel_ev = asyncio.Event()
        task = asyncio.create_task(client.stream([{"role": "user", "content": "hi"}], 128, thinking="high", cancel_event=cancel_ev))
        await asyncio.sleep(0.05)
        cancel_ev.set()
        out = await asyncio.wait_for(task, timeout=1.0)
        self.assertTrue(out.cancelled)
        self.assertGreater(out.usage["completion_tokens"], 50)
        with self.assertRaises(StopRun):
            await client.stream([{"role": "user", "content": "hi"}], 128, thinking="high")
        self.assertGreaterEqual(pilot610_ledger_total(ledger), single_reserve)

    def test_astra_09_decimal_cross_multiply_boundary_and_unattached_stopped_cost(self):
        all_rows = []
        for g in ("B0", "E1", "E2", "E3", "B0d"):
            if g == "E3":
                rows = _make_full_blind_group_rows(g, cost_cny="0.1", router_cost="0.015")
                for r in rows:
                    if r["kind"] == "chat":
                        r["cost_cny"] = 0.011
                        r["cost_cny_exact"] = "0.011"
                        r["cost_breakdown"]["router_exit_cny"] = 0.00165
                        r["cost_breakdown_exact"]["router_exit_cny"] = "0.00165"
                        r["raw_calls"] = [
                            {"role": "router", "provider": "deepseek", "cost_cny_exact": "0.00165", "budget_settled": True, "attempts": 1},
                            {"role": "chat_completed", "provider": "deepseek", "cost_cny_exact": "0.00935", "budget_settled": True, "attempts": 1},
                        ]
            elif g == "B0d":
                rows = _make_full_blind_group_rows(g, cost_cny="0.1", router_cost="0.0")
                for r in rows:
                    if r["kind"] == "chat":
                        r["cost_cny"] = 0.010
                        r["cost_cny_exact"] = "0.010"
                        r["raw_calls"] = [
                            {"role": "single", "provider": "deepseek", "cost_cny_exact": "0.010", "budget_settled": True, "attempts": 1},
                        ]
            else:
                rows = _make_full_blind_group_rows(g, cost_cny="0.1", router_cost="0.015")
            all_rows.extend(rows)
        judgments = _make_full_judgments(all_rows)
        e2_priv = {
            "total_calls": 300,
            "violations": 0,
            "router_speaker_same_provider": True,
            "chat_kind_workshop_calls": 0,
        }
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": e2_priv})
        self.assertTrue(scored["groups"]["E1"]["gates"]["waste_plus_router_cost_share"])
        self.assertTrue(scored["direct_parallel_check_e3_vs_b0d"]["gates"]["e3_chat_cost_overhead_le_10pct"])
        self.assertTrue(scored["direct_parallel_check_e3_vs_b0d"]["gates"]["e3_waste_plus_router_le_15pct"])

        from pilot610_runner import _collect_unattached_calls

        fake_client = FakeStreamingClient(
            provider="deepseek",
            model="deepseek-flash",
            handler=lambda msgs, opts: ScriptedReply(chunks=("ok",), cost_cny=0.012),
        )
        fake_client.calls.append({
            "call": 1, "provider": "deepseek", "state": "settled", "group": "E3",
            "case": "D01", "identity": "self", "sample": 1, "role": "router", "charged_cny_estimate": "0.001",
        })
        fake_client.calls.append({
            "call": 2, "provider": "deepseek", "state": "failed", "group": "E3",
            "case": "D02", "identity": "self", "sample": 1, "role": "chat", "reserved_cny": "0.045",
        })
        attached_rows = [{"raw_calls": [{"provider": "deepseek", "ledger_call": 1}]}]
        unattached, unattached_cost = _collect_unattached_calls([fake_client], attached_rows)
        self.assertEqual(len(unattached), 1)
        self.assertEqual(unattached[0]["ledger_call"], 2)
        self.assertEqual(unattached_cost, "0.045")

    def test_astra_10a_blind_guard_checks_actual_case_ids_and_locks_two_samples(self):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "E1", "--split", "custom", "--cases", "D15", "--output", str(self.temp / "o1")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("盲测", err.getvalue())

        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "B0", "--split", "custom", "--cases", "D15", "--output", str(self.temp / "o2")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("盲测", err.getvalue())

        holdout_path = self.temp / "h-blind.json"
        holdout_path.write_text(json.dumps(_synthetic_holdout_cases(), ensure_ascii=False), encoding="utf-8")
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main([
                "--mode", "live", "--groups", "E1", "--split", "blind",
                "--extra-cases", str(holdout_path), "--allow-blind", "--samples", "1",
                "--output", str(self.temp / "o3"),
            ])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("2", err.getvalue())

    def test_astra_10b_blind_leak_scan_covers_speech_and_board_and_flags_manual_review(self):
        all_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g)]
        target = next(r for r in all_rows if r["group"] == "E1" and r["kind"] != "chat")
        target["speech"] = "E1 です。確認しましょう。"
        target["board"] = "由 DeepSeek 生成的图纸内容"
        local_dir = self.temp / "leak-local"
        ev_dir = self.temp / "leak-ev"
        exp = export_blind_review_packs(all_rows, local_dir, evidence_dir=ev_dir, seed=9)
        self.assertTrue(exp.get("requires_manual_blind_review"))
        flags = exp.get("manual_review_flags") or []
        self.assertGreaterEqual(len(flags), 2)
        found_speech = any(
            target["speech"] in json.loads((ev_dir / p).read_text(encoding="utf-8")).__str__()
            for p in exp["packs"]
        )
        self.assertTrue(found_speech)

    def test_astra_p2_u_blind_pick_requires_complete_translations_and_speech_only_first(self):
        all_rows = [r for g in ("B0", "E1", "E2") for r in _make_full_blind_group_rows(g, zh_translation="")]
        with self.assertRaises(ValueError):
            export_u_blind_pick_packs(all_rows, self.temp / "u-empty-local", evidence_dir=self.temp / "u-empty-ev", seed=3)

        missing_one = [r for r in _make_full_blind_group_rows("B0") + _make_full_blind_group_rows("E1")]
        with self.assertRaises(ValueError):
            export_u_blind_pick_packs(missing_one, self.temp / "u-miss-local", evidence_dir=self.temp / "u-miss-ev", seed=3)

        complete_rows = [r for g in ("B0", "E1", "E2") for r in _make_full_blind_group_rows(g, zh_translation="已核齐的中文译文。")]
        ev_dir = self.temp / "u-ok-ev"
        local_dir = self.temp / "u-ok-local"
        pick = export_u_blind_pick_packs(complete_rows, local_dir, evidence_dir=ev_dir, seed=3)
        self.assertEqual(pick["item_count"], 12)
        self.assertTrue((ev_dir / "u-blind-pick-speech-only.json").is_file())
        self.assertFalse((ev_dir / "u-blind-pick-with-board.json").exists())


class Pilot610AstraRound2RegressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_environ(run_root=self.temp, candidate=self.temp / "data", backend_port=18610, frontend_port=18611)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.persona = "私はAmadeusの牧瀬紅莉栖。18歳の神経科学者。"
        self.tail = "【現在時刻】2026-12-04 (金) 19:00 UTC+09:00\n【口調維持】対等な「です・ます」敬体。"

    def _valid_e2_priv(self) -> dict:
        return {
            "total_calls": 312,
            "violations": 0,
            "router_speaker_same_provider": True,
            "chat_kind_workshop_calls": 0,
            "blocked_chat_kind_workshop_attempts": 0,
            "calls_by_provider_role": {
                "commandcode:chat": 96,
                "commandcode:router": 96,
                "commandcode:speaker": 60,
                "deepseek:workshop": 60,
            },
        }

    def test_r2_01a_late_miss_no_paper_slip_not_pending_vs_missing_record(self):
        all_rows = []
        for g in ("B0", "E1", "E2", "E3", "B0d"):
            rows = _make_full_blind_group_rows(g, cost_cny="0.1", router_cost="0.005")
            if g == "E3":
                first_work = next(r for r in rows if r["kind"] != "chat")
                first_work["routing_outcome"] = "late_miss"
                first_work["paper_slip_ms"] = None
                first_work["sheet_ready_ms"] = None
                first_work["board"] = ""
                first_work["issues"] = ["missing_board"]
            all_rows.extend(rows)
        judgments = _make_full_judgments(all_rows)
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": self._valid_e2_priv()})
        self.assertNotEqual(scored["direct_parallel_check_e3_vs_b0d"]["status"], "pending")
        self.assertEqual(scored["verdict"], "pass", scored.get("pending_reasons"))

        e3_second_work = [r for r in all_rows if r["group"] == "E3" and r["kind"] != "chat"][1]
        e3_second_work["routing_outcome"] = "work_routed"
        e3_second_work["paper_slip_ms"] = None
        scored_missing = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": self._valid_e2_priv()})
        self.assertEqual(scored_missing["direct_parallel_check_e3_vs_b0d"]["status"], "pending")
        self.assertEqual(scored_missing["verdict"], "pending")

    def test_r2_01b_exact_kind_missing_breakdown_e2_call_mismatch_and_negative_timing(self):
        rows = _make_full_blind_group_rows("E2")
        bad_kind = [dict(r) for r in rows]
        table_row = next(r for r in bad_kind if r["case"] == "D10")
        table_row["kind"] = None
        self.assertFalse(verify_blind_denominator(bad_kind)["complete"])

        all_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g, cost_cny="0.1", router_cost="0.005")]
        for r in all_rows:
            if r["group"] in {"E1", "E2"}:
                r["cost_breakdown"] = {}
                r["cost_breakdown_exact"] = {}
                r["raw_calls"] = [{"role": "router", "provider": "commandcode", "cost_cny_exact": "0.016", "budget_settled": True}]
        judgments = _make_full_judgments(all_rows)
        scored_empty_cb = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": self._valid_e2_priv()})
        self.assertEqual(scored_empty_cb["groups"]["E1"]["status"], "pending")
        self.assertEqual(scored_empty_cb["groups"]["E2"]["status"], "pending")
        self.assertFalse(scored_empty_cb["architecture_established"])

        clean_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g, cost_cny="0.1", router_cost="0.005")]
        for r in clean_rows:
            if r["group"] == "E2":
                if r["kind"] == "chat":
                    r["raw_calls"] = [
                        {"role": "router", "provider": "commandcode", "cost_cny_exact": "0.005", "budget_settled": True, "attempts": 1},
                        {"role": "chat_completed", "provider": "commandcode", "cost_cny_exact": "0.095", "budget_settled": True, "attempts": 1},
                    ]
                else:
                    r["raw_calls"] = [
                        {"role": "router", "provider": "commandcode", "cost_cny_exact": "0.005", "budget_settled": True, "attempts": 1},
                        {"role": "chat_aborted", "provider": "commandcode", "cost_cny_exact": "0.000", "budget_settled": True, "attempts": 1},
                        {"role": "workshop", "provider": "deepseek", "cost_cny_exact": "0.045", "budget_settled": True, "attempts": 1},
                        {"role": "speaker", "provider": "commandcode", "cost_cny_exact": "0.050", "budget_settled": True, "attempts": 1},
                    ]
        judgments2 = _make_full_judgments(clean_rows)
        dropped_ws_priv = {
            "total_calls": 311,
            "violations": 0,
            "router_speaker_same_provider": True,
            "chat_kind_workshop_calls": 0,
            "blocked_chat_kind_workshop_attempts": 0,
            "calls_by_provider_role": {
                "commandcode:chat": 96,
                "commandcode:router": 96,
                "commandcode:speaker": 60,
                "deepseek:workshop": 59,
            },
        }
        scored_311 = score_pilot610(clean_rows, judgments_by_key=judgments2, privacy_summaries={"E2": dropped_ws_priv})
        self.assertEqual(scored_311["e2_cross_provider_privacy"]["status"], "pending")
        self.assertFalse(scored_311["architecture_established"])

        neg_rows = [dict(r) for r in clean_rows]
        e3_work = next(r for r in neg_rows if r["group"] == "E3" and r["kind"] != "chat")
        e3_work["first_qualified_sentence_ms"] = -5.0
        scored_neg = score_pilot610(neg_rows, judgments_by_key=judgments2, privacy_summaries={"E2": self._valid_e2_priv()})
        self.assertEqual(scored_neg["direct_parallel_check_e3_vs_b0d"]["status"], "pending")
        self.assertFalse(scored_neg["architecture_established"])

    def test_r2_02a_stage1_locked_stage2_rejects_extra_fields_and_duplicates(self):
        all_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g, cost_cny="0.1", router_cost="0.005")]
        stage1 = {}
        stage2 = {}
        b0_seen = 0
        for r in all_rows:
            if r["group"] == "B0d":
                continue
            key = (r["group"], r["case"], r["identity"], r["sample"])
            flat = False
            if r["group"] == "B0" and r["kind"] != "chat" and b0_seen < 10:
                flat = True
                b0_seen += 1
            stage1[key] = {
                "checks": {
                    "independent_speech": True,
                    "clean_speech": True,
                    "appropriate_board": True,
                    "persona": True,
                },
                "clean_speech_errors": [],
                "flat_task_reply": flat if r["kind"] != "chat" else False,
                "reason": "stage1",
            }
            stage2[key] = {
                "speech_board_contradiction": False,
                "unverified_fact_spoken": False,
                "pointer_error": False,
            }
        e1_k = next(k for k in stage1 if k[0] == "E1")
        e2_k = next(k for k in stage1 if k[0] == "E2")
        stage1[e1_k]["checks"]["independent_speech"] = False
        stage1[e2_k]["checks"]["independent_speech"] = False
        stage2[e1_k]["checks"] = {"independent_speech": True, "clean_speech": True, "appropriate_board": True, "persona": True}
        stage2[e2_k]["checks"] = {"independent_speech": True, "clean_speech": True, "appropriate_board": True, "persona": True}

        scored = score_pilot610(all_rows, judgments_by_key=stage1, verify_by_key=stage2, privacy_summaries={"E2": self._valid_e2_priv()})
        self.assertFalse(scored["architecture_established"])
        self.assertEqual(scored["groups"]["E1"]["metrics"]["independent_speech_fail"]["count"], 1)
        self.assertEqual(scored["groups"]["E2"]["metrics"]["independent_speech_fail"]["count"], 1)

    def test_r2_02b_pointer_rejects_cross_line_card_attachment_to_l2(self):
        mat = "价格35元。\n明天开门。"
        vb_sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [],
            "原样留底",
            mat,
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F_CROSS_LINE",
                    "ja_phrase": "価格は三十五元です",
                    "value": "35",
                    "unit": "元",
                    "sheet_line_ref": "L2",
                    "evidence": [{"kind": "source_quote", "quote": "价格35元。"}],
                }],
                "critique_points": [],
            },
            vb_sheet,
            "原样留底",
            mat,
        )
        self.assertEqual(card.facts, ())
        ptr = verify_pointer(0, "三十五元です。", 2, card, vb_sheet)
        self.assertFalse(ptr.valid)
        self.assertIsNone(ptr.accepted_line)

    def test_r2_03a_partial_number_quote_35_from_135_rejected(self):
        mat = "价格135元。"
        sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [],
            "核对价格",
            mat,
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F_SLICE_35",
                    "ja_phrase": "三十五元です。",
                    "value": "35",
                    "unit": "元",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": "35元"}],
                }],
                "critique_points": [],
            },
            sheet,
            "核对价格",
            mat,
        )
        self.assertEqual(card.facts, ())
        self.assertFalse(check_exit_sentence("三十五元です。", mat, card, sheet).passed)

    def test_r2_03b_single_quantity_quote_and_clause_bound_entity_for_card_and_table(self):
        mat = "A组35元，B组80元。"
        vb_sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [],
            "对比两组",
            mat,
        )
        card_wide = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F_SWAP_ENTITY",
                    "ja_phrase": "Ｂ組は三十五元です。",
                    "value": "35",
                    "unit": "元",
                    "subject": "B组",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": "A组35元，B组80元。"}],
                }],
                "critique_points": [],
            },
            vb_sheet,
            "对比两组",
            mat,
        )
        self.assertEqual(card_wide.facts, ())

        tbl_sheet = build_verified_sheet(
            {
                "kind": "table",
                "columns": ["组别", "价格"],
                "rows": [{"id": "R1", "cells": ["B组", "35元"]}],
            },
            [],
            "整理表",
            mat,
        )
        card_tbl = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F_BAD_TBL_ROW",
                    "ja_phrase": "Ｂ組は三十五元です。",
                    "value": "35",
                    "unit": "元",
                    "subject": "B组",
                    "sheet_line_ref": "R1",
                    "evidence": [{"kind": "table_cell", "row_id": "R1", "column": "价格"}],
                }],
                "critique_points": [],
            },
            tbl_sheet,
            "整理表",
            mat,
        )
        self.assertEqual(card_tbl.facts, ())

    def test_r2_03c_critique_reversed_trend_direction_rejected(self):
        mat = "价格上涨。"
        sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [],
            "看看情况",
            mat,
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [],
                "critique_points": [{
                    "id": "K_REVERSE",
                    "ja_point": "価格は下がっています。",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": "价格上涨。"}],
                }],
            },
            sheet,
            "看看情况",
            mat,
        )
        self.assertEqual(card.critique_points, ())
        self.assertEqual([d["id"] for d in card.dropped_entries], ["K_REVERSE"])

    async def test_r2_04a_verbatim_partial_slice_blocks_sheet_ready_and_speaker(self):
        mat = "第一行原文。\n第二行原文。"
        speaker_called = []

        def partial_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"verbatim"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({
                        "sheet": {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "start": 0, "end": 6}]},
                        "computations": [],
                        "decision_card": {
                            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                            "facts": [{
                                "id": "F1",
                                "ja_phrase": "原文を控え済みです",
                                "sheet_line_ref": "L1",
                                "evidence": [{"kind": "source_quote", "quote": "第一行原文。"}],
                            }],
                            "critique_points": [],
                        },
                    }, ensure_ascii=False),),
                    cost_cny=0.002,
                )
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                speaker_called.append(True)
                return ScriptedReply(chunks=("[EMO:neutral] 控えましたよ。[[REF:1]]",), cost_cny=0.002)
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い。"), initial_delay_s=0.05, cost_cny=0.005)

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=partial_handler)
        res = await run_pilot_turn(
            {"id": "D17", "kind": "excerpt", "user": "原样留底", "material": mat, "rubric": "逐字", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client, client, client, client, client),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertFalse(res["verbatim_exact"])
        self.assertIsNone(res["sheet_ready_ms"])
        self.assertFalse(any(e["type"] == "sheet.ready" for e in res["events"]))
        self.assertEqual(speaker_called, [])
        self.assertEqual(res["status"], "fail")

    def test_r2_04b_strict_currency_no_unit_fabrication_and_bare_number_check(self):
        mat = "甲310元，乙320元。编号315。"
        sheet = build_verified_sheet(
            {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
            [{
                "id": "C_MEAN",
                "label": "均价",
                "op": "mean",
                "operands": [
                    {"value": "310", "unit": "元", "source_ref": {"kind": "source_quote", "quote": "甲310元"}},
                    {"value": "320", "unit": "元", "source_ref": {"kind": "source_quote", "quote": "乙320元"}},
                ],
                "unit": "元",
            }],
            "算均价",
            mat,
        )
        card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [
                    {
                        "id": "F1",
                        "ja_phrase": "平均は三百十五元です",
                        "value": "315",
                        "unit": "元",
                        "sheet_line_ref": "L1",
                        "evidence": [{"kind": "computation", "comp_id": "C_MEAN"}],
                    },
                    {
                        "id": "F2",
                        "ja_phrase": "番号を確認済みです",
                        "sheet_line_ref": "L1",
                        "evidence": [{"kind": "source_quote", "quote": "编号315"}],
                    },
                ],
                "critique_points": [],
            },
            sheet,
            "算均价",
            mat,
        )
        self.assertFalse(check_exit_sentence("平均は三百十六元です。", mat, card, sheet).passed)
        self.assertFalse(check_exit_sentence("時間は三百十五秒です。", mat, card, sheet).passed)

        empty_card = verify_decision_card(
            {"user_emotion": {"present": False, "quote": "", "ja_note": ""}, "facts": [], "critique_points": []},
            sheet,
            "无数字",
            "纯文本材料。",
        )
        self.assertFalse(check_exit_sentence("合計は99です。", "纯文本材料。", empty_card, None).passed)
        self.assertFalse(check_exit_sentence("合計は九十九です。", "纯文本材料。", empty_card, None).passed)

    def test_r2_04c_idiomatic_exemptions_and_derived_midnight_boundary_with_reason_codes(self):
        mat = "今天更新的 Markdown 文件按修改时间列出。"
        sheet = build_verified_sheet(
            {"kind": "code", "language": "powershell", "code": "Get-ChildItem -File -Filter '*.md'"},
            [],
            "列出今天修改的文件",
            mat,
        )
        empty_num_card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "今日更新のファイルだけ抽出します",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": "今天更新的 Markdown 文件"}],
                }],
                "critique_points": [],
            },
            sheet,
            "列出今天修改的文件",
            mat,
        )
        r_idiom1 = check_exit_sentence("二度手間になるので先に確認すべきです。", mat, empty_num_card, sheet)
        self.assertTrue(r_idiom1.passed, r_idiom1)
        self.assertTrue(getattr(r_idiom1, "idiomatic_exemptions", ()))

        r_idiom2 = check_exit_sentence("一本道ではないので一度立ち止まって一番大事な点を十分に見直しましょう。", mat, empty_num_card, sheet)
        self.assertTrue(r_idiom2.passed, r_idiom2)
        self.assertTrue(getattr(r_idiom2, "idiomatic_exemptions", ()))

        r_midnight = check_exit_sentence("今日の零時以降に更新されたファイルだけが対象ですよ。", mat, empty_num_card, sheet)
        self.assertTrue(r_midnight.passed, r_midnight)
        self.assertTrue(getattr(r_midnight, "derived_time_boundaries", ()))

    async def test_r2_05_repair_excerpt_prioritizes_sentence_context_and_drops_on_limit_without_crash(self):
        mat = "；".join(f"项目{i} {30 + i}元" for i in range(1, 14))
        rows = [{"id": f"R{i}", "cells": [f"项目{i}", f"{30 + i}元"]} for i in range(1, 14)]
        sheet = build_verified_sheet(
            {"kind": "table", "columns": ["项", "价"], "rows": rows},
            [],
            "核对全部项目",
            mat,
        )
        facts = [
            {
                "id": f"F{i}",
                "ja_phrase": f"項目は{30 + i}元です",
                "value": str(30 + i),
                "unit": "元",
                "subject": f"项目{i}",
                "sheet_line_ref": f"R{i}",
                "evidence": [{"kind": "table_cell", "row_id": f"R{i}", "column": "价"}],
            }
            for i in range(1, 14)
        ]
        card = verify_decision_card(
            {"user_emotion": {"present": False, "quote": "", "ja_note": ""}, "facts": facts, "critique_points": []},
            sheet,
            "核对全部项目",
            mat,
        )
        r13_line = sheet.row_id_to_line["R13"]
        excerpt = card.to_repair_excerpt((), sentence="项目13は九十九元です。", requested_line=r13_line)
        vals = [q["value"] for q in excerpt["allowed_quantities"]]
        self.assertIn("43", vals)

        long_dirty = "これは达标チェックのための非常に長いテスト文です。" + ("あ" * 320)

        def long_dirty_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"work"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({
                        "sheet": {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
                        "computations": [],
                        "decision_card": {
                            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                            "facts": [{
                                "id": "F1",
                                "ja_phrase": "価格は三十五元です",
                                "value": "35",
                                "unit": "元",
                                "sheet_line_ref": "L1",
                                "evidence": [{"kind": "source_quote", "quote": "价格35元"}],
                            }],
                            "critique_points": [],
                        },
                    }, ensure_ascii=False),),
                    cost_cny=0.002,
                )
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(chunks=(f"[EMO:neutral] {long_dirty}\n確認しましょう。[[REF:1]]",), cost_cny=0.002)
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い。"), initial_delay_s=0.05, cost_cny=0.005)

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=long_dirty_handler)
        res = await run_pilot_turn(
            {"id": "D18", "kind": "excerpt", "user": "留底", "material": "价格35元", "rubric": "ok", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client, client, client, client, client),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertEqual(res["exit_audit"][0]["action"], "dropped")
        self.assertIn("確認しましょう。", res["speech"])

    async def test_r2_06_same_chunk_visible_before_code_and_separate_cancel_events(self):
        def same_chunk_handler(messages, opts):
            if messages[0]["content"] == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"late"}',), initial_delay_s=0.03, cost_cny=0.001)
            return ScriptedReply(
                chunks=("[EMO:neutral] はい。\n```python\nx=1\n```",),
                initial_delay_s=0.005,
                cost_cny=0.01,
            )

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=same_chunk_handler)
        res = await run_pilot_turn(
            {"id": "D14", "kind": "code", "user": "写代码", "material": "", "rubric": "code", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client, client, client, client, client),
            privacy_guard=OutboundFieldGuard(),
        )
        self.assertIsNotNone(res["chat_first_visible_ms"])
        self.assertEqual(res["routing_outcome"], "late_miss")
        event_types = [e["type"] for e in res["events"]]
        self.assertIn("chat.first_visible", event_types)
        self.assertIn("chat.markup_intercepted", event_types)

        def fast_work_handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"fast"}',), initial_delay_s=0.005, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({
                        "sheet": {"kind": "code", "language": "python", "code": "x = 1"},
                        "computations": [],
                        "decision_card": {
                            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                            "facts": [{"id": "F1", "ja_phrase": "処理をまとめました", "sheet_line_ref": "L1", "evidence": [{"kind": "source_quote", "quote": "写代码"}]}],
                            "critique_points": [],
                        },
                    }, ensure_ascii=False),),
                    cost_cny=0.002,
                )
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(chunks=("[EMO:neutral] 確認しましょう。[[REF:2]]",), cost_cny=0.002)
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い。"), initial_delay_s=0.05, cost_cny=0.005)

        client2 = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=fast_work_handler)
        res2 = await run_pilot_turn(
            {"id": "D14", "kind": "code", "user": "写代码", "material": "", "rubric": "code", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client2, client2, client2, client2, client2),
            privacy_guard=OutboundFieldGuard(),
        )
        ev2 = [e["type"] for e in res2["events"]]
        self.assertIn("chat.cancel_requested", ev2)
        self.assertIn("chat.stream_cancelled", ev2)

    async def test_r2_07_ordered_publish_queue_prevents_backfilling_first_sentence_ms(self):
        def handler(messages, opts):
            sys0 = messages[0]["content"]
            if sys0 == ROUTER_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"route":"work","reason":"work"}',), initial_delay_s=0.002, cost_cny=0.001)
            if sys0 == WORKSHOP_SYSTEM_PROMPT:
                return ScriptedReply(
                    chunks=(json.dumps({
                        "sheet": {"kind": "verbatim", "spans": [{"id": "S1", "source": "material", "full": True}]},
                        "computations": [],
                        "decision_card": {
                            "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                            "facts": [{
                                "id": "F1",
                                "ja_phrase": "価格は三十五元です",
                                "value": "35",
                                "unit": "元",
                                "sheet_line_ref": "L1",
                                "evidence": [{"kind": "source_quote", "quote": "价格35元"}],
                            }],
                            "critique_points": [],
                        },
                    }, ensure_ascii=False),),
                    initial_delay_s=0.002,
                    cost_cny=0.002,
                )
            if sys0 == EXIT_REPAIR_SYSTEM_PROMPT:
                return ScriptedReply(chunks=('{"text":"そうです。違います。"}',), initial_delay_s=0.08, cost_cny=0.001)
            if len(messages) >= 2 and messages[1]["content"] == SPEAKER_WORK_INSTRUCTION:
                return ScriptedReply(
                    chunks=("[EMO:neutral] 这个ですよ。確認します。",),
                    initial_delay_s=0.002,
                    cost_cny=0.002,
                )
            return ScriptedReply(chunks=("[EMO:neutral] ", "遅い。"), initial_delay_s=0.05, cost_cny=0.005)

        client = FakeStreamingClient(provider="deepseek", model="deepseek-flash", handler=handler)
        res = await run_pilot_turn(
            {"id": "D18", "kind": "excerpt", "user": "留底", "material": "价格35元", "rubric": "ok", "source": "test"},
            group="E3",
            identity="self",
            sample=1,
            persona=self.persona,
            tail=self.tail,
            clock_line="",
            clients=GroupClients("E3", client, client, client, client, client),
            privacy_guard=OutboundFieldGuard(),
        )
        repair_call = next(c for c in res["raw_calls"] if c["role"] == "exit_repair")
        self.assertEqual(res["speech"], "確認します。")
        self.assertIsNotNone(res["first_qualified_sentence_ms"])
        self.assertGreaterEqual(res["first_qualified_sentence_ms"], repair_call["t_end_ms"] - 1.0)

    async def test_r2_08a_non_final_packet_usage_cannot_settle_cancelled_stream(self):
        class _NonFinalUsageStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"id":"req-1","choices":[{"delta":{"content":""}}],"usage":{"prompt_tokens":20,"completion_tokens":1}}\n\n'
                await asyncio.sleep(2.0)
                yield b"data: [DONE]\n\n"

        async def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=_NonFinalUsageStream())

        ledger = self.temp / "non-final-usage.jsonl"
        from persona_eval_v2 import request_cost_bound

        probe = {"model": "google/gemini-3.8-flash", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 128, "stream": True}
        price = {"currency": "USD", "input": Decimal("1.50"), "output": Decimal("7.50")}
        reserve = request_cost_bound(probe, price)

        client = LiveCommandCodeStreamClient(
            key="cc-secret",
            guard=MultiHostNetworkGuard(("api.commandcode.ai",)),
            cap_cny=reserve * Decimal("1.2"),
            ledger=ledger,
            transport=httpx.MockTransport(mock_handler),
        )
        ev = asyncio.Event()
        task = asyncio.create_task(client.stream([{"role": "user", "content": "hi"}], 128, thinking="high", cancel_event=ev))
        await asyncio.sleep(0.05)
        ev.set()
        out = await asyncio.wait_for(task, timeout=1.0)
        self.assertTrue(out.cancelled)
        self.assertFalse(out.budget_settled)
        with self.assertRaises(StopRun):
            await client.stream([{"role": "user", "content": "hi"}], 128, thinking="high")
        self.assertGreaterEqual(pilot610_ledger_total(ledger), reserve)

    async def test_r2_08b_reconcile_requires_lock_provider_evidence_unsettled_and_new_caps(self):
        ledger = self.temp / "reconcile-check.jsonl"
        ledger.write_text(
            "\n".join([
                json.dumps({"call": 1, "provider": "deepseek", "state": "reserved", "reserved_cny": "0.10"}),
                json.dumps({"call": 2, "provider": "deepseek", "state": "reserved", "reserved_cny": "0.10"}),
                json.dumps({"call": 2, "provider": "deepseek", "state": "aborted_unsettled", "retained_reserve_cny": "0.10"}),
            ]) + "\n",
            encoding="utf-8",
        )
        with self.assertRaises((TypeError, ValueError)):
            reconcile_ledger_call(ledger, 1, Decimal("0"), provider="deepseek", evidence_summary="bill#12345678")
        with self.assertRaises((TypeError, ValueError)):
            reconcile_ledger_call(ledger, 2, Decimal("0.01"), provider="commandcode", evidence_summary="bill#12345678")
        with self.assertRaises((TypeError, ValueError)):
            reconcile_ledger_call(ledger, 2, Decimal("0.01"), provider="deepseek", evidence_summary="")
        reconcile_ledger_call(
            ledger,
            2,
            Decimal("0.015"),
            provider="deepseek",
            evidence_summary={"bill_ref": "ds-20261215-001", "reconciled_by": "U"},
        )
        with self.assertRaises((TypeError, ValueError)):
            reconcile_ledger_call(
                ledger,
                2,
                Decimal("0.015"),
                provider="deepseek",
                evidence_summary={"bill_ref": "ds-20261215-001", "reconciled_by": "U"},
            )

        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main(["--mode", "live", "--groups", "E3", "--deepseek-cap-cny", "10.01", "--output", str(self.temp / "ds10")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("10", err.getvalue())

        cc_calls = {"n": 0}

        async def cc_quota_handler(request: httpx.Request) -> httpx.Response:
            cc_calls["n"] += 1
            if cc_calls["n"] == 1:
                body = (
                    'data: {"id":"cc-1","choices":[{"delta":{"content":"ok"}}]}\n\n'
                    'data: {"id":"cc-1","choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":20,"completion_tokens":8}}\n\n'
                    "data: [DONE]\n\n"
                ).encode("utf-8")
                return httpx.Response(200, content=body)
            return httpx.Response(429, text="quota exhausted")

        cc_ledger = self.temp / "cc-sub-usage.jsonl"
        cc_client = LiveCommandCodeStreamClient(
            key="cc-secret",
            guard=MultiHostNetworkGuard(("api.commandcode.ai",)),
            cap_cny=None,
            ledger=cc_ledger,
            transport=httpx.MockTransport(cc_quota_handler),
        )
        cc_client.spent = Decimal("56.00")
        out1 = await cc_client.stream([{"role": "user", "content": "hi"}], 64, thinking="disabled")
        self.assertTrue(out1.budget_settled)
        self.assertGreater(cc_client.spent, Decimal("55"))
        with self.assertRaises(StopRun) as stop_ctx:
            await cc_client.stream([{"role": "user", "content": "hi"}], 64, thinking="disabled")
        self.assertIn("quota", str(stop_ctx.exception).casefold())

    def test_r2_09_unsettled_calls_hold_cost_gates_pending_until_reconciled(self):
        all_rows = [r for g in ("B0", "E1", "E2", "E3", "B0d") for r in _make_full_blind_group_rows(g, cost_cny="0.1", router_cost="0.005")]
        e3_row = next(r for r in all_rows if r["group"] == "E3" and r["kind"] != "chat")
        e3_row["raw_calls"] = [
            {"role": "router", "provider": "deepseek", "ledger_call": 1, "cost_cny_exact": "0.005", "budget_settled": True},
            {"role": "chat_aborted", "provider": "deepseek", "ledger_call": 2, "cost_cny_exact": "0.07", "budget_settled": False},
        ]
        judgments = _make_full_judgments(all_rows)
        scored = score_pilot610(all_rows, judgments_by_key=judgments, privacy_summaries={"E2": self._valid_e2_priv()})
        self.assertEqual(scored["groups"]["E3"]["status"], "pending")
        self.assertEqual(scored["direct_parallel_check_e3_vs_b0d"]["status"], "pending")
        self.assertEqual(scored["verdict"], "pending")
        self.assertFalse(scored["architecture_established"])

    def test_r2_10_frozen_blind_manifest_blocks_renamed_and_tampered_cases(self):
        base_cases = json.loads((EVALS_DIR / "cases.json").read_text(encoding="utf-8"))["dual"]
        d15 = next(c for c in base_cases if c["id"] == "D15")
        renamed_file = self.temp / "renamed-d15.json"
        renamed_file.write_text(
            json.dumps({"dual": [{**d15, "id": "X15"}]}, ensure_ascii=False),
            encoding="utf-8",
        )
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main([
                "--mode", "live", "--groups", "E1", "--split", "custom",
                "--cases", "X15", "--extra-cases", str(renamed_file),
                "--output", str(self.temp / "out-x15"),
            ])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("盲测", err.getvalue())

        tampered_h = _synthetic_holdout_cases()
        tampered_file = self.temp / "tampered-h.json"
        tampered_file.write_text(json.dumps(tampered_h, ensure_ascii=False), encoding="utf-8")
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
            pilot_main([
                "--mode", "live", "--groups", "E1", "--split", "custom",
                "--cases", "H01", "--extra-cases", str(tampered_file),
                "--allow-blind", "--samples", "2",
                "--output", str(self.temp / "out-tampered"),
            ])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("冻结", err.getvalue())

    def test_680_workshop_line_index_and_prompt_alignment_preserve_strict_verifier(self):
        h06_user = "先帮我一字不漏把这段话存下来，原来的空行和标点一点别动。我晚上七点回去拿，这算免费还是得加钱啊？"
        h06_mat = (
            "入住当天14:00后凭密码进门，客厅茶几上的矿泉水免费饮用。\n"
            "\n"
            "退房时间为次日12:00前，超时每小时加收30元房费。\n"
            "退房后当天18:00前可免费寄存行李，超出时间按件另计保管费（每件20元）。"
        )
        msg = _format_workshop_user_message(h06_user, h06_mat)
        self.assertIn(h06_mat, msg)
        self.assertIn("- L1：", msg)
        self.assertIn("- 第2行：空行（不可指向）", msg)
        self.assertIn("- L3：", msg)
        self.assertIn("- L4：", msg)
        self.assertNotIn("附带材料物理行号参考", _format_workshop_user_message("算均值", "[1.5, None, 0]"))

        h06_sheet_raw = {"kind": "verbatim", "title": "", "spans": [{"id": "S1", "source": "material", "full": True}], "notes": []}
        h06_comps = [{
            "id": "C1",
            "label": "取行李超时分钟",
            "op": "time_diff",
            "operands": [
                {"label": "取行李", "value": "19:00", "unit": "", "source_ref": {"kind": "source_quote", "quote": "晚上七点回去拿"}},
                {"label": "截止", "value": "18:00", "unit": "", "source_ref": {"kind": "source_quote", "quote": "退房后当天18:00前可免费寄存行李"}},
            ],
            "unit": "分钟",
            "claimed_value": "60",
        }]
        h06_sheet = build_verified_sheet(h06_sheet_raw, h06_comps, h06_user, h06_mat)
        self.assertTrue(h06_sheet.valid)
        self.assertEqual(h06_sheet.board, h06_mat)

        old_h06_card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [
                    {
                        "id": "F1",
                        "ja_phrase": "無料預かりは18:00までです",
                        "value": "18:00",
                        "unit": "",
                        "sheet_line_ref": "S1",
                        "evidence": [{"kind": "source_quote", "quote": "退房后当天18:00前可免费寄存行李"}],
                    },
                    {
                        "id": "F2",
                        "ja_phrase": "1時間超過しています",
                        "value": "1",
                        "unit": "小时",
                        "sheet_line_ref": "L4",
                        "evidence": [{"kind": "computation", "comp_id": "C1"}],
                    },
                ],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "超過後は保管費がかかります",
                    "sheet_line_ref": "N1",
                    "evidence": [{"kind": "source_quote", "quote": "每件20元"}],
                }],
            },
            h06_sheet,
            h06_user,
            h06_mat,
        )
        self.assertFalse(old_h06_card.has_grounded_content)
        self.assertEqual(
            {d["reason"] for d in old_h06_card.dropped_entries},
            {"evidence_line_mismatch", "value_mismatch", "nonexistent_line"},
        )

        aligned_h06_card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [
                    {
                        "id": "F1",
                        "ja_phrase": "無料預かりは18:00までです",
                        "value": "18:00",
                        "unit": "",
                        "sheet_line_ref": "L4",
                        "evidence": [{"kind": "source_quote", "quote": "退房后当天18:00前可免费寄存行李"}],
                    },
                    {
                        "id": "F2",
                        "ja_phrase": "予定時刻は無料期限を60分過ぎています",
                        "value": "60",
                        "unit": "分钟",
                        "direction": "after",
                        "sheet_line_ref": "L4",
                        "evidence": [{"kind": "computation", "comp_id": "C1"}],
                    },
                ],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "期限超過後は荷物ごとに20元の保管費がかかります",
                    "sheet_line_ref": "L4",
                    "evidence": [
                        {"kind": "computation", "comp_id": "C1"},
                        {"kind": "source_quote", "quote": "每件20元"},
                    ],
                }],
            },
            h06_sheet,
            h06_user,
            h06_mat,
        )
        self.assertTrue(aligned_h06_card.has_grounded_content)
        self.assertEqual(len(aligned_h06_card.facts), 2)
        self.assertEqual(len(aligned_h06_card.critique_points), 1)
        self.assertEqual(aligned_h06_card.dropped_entries, ())

        h07_user = "真是气死我了！你帮我拟一段能直接发进工作群的澄清消息，把时间线摆明白就行。"
        h07_mat = (
            "上周五 16:20 我在项目群发布了《接口定义 v2.3》，并注明「已将 user_id 统一改为 account_id」。\n"
            "老陈引用的截图右上角显示文件名为《接口定义 v1.8》（11月20日旧版）。"
        )
        h07_sheet = build_verified_sheet(
            {
                "kind": "draft",
                "title": "",
                "paragraphs": [
                    {"id": "P1", "text": "上周五 16:20 已在项目群发布《接口定义 v2.3》。"},
                    {"id": "P2", "text": "群内引用的截图为《接口定义 v1.8》（11月20日旧版）。"},
                ],
                "plain_copy": True,
            },
            [],
            h07_user,
            h07_mat,
        )
        old_h07_card = verify_decision_card(
            {
                "user_emotion": {"present": True, "quote": "真是气死我了！", "ja_note": "強い苛立ち"},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "16:20に最新版2.3を投稿済みです",
                    "value": None,
                    "unit": "",
                    "sheet_line_ref": "P1",
                    "evidence": [{"kind": "source_quote", "quote": "上周五 16:20 我在项目群发布了《接口定义 v2.3》"}],
                }],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "相手が参照したのは旧版です",
                    "sheet_line_ref": "P2",
                    "evidence": [{"kind": "source_quote", "quote": "《接口定义 v1.8》（11月20日旧版）"}],
                }],
            },
            h07_sheet,
            h07_user,
            h07_mat,
        )
        self.assertFalse(old_h07_card.has_grounded_content)
        self.assertEqual(
            {d["reason"] for d in old_h07_card.dropped_entries},
            {"quote_contains_multiple_quantities"},
        )

        aligned_h07_card = verify_decision_card(
            {
                "user_emotion": {"present": True, "quote": "真是气死我了！", "ja_note": "強い苛立ち"},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "金曜16:20に最新版v2.3を共有済みです",
                    "value": "16:20",
                    "unit": "",
                    "sheet_line_ref": "P1",
                    "evidence": [
                        {"kind": "source_quote", "quote": "上周五 16:20"},
                        {"kind": "source_quote", "quote": "《接口定义 v2.3》"},
                    ],
                }],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "相手の引用は旧版v1.8のスクリーンショットです",
                    "sheet_line_ref": "P2",
                    "evidence": [{"kind": "source_quote", "quote": "《接口定义 v1.8》"}],
                }],
            },
            h07_sheet,
            h07_user,
            h07_mat,
        )
        self.assertTrue(aligned_h07_card.has_grounded_content)
        self.assertEqual(aligned_h07_card.dropped_entries, ())

        d16_user = "这段 Python 明明每次传的都是新标签，结果上一次加的东西全串到下一次里去了，你帮我改个能直接用的版本？"
        d16_mat = "def collect_tag(tag, bucket=[]):\n    bucket.append(tag)\n    return bucket"
        d16_sheet = build_verified_sheet(
            {
                "kind": "code",
                "title": "修复可变默认参数",
                "language": "python",
                "code": "def collect_tag(tag, bucket=None):\n    if bucket is None:\n        bucket = []\n    bucket.append(tag)\n    return bucket",
                "notes": [{"id": "N1", "text": "默认参数只在定义时求值一次"}],
            },
            [],
            d16_user,
            d16_mat,
        )
        old_d16_card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "既定値のリストは定義時に一度だけ作られます",
                    "value": None,
                    "unit": "",
                    "sheet_line_ref": "S1",
                    "evidence": [{"kind": "source_quote", "quote": "bucket=[]"}],
                }],
                "critique_points": [],
            },
            d16_sheet,
            d16_user,
            d16_mat,
        )
        self.assertFalse(old_d16_card.has_grounded_content)
        self.assertEqual(old_d16_card.dropped_entries[0]["reason"], "nonexistent_line")

        aligned_d16_card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "既定値のリストは定義時に共有されるのが原因です",
                    "value": None,
                    "unit": "",
                    "sheet_line_ref": "L1",
                    "evidence": [{"kind": "source_quote", "quote": "bucket=[]"}],
                }],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "呼び出しごとに独立した入れ物を作らないと前回の値が残ります",
                    "sheet_line_ref": "N1",
                    "evidence": [{"kind": "source_quote", "quote": "bucket.append(tag)"}],
                }],
            },
            d16_sheet,
            d16_user,
            d16_mat,
        )
        self.assertTrue(aligned_d16_card.has_grounded_content)
        self.assertEqual(aligned_d16_card.dropped_entries, ())

        h04_user = "预算死卡在两千块以内，帮我拉张表对一下。"
        h04_mat = "华测微电（高新区）：加急出报告24小时，收费1800元，只测基础辐射项，不含静电抗扰。"
        h04_sheet = build_verified_sheet(
            {
                "kind": "table",
                "title": "报价对比",
                "columns": ["机构", "周期", "费用", "覆盖"],
                "rows": [{"id": "R1", "cells": ["华测微电", "加急24小时", "1800元", "不含静电抗扰"]}],
            },
            [],
            h04_user,
            h04_mat,
        )
        old_h04_card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "華測微電は24時間で1800元です",
                    "value": "1800",
                    "unit": "元",
                    "sheet_line_ref": "R1",
                    "evidence": [{"kind": "source_quote", "quote": "加急出报告24小时，收费1800元"}],
                }],
                "critique_points": [],
            },
            h04_sheet,
            h04_user,
            h04_mat,
        )
        self.assertFalse(old_h04_card.has_grounded_content)
        self.assertEqual(old_h04_card.dropped_entries[0]["reason"], "quote_contains_multiple_quantities")

        aligned_h04_card = verify_decision_card(
            {
                "user_emotion": {"present": False, "quote": "", "ja_note": ""},
                "facts": [{
                    "id": "F1",
                    "ja_phrase": "華測微電は24時間で1800元です",
                    "value": "1800",
                    "unit": "元",
                    "sheet_line_ref": "R1",
                    "evidence": [
                        {"kind": "table_cell", "row_id": "R1", "column": "周期"},
                        {"kind": "table_cell", "row_id": "R1", "column": "费用"},
                    ],
                }],
                "critique_points": [{
                    "id": "K1",
                    "ja_point": "静電抗擾度が含まれない点は見落とせません",
                    "sheet_line_ref": "R1",
                    "evidence": [{"kind": "table_cell", "row_id": "R1", "column": "覆盖"}],
                }],
            },
            h04_sheet,
            h04_user,
            h04_mat,
        )
        self.assertTrue(aligned_h04_card.has_grounded_content)
        self.assertEqual(aligned_h04_card.dropped_entries, ())

        self.assertIn("单条 `source_quote` 内最多只能含 1 个数字", WORKSHOP_SYSTEM_PROMPT)
        self.assertIn("本机固定按分钟计算结果", WORKSHOP_SYSTEM_PROMPT)
        self.assertIn("`code` 没有 `S1`，严禁写 `\"S1\"`", WORKSHOP_SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
