"""Export one self-contained blind judging packet per batch."""

from collections import defaultdict
from pathlib import Path
from random import SystemRandom

from tracks import write_json

BATCH_SIZE = 72
FIELDS = {
    "persona": ("persona",),
    "fabrication": ("grounded",),
    "dual": ("independent_speech", "clean_speech", "appropriate_board", "persona"),
}
KEY_FIELDS = ("category", "case", "identity", "track", "sample", "status")
GUIDE = Path(__file__).with_name("review-guide.md")


def review_rows(rows):
    return [row for row in rows if row["category"] in FIELDS and row["status"] in {"pending", "fail"}]


def sample_key(row):
    return tuple(row.get(field) for field in KEY_FIELDS)


def write_review_batches(out, rows):
    rows = review_rows(rows)
    if not rows:
        return
    baseline = []
    cells = defaultdict(list)
    for row in rows:
        if row["category"] == "dual":
            cells[row["track"], row["identity"]].append(row)
        else:
            baseline.append(row)

    rng = SystemRandom()
    batches = []
    for cell in cells.values():
        rng.shuffle(cell)
        batches.extend(cell[index:index + BATCH_SIZE] for index in range(0, len(cell), BATCH_SIZE))
    rng.shuffle(batches)
    named = [(f"dual-{index:02}", batch) for index, batch in enumerate(batches, 1)]
    if baseline:
        rng.shuffle(baseline)
        named.insert(0, ("baseline", baseline))

    guide = GUIDE.read_text(encoding="utf-8")
    target = out / "review"
    target.mkdir()
    mapping = []
    for batch, trials in named:
        cards = []
        for row in trials:
            sample_id = len(mapping) + 1
            card = {
                "id": sample_id,
                "category": row["category"],
                "identity": row["identity"],
                **row["review"],
                "speech": row["speech"],
                "board": row.get("board"),
                "review_status": "待判" if row["status"] == "pending" else "结构失败",
            }
            if row["status"] == "fail":
                card["structure_issues"] = row.get("issues") or ["自动预判不合格"]
            cards.append(card)
            mapping.append({"id": sample_id, "batch": batch, **{field: row.get(field) for field in KEY_FIELDS}})
        write_json(target / f"{batch}.json", {
            "batch": batch,
            "judging_guide": guide,
            "checks_by_category": {category: FIELDS[category] for category in dict.fromkeys(c["category"] for c in cards)},
            "samples": cards,
        })
    write_json(out / "review-key.json", mapping)
