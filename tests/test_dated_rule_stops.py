"""A program doesn't go on with last year's amount that a rule holds itself.

These contracts build a small program with axiom-compose and axiom-rules-engine
(tools/build_program_artifacts.py). They skip without those tools, unless
``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (the program-artifacts workflow). How a
stop is found and applied is tested in tests/test_extend_program_years.py. The
tests of a program that the assembler wrote need the two tools only for the last one.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest
import yaml
from test_snap_fiscal_year_join import (  # noqa: F401  (engine is a fixture)
    SMALL_SERIES,
    SMALL_SPEC,
    builder,
    engine,
    run,
    small_corpus,
)

stop_tool = builder.dated_rule_stops
STATUTE = "us:statutes/2"
SPEC = "programs/us/small/fy-2026.yaml"
ASSEMBLED_RECORD = ".axiom/composer/last-days/us/small/fy-2026.json"
STOP = {"rule": f"{STATUTE}#copied_rate", "last_day": "2026-09-30", "amounts": ["298"], "reason": "a copy"}


def build(
    tmp_path: Path,
    engine: str,  # noqa: F811
    stops: list | None,
    assembled_by: list | None = None,
) -> tuple[Path, list[dict]]:
    """The small program with a statute that has the first year's 298 in its own text."""
    from axiom_compose import load_corpus_from_roots

    root = small_corpus(tmp_path)
    copied = {
        "dtype": "Money",
        "unit": "USD",
        "versions": [{"effective_from": "2018-01-01", "formula": "298"}],
    }
    reads = {"effective_from": "2018-01-01", "formula": "copied_rate"}
    rules = [
        {"name": "copied_rate", "kind": "parameter", **copied},
        {
            "name": "copied_benefit",
            "kind": "derived",
            "entity": "Household",
            "period": "Month",
            **copied,
            "versions": [reads],
        },
    ]
    module = builder.module_file(root, STATUTE)
    module.write_text(yaml.safe_dump({"format": "rulespec/v1", "rules": rules}, sort_keys=False))
    spec = root / SPEC
    spec.parent.mkdir(parents=True)
    scope = {"federal": [*SMALL_SPEC["scope"]["federal"], "statutes/2"]}
    outputs = ["benefit", "copied_benefit"]
    head = "" if assembled_by is None else assembled(root, assembled_by)
    spec.write_text(
        head + yaml.safe_dump({**SMALL_SPEC, "outputs": outputs, "scope": scope}, sort_keys=False)
    )
    if stops is not None:
        record = root / stop_tool.record_name(SPEC)
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"stops": stops}))
    (item,) = builder.discover_specs(root)
    out = tmp_path / "out"
    out.mkdir()
    artifact = out / "us-small.compiled.json"
    _, joins = builder.build_program(
        root,
        item,
        out / "us-small.rulespec.yaml",
        artifact,
        load_corpus_from_roots([root]),
        engine,
        SMALL_SERIES,
    )
    return artifact, joins


def test_a_stopped_rule_answers_the_old_year_and_no_later_day(tmp_path: Path, engine: str) -> None:  # noqa: F811
    artifact, (_, stop) = build(tmp_path, engine, [STOP])
    assert run(engine, artifact, "2026-09", {}, 0, ["benefit", "copied_benefit"]) == ["298", "298"]
    assert run(engine, artifact, "2026-10", {}, 0, ["benefit"]) == ["306"]
    with pytest.raises(RuntimeError, match="copied_rate"):
        run(engine, artifact, "2026-10", {}, 0, ["copied_benefit"])
    # The report has the changed file with its digest, like every joined one.
    content = builder.module_file(tmp_path / "rulespec-us", STATUTE).read_bytes()
    assert stop["stopped_rule"] == STOP["rule"]
    assert stop["periods"][0]["modules"] == {STATUTE: hashlib.sha256(content).hexdigest()}


def test_a_program_without_a_record_is_built_as_before(tmp_path: Path, engine: str) -> None:  # noqa: F811
    artifact, joins = build(tmp_path, engine, None)
    assert len(joins) == 1
    assert run(engine, artifact, "2026-10", {}, 0, ["copied_benefit"]) == ["298"]


