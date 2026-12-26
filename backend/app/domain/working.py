"""The arithmetic of a working sheet: amounts with units, put together with + - * / and nothing else.

A unit the table knows is converted; any other word (杯, 次, 枚) is a unit of its own that has to cancel out. Whatever does
not come out as a positive amount in the unit asked for stops with a reason: it is never shown as a number.
`desktop/src/workstation/working/working.ts` does the same; `contracts/working.cases.json` holds both to it.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re


class Stopped(ValueError):
    """There is no number, and why. `waiting`: nothing is wrong, a line is still empty."""

    def __init__(self, why: str, waiting: bool = False):
        super().__init__(why)
        self.waiting = waiting


@dataclass(frozen=True)
class Amount:
    size: float
    of: tuple[tuple[str, int], ...] = ()


def _amount(size: float, **of: int) -> Amount:
    return Amount(size, tuple(sorted(of.items())))


_NAMES = {
    "秒 s": _amount(1, 秒=1), "分 分钟 min": _amount(60, 秒=1), "小时 时 h": _amount(3600, 秒=1),
    "天 日 d": _amount(86400, 秒=1), "周 星期": _amount(604800, 秒=1), "月 个月": _amount(2629800, 秒=1),
    "年": _amount(31557600, 秒=1),
    "毫克 mg": _amount(1e-3, 克=1), "克 g": _amount(1, 克=1), "两": _amount(50, 克=1), "斤": _amount(500, 克=1),
    "公斤 千克 kg": _amount(1e3, 克=1), "吨 t": _amount(1e6, 克=1),
    "微米 μm um": _amount(1e-6, 米=1), "毫米 mm": _amount(1e-3, 米=1), "厘米 cm": _amount(1e-2, 米=1), "米 m": _amount(1, 米=1),
    "公里 千米 km": _amount(1e3, 米=1),
    "平方厘米": _amount(1e-4, 米=2), "平方米 平米": _amount(1, 米=2), "亩": _amount(2000 / 3, 米=2),
    "平方公里 平方千米": _amount(1e6, 米=2),
    "毫升 ml mL": _amount(1e-6, 米=3), "立方厘米": _amount(1e-6, 米=3), "升 l L": _amount(1e-3, 米=3), "立方米 方": _amount(1, 米=3),
    "焦 焦耳 J": _amount(1e3, 克=1, 米=2, 秒=-2), "千焦 kJ": _amount(1e6, 克=1, 米=2, 秒=-2),
    "千卡 大卡 kcal": _amount(4.184e6, 克=1, 米=2, 秒=-2), "度 千瓦时 kWh": _amount(3.6e9, 克=1, 米=2, 秒=-2),
    "瓦 W": _amount(1e3, 克=1, 米=2, 秒=-3), "千瓦 kW": _amount(1e6, 克=1, 米=2, 秒=-3),
    "元 块 块钱": _amount(1, 元=1), "% ％": _amount(0.01), "倍 1": _amount(1),
}
UNITS = {name: amount for names, amount in _NAMES.items() for name in names.split()}
_MANY = {"千": 1e3, "万": 1e4, "亿": 1e8}
_POWER = {"²": 2, "³": 3}
MAX_LINES = 9


def _times(a: Amount, b: Amount, sign: int = 1) -> Amount:
    of = dict(a.of)
    for name, power in b.of:
        of[name] = of.get(name, 0) + sign * power
    size = a.size * b.size if sign > 0 else a.size / b.size
    return Amount(size, tuple(sorted((name, power) for name, power in of.items() if power)))


def unit(text: str) -> Amount:
    """`克/杯`, `万人`, `米·米`, `元/平方米/月`. No unit at all is a plain count."""
    total = Amount(1.0)
    for place, part in enumerate(re.split(r"[/／每]", text.strip())):
        for word in re.split(r"[·*×]", part):
            word = word.strip()
            if not word:
                continue
            one = _one(word)
            total = _times(total, one, -1 if place else 1)
    return total


def _one(word: str) -> Amount:
    if word in UNITS:
        return UNITS[word]
    if word[-1] in _POWER and word[:-1] in UNITS:
        base, found = UNITS[word[:-1]], Amount(1.0)
        for _ in range(_POWER[word[-1]]):
            found = _times(found, base)
        return found
    if word[0] in _MANY:
        return _times(Amount(_MANY[word[0]]), _one(word[1:]) if word[1:] else Amount(1.0))
    return Amount(1.0, ((word, 1),))


def without_many(text: str) -> tuple[float, str]:
    """`万人/年` is 10000 `人/年`: a number is written whole, for beside 万人 thirty thousand and thirty look alike."""
    text, times = text.strip(), 1.0
    while text and text[0] in _MANY and not any(text.startswith(name) for name in UNITS if len(name) > 1):
        times, text = times * _MANY[text[0]], text[1:]
    return times, text or "个"


def spell(amount: Amount) -> str:
    """The units an amount is left with, for saying why it does not fit."""
    over = "·".join(name for name, power in amount.of for _ in range(max(0, power)))
    under = "".join("/" + name for name, power in amount.of for _ in range(max(0, -power)))
    return (over or "1") + under if over or under else "没有单位"


_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([-+*/()×÷（）π]))")
_SAME = {"×": "*", "÷": "/", "（": "(", "）": ")"}

_COUNTS = {str(count) for count in range(1, 7)}


def _words(formula: str, names: list[str]) -> list[tuple[str, str]]:
    names = sorted(names, key=len, reverse=True)
    found, at = [], 0
    while formula[at:].strip():
        at += len(formula[at:]) - len(formula[at:].lstrip())
        name = next((name for name in names if formula.startswith(name, at)), None)
        if name is not None:
            found.append(("name", name))
            at += len(name)
            continue
        match = _TOKEN.match(formula, at)
        if match is None:
            raise Stopped(f"没有「{re.split(r'[-+*/()×÷（）\s]', formula[at:])[0][:16]}」这一行")
        found.append(("number", match[1]) if match[1] else ("sign", _SAME.get(match[2], match[2])))
        at = match.end()
    return found


def hangs_on(formula: str, names: list[str]) -> set[str]:
    """The lines the formula makes use of."""
    return {word for kind, word in _words(formula, names) if kind == "name"}


def bare_number(formula: str, names: list[str]) -> str | None:
    """A number written into the formula that may stand for a unit (100, 365, 7): units are converted already, so it would
    count twice and the answer still look right. Small counts, such as there and back, are what they say."""
    return next((word for kind, word in _words(formula, names) if kind == "number" and word not in _COUNTS), None)


def work_out(formula: str, lines: dict[str, tuple[float | None, str]], wanted: str) -> float:
    """What the formula comes to, in the unit wanted."""
    words = _words(formula, list(lines))
    at = 0

    def sign(*signs: str) -> str | None:
        nonlocal at
        if at < len(words) and words[at][0] == "sign" and words[at][1] in signs:
            at += 1
            return words[at - 1][1]
        return None

    def one() -> Amount:
        nonlocal at
        if sign("("):
            found = sum_()
            if not sign(")"):
                raise Stopped("算式少了半个括号")
            return found
        if sign("π"):
            return Amount(math.pi)
        if at >= len(words) or words[at][0] == "sign":
            raise Stopped("算式没写完")
        kind, word = words[at]
        at += 1
        if kind == "number":
            return Amount(float(word))
        value, of = lines[word]
        if value is None:
            raise Stopped(f"「{word}」还空着", waiting=True)
        return _times(Amount(float(value)), unit(of))

    def product() -> Amount:
        found = one()
        while which := sign("*", "/"):
            other = one()
            if which == "/" and not other.size:
                raise Stopped("除以零了")
            found = _times(found, other, 1 if which == "*" else -1)
        return found

    def sum_() -> Amount:
        found = product()
        while which := sign("+", "-"):
            other = product()
            if other.of != found.of:
                raise Stopped(f"「{spell(found)}」和「{spell(other)}」不能相加减")
            found = Amount(found.size + (other.size if which == "+" else -other.size), found.of)
        return found

    found = sum_()
    if at < len(words):
        raise Stopped("算式里有连不上的地方")
    asked = unit(wanted)
    if asked.of != found.of:
        raise Stopped(f"单位对不上：算出来是「{spell(found)}」，要的是「{spell(asked)}」")
    answer = found.size / asked.size
    if not math.isfinite(answer) or answer <= 0:
        raise Stopped("算出来不是一个正数")
    # The last digits are only what floating point leaves over.
    return float(f"{answer:.12g}")


def nearer(yours: float, hers: float, answer: float) -> str:
    """Whose guess is fewer times off: twice too much is as far as half."""
    you, she = abs(math.log(yours / answer)), abs(math.log(hers / answer))
    if math.isclose(you, she, rel_tol=1e-9, abs_tol=1e-9):
        return "even"
    return "you" if you < she else "her"
