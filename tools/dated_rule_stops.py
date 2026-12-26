"""Stop a rule that would go on with last year's amount.

The build joins the yearly versions of one rule by date (dated_rule_join.py). A
module outside the yearly series can hold an amount of the old year too, and
nothing gives it the next year's. A program with both years would go on with the
old amount and say nothing. A *stop* ends the rule with the old year. A question
about a later day is then an error.

``find_stops`` finds two kinds, both in a rule that goes on over the last day:

* **a copy.** A number in the rule's own text equals an amount of a series that
  changes with the later period, for example a statute module with this year's
  credit;
* **a yearly paper that no series declares.** A federal agency's paper gives an
  amount from a day in the old period and no end.

It can't tell a copy from a coincidence, so equal is enough: an error with a
reason is better than a wrong amount without one. It doesn't see an amount that
a module computes, a copy that was wrong already, or a paper that starts before
the old period. A State's amount that starts in the old period and has no end may
hold for longer. ``state_amounts`` only lists those.

The stops of a program stand, with their reasons, in the record that
extend_program_years.py writes: ``.axiom/program-years/us/fiit/fy-2026.json``
for ``programs/us/fiit/fy-2026.yaml``. The build ends what the search finds, in
the record or not, and what the record names as long as the rule itself still has
the amount. A program without a record is built as before.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any

import dated_rule_join as join_tool

RECORDS = ".axiom/program-years"
RECORD_FORMAT = "rulespec-program-years/v1"
# A value of these types is no amount. A whole number is one from 100 on, and so
# is a number in a formula of a series; a smaller one is mostly a count or a code.
NO_AMOUNT = frozenset({"Boolean", "Date", "Judgment", "String", "Text"})
WHOLE = frozenset({"Count", "Integer"})
LARGE = 100
_DAY = dt.timedelta(days=1)
_TEXTS = r"""'[^'\n]*'|"[^"\n]*"|\#[^\n]*"""
# What a formula holds besides amounts: text, comments, and codes of one or two
# digits (the key of a match, the row of a table, what something must equal).
_NOT_AMOUNTS = re.compile(
    _TEXTS + r"""|^\s*-?\d{1,2}\s*=>|\[\s*\d{1,2}\s*\]|[=!]=\s*-?\d{1,2}(?![\d_.])""",
    re.MULTILINE,
)
_NUMBER = re.compile(r"(?<![\w.])\d[\d_]*(?:\.\d+)?(?![\w.])")


@dataclass(frozen=True)
class Stop:
    rule: str  # module#name
    first_day: dt.date  # of the version that the stop ends
    last_day: dt.date
    amounts: tuple[str, ...]  # What the rule holds. Without them the stop is over.
    reason: str

    def as_json(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "last_day": self.last_day.isoformat(),
            "amounts": list(self.amounts),
            "reason": self.reason,
        }


def record_name(spec: str | Path) -> str:
    """The record of a program file: programs/us/a.yaml -> .axiom/program-years/us/a.json."""
    inside = PurePosixPath(Path(spec).as_posix()).relative_to("programs")
    return f"{RECORDS}/{inside.with_suffix('.json')}"


def names_in(formula: Any) -> set[str]:
    """Every name that a formula reads."""
    return set(re.findall(r"[A-Za-z_]\w*", re.sub(_TEXTS, " ", str(formula))))


def written_amounts(formula: Any) -> list[Decimal]:
    """The amounts that stand in a formula itself, in order; zero isn't one."""
    text = _NOT_AMOUNTS.sub(" ", str(formula))
    found = [Decimal(number.replace("_", "")) for number in _NUMBER.findall(text)]
    return [number for number in found if number]


def stated_amounts(rule: Mapping[str, Any], version: Mapping[str, Any]) -> dict[Any, Decimal]:
    """Table row (None without a table) -> amount, for a version that only states amounts."""
    values = version.get("values")
    cells = values if isinstance(values, Mapping) else {None: version.get("formula")}
    if rule.get("dtype") in NO_AMOUNT:
        return {}
    stated = {
        key: abs(Decimal(str(value).strip()))
        for key, value in cells.items()
        if join_tool._NUMBER.fullmatch(str(value).strip())
    }
    least = LARGE if rule.get("dtype") in WHOLE else 0
    return {key: amount for key, amount in stated.items() if amount >= least}


def held_amounts(rule: Mapping[str, Any], version: Mapping[str, Any]) -> list[Decimal]:
    """Every amount in the version's own text, also inside a formula; zero isn't one."""
    formula = version.get("formula")
    if formula is None or join_tool._NUMBER.fullmatch(str(formula).strip()):
        return [amount for amount in stated_amounts(rule, version).values() if amount]
    return written_amounts(formula)


