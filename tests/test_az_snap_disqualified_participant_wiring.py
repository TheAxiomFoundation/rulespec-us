"""Arizona SNAP: disqualified participants do not count toward eligibility.

FAA5 Disqualified NA Participant's Effect on the NA, block 2: "Disqualified
participants are not included when determining the budgetary unit size or
when assigning a benefit level." The encoded module states that per
participant as

    disqualified_participant_excluded_from_budgetary_unit_size_and_benefit_level
        := participant_is_disqualified

but nothing read it. The ProgramSpec eligibility join required the federal
``snap_household_member_eligible`` (any member passing the 7 CFR 273.4-273.7
and 273.24 member tests), so a unit whose only participant was disqualified
was eligible for the one-person maximum. The spec now also requires

    az_participant_counts_toward_budgetary_unit (Person)
        := snap_member_eligible and not <the Arizona exclusion>
    az_budgetary_unit_has_counted_participant (Household)
        := count_where(member_of_household, az_participant_counts_toward_budgetary_unit) > 0

Transformation relations are bare identifiers, so the Household count runs
over the program's own ``member_of_household`` relation, as the Alabama,
Florida and Georgia SNAP specs do. The join keeps the federal test over the
state-plan relation as well, so a request that populates only one of the two
member relations fails closed.

The static contracts pin the spec and the rules it relies on. The executable
contracts compose the program with axiom-compose, compile it with
axiom-rules-engine and run it. They need both tools and skip without them,
unless ``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (set by the program-artifacts
workflow, which installs both), in which case a missing tool fails.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "programs/us-az/snap/fy-2026.yaml"
DQ_SCOPE = (
    "policies/des/faa5/disqualified-na-participant-s-effect-on-the-na/"
    "disqualified-participant-effect-on-na-benefit-amount"
)
DQ_ID = f"us-az:{DQ_SCOPE}"
DQ_MODULE = ROOT / "us-az" / f"{DQ_SCOPE}.yaml"
SPC_ID = "us:policies/usda/snap/state-plan-composition"
SPC_MODULE = ROOT / "us/policies/usda/snap/state-plan-composition.yaml"
EXCLUSION = "disqualified_participant_excluded_from_budgetary_unit_size_and_benefit_level"
MEMBER = "az_participant_counts_toward_budgetary_unit"
COUNT = "az_budgetary_unit_has_counted_participant"
PROGRAM_RELATION = "member_of_household"
STATE_PLAN_RELATION = f"{SPC_ID}#relation.member_of_household"
STATUTE_RELATION = "us:statutes/7/2012/j#relation.member_of_household"
PERIOD = {"period_kind": "month", "start": "2026-09-01", "end": "2026-09-30"}
INTERVAL = {"start": PERIOD["start"], "end": PERIOD["end"]}
REQUIRE_EXECUTABLE = os.environ.get("AXIOM_REQUIRE_WIRING_EXECUTABLE") == "1"


def _transformations() -> dict[str, dict]:
    spec = yaml.safe_load(SPEC.read_text())
    return {item["name"]: item for item in spec.get("transformations") or []}


def _rules(path: Path) -> dict[str, dict]:
    payload = yaml.safe_load(path.read_text())
    return {rule["name"]: rule for rule in payload.get("rules") or []}


def _words(text: str) -> list[str]:
    return text.replace("(", " ( ").replace(")", " ) ").replace(",", " , ").split()


def test_spec_counts_only_participants_the_arizona_exclusion_leaves_in() -> None:
    spec = yaml.safe_load(SPEC.read_text())
    assert DQ_SCOPE in spec["scope"]["state"]
    assert "policies/usda/snap/state-plan-composition" in spec["scope"]["federal"]

    bound = _transformations()
    member = bound[MEMBER]
    assert member["pattern"] == "derived_formula"
    assert _words(member["formula"]) == _words(f"snap_member_eligible and not {EXCLUSION}")
    assert (member["entity"], member["dtype"], member["period"]) == ("Person", "Judgment", "Month")

    count = bound[COUNT]
    assert count["pattern"] == "any_related"
    assert (count["relation"], count["condition"]) == (PROGRAM_RELATION, MEMBER)
    assert (count["entity"], count["period"]) == ("Household", "Month")

    join = bound["na_budgetary_unit_is_eligible"]
    assert join["pattern"] == "all_of"
    assert join["conditions"] == [
        "snap_residency_eligible",
        "snap_household_member_eligible",
        COUNT,
        "az_income_and_resource_eligible",
    ]


def test_the_rules_it_relies_on_keep_their_shape() -> None:
    exclusion = _rules(DQ_MODULE)[EXCLUSION]
    assert (exclusion["kind"], exclusion["entity"], exclusion["dtype"], exclusion["period"]) == (
        "derived",
        "Person",
        "Judgment",
        "Month",
    )
    assert exclusion["versions"][-1]["formula"].split() == ["participant_is_disqualified"]

    state_plan = _rules(SPC_MODULE)
    assert (state_plan["snap_member_eligible"]["entity"], state_plan["snap_member_eligible"]["dtype"]) == (
        "Person",
        "Judgment",
    )
    household = state_plan["snap_household_member_eligible"]
    assert household["entity"] == "Household"
    assert _words(household["versions"][-1]["formula"]) == _words(
        "count_where(member_of_household, snap_member_eligible) > 0"
    )


def _engine_binary() -> Path | None:
    configured = os.environ.get("AXIOM_RULES_ENGINE_BIN")
    if configured:
        return Path(configured)
    dependency_root = os.environ.get("AXIOM_DEPENDENCY_ROOT")
    candidates = []
    if dependency_root:
        candidates += [
            Path(dependency_root) / "axiom-rules-engine/target" / p / "axiom-rules-engine"
            for p in ("release", "debug")
        ]
    on_path = shutil.which("axiom-rules-engine")
    if on_path:
        candidates.append(Path(on_path))
    candidates += [
        ROOT.parent / "axiom-rules-engine/target" / p / "axiom-rules-engine"
        for p in ("release", "debug")
    ]
    return next((c for c in candidates if c.is_file()), None)


def _missing(reason: str) -> None:
    if REQUIRE_EXECUTABLE:
        pytest.fail(f"{reason}; AXIOM_REQUIRE_WIRING_EXECUTABLE=1 requires the executable contracts")
    pytest.skip(reason)


def _leaf_inputs(artifact: dict, root: str) -> dict[str, set[str]]:
    """Leaf input name -> the modules whose rules read it, below ``root``."""
    by_name: dict[str, list[dict]] = {}
    for rule in artifact["program"]["derived"]:
        by_name.setdefault(rule["name"], []).append(rule)
    owners: dict[str, set[str]] = {}
    seen: set[str] = set()
    pending = [root]

    def walk(node, module: str) -> None:
        if isinstance(node, dict):
            if node.get("kind") == "derived":
                pending.append(node["name"])
            elif node.get("kind") in ("input", "input_or_else"):
                owners.setdefault(node["name"], set()).add(module)
            for value in node.values():
                walk(value, module)
        elif isinstance(node, list):
            for value in node:
                walk(value, module)

    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for rule in by_name.get(name, []):
            walk(rule["expr"], rule.get("id", "").split("#", 1)[0])
    return owners


@pytest.fixture(scope="module")
def compiled(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, dict[str, set[str]]]:
    try:
        import axiom_compose as compose
    except ImportError:
        _missing("axiom_compose is not importable")
    binary = _engine_binary()
    if binary is None:
        _missing("no axiom-rules-engine binary (set AXIOM_RULES_ENGINE_BIN)")
    tmp_path = tmp_path_factory.mktemp("az-snap-dq")
    corpus = compose.load_corpus_from_roots([ROOT])
    program = compose.compose(compose.load_spec(SPEC), corpus)
    module = tmp_path / "az-snap.rulespec.yaml"
    module.write_bytes(program.source)
    artifact = tmp_path / "az-snap.compiled.json"
    result = subprocess.run(
        [str(binary), "compile", "--program", str(module), "--output", str(artifact)],
        capture_output=True,
        text=True,
        timeout=600,
        cwd=tmp_path,
        env=dict(os.environ, AXIOM_RULESPEC_REPO_ROOTS=str(ROOT)),
    )
    assert result.returncode == 0, result.stderr or result.stdout
    owners = _leaf_inputs(json.loads(artifact.read_text()), MEMBER)
    assert all(owners.values()), "every leaf below the member rule belongs to a module"
    return binary, artifact, owners


# A 40-year-old citizen who meets the 273.6 SSN, 273.7 work, 273.5 student and
# 273.24 time-limit tests; every other leaf below the member rule is false.
ORDINARY_ADULT = {
    "member_is_us_citizen": {"kind": "bool", "value": True},
    "member_age": {"kind": "integer", "value": 40},
    "student_age": {"kind": "decimal", "value": "40"},
    "federal_minimum_wage": {"kind": "decimal", "value": "7.25"},
    "federal_or_state_minimum_wage": {"kind": "decimal", "value": "7.25"},
    "member_weekly_wages": {"kind": "decimal", "value": "115.38"},
    "member_weekly_work_hours": {"kind": "decimal", "value": "7"},
    "member_abawd_weekly_work_hours": {"kind": "decimal", "value": "7"},
    "member_abawd_monthly_work_hours": {"kind": "decimal", "value": "28"},
    "member_youngest_dependent_child_age": {"kind": "decimal", "value": "0"},
    "snap_abawd_countable_months_in_three_year_period": {"kind": "integer", "value": 0},
    "student_paid_employment_hours_per_week": {"kind": "decimal", "value": "0"},
    "student_self_employment_hours_per_week": {"kind": "decimal", "value": "0"},
    "student_self_employment_weekly_earnings": {"kind": "decimal", "value": "0"},
    "member_accepted_bona_fide_suitable_employment_offer_if_offered": {"kind": "bool", "value": True},
    "member_participated_in_snap_et_if_assigned": {"kind": "bool", "value": True},
    "member_participated_in_workfare_if_assigned": {"kind": "bool", "value": True},
    "member_provided_employment_status_or_availability_information": {"kind": "bool", "value": True},
    "member_registered_for_work_or_registered_by_state": {"kind": "bool", "value": True},
    "member_reported_to_referred_suitable_employer_if_referred": {"kind": "bool", "value": True},
}


def _person_facts(owners: dict[str, set[str]], person: dict) -> dict[str, dict]:
    facts = {slot: {"kind": "bool", "value": False} for slot in owners}
    facts.update({slot: value for slot, value in ORDINARY_ADULT.items() if slot in owners})
    if not person["federally_eligible"]:
        # No citizenship and no qualifying alien status: fails 7 CFR 273.4.
        facts["member_is_us_citizen"] = {"kind": "bool", "value": False}
    facts["participant_is_disqualified"] = {"kind": "bool", "value": person["disqualified"]}
    return facts


def _run(compiled, households: list[list[dict]], relations=(PROGRAM_RELATION, STATE_PLAN_RELATION, STATUTE_RELATION)):
    binary, artifact, owners = compiled
    inputs, rows = [], []
    for h, people in enumerate(households):
        household = f"h{h}"
        for p, person in enumerate(people):
            member = f"{household}-m{p}"
            for name in relations:
                rows.append({"name": name, "tuple": [member, household], "interval": INTERVAL})
            for slot, value in _person_facts(owners, person).items():
                for module in sorted(owners[slot]):
                    inputs.append(
                        {
                            "name": f"{module}#input.{slot}",
                            "entity": "Person",
                            "entity_id": member,
                            "interval": INTERVAL,
                            "value": value,
                        }
                    )
    request = {
        "mode": "explain",
        "dataset": {"inputs": inputs, "relations": rows},
        "queries": [{"entity_id": f"h{h}", "period": PERIOD, "outputs": [COUNT]} for h in range(len(households))],
    }
    ran = subprocess.run(
        [str(binary), "run-compiled", "--artifact", str(artifact)],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert ran.returncode == 0, ran.stderr or ran.stdout
    results = {r["entity_id"]: r["outputs"] for r in json.loads(ran.stdout)["results"]}
    outcomes = []
    for h in range(len(households)):
        (value,) = [v for k, v in results[f"h{h}"].items() if k.split("#")[-1] == COUNT]
        outcomes.append(value["outcome"])
    return outcomes


ELIGIBLE = {"federally_eligible": True, "disqualified": False}
DISQUALIFIED = {"federally_eligible": True, "disqualified": True}
INELIGIBLE = {"federally_eligible": False, "disqualified": False}


def test_disqualified_participants_do_not_make_the_unit_eligible(compiled) -> None:
    households = [
        [ELIGIBLE],
        [DISQUALIFIED],
        [ELIGIBLE, DISQUALIFIED],
        [DISQUALIFIED, DISQUALIFIED],
        [INELIGIBLE],
        [INELIGIBLE, DISQUALIFIED],
    ]
    assert _run(compiled, households) == [
        "holds",
        "not_holds",
        "holds",
        "not_holds",
        "not_holds",
        "not_holds",
    ]


def test_the_count_reads_the_program_member_relation(compiled) -> None:
    # Rows only in the federal relations leave the program relation empty, so
    # the count fails closed rather than falling back to the federal test.
    only_federal = (STATE_PLAN_RELATION, STATUTE_RELATION)
    assert _run(compiled, [[ELIGIBLE]], relations=only_federal) == ["not_holds"]
