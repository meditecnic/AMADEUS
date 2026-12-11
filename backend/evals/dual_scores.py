"""Fixed-panel metrics and selection for the dual-track pilot."""

from collections import Counter
from statistics import fmean

from persona_eval_v2 import quantiles

TRACKS = ("single", "two_step")
IDENTITIES = ("self", "okabe")
# A reply the service did not finish normally (output limit or other stop) is a structure failure.
PROTOCOL_ISSUES = {"bad_delimiters", "control_in_speech", "emo_in_board", "truncated", "incomplete"}
SPEECH_ISSUES = {"no_spoken_japanese", "artifact_markup_in_speech", "artifact_in_speech", "control_in_speech"}
JOINT = ("independent_speech", "clean_speech", "appropriate_board")


def by_kind(rows):
    return {
        "chat": [row for row in rows if row["kind"] == "chat"],
        "board": [row for row in rows if row["kind"] != "chat"],
    }


def performance(rows, *, live):
    result = {}
    tracks = list(TRACKS)
    for row in rows:
        track = row.get("track")
        if track and track not in tracks:
            tracks.append(track)
    for track in tracks:
        kinds = by_kind([row for row in rows if row.get("track") == track])
        result[track] = {}
        for kind, selected in kinds.items():
            costs = [row["cost_cny"] for row in selected]
            result[track][kind] = {
                "turns": len(selected),
                "ttft_ms": quantiles(row["ttft_ms"] for row in selected) if live else None,
                "cost_per_turn_cny": {
                    **quantiles(costs), "mean": fmean(costs) if costs else None, "total": sum(costs),
                },
            }
    return result


def matching_checks(row):
    return row.get("judgment", {}).get("checks", {})


def joint_pass(row):
    checks = matching_checks(row)
    return all(checks.get(field) is True for field in JOINT)


def ratio(count, total):
    return {"count": count, "total": total, "rate": count / total if total else None}


def track_metrics(rows):
    kinds = by_kind(rows)
    issues = Counter(issue for row in rows for issue in set(row.get("issues", ())))
    judge_failures = Counter(field for row in rows for field, passed in matching_checks(row).items() if not passed)
    persona = {}
    for identity in IDENTITIES:
        selected = [row for row in rows if row["identity"] == identity]
        judged_total = 0
        judge_fail = 0
        speech_issue_fail = 0
        evaluated = 0
        failures = 0
        for row in selected:
            persona_check = matching_checks(row).get("persona")
            judged = isinstance(persona_check, bool)
            speech_fail = bool(SPEECH_ISSUES.intersection(row.get("issues", ())))
            if judged:
                judged_total += 1
                if not persona_check:
                    judge_fail += 1
            if speech_fail:
                speech_issue_fail += 1
            if judged or speech_fail:
                evaluated += 1
                if (judged and not persona_check) or speech_fail:
                    failures += 1
        persona[identity] = {
            **ratio(failures, evaluated),
            "judge_fail": judge_fail,
            "judged_total": judged_total,
            "speech_issue_fail": speech_issue_fail,
            "unjudged_non_speech": len(selected) - evaluated,
            "total_panel": len(selected),
        }
    protocol = sum(bool(PROTOCOL_ISSUES.intersection(row.get("issues", ()))) for row in rows)
    unexpected = sum("unexpected_board" in row.get("issues", ()) for row in kinds["chat"])
    missing = sum("missing_board" in row.get("issues", ()) for row in kinds["board"])
    return {
        "issues": dict(issues),
        "judge_failures": dict(judge_failures),
        "existing_protocol_failures": {issue: issues[issue] for issue in sorted(PROTOCOL_ISSUES)},
        "other_structure_failures": {issue: count for issue, count in issues.items() if issue not in PROTOCOL_ISSUES},
        "protocol": ratio(protocol, len(rows)),
        "unexpected_board": ratio(unexpected, len(kinds["chat"])),
        "missing_board": ratio(missing, len(kinds["board"])),
        "persona_by_identity": persona,
        "joint_board": ratio(sum(joint_pass(row) for row in kinds["board"]), len(kinds["board"])),
        "joint_all": ratio(sum(joint_pass(row) for row in rows), len(rows)),
    }


def panel_key(row):
    return row["case"], row["identity"], row["sample"], row["kind"] == "chat"