def _in_force(rule: Mapping[str, Any], day: dt.date, at: str) -> Mapping[str, Any] | None:
    for version in rule.get("versions") or ():
        end = version.get("effective_to")
        start = join_tool._date(version.get("effective_from"), f"{at} effective_from")
        if start <= day and (end is None or join_tool._date(end, f"{at} effective_to") >= day):
            return version
    return None


def _goes_on(rule: Mapping[str, Any], last: dt.date, at: str) -> Mapping[str, Any] | None:
    """The version in force on ``last``, if it is in force on the next day too."""
    version = _in_force(rule, last, at)
    return version if version is _in_force(rule, last + _DAY, at) else None


def rules_of(module: str, payload: Mapping[str, Any]) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """(module#name, rule) for each parameter and derived rule."""
    for rule in payload.get("rules") or ():
        if isinstance(rule, Mapping) and rule.get("kind") in join_tool.JOINABLE_KINDS:
            yield f"{module}#{rule.get('name')}", rule


def long_date(day: dt.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _changing_amounts(
    modules: Iterable[str], end: dt.date, payloads: Mapping[str, Mapping[str, Any]]
) -> dict[Decimal, list[tuple[str, str]]]:
    """Old amount -> (rule and row, new amount or nothing), for the day after ``end``."""
    changing: dict[Decimal, list[tuple[str, str]]] = {}
    for module in modules:
        for at, rule in rules_of(module, payloads[module]):
            old, new = (_in_force(rule, day, at) for day in (end, end + _DAY))
            if old is None or new is None or old is new:
                continue
            name, stated, after = at.split("#")[1], stated_amounts(rule, old), stated_amounts(rule, new)
            for row, amount in stated.items():
                if amount and after.get(row) != amount:
                    where = name if row is None else f"{name} for {row}"
                    changing.setdefault(amount, []).append((where, str(after.get(row, ""))))
            if not stated:
                for amount in set(held_amounts(rule, old)) - set(held_amounts(rule, new)):
                    if amount >= LARGE:
                        changing.setdefault(amount, []).append((name, ""))
    return changing


def _year_ends(
    join: join_tool.Join, all_series: Iterable[join_tool.Series]
) -> Iterator[tuple[join_tool.SeriesPeriod, dict[Decimal, list[tuple[str, str]]]]]:
    """Each joined period that a later one follows, with the amounts that change then."""
    for series in all_series:
        used = [period for period in series.periods if period.modules[0] in join.payloads]
        modules: tuple[str, ...] = ()
        for period in used[:-1]:
            # A joined rule stays where its first period defines it.
            modules += period.modules
            yield period, _changing_amounts(modules, period.end, join.payloads)


def changing_amounts(join: join_tool.Join, all_series: Iterable[join_tool.Series]) -> set[Decimal]:
    return {amount for _, changing in _year_ends(join, all_series) for amount in changing}


def find_stops(
    join: join_tool.Join | None,
    all_series: Iterable[join_tool.Series],
    scope: Iterable[str],
    modules: Mapping[str, Mapping[str, Any]],
    recorded: Iterable[Mapping[str, Any]] = (),
) -> tuple[Stop, ...]:
    """Every rule that the program would carry over with an amount of the old year.

    A stop in ``recorded`` stays while its rule still has the amount, also when
    nothing in the series equals it any more.
    """
    if join is None:
        return ()
    outside = [
        (module, at, rule)
        for module in sorted(set(scope) - set(join.payloads))
        for at, rule in rules_of(module, modules[module])
    ]
    found: dict[str, Stop] = {}

    def add(at: str, version: Mapping[str, Any], last: dt.date, amounts: Iterable, reason: str) -> None:
        if at not in found or last < found[at].last_day:
            first = join_tool._date(version["effective_from"], at)
            found[at] = Stop(at, first, last, tuple(map(str, sorted(set(amounts)))), reason)

    for period, changing in _year_ends(join, all_series):
        for module, at, rule in outside:
            version = _goes_on(rule, period.end, at)
            held = held_amounts(rule, version) if version else []
            copies = [(amount, *copied) for amount in held for copied in changing.get(amount, ())]
            if copies:
                add(at, version, period.end, (copy[0] for copy in copies), _copied(copies, period.end))
            elif held and module.startswith("us:policies/"):
                first = join_tool._date(version["effective_from"], at)
                if first >= period.start:
                    add(at, version, period.end, held, _no_series(first, period.end))
    earlier = {stop["rule"]: stop for stop in recorded}
    for _, at, rule in outside:
        if at in earlier and at not in found:
            stop = earlier[at]
            last = join_tool._date(stop["last_day"], f"{at} last_day")
            version = _goes_on(rule, last, at)
            amounts = set(map(Decimal, stop["amounts"]))
            if version and amounts & set(held_amounts(rule, version)):
                add(at, version, last, amounts, stop["reason"])
    return tuple(found[at] for at in sorted(found))


def _copied(copies: list[tuple[Decimal, str, str]], end: dt.date) -> str:
    amount, name, new = min(copies)
    after = f" and {new} after it" if new else ", and something else after it"
    return (
        f"Has {amount} in its own text. {name} is {amount} until {long_date(end)}{after}. "
        "Nothing gives this rule the new amount."
    )


def _no_series(first: dt.date, end: dt.date) -> str:
    return (
        f"A yearly paper gives this amount from {long_date(first)}, without an end, and no series "
        f"declares the paper. Nothing gives this rule an amount after {long_date(end)}."
    )


def printed_amounts(rule: Mapping[str, Any], version: Mapping[str, Any]) -> dict[Any, Decimal]:
    """The amounts that a version states. In a formula only from 100 on; zero isn't one."""
    held = {i: n for i, n in enumerate(held_amounts(rule, version)) if n >= LARGE}
    return {row: n for row, n in (stated_amounts(rule, version) or held).items() if n}


def state_amounts(
    join: join_tool.Join | None,
    all_series: Iterable[join_tool.Series],
    scope: Iterable[str],
    modules: Mapping[str, Mapping[str, Any]],
) -> dict[str, tuple[str, ...]]:
    """module#name -> amounts, for each State rule that starts in an old period and goes on."""
    found: dict[str, tuple[str, ...]] = {}
    if join is None:
        return found
    periods = [period for period, _ in _year_ends(join, all_series)]
    for module in sorted(set(scope) - set(join.payloads)):
        for at, rule in rules_of(module, modules[module]) if "-" in module.split(":")[0] else ():
            for period in periods:
                version = _goes_on(rule, period.end, at)
                if version and join_tool._date(version["effective_from"], at) >= period.start:
                    if amounts := printed_amounts(rule, version):
                        found[at] = tuple(str(n) for n in dict.fromkeys(amounts.values()))
    return found


def _ended(payload: Mapping[str, Any], names: Mapping[str, dt.date], module: str) -> dict[str, Any]:
    rules = []
    for rule in payload["rules"]:
        name = rule.get("name") if isinstance(rule, Mapping) else None
        if name in names:
            last = names[name]
            old = _in_force(rule, last, f"{module}#{name}")
            closed = {**old, "effective_to": last.isoformat()}
            rule = {**rule, "versions": [closed if v is old else v for v in rule["versions"]]}
        rules.append(rule)
    return {**payload, "rules": rules}


def end_rules(
    root: Path,
    spec: str | Path,
    join: join_tool.Join | None,
    all_series: Iterable[join_tool.Series],
    scope: Iterable[str],
    modules: Mapping[str, Mapping[str, Any]],
) -> join_tool.Join | None:
    """The join with the stops of the program file ``spec``, if it has a record.

    A stop that the record lacks counts too. The guard asks for a new record;
    until there is one, no wrong amount comes out.
    """
    record = root / record_name(spec) if Path(spec).parts[:1] == ("programs",) else None
    if join is None or record is None or not record.is_file():
        return join
    stops = find_stops(join, all_series, scope, modules, json.loads(record.read_text())["stops"])
    ends: dict[str, dict[str, dt.date]] = {}
    for stop in stops:
        module, name = stop.rule.split("#", 1)
        ends.setdefault(module, {})[name] = stop.last_day
    payloads = {module: _ended(modules[module], names, module) for module, names in ends.items()}
    # One entry for each stop, in the form of a joined series: whoever reads the
    # report finds every changed module, with its digest, in the same place.
    report = tuple(
        {
            "series": None,
            "periods": [
                {
                    "from": stop.first_day.isoformat(),
                    "to": stop.last_day.isoformat(),
                    "source": stop.reason,
                    "modules": [stop.rule.split("#", 1)[0]],
                    "carried_forward": {},
                }
            ],
            "joined_rules": [],
            "stopped_rule": stop.rule,
        }
        for stop in stops
    )
    return join_tool.Join(payloads={**join.payloads, **payloads}, report=(*join.report, *report))
