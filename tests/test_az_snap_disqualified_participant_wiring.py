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
    az_counted_participant_of_budgetary_unit (relation)
        := the state-plan member_of_household rows whose person passes
           the rule above
    az_budgetary_unit_has_counted_participant (Household)
        := count_where(az_counted_participants,
                       az_participant_counts_toward_budgetary_unit) > 0

The derived relation reads the same state-plan ``member_of_household`` as the
federal test, so callers supply no new relation. The count applies the
predicate again: the engine adds rows a request supplies for a derived
relation to its derived members, and a listed disqualified participant must
still not count. Callers send membership only through the source relations.

The static contracts pin the spec and the rules it relies on. The executable
contracts compose the program with axiom-compose, compile it with
axiom-rules-engine and run whole households through ``snap_eligible`` and
``snap_benefit``. They need both tools and skip without them, unless
``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (set by the program-artifacts workflow,
which installs both), in which case a missing tool fails.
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
DQ_MODULE = ROOT / "us-az" / f"{DQ_SCOPE}.yaml"
SPC_ID = "us:policies/usda/snap/state-plan-composition"
SPC_MODULE = ROOT / "us/policies/usda/snap/state-plan-composition.yaml"
EXCLUSION = "disqualified_participant_excluded_from_budgetary_unit_size_and_benefit_level"
MEMBER = "az_participant_counts_toward_budgetary_unit"
ROSTER = "az_counted_participant_of_budgetary_unit"
ROSTER_ALIAS = "az_counted_participants"
COUNT = "az_budgetary_unit_has_counted_participant"
STATE_PLAN_RELATION = f"{SPC_ID}#relation.member_of_household"
# The membership relations a caller populates for the Arizona program.
MEMBERSHIP_RELATIONS = (
    "us:statutes/7/2012/j#relation.member_of_household",
    STATE_PLAN_RELATION,
    "us-az:policies/des/faa5/na-categorical-eligibility/basic-categorical-eligibility"
    "#relation.member_of_budgetary_unit",
)
PROGRAM_INPUT = "axiom:us-az-snap#input"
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

    roster = bound[ROSTER]
    assert roster["pattern"] == "derived_relation"
    assert roster["source_relation"] == STATE_PLAN_RELATION
    assert (roster["member_relation"], roster["predicate"]) == (ROSTER_ALIAS, MEMBER)
    assert (roster["arity"], roster["entity"], roster["slot_entities"]) == (2, "Household", ["Person", "Household"])

    count = bound[COUNT]
    assert count["pattern"] == "any_related"
    # The predicate is applied again over the derived roster, so supplied
    # roster rows cannot count a disqualified participant.
    assert (count["relation"], count["condition"]) == (ROSTER_ALIAS, MEMBER)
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
    # The federal test reads the same relation the Arizona roster derives from.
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


