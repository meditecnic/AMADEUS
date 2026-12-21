"""Dispatch-wide usage accounting for the ¥3 baseline and ¥5 pilot, and the separate stage 2 gate ledger."""

import json
from decimal import Decimal, InvalidOperation

import portalocker

CAPS = {"baseline": Decimal(3), "dual": Decimal(5)}
UNKNOWN = "unattributed"

GATE_LIMITS = {"security": Decimal(4), "core": Decimal(2), "samples": Decimal(3)}
GATE_RESERVE = Decimal(3)
GATE_TOTAL = sum(GATE_LIMITS.values()) + GATE_RESERVE
GATE_SUITES = tuple(f"gate-{segment}" for segment in GATE_LIMITS)


def gate_suite(segment):
    return f"gate-{segment}"


def lock(root):
    return portalocker.Lock(root / ".usage.lock", timeout=0, fail_when_locked=True)


def amount(row, field):
    try:
        value = Decimal(str(row[field]))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise ValueError("账本金额缺失或格式无效") from None
    if not value.is_finite() or value < 0:
        raise ValueError("账本金额无效")
    return value


def ledger_total(path, suites=CAPS, *, allow_rejected=False):
    suite = UNKNOWN
    total = Decimal(0)
    pending = None
    retry_reserved = Decimal(0)
    rejected = False
    call = 0
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line, parse_float=Decimal)
            group = row.get("suite", UNKNOWN) if isinstance(row, dict) else None
            if (rejected or group not in (*suites, UNKNOWN) or (call and group != suite)
                    or type(row.get("call")) is not int):
                raise ValueError("账本批次格式无效")
            suite = group
            if row.get("state") == "reserved" and pending is None and row["call"] == call + 1:
                call += 1
                pending = amount(row, "reserved_cny")
                retry_reserved = Decimal(0)
            elif (allow_rejected and row.get("state") == "retry_reserved"
                  and pending is not None and row["call"] == call):
                delta = amount(row, "retry_reserved_cny")
                pending += delta
                retry_reserved += delta
            elif (allow_rejected and row.get("state") in ("usage_rejected", "failed")
                  and pending is not None and row["call"] == call):
                # Terminal observation, not a settlement: the preceding reservation is still owed.
                rejected = True
            elif row.get("state") == "settled" and pending is not None and row["call"] == call:
                total += amount(row, "charged_cny_estimate") + retry_reserved
                pending = None
                retry_reserved = Decimal(0)
            else:
                raise ValueError("账本预留与结算顺序无效")
    return suite, total + (pending if pending is not None else Decimal(0))


def accumulated(root, suites=tuple(CAPS), *, reject_links=False):
    totals = dict.fromkeys((*suites, UNKNOWN), Decimal(0))

    def unreadable(error):
        raise error

    for directory, subdirectories, files in root.walk(on_error=unreadable):
        if reject_links and any(
            (directory / name).is_symlink() or (directory / name).is_junction() for name in (*subdirectories, *files)
        ):
            raise ValueError("账本目录内不能有符号链接或目录联接")
        if "usage.jsonl" not in files:
            continue
        path = directory / "usage.jsonl"
        if not path.resolve().is_relative_to(root):
            raise ValueError("账本须位于本次产物根目录")
        suite, total = ledger_total(path, suites)
        totals[suite] += total
    return totals


def available(totals, suite):
    return min(CAPS[suite] - totals[suite] - totals[UNKNOWN], sum(CAPS.values()) - sum(totals.values()))


def gate_available(totals, segment, *, use_reserve=False):
    """Own limit left on the segment, plus the shared reserve only when the run asked for it, never past the ¥12 total."""
    spent = {name: totals[gate_suite(name)] for name in GATE_LIMITS}
    overage = totals[UNKNOWN] + sum(max(Decimal(0), spent[name] - limit) for name, limit in GATE_LIMITS.items())
    own = max(Decimal(0), GATE_LIMITS[segment] - spent[segment])
    reserve = max(Decimal(0), GATE_RESERVE - overage) if use_reserve else Decimal(0)
    return max(Decimal(0), min(own + reserve, GATE_TOTAL - sum(totals.values())))
