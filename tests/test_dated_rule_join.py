"""The join of two fiscal years' same-named rules (tools/dated_rule_join.py).

These tests need no engine. The executable contracts are in
tests/test_snap_fiscal_year_join.py.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import dated_rule_join as join  # noqa: E402

Y1, Y2, Y3 = "us:policies/a/y1", "us:policies/a/y2", "us:policies/a/y3"
USER = "us:statutes/1/1"


def rule(name="amount", start="2025-10-01", end=None, **changes):
    version = {"effective_from": start, "formula": "1"}
    if end:
        version["effective_to"] = end
    base = {
        "name": name,
        "kind": "derived",
        "entity": "Household",
        "dtype": "Money",
        "period": "Month",
        "unit": "USD",
        "source": f"notice {start[:4]}",
        "versions": [version],
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not None}


def table(start, end=None, keys=(1, 2)):
    version = {"effective_from": start, "values": {key: key * 100 for key in keys}}
    if end:
        version["effective_to"] = end
    return rule(
        "table", kind="parameter", entity=None, period=None, indexed_by="household_size", versions=[version]
    )


def series(*periods, carried=None):
    periods = periods or (
        ("2025-10-01", "2026-09-30", [Y1]),
        ("2026-10-01", "2027-09-30", [Y2]),
    )
    raw = [
        {"from": start, "to": end, "source": "notice", "modules": modules}
        for start, end, modules in periods
    ]
    if carried:
        raw[0]["carried_forward"] = carried
    return join.parse_series(
        {"format": join.SERIES_FORMAT, "series": [{"id": "s", "periods": raw}]}
    )


def run(first, second, *, declared=None, extra=None, scope=None):
    modules = {
        Y1: {"format": "rulespec/v1", "rules": first},
        Y2: {"format": "rulespec/v1", "rules": second},
        USER: {"format": "rulespec/v1", "imports": [f"{Y1}#amount"], "rules": []},
        **(extra or {}),
    }
    before = copy.deepcopy(modules)
    closure = join.import_closure(scope or modules, modules)
    try:
        return join.join_dated_rules(declared or series(), closure, modules)
    finally:
        assert modules == before, "the join must not change the parsed modules"


def test_open_first_year_is_joined_and_closed_on_its_declared_last_day() -> None:
    first, second = rule(), rule(start="2026-10-01", end="2027-09-30")
    result = run([first, table("2025-10-01")], [second, table("2026-10-01", "2027-09-30"), rule("new", "2026-10-01")])
    assert result is not None
    joined, joined_table = result.payloads[Y1]["rules"]
    # Closing 2025-26 matters after September 2027: an open first version would
    # apply again there, because the 2026-27 version has ended.
    assert joined["versions"] == [
        {"effective_from": "2025-10-01", "effective_to": "2026-09-30", "formula": "1"},
        {"effective_from": "2026-10-01", "effective_to": "2027-09-30", "formula": "1"},
    ]
    assert joined["source"] == (
        "2025-10-01 to 2026-09-30: notice 2025; 2026-10-01 to 2027-09-30: notice 2026"
    )
    assert [v["values"] for v in joined_table["versions"]] == [{1: 100, 2: 200}] * 2
    # The later module keeps only what the earlier one does not define.
    assert [r["name"] for r in result.payloads[Y2]["rules"]] == ["new"]
    assert result.report[0]["joined_rules"] == ["amount", "table"]
    assert USER not in result.payloads


def test_last_year_keeps_its_published_open_end() -> None:
    result = run([rule()], [rule(start="2026-10-01")])
    assert "effective_to" not in result.payloads[Y1]["rules"][0]["versions"][-1]


def test_versions_inside_one_year_are_kept() -> None:
    split = rule(
        versions=[
            {"effective_from": "2025-10-01", "effective_to": "2026-02-28", "formula": "1"},
            {"effective_from": "2026-03-01", "formula": "2"},
        ]
    )
    joined = run([split], [rule(start="2026-10-01")]).payloads[Y1]["rules"][0]
    assert [v.get("effective_to") for v in joined["versions"]] == ["2026-02-28", "2026-09-30", None]


def note(*affects, id="reading"):
    return {"id": id, "status": "open", "affects": list(affects)}


def run_with_notes(first, second, second_rules=()):
    def module(rules, notes):
        return {"module": {"summary": "s", "interpretations": notes}, "rules": rules}

    late = [rule(start="2026-10-01"), *second_rules]
    extra = {Y1: module([rule()], first), Y2: module(late, second)}
    payloads = run([], [], extra=extra).payloads
    return [payloads[y]["module"].get("interpretations") for y in (Y1, Y2)]


def test_a_reading_note_goes_with_the_rule_it_affects() -> None:
    assert run_with_notes([], [note("amount")]) == [[note("amount")], None]
    assert run_with_notes([note("amount", id="old")], [note("amount")]) == [
        [note("amount", id="old"), note("amount")],
        None,
    ]


def test_a_reading_note_of_moved_and_kept_rules_is_split() -> None:
    kept = [rule("new", "2026-10-01")]
    assert run_with_notes([], [note("amount", "new")], kept) == [[note("amount")], [note("new")]]


def test_a_reading_note_of_kept_rules_stays() -> None:
    kept = [rule("new", "2026-10-01")]
    first, second = [note("amount")], [note("new")]
    assert run_with_notes(first, second, kept) == [first, second]


def test_a_reading_note_with_an_id_of_the_other_year_gets_its_first_day() -> None:
    late = "reading-2026-10-01"
    assert run_with_notes([note("amount")], [note("amount")]) == [
        [note("amount"), note("amount", id=late)],
        None,
    ]
    with pytest.raises(join.DatedRuleJoinError, match="already has an interpretation with this id"):
        run_with_notes([note("amount"), note("amount", id=late)], [note("amount")])


def test_a_reading_note_of_a_dropped_relation_goes_with_the_one_that_stays() -> None:
    def module(year, name):
        rules = [rule(start=f"{2024 + year}-10-01"), relation(name, value=f"us:policies/a/y{year}#amount")]
        return {"module": {"interpretations": [note(name, id=name)]}, "rules": rules}

    payloads = run([], [], extra={Y1: module(1, "sets_it"), Y2: module(2, "sets_it_again")}).payloads
    assert payloads[Y1]["module"]["interpretations"] == [
        note("sets_it", id="sets_it"), note("sets_it", id="sets_it_again")
    ]
    assert payloads[Y2] == {"module": {}, "rules": []}


def test_a_reading_note_that_is_not_readable_is_refused() -> None:
    with pytest.raises(join.DatedRuleJoinError, match="no list of rule names"):
        run_with_notes([], [{"id": "reading", "affects": [["amount"]]}])


# --- source relations of a member module


def relation(name="sets_it", **changes):
    fields = {
        "type": "sets", "target": "us:regulations/9#option", "authority": "state",
        "value": f"{Y1}#amount", "basis": {"delegation": "us:regulations/9#delegation"}, **changes,
    }
    return {
        "name": name, "kind": "source_relation", "source": f"page of {fields['value']}",
        "source_relation": {key: value for key, value in fields.items() if value is not None},
    }


@pytest.mark.parametrize(
    "later",
    [
        [],
        [relation(value=f"{Y2}#amount")],
        [relation(value=f"{Y1}#amount")],
        [relation("another_name", value=f" {Y2}#amount ")],
    ],
    ids=["none", "the same", "of the first year's rule", "with another name"],
)
def test_the_first_year_keeps_its_relation_and_a_later_copy_goes(later) -> None:
    mine, cites = relation(), relation("cites_it", type="restates", value=None)
    result = run([mine, rule(), cites], [*later, rule(start="2026-10-01"), rule("new", "2026-10-01")])
    kept = result.payloads[Y1]["rules"]
    assert [kept[0], kept[2]] == [mine, cites]
    assert len(kept[1]["versions"]) == 2
    assert [r["name"] for r in result.payloads[Y2]["rules"]] == ["new"]
    assert result.report[0]["joined_rules"] == ["amount"]


ONLY_LATER = "is a source relation that no module for 2025-10-01 to 2026-09-30 has: "
OWN = relation(value=f"{Y2}#amount")
REFUSED_RELATIONS = {
    "only the later year has it": ([], [OWN], ONLY_LATER + "a relation that only a later period"),
    "another target": (
        [relation()], [relation(target="us:regulations/9#other", value=f"{Y2}#amount")], ONLY_LATER),
    **{
        f"another {key}": (
            [relation()], [relation(**{"value": f"{Y2}#amount", key: value})],
            f"{ONLY_LATER}{Y1}#sets_it differs in {key}")
        for key, value in {
            "type": "implements", "authority": "federal", "basis": {"delegation": "us:regulations/9#b"},
            "value": f"{Y2}#new", "amendment": {"operation": "replace"},
        }.items()
    },
    "a field of the rule differs": (
        [relation()], [{**OWN, "versions": [{"effective_from": "2026-10-01"}]}],
        "differs in rule field versions"),
    "no relation in it": ([{"name": "a", "kind": "source_relation"}], [], "has no source_relation mapping"),
    "a value that moves": ([OWN], [], f"refers to {Y2}#amount, which the join moves to {Y1}"),
    "the name of a rule": ([relation("new")], [], f"{Y1}#new is a source relation, and {Y2} has a rule"),
    "it sets a joined rule": ([relation(target=f"{Y1}#amount", value="us:x#y")], [], "it would overwrite"),
    "it sets a rule of the series": ([relation(target=f"{Y2}#new")], [], "it would overwrite"),
    "two values for one target": (
        [relation(), relation("b", value="us:x#y")], [], "option is set to different values by"),
}


@pytest.mark.parametrize("first, second, message", REFUSED_RELATIONS.values(), ids=REFUSED_RELATIONS.keys())
def test_a_relation_that_the_join_could_change_is_refused(first, second, message) -> None:
    late = [rule(start="2026-10-01"), rule("new", "2026-10-01")]
    with pytest.raises(join.DatedRuleJoinError) as refused:
        run([rule(), *first], [*late, *second])
    assert message in str(refused.value)


def test_relations_outside_the_series() -> None:
    def joined(outside, first=()):
        return run([rule(), *first], [rule(start="2026-10-01")], extra={"us:x": {"rules": [outside]}})

    # The engine executes only `sets`; a State page that restates the rule stays.
    assert joined(relation(type="restates", target=f"{Y1}#amount", value=None)) is not None
    assert joined(relation()) is not None
    assert joined(relation(), [relation()]) is not None
    # It would put one value over the amounts of both years.
    with pytest.raises(join.DatedRuleJoinError, match=f"us:x#sets_it sets {Y1}#amount"):
        joined(relation(target=f"{Y1}#amount", value="us:x#own"))
    with pytest.raises(join.DatedRuleJoinError, match=f"different values by {Y1}#sets_it and us:x#sets_it"):
        joined(relation(value="us:x#own"), [relation()])


# --- last year's amounts, printed again on the new page


def versions(*items):
    """(first day, last day or None, formula or table) -> versions"""
    result = []
    for start, end, content in items:
        version = {"effective_from": start}
        if end:
            version["effective_to"] = end
        version["values" if isinstance(content, dict) else "formula"] = content
        result.append(version)
    return result


def dated(*items, **changes):
    return rule(versions=versions(*items), **changes)


LAST, NEW = ("2025-10-01", "2026-09-30"), ("2026-10-01", None)
BLOCK = "if size <= limit:\n    small\nelse:\n    large"


@pytest.mark.parametrize(
    "first, second",
    [
        ("323", "323"), ("323", 323), ("323.00", "323"), (0.2, "0.20"), (BLOCK, "if size <= limit:\n  small else: large\n"),
        ({1: 100, 2: 200}, {2: 200, 1: 100}),
    ],
)
def test_a_reprinted_year_is_dropped_when_it_is_equal(first, second) -> None:
    new = {1: 110, 2: 220} if isinstance(first, dict) else "340"
    result = run([dated((LAST[0], None, first))], [dated((*LAST, second), (*NEW, new))])
    assert result.payloads[Y1]["rules"][0]["versions"] == versions((*LAST, first), (*NEW, new))
    assert result.payloads[Y2]["rules"] == []


def test_a_reprinted_year_with_two_versions() -> None:
    halves = [("2025-10-01", "2026-02-28", "1"), ("2026-03-01", "2026-09-30", "2")]
    first = dated(halves[0], (halves[1][0], None, "2"))
    for printed in (halves, halves[1:]):
        result = run([first], [dated(*printed, (*NEW, "3"))])
        assert result.payloads[Y1]["rules"][0]["versions"] == versions(*halves, (*NEW, "3"))
    with pytest.raises(join.DatedRuleJoinError, match="amount is 2 in .* but 1 in .* for 2025-10-01 to 2026-02-28"):
        run([first], [dated((*LAST, "2"), (*NEW, "3"))])


def test_a_third_year_can_print_both_years_before_it() -> None:
    declared = series(
        ("2025-10-01", "2026-09-30", [Y1]),
        ("2026-10-01", "2027-09-30", [Y2]),
        ("2027-10-01", "2028-09-30", [Y3]),
    )
    years = [(*LAST, "1"), ("2026-10-01", "2027-09-30", "2"), ("2027-10-01", None, "3")]
    second = dated(years[0], ("2026-10-01", None, "2"))

    def third(*printed):
        return run([rule()], [second], declared=declared, extra={Y3: {"rules": [dated(*printed)]}})

    for printed in (years, years[1:], years[2:]):
        assert third(*printed).payloads[Y1]["rules"][0]["versions"] == versions(*years)
    with pytest.raises(join.DatedRuleJoinError, match=f"amount is 9 in {Y3} but 2 in {Y2}"):
        third(("2026-10-01", "2027-09-30", "9"), years[2])
    # A program of the last two years has no module to compare the first one with.
    with pytest.raises(join.DatedRuleJoinError, match="from 2025-10-01 that overlaps 2026-10-01"):
        run([], [second], declared=declared, scope=[Y2, Y3], extra={Y3: {"rules": [dated(*years[2:])]}})


REPRINTS = {
    "another amount": (
        "323", [(*LAST, "324"), (*NEW, "340")],
        f"amount is 324 in {Y2} but 323 in {Y1} for 2025-10-01 to 2026-09-30; one of them is wrong"),
    "another formula": ("a + b", [(*LAST, "a - b"), (*NEW, "a + b")], f"amount is a - b in {Y2} but a + b in {Y1}"),
    "another text in a formula": ("a == 'b c'", [(*LAST, "a == 'b  c'"), (*NEW, "a")], "one of them is wrong"),
    "another table cell": (
        {1: 100, 2: 200}, [(*LAST, {1: 100, 2: 210}), (*NEW, {1: 1, 2: 2})],
        f"is {{2: 210}} in {Y2} but {{2: 200}} in {Y1}"),
    "a later first day": (
        "323", [("2025-11-01", "2026-09-30", "323"), (*NEW, "340")],
        "one amount for 2025-11-01 to 2026-09-30 in us:policies/a/y2 but for 2025-10-01 to 2026-09-30"),
    "an earlier last day": (
        "323", [("2025-10-01", "2026-08-31", "323"), (*NEW, "340")], "one amount for 2025-10-01 to 2026-08-31"),
    "a year that the program does not import": (
        "323", [("2024-10-01", "2025-09-30", "310"), (*NEW, "340")], "no earlier period of the program gives"),
    "it runs into the new year": (
        "323", [("2025-10-01", "2026-10-31", "323"), ("2026-11-01", None, "340")],
        "from 2025-10-01 that overlaps 2026-10-01"),
    "it has no end": ("323", [(LAST[0], None, "323"), (*NEW, "340")], "from 2025-10-01 that overlaps 2026-10-01"),
    "it is there twice": (
        "323", [(*LAST, "323"), (*LAST, "323"), (*NEW, "340")], "from 2025-10-01 that overlaps 2026-10-01"),
    "it comes after the new year": (
        "323", [("2026-10-01", "2027-09-30", "340"), (*LAST, "323")], "from 2025-10-01 that overlaps 2027-10-01"),
    "nothing for the new year": ("323", [(*LAST, "323")], "ends 2026-09-30, which leaves a gap before the end"),
}


@pytest.mark.parametrize("first, second, message", REPRINTS.values(), ids=REPRINTS.keys())
def test_a_reprinted_year_that_is_not_equal_is_refused(first, second, message) -> None:
    with pytest.raises(join.DatedRuleJoinError) as refused:
        run([dated((LAST[0], None, first))], [dated(*second)])
    assert message in str(refused.value)


def test_three_years() -> None:
    declared = series(
        ("2025-10-01", "2026-09-30", [Y1]),
        ("2026-10-01", "2027-09-30", [Y2]),
        ("2027-10-01", "2028-09-30", [Y3]),
    )
    third = {Y3: {"rules": [rule(start="2027-10-01")]}}
    result = run([rule()], [rule(start="2026-10-01")], declared=declared, extra=third)
    assert [v.get("effective_to") for v in result.payloads[Y1]["rules"][0]["versions"]] == [
        "2026-09-30",
        "2027-09-30",
        None,
    ]


def test_nothing_happens_for_one_year_or_an_undeclared_pair() -> None:
    modules_of_one_year = {Y1, USER}
    assert run([rule()], [rule(start="2026-10-01")], scope=modules_of_one_year) is None
    # Same shape and adjacent dates, but not declared: left for the engine,
    # which refuses it as a duplicate.
    other = series(
        ("2025-10-01", "2026-09-30", ["us:policies/b/y1"]),
        ("2026-10-01", "2027-09-30", ["us:policies/b/y2"]),
    )
    assert run([rule(end="2026-09-30")], [rule(start="2026-10-01")], declared=other) is None


SECOND = {"start": "2026-10-01"}
REFUSED = {
    # overlap
    "first year runs into the second": (
        [rule(end="2026-10-31")], [rule(**SECOND)], "to 2026-10-31 that overlaps the period after"),
    "second year starts in the first": (
        [rule()], [rule(start="2026-09-01")], "from 2026-09-01 that overlaps 2026-10-01"),
    "same dates": ([rule()], [rule()], "from 2025-10-01 that overlaps 2026-10-01"),
    "open version before another": (
        [rule(versions=[{"effective_from": "2025-10-01", "formula": "1"},
                        {"effective_from": "2026-03-01", "formula": "2"}])],
        [rule(**SECOND)], "no end that overlaps its next version"),
    # gap
    "first year ends early": (
        [rule(end="2026-08-31")], [rule(**SECOND)], "ends 2026-08-31, which leaves a gap"),
    "first year starts late": (
        [rule(start="2025-11-01")], [rule(**SECOND)], "leaves a gap before 2025-10-01"),
    "second year starts late": (
        [rule()], [rule(start="2026-11-01")], "leaves a gap before 2026-10-01"),
    # shape
    **{
        f"different {key}": ([rule()], [rule(**SECOND, **{key: value})], f"different shapes: {key}")
        for key, value in {
            "kind": "parameter", "dtype": "Decimal", "unit": "GBP", "entity": "Person",
            "period": "Year", "indexed_by": "household_size", "rounding": "nearest",
        }.items()
    },
    "missing unit": ([rule()], [rule(**SECOND, unit=None)], "different shapes: unit"),
    "field this code does not know": (
        [rule()], [rule(**SECOND, future_field=1)], "different shapes: future_field"),
    "different table keys": (
        [table("2025-10-01")], [table("2026-10-01", keys=(1, 2, 3))], "versions of different forms"),
    "formula against table": (
        [table("2025-10-01")],
        [{**table("2026-10-01"), "versions": [{"effective_from": "2026-10-01", "formula": "1"}]}],
        "versions of different forms"),
    # everything else that is not exactly the rule
    "no counterpart": ([rule(), rule("old_only")], [rule(**SECOND)], "not listed under carried_forward"),
    "relation": (
        [rule(kind="data_relation")], [rule(**SECOND, kind="data_relation")], "may hold only parameter and derived"),
    "defined twice in one year": ([rule(), rule()], [rule(**SECOND)], "defined twice"),
    "version that ends before it starts": (
        [rule(end="2025-09-01")], [rule(**SECOND)], "before it starts"),
    "relation beside a joined rule": (
        [rule()],
        [rule(**SECOND), {"name": "member_of_household", "kind": "data_relation", "arity": 2}],
        "may hold only parameter and derived"),
    "no versions": ([rule(versions=None)], [rule(**SECOND)], "no versions list"),
    "no start date": (
        [rule(versions=[{"formula": "1"}])], [rule(**SECOND)], "not a YYYY-MM-DD date"),
    "unknown version field": (
        [rule(versions=[{"effective_from": "2025-10-01", "formula": "1", "x": 1}])],
        [rule(**SECOND)], "fields this join does not read"),
}


@pytest.mark.parametrize("first, second, message", REFUSED.values(), ids=REFUSED.keys())
def test_refused(first, second, message) -> None:
    with pytest.raises(join.DatedRuleJoinError, match=message):
        run(first, second)


def test_carried_forward_is_explicit_and_exact() -> None:
    old_only = [rule(), rule("old_only")]
    result = run(old_only, [rule(**SECOND)], declared=series(carried={"old_only": "reason"}))
    assert result.payloads[Y1]["rules"][1] == rule("old_only")
    for name in ("amount", "absent"):
        carried = {"old_only": "reason", name: "reason"}
        with pytest.raises(join.DatedRuleJoinError, match=f"carried_forward lists {name}"):
            run(old_only, [rule(**SECOND)], declared=series(carried=carried))


def test_the_last_year_cannot_carry_forward() -> None:
    raw = [
        {"from": "2025-10-01", "to": "2026-09-30", "source": "a", "modules": [Y1]},
        {"from": "2026-10-01", "to": "2027-09-30", "source": "b", "modules": [Y2],
         "carried_forward": {"amount": "reason"}},
    ]
    with pytest.raises(join.DatedRuleJoinError, match="carries rules forward from its last period"):
        join.parse_series({"format": join.SERIES_FORMAT, "series": [{"id": "s", "periods": raw}]})


def test_a_program_takes_every_module_of_the_years_it_uses() -> None:
    declared = series(
        ("2025-10-01", "2026-09-30", [Y1]), ("2026-10-01", "2027-09-30", [Y2, Y3])
    )
    with pytest.raises(join.DatedRuleJoinError, match=f"does not import every module.*{Y3}"):
        run([rule()], [rule(**SECOND)], declared=declared)


def test_a_skipped_year_is_a_gap() -> None:
    declared = series(
        ("2025-10-01", "2026-09-30", [Y1]),
        ("2026-10-01", "2027-09-30", [Y3]),
        ("2027-10-01", "2028-09-30", [Y2]),
    )
    with pytest.raises(join.DatedRuleJoinError, match="leaves a gap.*2026-10-01 to 2027-09-30"):
        run([rule()], [rule(start="2027-10-01")], declared=declared)


def test_a_rule_missing_from_a_middle_year_is_refused() -> None:
    declared = series(
        ("2025-10-01", "2026-09-30", [Y1]),
        ("2026-10-01", "2027-09-30", [Y2]),
        ("2027-10-01", "2028-09-30", [Y3]),
    )
    third = {Y3: {"rules": [rule(start="2027-10-01"), rule("b", "2027-10-01")]}}
    with pytest.raises(join.DatedRuleJoinError, match="b leaves a gap"):
        run([rule(), rule("b")], [rule(**SECOND)], declared=declared, extra=third)


def test_a_carried_rule_must_have_an_amount_to_carry() -> None:
    first = [rule(), rule("old_only", end="2026-09-30")]
    with pytest.raises(join.DatedRuleJoinError, match="no amount to carry"):
        run(first, [rule(**SECOND)], declared=series(carried={"old_only": "reason"}))


@pytest.mark.parametrize("name", ["new", "old_only"])
def test_a_name_of_one_year_defined_outside_the_series_is_refused(name) -> None:
    # The pinned engine would let one of two same-named parameters win.
    parameter = {"kind": "parameter", "entity": None, "period": None}
    outside = {"us:policies/other": {"rules": [rule(name, **parameter)]}}
    with pytest.raises(join.DatedRuleJoinError, match=f"{name} is defined in series s and"):
        run(
            [rule(), rule("old_only", **parameter)],
            [rule(**SECOND), rule("new", "2026-10-01", **parameter)],
            declared=series(carried={"old_only": "reason"}),
            extra=outside,
        )


def test_a_third_definition_outside_the_series_is_refused() -> None:
    outside = {"us-az:policies/x": {"rules": [rule(start="2026-01-01")]}}
    with pytest.raises(join.DatedRuleJoinError, match="us-az:policies/x defines it too"):
        run([rule()], [rule(**SECOND)], extra=outside)


def test_a_reference_to_the_moved_rule_is_refused() -> None:
    relation = {
        "name": "sets_amount",
        "kind": "source_relation",
        "source_relation": {"type": "sets", "target": "us:x#y", "value": f"{Y2}#amount"},
    }
    with pytest.raises(join.DatedRuleJoinError, match="refers to us:policies/a/y2#amount"):
        run([rule()], [rule(**SECOND)], extra={"us:x": {"rules": [relation]}})


@pytest.mark.parametrize(
    "periods, message",
    [
        ([("2025-10-01", "2026-10-01", [Y1]), ("2026-10-01", "2027-09-30", [Y2])], "overlaps"),
        ([("2025-10-01", "2026-09-29", [Y1]), ("2026-10-01", "2027-09-30", [Y2])], "leaves a gap"),
        ([("2026-10-01", "2027-09-30", [Y2]), ("2025-10-01", "2026-09-30", [Y1])], "overlaps"),
        ([("2025-10-01", "2025-09-30", [Y1]), ("2026-10-01", "2027-09-30", [Y2])], "before it starts"),
        ([("2025-10-01", "2026-09-30", [Y1]), ("2026-10-01", "2027-09-30", [Y1])], "already in"),
        ([("2025-10-01", "2026-09-30", [Y1])], "at least two periods"),
        ([("October 2025", "2026-09-30", [Y1]), ("2026-10-01", "2027-09-30", [Y2])], "not a YYYY-MM-DD"),
        ([("2025-10-01", "2026-09-30", []), ("2026-10-01", "2027-09-30", [Y2])], "non-empty list"),
    ],
)
def test_a_declaration_that_is_not_adjacent_or_not_clear_is_refused(periods, message) -> None:
    with pytest.raises(join.DatedRuleJoinError, match=message):
        series(*periods)


def test_the_declared_fy2026_period_is_the_one_its_modules_state() -> None:
    (cola,) = [s for s in join.load_series(ROOT) if s.id == "usda-snap-cola"]
    period = cola.periods[0]
    assert (period.start.isoformat(), period.end.isoformat()) == ("2025-10-01", "2026-09-30")
    for module in period.modules:
        path = ROOT / module.replace(":", "/", 1)
        text = " ".join(path.with_suffix(".yaml").read_text().split())
        assert "effective October 1, 2025 through September 30, 2026" in text, module
