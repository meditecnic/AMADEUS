import json
from pathlib import Path

import pytest

from app.domain.working import Stopped, nearer, work_out

CASES = json.loads((Path(__file__).parents[2] / "contracts/working.cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["name"])
def test_a_sheet_comes_to_the_right_number_or_stops(case):
    lines = {name: tuple(line) for name, line in case["lines"].items()}
    if "answer" in case:
        assert work_out(case["formula"], lines, case["unit"]) == pytest.approx(case["answer"])
        return
    with pytest.raises(Stopped) as stopped:
        work_out(case["formula"], lines, case["unit"])
    assert (str(stopped.value), stopped.value.waiting) == (case["stopped"], case.get("waiting", False))


@pytest.mark.parametrize("case", CASES["nearer"])
def test_nearer_counts_times_off(case):
    assert nearer(case["you"], case["her"], case["answer"]) == case["is"]
