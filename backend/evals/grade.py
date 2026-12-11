"""Apply blinded offline judgments to a completed live run."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

from run_v02 import path_guard, read, scores, write_json
from dual_scores import selection
from review import FIELDS, review_rows, sample_key

def review(rows, mapping, packets):
    candidates = review_rows(rows)
    by_key = {sample_key(row): row for row in candidates}
    if (len(candidates) != len(by_key) or len(mapping) != len(by_key)
            or len({item["id"] for item in mapping}) != len(mapping)
            or by_key.keys() != {sample_key(item) for item in mapping}):
        raise ValueError("盲包对照表与样本不一致")

    expected = defaultdict(dict)
    for item in mapping:
        if item["status"] == "pending":
            expected[item["batch"]][item["id"]] = by_key[sample_key(item)]
    judges, checked_rows = {}, []
    for packet in packets:
        batch, judge = packet["batch"], packet["judge"]
        if batch not in expected or batch in judges:
            raise ValueError("批次不存在、无需打分或重复提交")
        if not isinstance(judge, str) or not judge.strip():
            raise ValueError("评分文件需要独立评委署名")
        grades = packet["rows"]
        by_id = {grade["id"]: grade for grade in grades}
        if (len(by_id) != len(grades) or any(type(sample_id) is not int for sample_id in by_id)
                or by_id.keys() != expected[batch].keys()):
            raise ValueError("评分须覆盖本批每个待判 ID 一次，结构失败无需评分")
        for sample_id, grade in by_id.items():
            row = expected[batch][sample_id]
            checked = grade.get("checks", {})
            if (not isinstance(checked, dict) or checked.keys() != set(FIELDS[row["category"]])
                    or any(type(answer) is not bool for answer in checked.values())
                    or not isinstance(grade.get("reason"), str) or not grade["reason"].strip()):
                raise ValueError(f"盲样 {sample_id} 缺少维度或判据")
            checked_rows.append((row, grade))
        judges[batch] = judge
    if judges.keys() != expected.keys():
        raise ValueError("还有批次缺少评分")
    for row, grade in checked_rows:
        row["status"] = "pass" if all(grade["checks"].values()) else "fail"
        row["judgment"] = grade
    return judges


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("grades", type=Path, nargs="*", help="每个有待判样本的批次一份评分文件")
    args = parser.parse_args()
    directory = path_guard(args.run_dir)
    summary = read(directory / "summary.json")
    if summary["evidence"] != "live_deepseek":
        parser.error("评分归档需要真模型运行")
    with (directory / "samples.jsonl").open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    try:
        judges = review(rows, read(directory / "review-key.json"), [read(path_guard(path)) for path in args.grades])
    except (KeyError, ValueError, TypeError, OSError) as exc:
        parser.error(str(exc))
    summary.update(categories=scores(rows, True), judges_by_batch=judges)
    if summary["suite"] == "dual":
        summary["dual_selection"] = selection(rows, stopped=bool(summary["stop_reason"]))
    target = directory / "graded-summary.json"
    graded_rows = directory / "graded-samples.jsonl"
    if target.exists() or graded_rows.exists():
        parser.error("评分归档已存在")
    with graded_rows.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    write_json(target, summary)
    print(json.dumps({name: result["counts"] for name, result in summary["categories"].items()}))
    print(target.name)
    return 1 if summary["stop_reason"] or any(row["status"] in {"fail", "error"} for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
