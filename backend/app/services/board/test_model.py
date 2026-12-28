"""Offline contract tests. No application startup or provider calls."""

import json
import unittest

from .model.facts import read_call, tool


def check(body, said, final=True):
    return read_call(json.dumps(body, ensure_ascii=False), said, final=final)


class ModelTests(unittest.TestCase):
    def test_prefix_never_publishes_an_answer(self):
        said = "21:33 散场，步行14分钟，末班是21:50，排十分钟队"
        call = json.dumps({"travel": {
            "event": "末班", "deadline": "21:50", "start": "21:33",
            "steps": [{"id": "q", "name": "排队", "duration": "十分钟"},
                      {"id": "w", "name": "步行", "duration": "14分钟", "after": ["q"]}],
        }}, ensure_ascii=False)
        previews = [read_call(call[:n], said, final=False) for n in range(len(call))]
        self.assertTrue(any(p and p.get("start") == 1293 for p in previews))
        self.assertFalse(any(p and p["steps"] for p in previews))
        self.assertIsNone(read_call(call[:-1], said, final=True))
        plan = read_call(call, said, final=True)
        self.assertEqual(plan["deadline"], 1310)
        self.assertEqual([s["minutes"] for s in plan["steps"]], [10, 14])

    def test_separate_airport_anchors(self):
        said = "十点起飞，提前两小时到，去机场一小时，先送猫来回半小时。"
        plan = check({"travel": {"event": "起飞", "deadline": "十点", "lead": "两小时",
                      "steps": [{"id": "cat", "name": "送猫", "duration": "半小时"},
                                {"id": "ride", "name": "去机场", "duration": "一小时", "after": ["cat"]}]}}, said)
        self.assertEqual((plan["deadline"], plan["lead"]), (600, 120))

    def test_unit_conversion_and_total(self):
        said = "限重 8 公斤，镜头 400 克，其他 5.6。合计 6 公斤"
        pack = {"limit": "8公斤", "total": "6公斤", "items": [
            {"name": "镜头", "id": "lens", "amount": "400克"},
            {"name": "其他", "id": "rest", "amount": "5.6"}]}
        self.assertEqual(check({"packing": pack}, said)["items"][0]["amount"], 400)
        for wrong in ("400毫升", "400", "4", "0.4公斤", "-400克", "400元"):
            pack["items"][0]["amount"] = wrong
            self.assertIsNone(check({"packing": {**pack, "total": ""}}, said + "，400毫升，400元"), wrong)
        self.assertIsNone(check({"packing": {"limit": "8公斤", "total": "6公斤",
                          "items": pack["items"][1:]}}, said))

    def test_unknown_precision_and_bad_calls(self):
        item = {"id": "a", "name": "a", "amount": None}
        pack = {"limit": "10元", "items": [item]}
        self.assertIsNone(check({"packing": pack}, "10元")["items"][0]["amount"])
        for value in ("0.001元", "0.5升", "1元", "0.3", "5元"):
            item["amount"] = value
            self.assertIsNone(check({"packing": pack}, "10元，0.001元，0.5升，11元，0.35元"), value)
        for bad in ('{"packing":1,"packing":{}}', '[]', 'null', '{"travel":[]}', 'x' * 17000):
            self.assertIsNone(read_call(bad, "10元", final=True))

    def test_schema_references(self):
        schema = tool()["function"]["parameters"]
        for key, attr in [("travel", "steps"), ("packing", "items")]:
            ref = schema["properties"][key]["properties"][attr]["items"]["$ref"]
            self.assertIn(ref.rsplit("/", 1)[-1], schema["$defs"])
