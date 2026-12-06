"""Apply blinded offline judgments to a completed live run."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from run_v02 import path_guard, read, scores, write_json

DUAL_FIELDS = {"independent_speech", "persona", "clean_speech", "appropriate_board"}
FIELDS = {"persona": {"persona"}, "fabrication": {"grounded"}, "dual": DUAL_FIELDS}


def key(row):
    return row["case"], row["identity"], row.get("track"), row.get("sample")


def review(rows, mapping, grades):
    by_id = {row["id"]: row for row in grades}
    if len(by_id) != len(grades) or by_id.keys() != {item["id"] for item in mapping}:
        raise ValueError("评分需覆盖盲包的每个 ID 一次")
    pending = {key(row): row for row in rows if row["status"] == "pending"}
    if len(pending) != len(mapping) or pending.keys() != {key(row) for row in mapping}:
        raise ValueError("盲包对照表与待评分样本不一致")
    for item in mapping:
        grade = by_id[item["id"]]
        row = pending[key(item)]
        checked = grade.get("checks", {})
        if (not isinstance(checked, dict) or checked.keys() != FIELDS[row["category"]]
                or any(type(answer) is not bool for answer in checked.values())
                or not isinstance(grade.get("reason"), str) or not grade["reason"].strip()):
            raise ValueError(f'盲样 {item["id"]} 缺少维度或判据')
        row["status"] = "pass" if all(checked.values()) else "fail"
        row["judgment"] = grade


def dual_breakdown(rows):
    tracks = {}
    for variant in ("single", "two_step"):
        tracks[variant] = {}
        for identity in ("self", "okabe"):
            for kind in ("chat", "board"):
                selected = [row for row in rows if row.get("track") == variant
                            and row["identity"] == identity and (row["kind"] == "chat") == (kind == "chat")]
                failures = Counter()
                only_structural = 0
                for row in selected:
                    judgment = row.get("judgment")
                    if judgment:
                        failures.update(k for k, passed in judgment["checks"].items() if not passed)
                    else:
                        only_structural += 1
                tracks[variant][f"{identity}/{kind}"] = {
                    "total": len(selected), "passed": sum(row["status"] == "pass" for row in selected),
                    "structural_failures": only_structural, "judge_failures": dict(failures),
                }
    return tracks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("grades", type=Path)
    args = parser.parse_args()
    directory = path_guard(args.run_dir)
    summary = read(directory / "summary.json")
    if summary["evidence"] != "live_deepseek":
        parser.error("评分归档需要真模型运行")
    grades = read(path_guard(args.grades))
    if not isinstance(grades.get("judge"), str) or not grades["judge"].strip():
        parser.error("评分文件需要独立评委署名")
    with (directory / "samples.jsonl").open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    try:
        review(rows, read(directory / "review-key.json"), grades["rows"])
    except (KeyError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    summary.update(categories=scores(rows, True), judge=grades["judge"], dual_breakdown=dual_breakdown(rows))
    target = directory / "graded-summary.json"
    if target.exists():
        parser.error("graded-summary.json 已存在")
    write_json(target, summary)
    print(json.dumps({name: result["counts"] for name, result in summary["categories"].items()}))
    print(target.name)
    return 1 if summary["stop_reason"] or any(row["status"] in {"fail", "error"} for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
