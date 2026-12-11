"""Export one self-contained blind judging packet per batch."""

from collections import defaultdict
from pathlib import Path
from random import SystemRandom

from tracks import write_json

CASES_PER_BATCH = 12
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


def write_review_batches(out, rows, *, cases_per_batch=CASES_PER_BATCH):
    if cases_per_batch < 1:
        raise ValueError("cases_per_batch must be >= 1")
    rows = review_rows(rows)
    if not rows:
        return
    baseline = []
    cases_by_identity = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row["category"] == "dual":
            cases_by_identity[row["identity"]][row["case"]].append(row)
        else:
            baseline.append(row)

    rng = SystemRandom()
    batches = []
    for by_case in cases_by_identity.values():
        trials = list(by_case.values())
        rng.shuffle(trials)
        for index in range(0, len(trials), cases_per_batch):
            batch = [row for case in trials[index:index + cases_per_batch] for row in case]
            rng.shuffle(batch)
            batches.append(batch)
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
            mapping.append({"id": sample_id, "batch": batch, **{field: row.get(field) for field in KEY_FIELDS}})
            if row["status"] != "pending":
                continue
            card = {
                "id": sample_id,
                "category": row["category"],
                "identity": row["identity"],
                **row["review"],
                "speech": row["speech"],
                "board": row.get("board"),
                "review_status": "待判",
            }
            cards.append(card)
        if cards:
            write_json(target / f"{batch}.json", {
                "batch": batch,
                "judging_guide": guide,
                "checks_by_category": {category: FIELDS[category] for category in dict.fromkeys(c["category"] for c in cards)},
                "samples": cards,
            })
    write_json(out / "review-key.json", mapping)
