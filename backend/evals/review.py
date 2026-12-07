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
    pairs_by_identity = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row["category"] == "dual":
            pairs_by_identity[row["identity"]][row["case"], row["sample"]].append(row)
        else:
            baseline.append(row)

    rng = SystemRandom()
    batches = []
    pairs_per_batch = BATCH_SIZE // 2
    for by_trial in pairs_by_identity.values():
        pairs = list(by_trial.values())
        rng.shuffle(pairs)
        for index in range(0, len(pairs), pairs_per_batch):
            batch = [row for pair in pairs[index:index + pairs_per_batch] for row in pair]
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