def test_a_copy_that_the_record_does_not_name_ends_too(tmp_path: Path, engine: str) -> None:  # noqa: F811
    artifact, (_, stop) = build(tmp_path, engine, [])
    assert stop["stopped_rule"] == STOP["rule"]
    with pytest.raises(RuntimeError, match="copied_rate"):
        run(engine, artifact, "2026-10", {}, 0, ["copied_benefit"])


# --- a program that the assembler wrote ----------------------------------------------


def assembled(root: Path, stops: list, *, named: bytes | None = None) -> str:
    """A program file as ``axiom-encode programs assemble`` writes it, with its record."""
    record = {"format": stop_tool.ASSEMBLED_FORMAT, "program": SPEC, "answers": {}, "stops": stops}
    content = json.dumps(record).encode()
    path = root / ASSEMBLED_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return (
        f"{stop_tool.ASSEMBLED} from slot map schema v2.\n# Last days: {ASSEMBLED_RECORD}\n"
        f"# Last days sha256: {hashlib.sha256(named or content).hexdigest()}\n"
    )


def law(*versions: tuple[str, str]) -> dict:
    stated = [{"effective_from": day, "formula": amount} for day, amount in versions]
    return {"rules": [{"name": "copied_rate", "kind": "parameter", "dtype": "Money", "versions": stated}]}


def ended(root: Path, head: str, modules: dict):
    (root / SPEC).parent.mkdir(parents=True, exist_ok=True)
    (root / SPEC).write_text(f"{head}program: us/small\n")
    return stop_tool.end_rules(root, SPEC, None, (), modules, modules)


def test_a_record_of_the_assembler_applies_without_joined_years(tmp_path: Path) -> None:
    # An older version without an end would apply again after the stop, so it ends too.
    modules = {STATUTE: law(("2015-01-01", "250"), ("2018-01-01", "298"))}
    join = ended(tmp_path, assembled(tmp_path, [STOP]), modules)
    (rule,) = join.payloads[STATUTE]["rules"]
    assert [version["effective_to"] for version in rule["versions"]] == ["2026-09-30"] * 2
    (stop,) = join.report
    assert (stop["stopped_rule"], stop["periods"][0]["from"]) == (STOP["rule"], "2018-01-01")


def test_an_assembled_program_needs_its_very_record(tmp_path: Path) -> None:
    modules = {STATUTE: law(("2018-01-01", "298"))}
    with pytest.raises(ValueError, match="without its record"):
        ended(tmp_path, assembled(tmp_path, [STOP], named=b"another"), modules)
    head = assembled(tmp_path, [STOP])
    (tmp_path / ASSEMBLED_RECORD).unlink()
    with pytest.raises(ValueError, match="without its record"):
        ended(tmp_path, head, modules)
    with pytest.raises(ValueError, match="isn't a rule of this program"):
        ended(tmp_path, assembled(tmp_path, [{**STOP, "rule": f"{STATUTE}#gone"}]), modules)
    # A program that nobody assembled has no such record.
    assert ended(tmp_path, "# by hand\n", modules) is None


def test_the_version_that_began_last_counts(tmp_path: Path) -> None:
    rule = law(("2015-01-01", "250"), ("2018-01-01", "298"))["rules"][0]
    day = dt.date(2026, 9, 30)
    assert stop_tool._in_force(rule, day, "x")["formula"] == "298"
    rule["versions"].reverse()
    assert stop_tool._goes_on(rule, day, "x")["formula"] == "298"


def test_an_assembled_program_is_built_with_its_stops(tmp_path: Path, engine: str) -> None:  # noqa: F811
    artifact, (_, stop) = build(tmp_path, engine, None, assembled_by=[STOP])
    assert stop["stopped_rule"] == STOP["rule"]
    assert run(engine, artifact, "2026-09", {}, 0, ["copied_benefit"]) == ["298"]
    with pytest.raises(RuntimeError, match="copied_rate"):
        run(engine, artifact, "2026-10", {}, 0, ["copied_benefit"])
