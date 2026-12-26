"""Stop a rule that has last year's amount written into its own text.

The build joins the yearly versions of one rule by date (dated_rule_join.py). A
module outside the yearly series can hold a copy of such an amount, for example
a statute module with this year's credit. Nothing gives that copy the next
year's amount, so a program with both years would go on with the old one and
say nothing. A *stop* ends the rule with the earlier year. A question about a
later day is then an error.

``find_stops`` finds the candidates: a number in a rule outside the series that
is still in force on the first day of the later period, and that equals an
amount of the series that changes on that day. It can't tell a copy from a
coincidence, so equal is enough: an error with a reason is better than a wrong
amount without one. It doesn't see an amount that a module computes, or a copy
that was wrong already.

The stops of a program stand, with their reasons, in the record beside its
program file (``fy-2026.years.json`` beside ``fy-2026.yaml``), which
extend_program_years.py writes. A program without a record is built as before.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import dated_rule_join as join_tool

RECORD_SUFFIX = ".years.json"
RECORD_FORMAT = "rulespec-program-years/v1"
# A number of these types is no dollar amount and no rate.
NO_AMOUNT = frozenset({"Boolean", "Count", "Date", "Integer", "Judgment", "String", "Text"})
_DAY = dt.timedelta(days=1)
# What a formula holds besides amounts: text, comments, the keys of a match, the
# row of a table, and a code that something must equal.
_NOT_AMOUNTS = re.compile(
    r"""'[^'\n]*'|"[^"\n]*"|\#[^\n]*|^\s*-?\d+\s*=>|\[\s*\d+\s*\]|[=!]=\s*-?\d+(?![\d.])""",
    re.MULTILINE,
)
_NUMBER = re.compile(r"(?<![\w.])\d[\d_]*(?:\.\d+)?(?![\w.])")


class DatedRuleStopError(ValueError):
    """A program would keep an old amount without a stop."""


@dataclass(frozen=True)
class Stop:
    rule: str  # module#name
    first_day: dt.date  # of the version that the stop ends
    last_day: dt.date
    series: str
    reason: str

    def as_json(self) -> dict[str, str]:
        return {
            "rule": self.rule,
            "last_day": self.last_day.isoformat(),
            "series": self.series,
            "reason": self.reason,
        }


def record_path(spec: Path) -> Path:
    return spec.with_name(spec.stem + RECORD_SUFFIX)


def written_amounts(formula: Any) -> list[Decimal]:
    """The amounts that stand in a formula itself, in order; zero isn't one."""
    text = _NOT_AMOUNTS.sub(" ", str(formula))
    found = [Decimal(number.replace("_", "")) for number in _NUMBER.findall(text)]
    return [number for number in found if number]


def _stated(rule: Mapping[str, Any], version: Mapping[str, Any]) -> dict[Any, Decimal]:
    """Table row (None without a table) -> amount, for a version that only states amounts."""
    values = version.get("values")
    cells = values if isinstance(values, Mapping) else {None: version.get("formula")}
    if rule.get("dtype") in NO_AMOUNT:
        return {}
    return {
        key: Decimal(str(value).strip())
        for key, value in cells.items()
        if join_tool._NUMBER.fullmatch(str(value).strip())
    }


def _held(rule: Mapping[str, Any], version: Mapping[str, Any]) -> list[Decimal]:
    """Every amount in the version's own text, also inside a formula."""
    formula = version.get("formula")
    if formula is None or join_tool._NUMBER.fullmatch(str(formula).strip()):
        return list(_stated(rule, version).values())
    return written_amounts(formula)


def _in_force(rule: Mapping[str, Any], day: dt.date, at: str) -> Mapping[str, Any] | None:
    for version in rule.get("versions") or ():
        end = version.get("effective_to")
        start = join_tool._date(version.get("effective_from"), f"{at} effective_from")
        if start <= day and (end is None or join_tool._date(end, f"{at} effective_to") >= day):
            return version
    return None


def _rules(module: str, payload: Mapping[str, Any]) -> Iterator[tuple[str, Mapping[str, Any]]]:
    for rule in payload.get("rules") or ():
        if isinstance(rule, Mapping) and rule.get("kind") in join_tool.JOINABLE_KINDS:
            yield f"{module}#{rule.get('name')}", rule


