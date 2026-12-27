"""The build holds a program to the last days in its file (``check_last_days``).

A program file can give the first and last day of an answer. The composer has to hand
the last day on, and the engine to keep it. Otherwise the program would answer for
every later month with old amounts.
"""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml
from test_snap_fiscal_year_join import (  # noqa: F401  (engine is a fixture)
    SMALL_SERIES,
    SMALL_SPEC,
    build,
    builder,
    engine,
    small_corpus,
)

FIRST, LAST = "2025-10-01", "2026-11-01"  # The last month begins on the last day.
ANSWER = {
    **{"pattern": "derived_formula", "name": "answer_benefit", "source": "test", "formula": "benefit"},
    **{"entity": "Household", "dtype": "Money", "period": "Month", "unit": "USD"},
    **{"effective_from": FIRST, "effective_to": LAST},
}
SAYS = f"answer_benefit: the program file says {FIRST} to {LAST}, the compiled program"
NOT_YET = "its last day can't be compared yet"
SPEC = {**SMALL_SPEC, "outputs": ["answer_benefit"], "transformations": [ANSWER]}
ONE_YEAR = {**SPEC, "scope": {"federal": ["statutes/1", "policies/a/y1"]}}


# --- with the engine ------------------------------------------------------------


def ask(engine: str, artifact: Path, start: str, end: str) -> str:  # noqa: F811
    """The answer for a month. A rule of the program file has no id, so its name asks for it."""
    period = {"period_kind": "month", "start": start, "end": end}
    query = {"entity_id": "h0", "period": period, "outputs": ["answer_benefit"]}
    ran = subprocess.run(
        [engine, "run-compiled", "--artifact", str(artifact)],
        input=json.dumps({"mode": "explain", "dataset": {"inputs": [], "relations": []}, "queries": [query]}),
        capture_output=True,
        text=True,
        timeout=600,
    )
    if ran.returncode:
        raise RuntimeError(ran.stderr or ran.stdout)
    (found,) = json.loads(ran.stdout)["results"][0]["outputs"].values()
    return str(found["value"]["value"])


def ends(engine: str, artifact: Path, last: str) -> None:  # noqa: F811
    assert ask(engine, artifact, "2026-09-01", "2026-09-30") == "298"
    assert ask(engine, artifact, "2026-11-01", "2026-11-30") == last
    with pytest.raises(RuntimeError, match="answer_benefit.*no formula version at 2026-12-01"):
        ask(engine, artifact, "2026-12-01", "2026-12-31")


@pytest.mark.parametrize(("spec", "last"), [(SPEC, "306"), (ONE_YEAR, "298")])
def test_a_last_day_is_kept_or_the_build_fails(tmp_path: Path, engine: str, spec: dict, last: str) -> None:  # noqa: F811
    """The composer that is pinned today drops the day. One that keeps it passes here too."""
    try:
        artifact = build(small_corpus(tmp_path), spec, tmp_path / "out", engine, SMALL_SERIES)
    except RuntimeError as error:
        # The older engine writes no days at all for a rule that never ends.
        assert str(error) in (f"{SAYS} [('{FIRST}', None)]", f"{SAYS} []")
    else:
        ends(engine, artifact, last)


@pytest.mark.parametrize(("spec", "last"), [(SPEC, "306"), (ONE_YEAR, "298")])
def test_a_program_that_keeps_its_last_day_is_built(
    tmp_path: Path, engine: str, monkeypatch, spec: dict, last: str  # noqa: F811
) -> None:
    compose = builder.compose_spec

    def with_the_day(root, item, path, state) -> None:
        compose(root, item, path, state)
        program = yaml.safe_load(path.read_text())
        (rule,) = [rule for rule in program["rules"] if rule["name"] == "answer_benefit"]
        rule["versions"][0]["effective_to"] = LAST
        path.write_text(yaml.safe_dump(program, sort_keys=False))

    monkeypatch.setattr(builder, "compose_spec", with_the_day)
    ends(engine, build(small_corpus(tmp_path), spec, tmp_path / "out", engine, SMALL_SERIES), last)


