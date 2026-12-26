"""A program doesn't go on with last year's amount that a rule holds itself.

The tests with ``engine`` build a small program with axiom-compose and
axiom-rules-engine (tools/build_program_artifacts.py). They skip without those
tools, unless ``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (the program-artifacts
workflow). Each asks for one output at a time: the engine ends a whole request at
its first error. How the script finds and records a stop is tested in
tests/test_extend_program_years.py.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_snap_fiscal_year_join import (  # noqa: F401  (engine is a fixture)
    MONTHS,
    SMALL_SERIES,
    SMALL_SPEC,
    builder,
    engine,
    run,
    small_corpus,
)

stop_tool, join_tool = builder.dated_rule_stops, builder.dated_rule_join
STATUTE, OTHER = "us:statutes/2", "us:statutes/3"
COPY = f"{STATUTE}#copied_rate"
SPEC = "programs/us/small/fy-2026.yaml"
SCRIPT_RECORD = stop_tool.record_name(SPEC)
ASSEMBLED_RECORD = ".axiom/composer/last-days/us/small/fy-2026.json"
MONTHS |= {
    "2026-11": ("2026-11-01", "2026-11-30"),
    "2027-01": ("2027-01-01", "2027-01-31"),
    "2027-08": ("2027-08-01", "2027-08-31"),
}


def stop(last: str = "2026-09-30", amount: str = "298", rule: str = COPY) -> dict:
    return {"rule": rule, "last_day": last, "amounts": [amount], "reason": "a copy"}


STOP = stop()


def version(start: str, content, end: str | None = None) -> dict:
    return {
        "effective_from": start,
        **({"effective_to": end} if end else {}),
        "values" if isinstance(content, dict) else "formula": content,
    }


OPEN = version("2018-01-01", "298")


def law(*versions: dict, **fields) -> dict:
    """The statute's own copy of the rate, and a benefit that reads it."""
    rate = {"name": "copied_rate", "kind": "parameter", "dtype": "Money", "unit": "USD", **fields}
    benefit = {
        **{"name": "copied_benefit", "kind": "derived", "entity": "Household", "dtype": "Money"},
        **{"period": "Month", "unit": "USD"},
        "versions": [version("2015-01-01", "copied_rate[1]" if "indexed_by" in fields else "copied_rate")],
    }
    return {"format": "rulespec/v1", "rules": [rate | ({"versions": list(versions)} if versions else {}), benefit]}


def assembled(root: Path, stops: list, *, named: bytes | None = None) -> str:
    """The first lines of a program of ``axiom-encode programs assemble``, with its record in place."""
    record = {"format": stop_tool.ASSEMBLED_FORMAT, "program": SPEC, "answers": {}, "stops": stops}
    content = json.dumps(record).encode()
    path = root / ASSEMBLED_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return (
        f"{stop_tool.ASSEMBLED} from slot map schema v2.\n# Last days: {ASSEMBLED_RECORD}\n"
        f"# Last days sha256: {hashlib.sha256(named or content).hexdigest()}\n"
    )


def corpus(
    tmp_path: Path, statutes: dict[str, dict], *, record: list | None = None, assembled_by: list | None = None
) -> Path:
    """The small program with two yearly papers, and the statutes with the copy."""
    root = small_corpus(tmp_path)
    for target, payload in statutes.items():
        builder.module_file(root, target).write_text(yaml.safe_dump(payload, sort_keys=False))
    listed = [target.split(":")[1] for target in statutes]
    scope = {"federal": [*SMALL_SPEC["scope"]["federal"], *listed]}
    spec = {**SMALL_SPEC, "outputs": ["benefit", "copied_benefit"], "scope": scope}
    (root / SPEC).parent.mkdir(parents=True)
    head = assembled(root, assembled_by) if assembled_by is not None else ""
    (root / SPEC).write_text(head + yaml.safe_dump(spec, sort_keys=False))
    if record is not None:
        (root / SCRIPT_RECORD).parent.mkdir(parents=True)
        (root / SCRIPT_RECORD).write_text(json.dumps({"stops": record}))
    return root