def long_date(day: dt.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _changing_amounts(
    modules: Iterable[str], end: dt.date, payloads: Mapping[str, Mapping[str, Any]]
) -> dict[Decimal, list[tuple[str, str, Decimal]]]:
    """Old amount -> (rule, row as text, new amount), for the day after ``end``."""
    changing: dict[Decimal, list[tuple[str, str, Decimal]]] = {}
    for module in modules:
        for at, rule in _rules(module, payloads[module]):
            old, new = (_in_force(rule, day, at) for day in (end, end + _DAY))
            if old is None or new is None or old is new:
                continue
            after = _stated(rule, new)
            for row, amount in _stated(rule, old).items():
                if row in after and after[row] != amount:
                    where = "" if row is None else f" for {row}"
                    changing.setdefault(amount, []).append((at.split("#")[1], where, after[row]))
    return changing


def _year_ends(
    join: join_tool.Join, all_series: Iterable[join_tool.Series]
) -> Iterator[tuple[join_tool.Series, join_tool.SeriesPeriod, dict]]:
    """Each joined period that a later one follows, with the amounts that change then."""
    for series in all_series:
        used = [period for period in series.periods if period.modules[0] in join.payloads]
        modules: tuple[str, ...] = ()
        for period in used[:-1]:
            # A joined rule stays where its first period defines it.
            modules += period.modules
            yield series, period, _changing_amounts(modules, period.end, join.payloads)


def changing_amounts(join: join_tool.Join, all_series: Iterable[join_tool.Series]) -> set[Decimal]:
    return {amount for _, _, changing in _year_ends(join, all_series) for amount in changing}


def find_stops(
    join: join_tool.Join | None,
    all_series: Iterable[join_tool.Series],
    scope: Iterable[str],
    modules: Mapping[str, Mapping[str, Any]],
) -> tuple[Stop, ...]:
    """Every rule that the program would carry over with a copied old amount."""
    if join is None:
        return ()
    scope = sorted(scope)
    found: dict[str, Stop] = {}
    for series, period, changing in _year_ends(join, all_series):
        for module in scope:
            if module in join.payloads:
                continue
            for at, rule in _rules(module, modules[module]):
                version = _in_force(rule, period.end, at)
                if version is None or version is not _in_force(rule, period.end + _DAY, at):
                    continue
                copies = [(a, *copied) for a in _held(rule, version) for copied in changing.get(a, ())]
                if copies and (at not in found or period.end < found[at].last_day):
                    first = join_tool._date(version["effective_from"], at)
                    found[at] = Stop(at, first, period.end, series.id, _reason(copies, period))
    return tuple(found[at] for at in sorted(found))


def _reason(copies: list[tuple[Decimal, str, str, Decimal]], period: join_tool.SeriesPeriod) -> str:
    amount, name, row, new = min(copies, key=lambda copy: (copy[0], copy[1], copy[2]))
    others = len({copy[0] for copy in copies}) - 1
    more = f", and {others} more such amount{'s' * (others > 1)}" if others else ""
    return (
        f"Has {amount} in its own text{more}. {name}{row} is {amount} until "
        f"{long_date(period.end)} and {new} after it. Nothing gives this rule the new amount."
    )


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
    spec: Path,
    join: join_tool.Join | None,
    all_series: Iterable[join_tool.Series],
    scope: Iterable[str],
    modules: Mapping[str, Mapping[str, Any]],
) -> join_tool.Join | None:
    """The join with the stops of the program ``spec``, if it has a record.

    A stop of the record that finds nothing any more does nothing: the module has
    been encoded again. A copied amount that the record doesn't name is refused.
    """
    record = record_path(spec)
    if join is None or not record.is_file():
        return join
    stops = find_stops(join, all_series, scope, modules)
    declared = {stop["rule"] for stop in json.loads(record.read_text())["stops"]}
    unnamed = [stop for stop in stops if stop.rule not in declared]
    if unnamed:
        raise DatedRuleStopError(
            f"{record.name} has no stop for "
            + "; ".join(f"{stop.rule}: {stop.reason}" for stop in unnamed)
            + " Run tools/extend_program_years.py for this program."
        )
    ends: dict[str, dict[str, dt.date]] = {}
    for stop in stops:
        module, name = stop.rule.split("#", 1)
        ends.setdefault(module, {})[name] = stop.last_day
    payloads = {module: _ended(modules[module], names, module) for module, names in ends.items()}
    # One entry for each stop, in the form of a joined series: whoever reads the
    # report finds every changed module, with its digest, in the same place.
    report = tuple(
        {
            "series": stop.series,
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