def test_a_rule_file_that_sets_the_answer_is_refused(tmp_path: Path, engine: str) -> None:  # noqa: F811
    """The engine puts the file's amount, 999, in the place of the program's own, with fitting days."""
    corpus, page = small_corpus(tmp_path), "us:statutes/2"
    about = {key: ANSWER[key] for key in ("entity", "dtype", "period", "unit")}
    days = {"effective_from": FIRST, "effective_to": LAST}
    other = {"name": "other", "kind": "derived", **about, "versions": [{**days, "formula": "999"}]}
    sets = {
        **{"type": "sets", "target": f"{page}#answer_benefit", "value": f"{page}#other"},
        "basis": {"delegation": f"{page}#other"},
    }
    rules = [other, {"name": "answer_benefit", "kind": "source_relation", "source_relation": sets}]
    text = yaml.safe_dump({"format": "rulespec/v1", "rules": rules}, sort_keys=False)
    (corpus / "us/statutes/2.yaml").write_text(text)
    spec = {**ONE_YEAR, "scope": {"federal": ["statutes/1", "policies/a/y1", "statutes/2"]}}
    with pytest.raises(RuntimeError, match=NOT_YET):
        build(corpus, spec, tmp_path / "out", engine, SMALL_SERIES)
    program = json.loads((tmp_path / "out/program.compiled.json").read_text())["program"]
    (found,) = [rule for rule in program["derived"] if rule["name"] == "answer_benefit"]
    assert found["id"] == f"{page}#answer_benefit"
    assert [(version["effective_from"], version["effective_to"]) for version in found["versions"]] == [(FIRST, LAST)]


# --- without it -----------------------------------------------------------------


def check(tmp_path: Path, spec: dict | str, derived: list, **others: list) -> None:
    file, artifact = tmp_path / "fy-2026.yaml", tmp_path / "program.compiled.json"
    file.write_text(spec if isinstance(spec, str) else yaml.safe_dump(spec, sort_keys=False))
    artifact.write_text(json.dumps({"program": {"derived": derived, **others}}))
    builder.check_last_days(file, artifact)


def compiled(*days: tuple[str | None, str | None], name: str = "answer_benefit", **more: str) -> dict:
    """A rule as the engine writes it. Only a rule of a rule file has an id."""
    versions = [{"effective_from": first, **({"effective_to": last} if last else {})} for first, last in days]
    return {"name": name, **more, **({"versions": versions} if versions else {})}


BENEFIT = compiled((FIRST, None), name="benefit", id="us:statutes/1#benefit")
RIGHT = compiled((FIRST, LAST))


def test_the_two_days_of_the_entry_pass(tmp_path: Path) -> None:
    check(tmp_path, SPEC, [BENEFIT, RIGHT])
    # A day without quotes is the same day.
    text = yaml.safe_dump(SPEC, sort_keys=False).replace(f"'{LAST}'", LAST)
    assert LAST in text and f"'{LAST}'" not in text
    check(tmp_path, text, [RIGHT])
    # A yearly answer: the one day on which the year begins.
    yearly = {**SPEC, "transformations": [{**ANSWER, "effective_from": "2027-01-01", "effective_to": "2027-01-01"}]}
    check(tmp_path, yearly, [compiled(("2027-01-01", "2027-01-01"))])


@pytest.mark.parametrize(
    "rule",
    [
        compiled(),
        compiled((FIRST, None)),
        compiled((FIRST, "2026-12-01")),
        compiled((FIRST, "2026-10-01")),
        compiled(("2026-10-01", LAST)),
        compiled((None, LAST)),
        compiled((FIRST, LAST), ("2026-11-02", None)),
        compiled((FIRST, LAST), (FIRST, LAST)),
    ],
)
def test_any_other_days_are_refused(tmp_path: Path, rule: dict) -> None:
    with pytest.raises(RuntimeError, match=SAYS):
        check(tmp_path, SPEC, [BENEFIT, rule])


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("wrong", [compiled((FIRST, None), name="answer_other"), None])
def test_each_of_two_entries_is_compared(tmp_path: Path, wrong: dict | None, order: int) -> None:
    spec = {**SPEC, "transformations": [ANSWER, {**ANSWER, "name": "answer_other"}][::order]}
    check(tmp_path, spec, [RIGHT, compiled((FIRST, LAST), name="answer_other")])
    with pytest.raises(RuntimeError, match="answer_other"):
        check(tmp_path, spec, [RIGHT, *([wrong] if wrong else [])])