def build(tmp_path: Path, engine: str, statutes: dict[str, dict], **options) -> tuple[Path, list[dict]]:  # noqa: F811
    from axiom_compose import load_corpus_from_roots

    root = corpus(tmp_path, statutes, **options)
    (item,) = builder.discover_specs(root)
    out = tmp_path / "out"
    out.mkdir()
    artifact = out / "us-small.compiled.json"
    state = load_corpus_from_roots([root])
    module = out / "us-small.rulespec.yaml"
    _, joins = builder.build_program(root, item, module, artifact, state, engine, SMALL_SERIES)
    return artifact, joins


def answers(engine: str, artifact: Path, *months: str, output: str = "copied_benefit") -> list[str | None]:  # noqa: F811
    """What the engine says for each month; None if a rate has no version then."""
    found: list[str | None] = []
    for month in months:
        try:
            found += run(engine, artifact, month, {}, 0, [output])
        except RuntimeError as error:
            assert "rate" in str(error), error
            found.append(None)
    return found


# --- with the engine ----------------------------------------------------------------


def test_a_stopped_rule_answers_the_old_year_and_no_later_day(tmp_path: Path, engine: str) -> None:  # noqa: F811
    artifact, (_, entry) = build(tmp_path, engine, {STATUTE: law(OPEN)}, record=[STOP])
    assert answers(engine, artifact, "2026-09", "2026-10", output="benefit") == ["298", "306"]
    assert answers(engine, artifact, "2026-09", "2026-10") == ["298", None]
    # The report has the changed file with its digest, like every joined one.
    content = builder.module_file(tmp_path / "rulespec-us", STATUTE).read_bytes()
    assert entry["stopped_rule"] == COPY
    assert entry["periods"][0]["modules"] == {STATUTE: hashlib.sha256(content).hexdigest()}


def test_a_program_without_a_record_is_built_as_before(tmp_path: Path, engine: str) -> None:  # noqa: F811
    artifact, joins = build(tmp_path, engine, {STATUTE: law(OPEN)})
    assert len(joins) == 1
    assert answers(engine, artifact, "2026-10") == ["298"]


@pytest.mark.parametrize("record", ["empty", "of the script", "of the assembler"])
@pytest.mark.parametrize(
    "statute",
    [
        law(OPEN),
        law(effective_from="2018-01-01", formula="298"),
        law(**{"from": "2018-01-01", "formula": "298"}),
        law(version("2018-01-01", {1: 298, 2: 7}), indexed_by="size"),
        law(OPEN, version("2025-10-01", "298", "2026-09-30")),  # The older one would apply again.
        law(version("2025-10-01", "298", "2026-09-30"), OPEN),
        law(version("2015-01-01", "250"), OPEN),
        law(OPEN, version("2025-10-01", "298", "2026-12-31")),
    ],
)
def test_no_form_of_a_copy_answers_after_its_stop(tmp_path: Path, engine: str, statute, record) -> None:  # noqa: F811
    options = {
        "empty": {"record": []},  # The search finds it.
        "of the script": {"record": [STOP]},
        "of the assembler": {"assembled_by": [STOP]},
    }[record]
    artifact, _ = build(tmp_path, engine, {STATUTE: statute}, **options)
    assert answers(engine, artifact, "2026-09", "2026-10", "2026-11", "2027-09") == ["298", None, None, None]


@pytest.mark.parametrize("table", [False, True])
@pytest.mark.parametrize(("amounts", "stopped"), [(("250", "298"), True), (("298", "250"), False)])
def test_of_two_versions_with_one_first_day(tmp_path: Path, engine: str, amounts, stopped, table) -> None:  # noqa: F811
    """One engine takes the one below. A later one refuses such a file."""
    fields = {"indexed_by": "size"} if table else {}
    contents = [{1: int(amount), 2: 7} if table else amount for amount in amounts]
    statute = law(*(version("2025-10-01", content) for content in contents), **fields)
    try:
        artifact, _ = build(tmp_path, engine, {STATUTE: statute}, record=[])
    except RuntimeError as error:
        assert "more than one version effective from 2025-10-01" in str(error)
        return
    assert answers(engine, artifact, "2026-09", "2026-10") == [amounts[1], None if stopped else amounts[1]]