def is_track_complete(rows):
    keys = [panel_key(row) for row in rows]
    if len(keys) != 144 or len(set(keys)) != 144:
        return False
    # The frozen panel contains exactly one trial per sample, case and identity.
    cases = {(case, chat) for case, _, _, chat in keys}
    expected = {(case, identity, sample, chat) for case, chat in cases
                for identity in IDENTITIES for sample in (1, 2, 3)}
    return len(cases) == 24 and sum(chat for _, chat in cases) == 8 and set(keys) == expected


def is_complete(by_track, tracks=TRACKS):
    first, second = tracks
    if not is_track_complete(by_track[first]) or not is_track_complete(by_track[second]):
        return False
    return {panel_key(row) for row in by_track[first]} == {panel_key(row) for row in by_track[second]}


def paired_board_outcomes(by_track, tracks=TRACKS):
    first, second = tracks
    scores = {}
    for track, rows in by_track.items():
        cells = Counter()
        for row in by_kind(rows)["board"]:
            key = row["case"], row["identity"]
            cells[key] += int(joint_pass(row))
        scores[track] = cells
    paired = scores[first].keys() & scores[second].keys()
    outcomes = Counter(
        first if scores[first][key] > scores[second][key] else
        second if scores[first][key] < scores[second][key] else "tie"
        for key in paired
    )
    return {track: outcomes[track] for track in (*tracks, "tie")}


def _frozen_gate(values):
    return {
        "protocol": values["protocol"]["count"] <= 3,
        "unexpected_board": values["unexpected_board"]["count"] <= 2,
        "missing_board": values["missing_board"]["count"] <= 5,
        "persona": all(
            item["rate"] is not None and item["rate"] <= 0.20
            for item in values["persona_by_identity"].values()
        ),
    }


def selection(rows, *, stopped=False):
    tracks = list(TRACKS)
    for row in rows:
        track = row.get("track")
        if track and track not in tracks:
            tracks.append(track)
    by_track = {track: [row for row in rows if row.get("track") == track] for track in tracks}
    metrics = {track: track_metrics(selected) for track, selected in by_track.items()}
    active = [track for track, selected in by_track.items() if selected]
    if len(active) == 1 and active[0] != "two_step":
        chosen = active[0]
        complete = not stopped and is_track_complete(by_track[chosen])
        result = {"tracks": metrics, "complete": complete, "selected": None, "reason": "incomplete_panel"}
        if not complete:
            return result
        gate = _frozen_gate(metrics[chosen])
        metrics[chosen]["gate"] = gate
        if all(gate.values()):
            return {**result, "selected": chosen, "reason": f"{chosen}_track_passed_gate"}
        return {**result, "reason": f"{chosen}_track_failed_gate"}
    pair_tracks = (
        ("routed", "single")
        if set(active) == {"routed", "single"}
        else TRACKS
    )
    complete = not stopped and is_complete(by_track, pair_tracks)
    result = {"tracks": metrics, "complete": complete, "selected": None, "reason": "incomplete_panel"}
    if not complete:
        return result
    result["paired_board_outcomes"] = paired_board_outcomes(by_track, pair_tracks)
    eligible = []
    for track in pair_tracks:
        values = metrics[track]
        gate = _frozen_gate(values)
        values["gate"] = gate
        if all(gate.values()):
            eligible.append(track)
    if len(eligible) == 1:
        return {**result, "selected": eligible[0], "reason": "only_one_passed_gate"}
    if not eligible:
        return {**result, "reason": "both_failed_gate"}

    first_track, second_track = pair_tracks
    first_rate, second_rate = (metrics[track]["joint_board"]["rate"] for track in pair_tracks)
    gap = first_rate - second_rate
    if abs(gap) >= 0.08:
        return {**result, "selected": first_track if gap > 0 else second_track, "reason": "board_joint_rate"}
    speed = performance(rows, live=True)
    if any(speed[track]["board"]["ttft_ms"]["p90"] is None for track in pair_tracks):
        return {**result, "reason": "tied_missing_latency"}
    faster, slower = sorted(pair_tracks, key=lambda track: speed[track]["board"]["ttft_ms"]["p90"])
    fast_p90, slow_p90 = (speed[track]["board"]["ttft_ms"]["p90"] for track in (faster, slower))
    fast_cost, slow_cost = (fmean(row["cost_cny"] for row in by_track[track]) for track in (faster, slower))
    if slow_p90 > 0 and fast_p90 <= 0.85 * slow_p90 and fast_cost <= 1.10 * slow_cost:
        return {**result, "selected": faster, "reason": "board_p90_within_cost"}
    return {**result, "reason": "tied_no_latency_advantage"}