def _leaf_inputs(program: dict, roots: list[str]) -> set[str]:
    """Input slots the program reads below ``roots`` and the derived relations."""
    by_name: dict[str, list[dict]] = {}
    for rule in program["derived"]:
        by_name.setdefault(rule["name"], []).append(rule)
    slots: set[str] = set()
    seen: set[str] = set()
    pending = list(roots)

    def walk(node) -> None:
        if isinstance(node, dict):
            if node.get("kind") == "derived":
                pending.append(node["name"])
            elif node.get("kind") in ("input", "input_or_else"):
                slots.add(node["name"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for relation in program["relations"]:
        walk(relation.get("derivation", {}).get("predicate"))
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for rule in by_name.get(name, []):
            walk(rule["expr"])
    return slots


@pytest.fixture(scope="module")
def compiled(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, dict[str, str], set[str]]:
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
    module = tmp_path / "us-az-snap.rulespec.yaml"
    module.write_bytes(program.source)
    artifact = tmp_path / "us-az-snap.compiled.json"
    # Names relative to cwd: given an absolute path under the checkout (an
    # in-checkout --basetemp), the engine compiled without the transformations.
    result = subprocess.run(
        [str(binary), "compile", "--program", module.name, "--output", artifact.name],
        capture_output=True,
        text=True,
        timeout=600,
        cwd=tmp_path,
        env=dict(os.environ, AXIOM_RULESPEC_REPO_ROOTS=str(ROOT)),
    )
    assert result.returncode == 0, result.stderr or result.stdout
    compiled_program = json.loads(artifact.read_text())["program"]
    relations = {relation["name"]: relation for relation in compiled_program["relations"]}
    assert set(MEMBERSHIP_RELATIONS) <= set(relations), "the program declares the caller membership relations"
    assert relations.get(ROSTER, {}).get("derivation", {}).get("source_relation") == STATE_PLAN_RELATION, (
        f"{ROSTER} must be derived from {STATE_PLAN_RELATION}"
    )
    outputs: dict[str, str] = {}
    for name in ("snap_eligible", "snap_benefit", COUNT):
        rules = [rule for rule in compiled_program["derived"] if rule["name"] == name]
        assert len(rules) == 1, f"expected one compiled rule named {name}, found {len(rules)}"
        outputs[name] = rules[0].get("id") or name
    slots = _leaf_inputs(compiled_program, ["snap_eligible", "snap_benefit"])
    return binary, artifact, outputs, slots


def _bool(value: bool) -> dict:
    return {"kind": "bool", "value": value}


# A 40-year-old citizen who meets the 273.6 SSN, 273.7 work, 273.5 student and
# 273.24 time-limit tests.
ORDINARY_ADULT = {
    "member_is_us_citizen": _bool(True),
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
    "member_accepted_bona_fide_suitable_employment_offer_if_offered": _bool(True),
    "member_participated_in_snap_et_if_assigned": _bool(True),
    "member_participated_in_workfare_if_assigned": _bool(True),
    "member_provided_employment_status_or_availability_information": _bool(True),
    "member_registered_for_work_or_registered_by_state": _bool(True),
    "member_reported_to_referred_suitable_employer_if_referred": _bool(True),
}

# An Arizona budgetary unit budgeted as one person, with $500 of monthly
# earnings and no other income, expenses or resources. September 2026
# (FY 2026): net income 500 - 100 earned income deduction - 209 standard
# deduction = 191; benefit 298 maximum - ceil(0.3 * 191) = 240.
HOUSEHOLD = {
    "household_lives_in_application_state": _bool(True),
    "state_agency_rounds_thirty_percent_net_income_up": _bool(True),
    "household_size": {"kind": "integer", "value": 1},
    "az_utility_allowance_participant_count": {"kind": "integer", "value": 1},
    "snap_gross_monthly_earned_income": {"kind": "integer", "value": 500},
    "snap_total_monthly_unearned_income": {"kind": "integer", "value": 0},
    "snap_income_exclusions": {"kind": "integer", "value": 0},
    "snap_countable_financial_resources": {"kind": "decimal", "value": "0"},
    "household_shelter_costs_incurred": {"kind": "integer", "value": 0},
    "liheap_annual_payment_amount": {"kind": "integer", "value": 0},
    "snap_allowable_monthly_child_support_payments": {"kind": "integer", "value": 0},
    "snap_claimed_homeless_shelter_deduction": {"kind": "integer", "value": 0},
    "snap_initial_month_prorated_allotment": {"kind": "integer", "value": 0},
    "monthly_combined_out_of_pocket_medical_expenses": {"kind": "decimal", "value": "0"},
    "verified_out_of_pocket_medical_expenses": {"kind": "decimal", "value": "0"},
    "care_recipient_age": {"kind": "decimal", "value": "0"},
}

ELIGIBLE = {"federally_eligible": True, "disqualified": False}
DISQUALIFIED = {"federally_eligible": True, "disqualified": True}
INELIGIBLE = {"federally_eligible": False, "disqualified": False}

# (Arizona count, snap_eligible, snap_benefit)
ONE_PERSON = ("holds", "holds", "240")
NOT_ELIGIBLE = ("not_holds", "not_holds", "0")


def _facts(slots: set[str], values: dict[str, dict]) -> dict[str, dict]:
    # Every other leaf is a false fact. A new numeric leaf fails the run with
    # a type mismatch and needs a value in ORDINARY_ADULT or HOUSEHOLD.
    stale = set(values) - slots
    assert not stale, f"profile names slots the program no longer reads: {sorted(stale)}"
    facts = {slot: _bool(False) for slot in slots}
    facts.update(values)
    return facts


def _run(compiled, households: list[list[dict]], relations=MEMBERSHIP_RELATIONS, extra_rows=()) -> list[tuple]:
    """(Arizona count, snap_eligible, snap_benefit) for each household.

    Every leaf is supplied on the household and on each person; the engine
    reads a slot on the entity its rule runs on. Person ids are ``h<i>-m<j>``.
    """
    binary, artifact, outputs, slots = compiled
    inputs, rows = [], []

    def supply(entity: str, entity_id: str, facts: dict[str, dict]) -> None:
        for slot, value in sorted(facts.items()):
            inputs.append(
                {
                    "name": f"{PROGRAM_INPUT}.{slot}",
                    "entity": entity,
                    "entity_id": entity_id,
                    "interval": INTERVAL,
                    "value": value,
                }
            )

    for h, people in enumerate(households):
        household = f"h{h}"
        supply("Household", household, _facts(slots, HOUSEHOLD))
        for p, person in enumerate(people):
            member = f"{household}-m{p}"
            values = dict(ORDINARY_ADULT, participant_is_disqualified=_bool(person["disqualified"]))
            if not person["federally_eligible"]:
                # No citizenship and no qualifying alien status: fails 7 CFR 273.4.
                values["member_is_us_citizen"] = _bool(False)
            supply("Person", member, _facts(slots, values))
            for name in relations:
                rows.append({"name": name, "tuple": [member, household], "interval": INTERVAL})
    rows += [{"name": name, "tuple": list(pair), "interval": INTERVAL} for name, pair in extra_rows]
    request = {
        "mode": "explain",
        "dataset": {"inputs": inputs, "relations": rows},
        "queries": [
            {"entity_id": f"h{h}", "period": PERIOD, "outputs": list(outputs.values())}
            for h in range(len(households))
        ],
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
    observed = []
    for h in range(len(households)):
        result = results[f"h{h}"]
        observed.append(
            (
                result[outputs[COUNT]]["outcome"],
                result[outputs["snap_eligible"]]["outcome"],
                str(result[outputs["snap_benefit"]]["value"]["value"]),
            )
        )
    return observed


def test_disqualified_participants_do_not_make_the_unit_eligible(compiled) -> None:
    # Every unit is budgeted as one person, the size callers give a unit with
    # one disqualified participant (the case that paid the one-person maximum).
    households = [
        [ELIGIBLE],
        [DISQUALIFIED],
        [ELIGIBLE, DISQUALIFIED],
        [DISQUALIFIED, DISQUALIFIED],
        [INELIGIBLE],
        [INELIGIBLE, DISQUALIFIED],
    ]
    assert _run(compiled, households) == [
        ONE_PERSON,
        NOT_ELIGIBLE,
        ONE_PERSON,
        NOT_ELIGIBLE,
        NOT_ELIGIBLE,
        NOT_ELIGIBLE,
    ]


def test_the_count_reads_the_state_plan_roster(compiled) -> None:
    # The state-plan relation alone carries the Arizona count; without any
    # membership rows nobody counts and the unit is not eligible.
    only_state_plan = (STATE_PLAN_RELATION,)
    counts = [row[0] for row in _run(compiled, [[ELIGIBLE], [DISQUALIFIED]], relations=only_state_plan)]
    assert counts == ["holds", "not_holds"]
    assert _run(compiled, [[ELIGIBLE]], relations=()) == [NOT_ELIGIBLE]


def test_a_listed_disqualified_participant_still_does_not_count(compiled) -> None:
    # The engine adds rows a request supplies for a derived relation to its
    # derived members; the count's own predicate keeps this one out.
    rows = [(name, ("h0-m0", "h0")) for name in (ROSTER, f"axiom:us-az-snap#relation.{ROSTER}")]
    assert _run(compiled, [[DISQUALIFIED]], extra_rows=rows) == [NOT_ELIGIBLE]