def test_each_version_ends_on_its_own_day(tmp_path: Path, engine: str) -> None:  # noqa: F811
    statute = law(OPEN, version("2026-11-01", "410"))
    stops = [stop(), stop("2026-12-31", "410")]
    artifact, joins = build(tmp_path, engine, {STATUTE: statute}, assembled_by=stops)
    assert answers(engine, artifact, "2026-09", "2026-10", "2026-11", "2027-01") == ["298", None, "410", None]
    assert [entry["periods"][0]["to"] for entry in joins if "stopped_rule" in entry] == ["2026-09-30", "2026-12-31"]


def test_a_stop_on_a_later_year_ends_the_joined_rule(tmp_path: Path, engine: str) -> None:  # noqa: F811
    stops = [stop("2027-08-31", "300", "us:policies/a/y2#rate")]
    artifact, joins = build(tmp_path, engine, {STATUTE: law(OPEN)}, assembled_by=stops)
    assert joins[-1]["stopped_rule"] == "us:policies/a/y1#rate"
    assert answers(engine, artifact, "2026-09", "2027-08", "2027-09", output="benefit") == ["298", "306", None]


SETTER = {
    "format": "rulespec/v1",
    "imports": [STATUTE],
    "rules": [
        {"name": "own_rate", "kind": "parameter", "dtype": "Money", "unit": "USD", "versions": [OPEN]},
        {
            "name": "sets_the_copy",
            "kind": "source_relation",
            "source": "another section",
            "source_relation": {
                "type": "sets",
                "target": COPY,
                "value": f"{OTHER}#own_rate",
                "authority": "state",
                "basis": {"delegation": COPY},
            },
        },
    ],
}


def test_a_stopped_rule_that_another_one_sets_is_refused(tmp_path: Path, engine: str, monkeypatch) -> None:  # noqa: F811
    statutes = {STATUTE: law(OPEN), OTHER: SETTER}
    with pytest.raises(ValueError, match="us:statutes/3#sets_the_copy sets it"):
        build(tmp_path / "source", engine, statutes, assembled_by=[STOP])
    # Without that look at the source, the compiled program shows it.
    monkeypatch.setattr(stop_tool, "_refuse_a_setter", lambda *_: None)
    with pytest.raises(ValueError, match="the compiled program still answers after that day"):
        build(tmp_path / "compiled", engine, statutes, assembled_by=[STOP])


