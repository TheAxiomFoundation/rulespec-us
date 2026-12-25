"""Join the dated versions of one rule that two fiscal years publish separately.

A yearly source document is encoded as its own module, so the FY2026 and the
FY2027 module of one program both define, for example, ``snap_maximum_allotment``.
Imports flatten into one namespace, and the engine refuses two derived rules
with one name. A program could therefore hold only one fiscal year.

This step runs between composing and compiling. For a program whose imports
reach two or more periods of a series declared in
``.axiom/dated-rule-series.json``, it gives the composer and the engine a staged
copy of the corpus in which the same-named rules of those periods are one rule
with several dated versions. The engine then selects the version by the date of
the requested period, as it does for any rule with several versions. No file in
the repository changes, no module's import changes, and a program that does not
reach two periods of a series is built exactly as before.

The rule
--------
Rules of one name are joined only when all of this holds:

1. Their modules are declared members of one series. A shared name alone never
   joins: two unrelated modules can use one name with one shape.
2. Every field the engine executes is equal: kind, dtype, unit, entity, period,
   ``indexed_by``, rounding and any other non-descriptive field. The versions
   have one form (formula or table), and tables have equal index keys.
3. The declared periods are adjacent: each starts the day after the one before
   it ends. An overlap or a gap is refused.
4. The versions of each rule cover its declared period exactly, from the first
   day to the last, without an overlap or a gap. Only an amount of an earlier
   period that a later page prints again may lie before it.

An end date that a module leaves out is the one thing the declaration supplies.
The FY2026 modules state "effective October 1, 2025 through September 30, 2026"
in their text and give their versions no ``effective_to``. Read alone, such a
version applies forever, so it would overlap every later year, and it would
answer again once the last joined year ends. The joined copy closes it on the
declared last day of its period.

A rule that an earlier period defines and a later one does not would keep its
old amount without a message. That is refused unless the series lists the name
under ``carried_forward`` with the reason.

A new page often prints last year's amounts beside the new ones, so its module
holds both years under one name. The earlier period's module already gives those
days. The version of the later module goes only when it starts and ends with
versions of the earlier one and has their content; a difference is refused,
because then one of the two modules is wrong.

A reading note (``module.interpretations``) goes with the rules it affects, so
an open question about one year's text stays in the joined program.

Source relations
----------------
The engine executes one type, ``sets``: every version of the target becomes a
version of the value, whatever its date. It finds both by module and name. A
relation of the first period in use therefore stays where it is: its module
keeps the joined rule, and the target gets the amounts of all the years. A later
module may leave the relation out. If it states the same relation (every field
equal, and a ``value`` that names the same joined rule), its copy goes. A
relation that only a later module has would also apply to the years before it, so
it is refused. So is a ``sets`` relation that would overwrite a joined rule, and
a second one that gives another value to the same target.

The declaration
---------------
``periods`` are in date order. ``from`` and ``to`` are the first and last day
that the source document states, and ``source`` says where it states them.
``modules`` lists every module that encodes the document: a program that uses a
period must import all of them.

Everything else is refused with the names and modules involved. That includes a
member module with a data relation or a derived relation, because the engine
binds the name of one by the module of the formula that reads it, and a name of
a member module that a module outside the series also defines. A duplicate name
outside a declared series is not touched here. The engine refuses it for derived
rules, as before; the pinned engine and composer do not refuse a duplicate
parameter.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

SERIES_PATH = Path(".axiom") / "dated-rule-series.json"
SERIES_FORMAT = "rulespec-dated-rule-series/v1"

# Fields the engine never executes. Every other field of two joined rules must
# be equal, so a field added to RuleSpec later is compared by default.
DESCRIPTIVE_RULE_FIELDS = frozenset(
    {"name", "versions", "metadata", "source", "source_url", "sources", "label", "description"}
)
JOINABLE_KINDS = frozenset({"parameter", "derived"})
SOURCE_RELATION = "source_relation"
VERSION_FIELDS = frozenset({"effective_from", "effective_to", "formula", "values"})
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_DAY = dt.timedelta(days=1)


class DatedRuleJoinError(ValueError):
    """A join that the rule above does not allow."""


@dataclass(frozen=True)
class SeriesPeriod:
    start: dt.date
    end: dt.date
    source: str
    modules: tuple[str, ...]
    carried_forward: Mapping[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.start} to {self.end}"


@dataclass(frozen=True)
class Series:
    id: str
    periods: tuple[SeriesPeriod, ...]


@dataclass(frozen=True)
class Join:
    """Replacement payloads for the member modules, and what was done."""

    payloads: Mapping[str, Mapping[str, Any]]
    report: tuple[Mapping[str, Any], ...]


def module_id(target: str) -> str:
    """The module of an import target, without a ``#rule`` fragment."""
    return target.split("#", 1)[0].strip()