@pytest.mark.parametrize(
    ("derived", "others"),
    [
        ([], {}),
        ([BENEFIT], {}),
        ([RIGHT, RIGHT], {}),
        # A rule file has a rule of that name, or sets it.
        ([compiled((FIRST, LAST), id="us:statutes/2#answer_benefit")], {}),
        ([RIGHT], {"parameters": [RIGHT]}),
        ([RIGHT], {"relations": [{"name": "answer_benefit", "arity": 2}]}),
        ([RIGHT], {"relations": [{"name": "us:statutes/2#relation.answer_benefit", "arity": 2}]}),
        ([], {"parameters": [RIGHT]}),
        ([], {"parameters": [RIGHT], "relations": [{"name": "answer_benefit", "arity": 2}]}),
    ],
)
def test_a_name_that_is_not_the_programs_alone_is_refused(tmp_path: Path, derived: list, others: dict) -> None:
    with pytest.raises(RuntimeError, match=NOT_YET):
        check(tmp_path, SPEC, derived, **others)


@pytest.mark.parametrize(
    "transformations",
    [
        [{**ANSWER, "pattern": "data_relation", "arity": 2}],
        [{**ANSWER, "pattern": "derived_relation"}],
        [{**ANSWER, "pattern": "sum_terms"}],
        [{**ANSWER, "id": "us:statutes/2#answer_benefit"}],
        [{**ANSWER, "sets": "us:statutes/2#answer_benefit"}],
        [ANSWER, ANSWER],
        [ANSWER, {"pattern": "data_relation", "name": "answer_benefit", "arity": 2}],
    ],
)
def test_another_form_of_an_entry_is_refused(tmp_path: Path, transformations: list) -> None:
    with pytest.raises(RuntimeError, match=NOT_YET):
        check(tmp_path, {**SPEC, "transformations": transformations}, [RIGHT])


@pytest.mark.parametrize(
    "spec",
    [
        {**SPEC, "effective_to": LAST},
        {**SPEC, "transformations": [{**ANSWER, "versions": [{"effective_to": LAST}]}]},
        {**SMALL_SPEC, "scope": {**SMALL_SPEC["scope"], "effective_to": LAST}},
    ],
)
def test_a_last_day_in_another_place_is_refused(tmp_path: Path, spec: dict) -> None:
    with pytest.raises(RuntimeError, match="isn't a field of one of its transformations"):
        check(tmp_path, spec, [RIGHT])


def test_a_program_without_a_last_day_is_left_alone(tmp_path: Path) -> None:
    without = {key: value for key, value in ANSWER.items() if key != "effective_to"}
    check(tmp_path, {**SPEC, "transformations": [without]}, [compiled((FIRST, None))])
    check(tmp_path, SMALL_SPEC, [])


# YAML would keep the second list and drop the first one, with its last day.
WITHOUT = {key: value for key, value in ANSWER.items() if key != "effective_to"}
TWICE = "".join(yaml.safe_dump({"transformations": [entry]}, sort_keys=False) for entry in (ANSWER, WITHOUT))
HIDDEN = [
    (TWICE, "the key transformations stands twice"),
    ("<<:\n" + textwrap.indent(TWICE, "  "), "can't have a merge key"),
]


def hiding(text: str) -> str:
    """A program file with a last day that YAML loses."""
    text = yaml.safe_dump({**SMALL_SPEC, "outputs": ["answer_benefit"]}, sort_keys=False) + text
    assert yaml.safe_load(text)["transformations"] == [WITHOUT]
    return text


@pytest.mark.parametrize(("text", "said"), HIDDEN)
def test_the_comparison_refuses_what_hides_a_last_day(tmp_path: Path, text: str, said: str) -> None:
    with pytest.raises(ValueError, match=f"{said}.*fy-2026.yaml"):
        check(tmp_path, hiding(text), [compiled((FIRST, None))])


@pytest.mark.parametrize(("text", "said"), HIDDEN)
def test_the_search_for_programs_refuses_it_too(tmp_path: Path, text: str, said: str) -> None:
    file = tmp_path / "programs/us/small/fy-2026.yaml"
    file.parent.mkdir(parents=True)
    file.write_text(hiding(text))
    with pytest.raises(ValueError, match=f"{said}.*fy-2026.yaml"):
        builder.discover_specs(tmp_path)