def test_a_stop_that_closes_nothing_fails_the_build(tmp_path: Path, engine: str, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(stop_tool, "_closed", lambda rule, last, at: dict(rule))
    with pytest.raises(ValueError, match="the compiled program still answers after that day"):
        build(tmp_path, engine, {STATUTE: law(OPEN)}, assembled_by=[STOP])


def test_the_command_ends_a_rule_without_any_series(tmp_path: Path, engine: str) -> None:  # noqa: F811
    root = tmp_path / "rulespec-us"
    file = builder.module_file(root, STATUTE)
    file.parent.mkdir(parents=True)
    file.write_text(yaml.safe_dump(law(OPEN), sort_keys=False))
    spec = {"program": "us/small", "period": "2025-10", "outputs": ["copied_benefit"]}
    spec["scope"] = {"federal": ["statutes/2"]}
    (root / SPEC).parent.mkdir(parents=True)
    (root / SPEC).write_text(assembled(root, [STOP]) + yaml.safe_dump(spec, sort_keys=False))
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], [*identity, "commit", "-qm", "corpus"]):
        subprocess.run(["git", "-C", str(root), *args], check=True)
    ran = subprocess.run(
        [sys.executable, builder.__file__, "--root", str(root), "--dist", str(tmp_path / "dist")],
        env={**os.environ, "AXIOM_RULES_ENGINE_BIN": engine},
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    (artifact,) = (tmp_path / "dist").glob("*.compiled.json")
    assert answers(engine, artifact, "2026-09", "2026-10") == ["298", None]


# --- without the engine -------------------------------------------------------------


def ended(root: Path, head: str, modules: dict, join=None):
    (root / SPEC).parent.mkdir(parents=True, exist_ok=True)
    (root / SPEC).write_text(f"{head}program: us/small\n")
    return stop_tool.end_rules(root, SPEC, join, (), modules, modules)


def test_every_version_that_began_gets_the_last_day(tmp_path: Path) -> None:
    statute = law(version("2015-01-01", "250"), OPEN, version("2026-11-01", "306"))
    join = ended(tmp_path, assembled(tmp_path, [STOP]), {STATUTE: statute})
    rate, _ = join.payloads[STATUTE]["rules"]
    assert [item.get("effective_to") for item in rate["versions"]] == ["2026-09-30", "2026-09-30", None]
    (entry,) = join.report
    assert (entry["stopped_rule"], entry["periods"][0]["from"]) == (COPY, "2018-01-01")
    assert statute["rules"][0]["versions"][1] == OPEN  # What was read isn't changed.


# As many rule files are written, for example 26 U.S.C. 213: the lists aren't indented.
LESS_INDENTED = """\
format: rulespec/v1
module:
  summary: 'A cap for each night: $298'
rules:
- name: copied_rate
  kind: parameter
  dtype: Money
  unit: USD
  versions:
  - effective_from: '2018-01-01'
    formula: '298'
- name: another_rate
  kind: parameter
  dtype: Rate
  versions:
  - effective_from: '2018-01-01'
    formula: '0.075'
"""


def test_a_file_with_less_indentation_is_read_as_any_other(tmp_path: Path) -> None:
    """The stop is found, and the staged copy has one last day more. Nothing writes in the file itself."""
    assert found(yaml.safe_load(LESS_INDENTED)) == [SEPTEMBER]
    file = builder.module_file(tmp_path, STATUTE)
    file.parent.mkdir(parents=True)
    file.write_text(LESS_INDENTED)
    modules = {STATUTE: yaml.safe_load(LESS_INDENTED)}
    join = ended(tmp_path, assembled(tmp_path, [STOP]), modules)
    builder.stage_joined_corpus(tmp_path, tmp_path / "stage", [STATUTE], join.payloads)
    assert file.read_text() == LESS_INDENTED
    expected = yaml.safe_load(LESS_INDENTED)
    expected["rules"][0]["versions"][0]["effective_to"] = "2026-09-30"
    assert yaml.safe_load(builder.module_file(tmp_path / "stage", STATUTE).read_text()) == expected


def test_an_assembled_program_needs_its_very_record(tmp_path: Path) -> None:
    modules = {STATUTE: law(OPEN)}
    head = assembled(tmp_path, [STOP])
    first, record, digest = head.splitlines(keepends=True)
    for whole in (head, f"\n{head}", f"# by us\n\n{first}\n# more\n{record}{digest}", f"\ufeff{head}"):
        assert ended(tmp_path, whole, modules).report
    for broken in (
        first,
        record + digest,
        first + record,
        first + digest,
        first + digest + record,
        head + record,
        f"---\n{head}",
        f"a: 1\n{head}",
        f"a: 1  {first}",
        head.replace("# Last days:", "#Last days:"),
        head.replace("fy-2026.json", "fy-2027.json"),
        assembled(tmp_path, [STOP], named=b"another"),
    ):
        with pytest.raises(ValueError, match="doesn't name its record"):
            ended(tmp_path, broken, modules)
    head = assembled(tmp_path, [stop(rule=f"{STATUTE}#gone")])
    with pytest.raises(ValueError, match="isn't a rule of this program"):
        ended(tmp_path, head, modules)
    (tmp_path / ASSEMBLED_RECORD).unlink()
    with pytest.raises(ValueError, match="doesn't name its record"):
        ended(tmp_path, head, modules)
    (tmp_path / "elsewhere.yaml").write_text(head)
    with pytest.raises(ValueError, match="outside programs/"):
        stop_tool.end_rules(tmp_path, "elsewhere.yaml", None, (), modules, modules)
    # A program that nobody assembled has no such record.
    assert ended(tmp_path, "# by hand\n", modules) is None


def test_a_recorded_stop_needs_its_rule_and_no_join(tmp_path: Path) -> None:
    (tmp_path / SCRIPT_RECORD).parent.mkdir(parents=True)
    (tmp_path / SCRIPT_RECORD).write_text(json.dumps({"stops": [STOP]}))
    join = ended(tmp_path, "", {STATUTE: law(OPEN)})
    assert join.payloads[STATUTE]["rules"][0]["versions"] == [version("2018-01-01", "298", "2026-09-30")]
    # Repaired: the rule is there and has another amount.
    assert ended(tmp_path, "", {STATUTE: law(version("2018-01-01", "yearly_rate"))}) is None
    with pytest.raises(ValueError, match="the program has no such rule any more"):
        ended(tmp_path, "", {STATUTE: {"rules": []}})
    with pytest.raises(ValueError, match="the program has no such rule any more"):
        ended(tmp_path, "", {OTHER: law(OPEN)})


def years(first: str, amount: int, name: str) -> tuple[join_tool.Series, dict]:
    """A series of two years from the day ``first`` on, whose amount goes up by 8."""
    start = dt.date.fromisoformat(first)
    starts = [start.replace(year=start.year + more) for more in range(3)]
    periods, modules = [], {}
    for index in (0, 1):
        days = (starts[index].isoformat(), (starts[index + 1] - dt.timedelta(days=1)).isoformat())
        target = f"us:policies/{name}/{index}"
        periods.append({"from": days[0], "to": days[1], "source": "a page", "modules": [target]})
        given = version(days[0], str(amount + 8 * index), days[1])
        modules[target] = {"rules": [{"name": name, "kind": "parameter", "dtype": "Money", "versions": [given]}]}
    declared = {"format": join_tool.SERIES_FORMAT, "series": [{"id": name, "periods": periods}]}
    return join_tool.parse_series(declared)[0], modules


FISCAL, CALENDAR = years("2025-10-01", 298, "fiscal"), years("2026-01-01", 410, "calendar")
SEPTEMBER, DECEMBER = ("2026-09-30", "298"), ("2026-12-31", "410")


def found(statute: dict, recorded: tuple = (), papers=(FISCAL, CALENDAR)) -> list[tuple[str, str]]:
    declared = [series for series, _ in papers]
    modules = {STATUTE: statute, **papers[0][1], **papers[1][1]}
    join = join_tool.join_dated_rules(declared, modules, modules)
    stops = stop_tool.find_stops(join, declared, modules, modules, recorded)
    assert {item.rule for item in stops} <= {COPY}
    return [(item.last_day.isoformat(), ",".join(item.amounts)) for item in stops]


@pytest.mark.parametrize(
    ("statute", "stops"),
    [
        (law(OPEN), [SEPTEMBER]),
        (law(effective_from="2018-01-01", formula="298"), [SEPTEMBER]),
        (law(**{"from": "2018-01-01", "to": "2030-12-31", "formula": "298"}), [SEPTEMBER]),
        (law(version("2018-01-01", "298", "2026-09-30")), []),
        (law(OPEN, version("2026-10-01", "306")), []),
        # The old amount would come back when the new one ends.
        (law(OPEN, version("2026-10-01", "306", "2027-09-30")), [SEPTEMBER]),
        (law(OPEN, version("2025-10-01", "298", "2026-09-30")), [SEPTEMBER]),
        (law(version("2025-10-01", "250"), version("2025-10-01", "298")), [SEPTEMBER]),
        (law(version("2025-10-01", "298"), version("2025-10-01", "250")), []),
        # The years end on two days, and each version ends on its own.
        (law(OPEN, version("2026-11-01", "410")), [SEPTEMBER, DECEMBER]),
        (law(version("2018-01-01", "298", "2026-10-31"), version("2026-11-01", "410")), [SEPTEMBER, DECEMBER]),
        # One stop is enough if it leaves nothing open.
        (law(version("2018-01-01", "298 + 410")), [SEPTEMBER]),
    ],
)
def test_what_the_search_finds(statute, stops) -> None:
    assert found(statute) == stops


def test_a_new_find_does_not_move_a_recorded_stop() -> None:
    """The paper's old amount was corrected. The rule has the one before, and another year's."""
    both, papers = law(version("2018-01-01", "298 + 410")), (years("2025-10-01", 299, "fiscal"), CALENDAR)
    assert found(both, (), papers) == [DECEMBER]
    assert found(both, (STOP,), papers) == [SEPTEMBER]


def test_a_stop_on_a_joined_file_is_found_where_the_join_puts_the_rule(tmp_path: Path) -> None:
    series, modules = FISCAL
    join = join_tool.join_dated_rules([series], modules, modules)
    first, second = sorted(modules)
    head = assembled(tmp_path, [stop("2027-06-30", "306", f"{second}#fiscal")])
    after = ended(tmp_path, head, modules, join)
    (rule,) = after.payloads[first]["rules"]
    assert [item["effective_to"] for item in rule["versions"]] == ["2026-09-30", "2027-06-30"]
    assert after.report[-1]["stopped_rule"] == f"{first}#fiscal"
    head = assembled(tmp_path, [stop(rule=f"{second}#other")])
    with pytest.raises(ValueError, match="isn't a rule of this program"):
        ended(tmp_path, head, modules, join)


CLOSED = {"effective_from": "2018-01-01", "effective_to": "2026-09-30"}
COMPILED = {"id": COPY, "name": "copied_rate", "versions": [CLOSED]}


@pytest.mark.parametrize(
    ("parameters", "derived", "message"),
    [
        ([COMPILED], [], None),
        ([], [COMPILED], None),
        ([], [], "of that name are: none"),
        ([{**COMPILED, "id": f"{OTHER}#copied_rate"}], [], f"are: {OTHER}#copied_rate"),
        ([COMPILED, COMPILED], [], f"are: {COPY}, {COPY}"),
        ([COMPILED], [{**COMPILED, "id": None}], f"are: {COPY}, None"),
        ([{**COMPILED, "versions": []}], [], "still answers"),
        ([{**COMPILED, "versions": [{"effective_from": "2018-01-01"}]}], [], "still answers"),
        ([{**COMPILED, "versions": [{**CLOSED, "effective_to": "2026-10-01"}]}], [], "still answers"),
        ([{**COMPILED, "versions": [CLOSED, {"effective_from": "2015-01-01"}]}], [], "still answers"),
        ([{**COMPILED, "versions": [CLOSED, {"effective_from": "2026-10-01"}]}], [], "other days"),
        ([{**COMPILED, "versions": [{**CLOSED, "effective_to": "2026-08-31"}]}], [], "other days"),
    ],
)
def test_the_compiled_program_decides(tmp_path: Path, parameters, derived, message) -> None:
    join = ended(tmp_path, assembled(tmp_path, [STOP]), {STATUTE: law(OPEN)})
    artifact = tmp_path / "x.compiled.json"
    artifact.write_text(json.dumps({"program": {"parameters": parameters, "derived": derived}}))
    if message is None:
        stop_tool.check_compiled(artifact, join)
        return
    with pytest.raises(ValueError, match=message):
        stop_tool.check_compiled(artifact, join)


def test_a_change_of_a_record_alone_builds_the_programs() -> None:
    workflow = Path(builder.__file__).resolve().parents[1] / ".github/workflows/program-artifacts.yml"
    # YAML 1.1 reads the key ``on`` as true.
    paths = yaml.safe_load(workflow.read_text())[True]["pull_request"]["paths"]
    for folder in (stop_tool.RECORDS, stop_tool.ASSEMBLED_RECORDS, "programs"):
        assert f"{folder}/**" in paths