# --- the declared series ----------------------------------------------------


def _date(value: Any, where: str) -> dt.date:
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    if isinstance(value, str) and _DATE.fullmatch(value):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            pass
    raise DatedRuleJoinError(f"{where}: {value!r} is not a YYYY-MM-DD date")


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DatedRuleJoinError(f"{where} must be a non-empty string")
    return " ".join(value.split())


def _fields(raw: Any, where: str, required: set[str], optional: set[str] = frozenset()) -> Mapping:
    if not isinstance(raw, Mapping):
        raise DatedRuleJoinError(f"{where} must be a mapping")
    missing = sorted(required - set(raw))
    unknown = sorted(str(key) for key in set(raw) - required - optional)
    if missing or unknown:
        raise DatedRuleJoinError(f"{where}: missing fields {missing}, unknown fields {unknown}")
    return raw


def _list(raw: Any, where: str) -> list:
    if not isinstance(raw, list) or not raw:
        raise DatedRuleJoinError(f"{where} must be a non-empty list")
    return raw


def parse_series(raw: Any, where: str = str(SERIES_PATH)) -> tuple[Series, ...]:
    document = _fields(raw, where, {"format", "series"})
    if document["format"] != SERIES_FORMAT:
        raise DatedRuleJoinError(f"{where}: format must be {SERIES_FORMAT}")
    result: list[Series] = []
    owner: dict[str, str] = {}
    for item in _list(document["series"], f"{where}: series"):
        item = _fields(item, f"{where}: series entry", {"id", "periods"})
        series_id = _text(item["id"], f"{where}: series id")
        if any(series.id == series_id for series in result):
            raise DatedRuleJoinError(f"{where}: series {series_id} is declared twice")
        periods: list[SeriesPeriod] = []
        for raw_period in _list(item["periods"], f"{where}: {series_id} periods"):
            at = f"{where}: {series_id} period {len(periods) + 1}"
            raw_period = _fields(
                raw_period, at, {"from", "to", "source", "modules"}, {"carried_forward"}
            )
            start, end = _date(raw_period["from"], at), _date(raw_period["to"], at)
            if end < start:
                raise DatedRuleJoinError(f"{at}: ends {end}, before it starts {start}")
            if periods and start <= periods[-1].end:
                raise DatedRuleJoinError(
                    f"{at}: starts {start}, which overlaps the period {periods[-1].label}"
                )
            if periods and start != periods[-1].end + _DAY:
                raise DatedRuleJoinError(
                    f"{at}: starts {start}, which leaves a gap after the period {periods[-1].label}"
                )
            modules = tuple(
                _text(module, f"{at} module") for module in _list(raw_period["modules"], f"{at} modules")
            )
            for module in modules:
                if module_id(module) != module or ":" not in module:
                    raise DatedRuleJoinError(f"{at}: {module!r} is not a module target")
                if module in owner:
                    raise DatedRuleJoinError(f"{at}: {module} is already in {owner[module]}")
                owner[module] = f"{series_id} period {len(periods) + 1}"
            carried = raw_period.get("carried_forward") or {}
            if not isinstance(carried, Mapping):
                raise DatedRuleJoinError(f"{at}: carried_forward must map a rule name to a reason")
            periods.append(
                SeriesPeriod(
                    start=start,
                    end=end,
                    source=_text(raw_period["source"], f"{at} source"),
                    modules=modules,
                    carried_forward={
                        _text(name, f"{at} carried_forward name"): _text(
                            reason, f"{at} carried_forward {name}"
                        )
                        for name, reason in carried.items()
                    },
                )
            )
        if len(periods) < 2:
            raise DatedRuleJoinError(f"{where}: {series_id} needs at least two periods")
        if periods[-1].carried_forward:
            raise DatedRuleJoinError(
                f"{where}: {series_id} carries rules forward from its last period {periods[-1].label}"
            )
        result.append(Series(id=series_id, periods=tuple(periods)))
    return tuple(result)


def load_series(root: Path) -> tuple[Series, ...]:
    path = root / SERIES_PATH
    if not path.exists():
        return ()
    return parse_series(json.loads(path.read_text()))


# --- the join ---------------------------------------------------------------


def import_closure(
    roots: Iterable[str], modules: Mapping[str, Mapping[str, Any]]
) -> tuple[str, ...]:
    """Every module the roots import, directly or through another module."""
    seen: dict[str, None] = {}
    pending = [module_id(root) for root in roots]
    while pending:
        target = pending.pop()
        if target in seen:
            continue
        seen[target] = None
        pending += [module_id(str(item)) for item in modules.get(target, {}).get("imports") or ()]
    return tuple(sorted(seen))


def _rules(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [rule for rule in payload.get("rules") or () if isinstance(rule, Mapping)]


def _versions(rule: Mapping[str, Any], at: str) -> list[dict[str, Any]]:
    versions = rule.get("versions")
    if not isinstance(versions, list) or not versions:
        raise DatedRuleJoinError(f"{at} has no versions list")
    for version in versions:
        if not isinstance(version, Mapping) or set(version) - VERSION_FIELDS:
            raise DatedRuleJoinError(f"{at} has a version with fields this join does not read")
        if ("formula" in version) == ("values" in version):
            raise DatedRuleJoinError(f"{at} has a version without exactly one of formula and values")
        if "values" in version and not isinstance(version["values"], Mapping):
            raise DatedRuleJoinError(f"{at} has a table that is not a mapping")
    return [dict(version) for version in versions]


def _version_form(version: Mapping[str, Any]) -> tuple:
    if "formula" in version:
        return ("formula",)
    return ("table", tuple(sorted(version["values"], key=str)))


def _content(version: Mapping[str, Any]) -> Any:
    """What the engine executes of a version.

    323 equals '323.00'. The engine skips the line breaks and indents of a
    formula, except inside a string or at the end of a comment.
    """
    if "values" in version:
        return dict(version["values"])
    formula = version["formula"]
    text = str(formula).lower() if isinstance(formula, bool) else str(formula).strip()
    if _NUMBER.fullmatch(text):
        return Decimal(text)
    return text if re.search("[\"'#]", text) else " ".join(text.split())


def _shown(content: Any, other: Any) -> str:
    """A version's content for a message; of two tables only the cells that differ."""
    if isinstance(content, dict) and isinstance(other, dict):
        content = {
            key: value for key, value in content.items() if key not in other or other[key] != value
        }
    return " ".join(str(content).split())


def _without_reprints(
    name: str,
    versions: list[dict[str, Any]],
    period: SeriesPeriod,
    module: str,
    given: list[tuple[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    """The versions without those that repeat an earlier period's amounts.

    ``given`` holds the versions that the earlier modules give, each with an
    end. A version that ends before the period must start and end with versions
    of them and equal each one. What is not clearly such a version stays, and
    ``_covering_versions`` refuses it.
    """
    passed: dt.date | None = None
    for index, version in enumerate(versions):
        start = _date(version.get("effective_from"), f"{module}#{name} effective_from")
        end = version.get("effective_to")
        end = None if end is None else _date(end, f"{module}#{name} effective_to")
        if end is None or end >= period.start or end < start or (passed and start <= passed):
            return versions[index:]
        passed = end
        same_days = []
        for owner, earlier in given:
            first = _date(earlier["effective_from"], owner)
            last = _date(earlier["effective_to"], owner)
            if first <= end and start <= last:
                same_days.append((first, last, owner, _content(earlier)))
        own = _content(version)
        if not same_days:
            raise DatedRuleJoinError(
                f"{name} has a version for {start} to {end} in {module}, before {period.start}, "
                "and no earlier period of the program gives those days"
            )
        for first, last, owner, content in same_days:
            if content != own:
                raise DatedRuleJoinError(
                    f"{name} is {_shown(own, content)} in {module} but {_shown(content, own)} in "
                    f"{owner} for {max(first, start)} to {min(last, end)}; one of them is wrong"
                )
        if (same_days[0][0], same_days[-1][1]) != (start, end):
            raise DatedRuleJoinError(
                f"{name} has one amount for {start} to {end} in {module} but for "
                f"{same_days[0][0]} to {same_days[-1][1]} in {same_days[0][2]}; one of them is wrong"
            )
    return []


def _covering_versions(
    versions: list[dict[str, Any]], period: SeriesPeriod, at: str, *, closes: bool
) -> list[dict[str, Any]]:
    """The versions of a rule, checked to cover the period exactly.

    ``closes`` puts the period's last day on an open last version. It is set
    when a later period follows; the last period in use stays as published.
    """
    expected = period.start
    for index, version in enumerate(versions):
        start = _date(version.get("effective_from"), f"{at} effective_from")
        if start != expected:
            problem = "overlaps" if start < expected else "leaves a gap before"
            raise DatedRuleJoinError(
                f"{at} has a version from {start} that {problem} {expected}; "
                f"its versions must cover {period.label} exactly"
            )
        end = version.get("effective_to")
        if end is None:
            if index != len(versions) - 1:
                raise DatedRuleJoinError(
                    f"{at} has a version from {start} with no end that overlaps its next version"
                )
            if closes:
                version["effective_to"] = period.end.isoformat()
            return versions
        end = _date(end, f"{at} effective_to")
        if end < start:
            raise DatedRuleJoinError(f"{at} has a version that ends {end}, before it starts {start}")
        if end > period.end:
            raise DatedRuleJoinError(
                f"{at} has a version to {end} that overlaps the period after {period.label}"
            )
        expected = end + _DAY
    if expected != period.end + _DAY:
        raise DatedRuleJoinError(
            f"{at} ends {expected - _DAY}, which leaves a gap before the end of {period.label}"
        )
    return versions


def _joined_text(rules: list[tuple[SeriesPeriod, Mapping[str, Any]]], key: str) -> Any:
    values = [rule.get(key) for _, rule in rules]
    if all(value == values[0] for value in values):
        return values[0]
    return "; ".join(
        f"{period.label}: {value}" for (period, _), value in zip(rules, values) if value is not None
    )


def _join_rule(
    name: str, defined: list[tuple[SeriesPeriod, str, Mapping[str, Any]]]
) -> dict[str, Any]:
    _, first_module, first = defined[0]
    versions: list[dict[str, Any]] = []
    given: list[tuple[str, dict[str, Any]]] = []
    for position, (period, module, rule) in enumerate(defined):
        at = f"{module}#{name}"
        different = {
            key: (first.get(key), rule.get(key))
            for key in sorted((set(first) | set(rule)) - DESCRIPTIVE_RULE_FIELDS)
            if first.get(key) != rule.get(key)
        }
        if different:
            raise DatedRuleJoinError(
                f"{first_module}#{name} and {at} have different shapes: "
                + ", ".join(f"{key} {a!r} against {b!r}" for key, (a, b) in different.items())
            )
        own = _versions(rule, at)
        if given:
            own = _without_reprints(name, own, period, module, given)
        own = _covering_versions(own, period, at, closes=position < len(defined) - 1)
        versions += own
        given += [(module, version) for version in own]
    forms = {_version_form(version) for version in versions}
    if len(forms) != 1:
        raise DatedRuleJoinError(
            f"{name} has versions of different forms in "
            + ", ".join(module for _, module, _ in defined)
            + ": "
            + " against ".join(str(form) for form in sorted(forms, key=str))
        )
    joined = {**first, "versions": versions}
    for key in ("source", "source_url"):
        text = _joined_text([(period, rule) for period, _, rule in defined], key)
        if text is not None:
            joined[key] = text
    return joined


def _move_interpretations(
    replacements: dict[str, Mapping[str, Any]],
    home: Mapping[str, Mapping[str, str]],
    starts: Mapping[str, str],
) -> None:
    """Keep each reading note in the module that holds the rules it affects.

    An engine that knows ``module.interpretations`` refuses a note whose
    ``affects`` names a rule of another module. ``home`` gives, for a module, the
    ``module#name`` that now stands for each rule the join took out of it. Two
    years can use one note id, and an id is unique in a module, so the note that
    moves then gets the first day of its period, from ``starts``, at the end of
    its id.
    """

    notes = {}
    for module in replacements:
        metadata = replacements[module].get("module")
        listed = metadata.get("interpretations") if isinstance(metadata, Mapping) else None
        if listed is not None:
            notes[module] = listed
    if not any(home.get(module) for module in notes):
        return
    staged: dict[str, list[Any]] = {module: [] for module in replacements}
    moved = []
    for module, listed in notes.items():
        if not isinstance(listed, list):
            raise DatedRuleJoinError(f"{module}: module.interpretations is not a list")
        for note in listed:
            affects = note.get("affects") if isinstance(note, Mapping) else None
            if not isinstance(affects, list) or not all(isinstance(n, str) for n in affects):
                raise DatedRuleJoinError(f"{module}: an interpretation has no list of rule names")
            groups: dict[str, list[Any]] = {}
            for name in affects:
                holder, new = home.get(module, {}).get(name, f"{module}#{name}").split("#", 1)
                groups.setdefault(holder, []).append(new)
            if set(groups) <= {module}:
                staged[module].append(note)
                continue
            for target, names in groups.items():
                part = {**note, "affects": names}
                (staged[module] if target == module else moved).append(
                    part if target == module else (module, target, part)
                )
    for module, target, note in moved:
        ids = {other.get("id") for other in staged[target]}
        if note.get("id") in ids:
            note["id"] = f"{note['id']}-{starts[module]}"
        if note.get("id") in ids:
            raise DatedRuleJoinError(
                f"interpretation {note['id']} of {module} moves to {target} with its rule, "
                "but that module already has an interpretation with this id"
            )
        staged[target].append(note)
    for module, listed in staged.items():
        if listed == notes.get(module, []):
            continue
        payload = replacements[module]
        metadata = payload.get("module") or {}
        if not isinstance(metadata, Mapping):
            raise DatedRuleJoinError(f"{module}: module is not a mapping")
        metadata = {**metadata, "interpretations": listed}
        if not listed:
            del metadata["interpretations"]
        replacements[module] = {**payload, "module": metadata}


def _relation(rule: Mapping[str, Any], at: str) -> dict[str, Any]:
    relation = rule.get(SOURCE_RELATION)
    if not isinstance(relation, Mapping):
        raise DatedRuleJoinError(f"{at} has no {SOURCE_RELATION} mapping")
    # The engine reads a reference without its outer spaces.
    return {key: v.strip() if isinstance(v, str) else v for key, v in relation.items()}


def _repeated_relations(
    relations: list[tuple[int, str, Mapping[str, Any]]],
    homes: Mapping[str, str],
    first: SeriesPeriod,
) -> dict[str, str]:
    """Each later relation that the first period has too -> the one that stays.

    ``homes`` gives, for every definition of a joined rule, the one that stays.
    """

    def fields(rule: Mapping[str, Any], at: str) -> dict[str, Any]:
        relation = _relation(rule, at)
        if isinstance(relation.get("value"), str):
            relation["value"] = homes.get(relation["value"], relation["value"])
        others = {
            key: value
            for key, value in rule.items()
            if key == "versions" or key not in DESCRIPTIVE_RULE_FIELDS | {SOURCE_RELATION}
        }
        return {**{f"rule field {key}": value for key, value in others.items()}, **relation}

    kept: dict[str, dict[str, Any]] = {}
    repeated: dict[str, str] = {}
    for position, module, rule in relations:
        at = f"{module}#{rule['name']}"
        own = fields(rule, at)
        if position == 0:
            kept[at] = own
            continue
        same = [other for other, theirs in kept.items() if theirs == own]
        if same:
            repeated[at] = same[0]
            continue
        problem = "a relation that only a later period states would also apply before it"
        for other, theirs in kept.items():
            if theirs.get("target") == own.get("target"):
                problem = f"{other} differs in " + ", ".join(
                    f"{key} ({own.get(key)!r} against {theirs.get(key)!r})"
                    for key in sorted(set(own) | set(theirs))
                    if own.get(key) != theirs.get(key)
                )
                break
        raise DatedRuleJoinError(
            f"{at} is a source relation that no module for {first.label} has: {problem}"
        )
    return repeated


def _check_relations(
    scope: Iterable[str],
    modules: Mapping[str, Mapping[str, Any]],
    homes: Mapping[str, str],
    members: set[str],
    repeated: Mapping[str, str],
) -> None:
    """Refuse a relation of the program that the join would break or change."""
    setters: dict[str, list[tuple[str, str, str]]] = {}
    for target in sorted(scope):
        for rule in _rules(modules.get(target, {})):
            at = f"{target}#{rule.get('name')}"
            if at in repeated or not isinstance(rule.get(SOURCE_RELATION), Mapping):
                continue
            relation = _relation(rule, at)
            for value in relation.values():
                if isinstance(value, str) and homes.get(value, value) != value:
                    raise DatedRuleJoinError(
                        f"{at} refers to {value}, which the join moves to {module_id(homes[value])}"
                    )
            # The other types of relation execute nothing.
            overwritten = relation.get("target")
            if relation.get("type") != "sets" or not isinstance(overwritten, str):
                continue
            if overwritten in homes or (target in members and module_id(overwritten) in members):
                raise DatedRuleJoinError(
                    f"{at} sets {overwritten}, a rule of the series: it would overwrite the "
                    "amounts of every joined period"
                )
            setters.setdefault(overwritten, []).append((target, at, str(relation.get("value"))))
    for overwritten, found in setters.items():
        # The engine lets the last one win for all dates, without a message.
        if len({value for _, _, value in found}) > 1 and any(m in members for m, _, _ in found):
            raise DatedRuleJoinError(
                f"{overwritten} is set to different values by "
                + " and ".join(at for _, at, _ in found)
            )


def _join_series(
    series: Series, scope: frozenset[str], modules: Mapping[str, Mapping[str, Any]]
) -> tuple[dict[str, Mapping[str, Any]], Mapping[str, Any]] | None:
    used = [index for index, period in enumerate(series.periods) if scope & set(period.modules)]
    if len(used) < 2:
        return None
    if used != list(range(used[0], used[-1] + 1)):
        skipped = [series.periods[i].label for i in range(used[0], used[-1]) if i not in used]
        raise DatedRuleJoinError(
            f"series {series.id}: the program leaves a gap; it does not import {', '.join(skipped)}"
        )
    periods = [series.periods[index] for index in used]
    absent = sorted(
        module for period in periods for module in period.modules if module not in scope
    )
    if absent:
        raise DatedRuleJoinError(
            f"series {series.id}: the program uses {' and '.join(p.label for p in periods)} "
            f"but does not import every module of those periods: {', '.join(absent)}"
        )

    # name -> its one definition in each period, in period order.
    defined: dict[str, list[tuple[int, str, Mapping[str, Any]]]] = {}
    relations: list[tuple[int, str, Mapping[str, Any]]] = []
    for position, period in enumerate(periods):
        for module in period.modules:
            for rule in _rules(modules[module]):
                name = rule.get("name")
                if not isinstance(name, str) or not name:
                    raise DatedRuleJoinError(f"{module} has a rule without a name")
                if rule.get("kind") == SOURCE_RELATION:
                    relations.append((position, module, rule))
                    continue
                if rule.get("kind") not in JOINABLE_KINDS:
                    # The engine binds the name of a data relation or a derived
                    # relation by the module of the formula that reads it, and a
                    # joined formula moves.
                    raise DatedRuleJoinError(
                        f"{module}#{name} is a {rule.get('kind')!r} rule; a module of a joined "
                        "series may hold only parameter and derived rules and source relations"
                    )
                entries = defined.setdefault(name, [])
                if entries and entries[-1][0] == position:
                    raise DatedRuleJoinError(
                        f"{name} is defined twice for {period.label}: {entries[-1][1]} and {module}"
                    )
                entries.append((position, module, rule))

    for _, module, rule in relations:
        if rule["name"] in defined:
            raise DatedRuleJoinError(
                f"{module}#{rule['name']} is a source relation, and "
                f"{defined[rule['name']][0][1]} has a rule with its name"
            )

    last = len(periods) - 1
    unmatched = []
    for name, entries in defined.items():
        positions = [position for position, _, _ in entries]
        if positions != list(range(positions[0], positions[-1] + 1)):
            raise DatedRuleJoinError(
                f"{name} leaves a gap: it is defined for "
                + " and ".join(periods[position].label for position in positions)
                + " but not between them"
            )
        if positions[-1] < last and name not in periods[positions[-1]].carried_forward:
            unmatched.append(f"{entries[-1][1]}#{name}")
    if unmatched:
        raise DatedRuleJoinError(
            f"series {series.id}: these rules have no version for the next period and are not "
            f"listed under carried_forward: {', '.join(sorted(unmatched))}"
        )
    for position, period in enumerate(periods[:-1]):
        for name in period.carried_forward:
            entries = defined.get(name, [])
            if not entries or entries[-1][0] != position:
                raise DatedRuleJoinError(
                    f"series {series.id}: carried_forward lists {name} for {period.label}, but that "
                    "period does not define it or a later period does"
                )
            _, module, rule = entries[-1]
            if _versions(rule, f"{module}#{name}")[-1].get("effective_to") is not None:
                raise DatedRuleJoinError(
                    f"series {series.id}: carried_forward lists {name}, but its last version in "
                    f"{module} has an end date, so it has no amount to carry"
                )

    joined = {name: entries for name, entries in defined.items() if len(entries) > 1}
    members = {module for period in periods for module in period.modules}
    homes = {
        f"{module}#{name}": f"{entries[0][1]}#{name}"
        for name, entries in joined.items()
        for _, module, _ in entries
    }
    repeated = _repeated_relations(relations, homes, periods[0])
    for target in sorted(scope - members):
        for rule in _rules(modules.get(target, {})):
            # Not only joined names: the pinned engine lets one of two
            # parameters with one name win without a message.
            if rule.get("name") in defined:
                raise DatedRuleJoinError(
                    f"{rule['name']} is defined in series {series.id} and {target} defines it too"
                )
    _check_relations(scope, modules, homes, members, repeated)

    # Each joined rule stays where its first period defines it, because that is
    # where existing importers read it; the later definitions go.
    replacements: dict[str, Mapping[str, Any]] = {}
    for position, period in enumerate(periods):
        for module in period.modules:
            rules = []
            for rule in _rules(modules[module]):
                if f"{module}#{rule['name']}" in repeated:
                    continue
                entries = joined.get(rule["name"])
                if entries is None:
                    rules.append(rule)
                elif entries[0][0] == position:
                    rules.append(
                        _join_rule(rule["name"], [(periods[p], m, r) for p, m, r in entries])
                    )
            replacements[module] = {**modules[module], "rules": rules}
    home: dict[str, dict[str, str]] = {}
    for old, new in {**homes, **repeated}.items():
        if old != new:
            module, name = old.split("#", 1)
            home.setdefault(module, {})[name] = new
    starts = {module: period.start.isoformat() for period in periods for module in period.modules}
    _move_interpretations(replacements, home, starts)
    report = {
        "series": series.id,
        "periods": [
            {
                "from": period.start.isoformat(),
                "to": period.end.isoformat(),
                "source": period.source,
                "modules": list(period.modules),
                "carried_forward": dict(sorted(period.carried_forward.items())),
            }
            for period in periods
        ],
        "joined_rules": sorted(joined),
    }
    return replacements, report


def join_dated_rules(
    all_series: Iterable[Series],
    scope: Iterable[str],
    modules: Mapping[str, Mapping[str, Any]],
) -> Join | None:
    """Join every series of which ``scope`` reaches two periods.

    ``scope`` is the program's import closure and ``modules`` maps a module
    target to its parsed payload. Returns None when nothing is to be joined.
    """
    scope = frozenset(scope)
    payloads: dict[str, Mapping[str, Any]] = {}
    report = []
    for series in all_series:
        result = _join_series(series, scope, modules)
        if result is not None:
            payloads.update(result[0])
            report.append(result[1])
    return Join(payloads=payloads, report=tuple(report)) if report else None


# --- the joined copy of a module --------------------------------------------


def refuse_scalars_a_rewrite_changes(source: Path) -> None:
    """Refuse a module whose parsed values can differ from what the engine reads.

    The engine reads YAML 1.2; the parser here reads 1.1. For example ``0777``
    is 777 there and 511 here, and ``yes`` is a string there and true here.
    """
    text = source.read_text()
    for token in yaml.scan(text, Loader=yaml.SafeLoader):
        if isinstance(token, yaml.TagToken):
            raise DatedRuleJoinError(
                f"{source.name}:{token.start_mark.line + 1}: explicit YAML tag"
            )
    pending = [yaml.compose(text, Loader=yaml.SafeLoader)]
    while pending:
        node = pending.pop()
        if isinstance(node, yaml.MappingNode):
            keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
            if len(keys) != len(set(keys)) or len(keys) != len(node.value) or "<<" in keys:
                raise DatedRuleJoinError(
                    f"{source.name}:{node.start_mark.line + 1}: unclear mapping keys"
                )
            pending += [item for pair in node.value for item in pair]
        elif isinstance(node, yaml.SequenceNode):
            pending += node.value
        elif isinstance(node, yaml.ScalarNode):
            kind, text = node.tag.rsplit(":", 1)[-1], node.value
            same = {
                # A 1.2 number that the 1.1 writer leaves without its quotes.
                "str": lambda: not re.fullmatch(
                    r"[-+]?(([0-9]+\.?[0-9]*|\.[0-9]+)[eE][-+]?[0-9]+|0o[0-7]+|\.[0-9]+)", text
                ),
                "int": lambda: re.fullmatch(r"-?(0|[1-9][0-9]*)", text),
                "float": lambda: re.fullmatch(r"-?[0-9]+\.[0-9]+", text)
                and Decimal(repr(float(text))) == Decimal(text),
                "bool": lambda: text in ("true", "false"),
                "timestamp": lambda: re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text),
            }.get(kind, lambda: True)
            if not same():
                raise DatedRuleJoinError(
                    f"{source.name}:{node.start_mark.line + 1}: {text} can change when the module "
                    "is rewritten for a join; quote it or write it in plain form"
                )
