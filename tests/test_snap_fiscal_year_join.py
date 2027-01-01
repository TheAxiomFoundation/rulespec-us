"""One compiled program serves two fiscal years of SNAP amounts.

rulespec-us#1394. These contracts compose and compile with axiom-compose and
axiom-rules-engine through tools/build_program_artifacts.py. They skip without
those tools, unless ``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (set by the
program-artifacts workflow, which installs both).

The Arizona contracts also need the fiscal 2027 modules (rulespec-us#3979).
They run when this tree holds them, or when ``AXIOM_FY2027_CORPUS_ROOT`` names
a rulespec-us checkout that does. Without an Arizona program for September 2026
they skip; tests/test_snap_programs_fiscal_2027.py has the same questions for
California and New York. The small corpus below needs neither.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_program_months import program_for

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_program_artifacts as builder  # noqa: E402
import dated_rule_join as join  # noqa: E402

REQUIRE_EXECUTABLE = os.environ.get("AXIOM_REQUIRE_WIRING_EXECUTABLE") == "1"
MONTHS = {
    "2026-09": ("2026-09-01", "2026-09-30"),
    "2026-10": ("2026-10-01", "2026-10-31"),
    "2027-09": ("2027-09-01", "2027-09-30"),
    "2027-10": ("2027-10-01", "2027-10-31"),
}


@pytest.fixture(scope="module")
def engine() -> str:
    binary = os.environ.get("AXIOM_RULES_ENGINE_BIN", "")
    missing = "" if Path(binary).is_file() else "AXIOM_RULES_ENGINE_BIN is not set to an engine"
    try:
        import axiom_compose  # noqa: F401
    except ImportError:
        missing = "axiom_compose is not importable"
    if missing and REQUIRE_EXECUTABLE:
        pytest.fail(f"{missing}; AXIOM_REQUIRE_WIRING_EXECUTABLE=1 requires it")
    if missing:
        pytest.skip(missing)
    return binary


def build(corpus: Path, spec: dict, out: Path, engine: str, series, state=None) -> Path:
    from axiom_compose import load_corpus_from_roots

    out.mkdir(parents=True)
    path = out / "spec.yaml"
    path.write_text(yaml.safe_dump(spec, sort_keys=False))
    item = builder.SpecBuild(
        spec_path=path,
        jurisdiction=spec["program"].split("/")[0],
        program_id=spec["program"].split("/")[-1],
        period=str(spec["period"]),
        outputs=list(spec["outputs"]),
        artifact_name="program",
    )
    artifact = out / "program.compiled.json"
    builder.build_program(
        corpus, item, out / "program.rulespec.yaml", artifact,
        state or load_corpus_from_roots([corpus]), engine, series,
    )
    return artifact


def run(engine: str, artifact: Path, month: str, facts: dict, members: int, outputs: list[str]):
    start, end = MONTHS[month]
    interval = {"start": start, "end": end}
    program = json.loads(artifact.read_text())["program"]
    people = [f"p{i}" for i in range(members)]
    inputs = [
        {
            "name": f"us:program#input.{name}",
            "entity": "Household" if household else "Person",
            "entity_id": entity,
            "interval": interval,
            "value": {"kind": kind, "value": value},
        }
        for name, (household, kind, value) in facts.items()
        for entity in (["h0"] if household else people)
    ]
    relations = [
        {"name": relation["name"], "tuple": [person, "h0"], "interval": interval}
        for relation in program.get("relations", [])
        if "member" in relation["name"] and relation["arity"] == 2
        for person in people
    ]
    ids = {rule["name"]: rule["id"] for rule in program["derived"] if rule.get("id")}
    request = {
        "mode": "explain",
        "dataset": {"inputs": inputs, "relations": relations},
        "queries": [
            {
                "entity_id": "h0",
                "period": {"period_kind": "month", **interval},
                "outputs": [ids[name] for name in outputs],
            }
        ],
    }
    ran = subprocess.run(
        [engine, "run-compiled", "--artifact", str(artifact)],
        input=json.dumps(request), capture_output=True, text=True, timeout=600, check=False,
    )
    if ran.returncode:
        raise RuntimeError(ran.stderr or ran.stdout)
    found = json.loads(ran.stdout)["results"][0]["outputs"]
    return [
        str(found[ids[name]]["value"]["value"] if "value" in found[ids[name]] else found[ids[name]]["outcome"])
        for name in outputs
    ]


# --- a small corpus, so the contract runs without the fiscal 2027 modules ---


def small_corpus(tmp_path: Path) -> Path:
    root = tmp_path / "rulespec-us"
    amount = {
        "name": "amount", "kind": "derived", "entity": "Household", "dtype": "Money",
        "period": "Month", "unit": "USD",
    }
    rate = {"name": "rate", "kind": "parameter", "dtype": "Money", "unit": "USD"}
    modules = {
        "policies/a/y1": [
            {**rate, "versions": [{"effective_from": "2025-10-01", "formula": "298"}]},
            {**amount, "versions": [{"effective_from": "2025-10-01", "formula": "rate"}]},
        ],
        # Its formula reads a rule that only this year has.
        "policies/a/y2": [
            {**rate, "versions": [{"effective_from": "2026-10-01", "effective_to": "2027-09-30", "formula": "300"}]},
            {**rate, "name": "extra", "versions": [{"effective_from": "2026-10-01", "formula": "6"}]},
            {**amount, "versions": [{"effective_from": "2026-10-01", "effective_to": "2027-09-30", "formula": "rate + extra"}]},
        ],
        "statutes/1": [
            {**amount, "name": "benefit", "versions": [{"effective_from": "2025-10-01", "formula": "amount"}]},
        ],
    }
    for path, rules in modules.items():
        file = root / "us" / f"{path}.yaml"
        file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"format": "rulespec/v1", "rules": rules}
        if path == "statutes/1":
            payload["imports"] = ["us:policies/a/y1"]
        file.write_text(yaml.safe_dump(payload, sort_keys=False))
    return root


SMALL_SPEC = {
    "program": "us/small", "period": "2025-10", "outputs": ["benefit"],
    "scope": {"federal": ["statutes/1", "policies/a/y1", "policies/a/y2"]},
}
SMALL_DECLARATION = {
    "format": join.SERIES_FORMAT,
    "series": [
        {
            "id": "small",
            "periods": [
                {"from": "2025-10-01", "to": "2026-09-30", "source": "a", "modules": ["us:policies/a/y1"]},
                {"from": "2026-10-01", "to": "2027-09-30", "source": "b", "modules": ["us:policies/a/y2"]},
            ],
        }
    ],
}
SMALL_SERIES = join.parse_series(SMALL_DECLARATION)


def test_small_program_serves_both_years(tmp_path: Path, engine: str) -> None:
    corpus = small_corpus(tmp_path)
    before = {p: p.read_bytes() for p in corpus.rglob("*.yaml")}
    artifact = build(corpus, SMALL_SPEC, tmp_path / "joined", engine, SMALL_SERIES)
    assert {p: p.read_bytes() for p in corpus.rglob("*.yaml")} == before
    # 298 is the first year's rate; 300 + 6 is the second year's formula.
    for month, expected in {"2026-09": "298", "2026-10": "306", "2027-09": "306"}.items():
        assert run(engine, artifact, month, {}, 0, ["benefit"]) == [expected]
    # No year covers October 2027. An open first version would answer 298.
    with pytest.raises(RuntimeError, match="no .*version at 2027-10-01"):
        run(engine, artifact, "2027-10", {}, 0, ["benefit"])


def test_the_command_reads_the_declaration_and_records_the_join(tmp_path: Path, engine: str) -> None:
    corpus = small_corpus(tmp_path)
    spec = corpus / "programs/us/small/fy-2026.yaml"
    spec.parent.mkdir(parents=True)
    spec.write_text(yaml.safe_dump(SMALL_SPEC, sort_keys=False))
    declared = corpus / join.SERIES_PATH
    declared.parent.mkdir()
    declared.write_text(json.dumps(SMALL_DECLARATION))
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], [*identity, "commit", "-qm", "corpus"]):
        subprocess.run(["git", "-C", str(corpus), *args], check=True)
    ran = subprocess.run(
        [sys.executable, builder.__file__, "--root", str(corpus), "--dist", str(tmp_path / "dist")],
        env={**os.environ, "AXIOM_RULES_ENGINE_BIN": engine},
        capture_output=True, text=True, timeout=600, check=False,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    (entry,) = json.loads((tmp_path / "dist/manifest.json").read_text())["programs"]
    (record,) = entry["dated_rule_joins"]
    assert record["joined_rules"] == ["amount", "rate"]
    member = corpus / "us/policies/a/y1.yaml"
    assert record["periods"][0]["modules"] == {
        "us:policies/a/y1": hashlib.sha256(member.read_bytes()).hexdigest()
    }
    artifact = next((tmp_path / "dist").glob("*.compiled.json"))
    metadata = json.loads(artifact.read_text())["metadata"]
    assert metadata["provenance"]["dated_rule_joins"] == [record]


def edited_corpus(tmp_path: Path, year: str, old: str, new: str) -> Path:
    corpus = small_corpus(tmp_path)
    module = corpus / f"us/policies/a/{year}.yaml"
    assert old in module.read_text()
    module.write_text(module.read_text().replace(old, new))
    return corpus


def test_a_joined_build_checks_the_values_it_rewrites(tmp_path: Path, engine: str) -> None:
    corpus = edited_corpus(tmp_path, "y1", "formula: '298'", "formula: 0452")
    with pytest.raises(join.DatedRuleJoinError, match="0452 can change"):
        build(corpus, SMALL_SPEC, tmp_path / "out", engine, SMALL_SERIES)


def test_a_program_that_defines_a_name_of_a_year_is_refused(tmp_path: Path, engine: str) -> None:
    # `extra` is a parameter of the second year only. The engine would read it
    # instead of the program's own rule, without a message.
    own = {
        "pattern": "derived_formula", "name": "extra", "effective_from": "2025-10-01",
        "source": "test", "entity": "Household", "dtype": "Money",
        "period": "Month", "unit": "USD", "formula": "50",
    }
    spec = {**SMALL_SPEC, "transformations": [own]}
    with pytest.raises(RuntimeError, match=r"itself defines names of a joined series: \['extra'\]"):
        build(small_corpus(tmp_path), spec, tmp_path / "out", engine, SMALL_SERIES)


def test_a_missing_import_is_reported(tmp_path: Path, engine: str) -> None:
    corpus = edited_corpus(tmp_path, "y1", "format:", "imports: [us:policies/absent]\nformat:")
    with pytest.raises((RuntimeError, ValueError), match="policies/absent"):
        build(corpus, SMALL_SPEC, tmp_path / "out", engine, SMALL_SERIES)


def test_undeclared_duplicate_is_still_refused(tmp_path: Path, engine: str) -> None:
    # By the engine; a composer after the pinned one refuses it first.
    refusal = "duplicate derived rule `amount`|is defined by two imported modules"
    with pytest.raises((RuntimeError, ValueError), match=refusal):
        build(small_corpus(tmp_path), SMALL_SPEC, tmp_path / "plain", engine, ())


# --- a State's amounts of two years: its relation, and last year printed again


def state_corpus(tmp_path: Path, later_relation: bool, change: tuple[str, str] | None = None) -> Path:
    """The federal rule `option` gets its amounts from a State page of each year.

    The second page prints both years. ``change`` replaces one text in it.
    """
    root = tmp_path / "rulespec-us"
    page = "us-az:policies/allowance"

    def money(name, *versions, **fields):
        return {"name": name, "dtype": "Money", "unit": "USD", **fields, "versions": list(versions)}

    def version(start, formula, end=None):
        return {"effective_from": start, **({"effective_to": end} if end else {}), "formula": formula}

    def sets(year):
        return {
            "name": "sets_option", "kind": "source_relation", "source": f"State page {year}",
            "source_relation": {
                "type": "sets", "target": "us:regulations/9#option", "authority": "state",
                "value": f"{page}/{year}#state_allowance",
                "basis": {"delegation": "us:regulations/9#option_delegation"},
            },
        }

    household = {"kind": "derived", "entity": "Household", "period": "Month"}
    last, new = ("2025-10-01", "2026-09-30"), "2026-10-01"
    formula = "if state_rate > 0:\n    state_rate\nelse:\n    0"
    first_page = [
        sets("y1"),
        money("state_rate", version(last[0], "323"), kind="parameter"),
        money("state_allowance", version(last[0], formula), **household),
    ]
    second_page = [
        *([sets("y2")] if later_relation else []),
        money("state_rate", version(last[0], "323", last[1]), version(new, "340"), kind="parameter"),
        money(
            "state_allowance", version(last[0], formula, last[1]), version(new, formula), **household
        ),
    ]
    federal = [
        money("option", version(last[0], "0"), **household),
        money("benefit", version(last[0], "option"), **household),
    ]
    for path, rules in {
        "us/regulations/9": federal,
        "us-az/policies/allowance/y1": first_page,
        "us-az/policies/allowance/y2": second_page,
    }.items():
        file = root / f"{path}.yaml"
        file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"format": "rulespec/v1", "rules": rules}
        if path != "us/regulations/9":
            payload["imports"] = ["us:regulations/9"]
        text = yaml.safe_dump(payload, sort_keys=False)
        if change and path.endswith("y2"):
            assert change[0] in text
            text = text.replace(*change)
        file.write_text(text)
    return root


STATE_PAGES = ["policies/allowance/y1", "policies/allowance/y2"]
STATE_SPEC = {
    "program": "us-az/small", "period": "2025-10", "outputs": ["benefit"],
    "scope": {"federal": ["regulations/9"], "state": STATE_PAGES},
}
STATE_SERIES = join.parse_series(
    {
        "format": join.SERIES_FORMAT,
        "series": [
            {
                "id": "state",
                "periods": [
                    {"from": "2025-10-01", "to": "2026-09-30", "source": "a", "modules": ["us-az:policies/allowance/y1"]},
                    {"from": "2026-10-01", "to": "2027-09-30", "source": "b", "modules": ["us-az:policies/allowance/y2"]},
                ],
            }
        ],
    }
)


@pytest.mark.parametrize("later_relation", [False, True], ids=["relation once", "relation on both pages"])
def test_a_state_page_with_both_years_sets_each_year_its_amount(
    tmp_path: Path, engine: str, later_relation: bool
) -> None:
    corpus = state_corpus(tmp_path, later_relation)
    artifact = build(corpus, STATE_SPEC, tmp_path / "joined", engine, STATE_SERIES)
    today = {**STATE_SPEC, "scope": {**STATE_SPEC["scope"], "state": STATE_PAGES[:1]}}
    alone = build(corpus, today, tmp_path / "today", engine, STATE_SERIES)
    # The federal rule itself says 0; only the relation gives it the State's amount.
    assert run(engine, alone, "2026-09", {}, 0, ["benefit"]) == ["323"]
    assert run(engine, alone, "2026-10", {}, 0, ["benefit"]) == ["323"]
    assert run(engine, artifact, "2026-09", {}, 0, ["benefit"]) == ["323"]
    assert run(engine, artifact, "2026-10", {}, 0, ["benefit"]) == ["340"]


@pytest.mark.parametrize(
    "change, message",
    [
        (("'323'", "'324'"), "state_rate is 324 in us-az:policies/allowance/y2 but 323 in us-az:policies/allowance/y1"),
        (("effective_to: '2026-09-30'\n    formula: '323'", "effective_to: '2026-10-31'\n    formula: '323'"),
         "from 2025-10-01 that overlaps 2026-10-01"),
        (("authority: state", "authority: federal"), "differs in authority"),
        (("y2#state_allowance", "y2#state_rate"), "differs in value"),
    ],
    ids=["another amount for last year", "a version across the border", "another authority", "another value"],
)
def test_a_state_page_that_disagrees_with_the_first_one_is_refused(
    tmp_path: Path, engine: str, change: tuple[str, str], message: str
) -> None:
    corpus = state_corpus(tmp_path, True, change)
    with pytest.raises(join.DatedRuleJoinError, match=message):
        build(corpus, STATE_SPEC, tmp_path / "out", engine, STATE_SERIES)


@pytest.mark.parametrize(
    "text", ["a: 0777", "a: yes", "a: 1_000", "a: 1:30", "{1: 2, 1: 3}", "a: 0.12345678901234567890",
     "a: '1e3'", "a: '0o17'", "a: '-0o17'", "a: '+.5'", 'a: !!int "0777"', "[{a: 0777}]", "{x: &x {b: 1}, a: {<<: *x}}"]
)
def test_a_value_that_a_rewrite_can_change_is_refused(tmp_path: Path, text: str) -> None:
    module = tmp_path / "module.yaml"
    module.write_text(text)
    with pytest.raises(join.DatedRuleJoinError, match=r"module.yaml:1: "):
        join.refuse_scalars_a_rewrite_changes(module)


# --- Arizona SNAP on the fiscal 2026 and fiscal 2027 modules ----------------

(COLA,) = [series for series in join.load_series(ROOT) if series.id == "usda-snap-cola"]
PAGES = [module.removeprefix("us:") for module in COLA.periods[1].modules]
BENEFIT = ["snap_eligible", "snap_benefit"]


def corpus_with_fy2027() -> Path | None:
    for root in (ROOT, Path(os.environ.get("AXIOM_FY2027_CORPUS_ROOT") or ROOT)):
        if all((root / "us" / f"{page}.yaml").is_file() for page in PAGES):
            return root.resolve()
    return None


HOUSEHOLD, PERSON = True, False


def no(*names, on):
    return {name: (on, "bool", False) for name in names}


def yes(*names, on):
    return {name: (on, "bool", True) for name in names}


def zero(*names, on, kind="decimal"):
    return {name: (on, kind, "0" if kind == "decimal" else 0) for name in names}


# Every fact the program asks for: citizens aged 30 who meet the work rules,
# with no income, resources, expenses or categorical route.
FACTS = {
    **yes("household_lives_in_application_state", on=HOUSEHOLD),
    **no(
        "budgetary_unit_billed_separately_for_utility_expenses",
        "budgetary_unit_is_considered_for_na_expanded_categorical_eligibility",
        "budgetary_unit_is_na_basic_categorically_eligible",
        "care_recipient_is_dependent_child",
        "care_recipient_is_incapacitated_adult",
        "household_contains_individual_participating_in_more_than_one_household_or_project_area",
        "household_in_project_area_solely_for_vacation",
        "household_initial_month",
        "snap_categorically_eligible_for_resource_exemption",
        "state_agency_rounds_thirty_percent_net_income_up",
        on=HOUSEHOLD,
    ),
    **zero(
        "household_shelter_costs_incurred",
        "monthly_combined_out_of_pocket_medical_expenses",
        "snap_allowable_monthly_child_support_payments",
        "snap_claimed_homeless_shelter_deduction",
        "snap_countable_financial_resources",
        "snap_gross_monthly_earned_income",
        "snap_income_exclusions",
        "snap_total_monthly_unearned_income",
        on=HOUSEHOLD,
    ),
    **yes(
        "member_accepted_bona_fide_suitable_employment_offer_if_offered",
        "member_is_us_citizen",
        "member_participated_in_snap_et_if_assigned",
        "member_participated_in_workfare_if_assigned",
        "member_provided_employment_status_or_availability_information",
        "member_registered_for_work_or_registered_by_state",
        "member_reported_to_referred_suitable_employer_if_referred",
        on=PERSON,
    ),
    **no(
        "alaska_subsistence_hunts_or_fishes_30_hours_weekly",
        "enrolled_at_least_half_time",
        "member_age_16_or_17_is_not_household_head_or_attends_school_or_training_half_time",
        "member_combines_work_and_work_program_20_hours_weekly",
        "member_covered_by_abawd_time_limit_waiver",
        "member_is_california_indian",
        "member_is_indian_or_urban_indian",
        "member_is_parent_or_household_member_responsible_for_dependent_child",
        "member_is_pregnant",
        "member_medically_certified_physically_or_mentally_unfit_for_employment",
        "member_participates_in_abawd_work_program_20_hours_weekly",
        "member_participates_in_abawd_workfare_program",
        "member_physically_or_mentally_unfit_for_employment",
        "member_receiving_or_applying_for_unemployment_compensation_and_complying",
        "member_refused_or_failed_to_provide_or_apply_for_ssn",
        "member_regular_participant_in_drug_or_alcohol_treatment",
        "member_responsible_for_dependent_child_under_six_or_incapacitated_person",
        "member_snap_work_requirements_waived_due_to_pending_ssi_joint_application",
        "member_student_enrolled_at_least_half_time_and_student_eligible",
        "member_subject_to_and_complying_with_title_iv_work_requirement",
        "member_voluntarily_quit_or_reduced_work_below_30_hours_without_good_cause",
        "migrant_or_seasonal_farmworker_under_contract_to_begin_employment_within_30_days",
        "snap_member_is_elderly_or_disabled",
        on=PERSON,
    ),
    **zero(
        "member_abawd_monthly_work_hours",
        "member_abawd_weekly_work_hours",
        "member_weekly_wages",
        "member_weekly_work_hours",
        on=PERSON,
    ),
    **zero("snap_abawd_countable_months_in_three_year_period", on=PERSON, kind="integer"),
    "federal_or_state_minimum_wage": (PERSON, "decimal", "7.25"),
    "member_age": (PERSON, "decimal", "30"),
}


def household(size: int, **amounts: str) -> dict:
    return {
        **FACTS,
        "household_size": (HOUSEHOLD, "integer", size),
        **{name: (HOUSEHOLD, "decimal", value) for name, value in amounts.items()},
    }


# Hand arithmetic from the USDA tables (48 states and D.C.) and 7 CFR 273.9(d)
# and 273.10(e). It uses no program output.
#
# One person, no income: the maximum allotment for one person.
#   FY2026 298. FY2027 306 (memo page 4).
#
# Two people, 1,200 earned, 900 shelter costs, no utilities.
#   After the 20% earned income deduction: 1,200 - 240 = 960.
#   FY2026: standard deduction 209 -> 751. Shelter over half of that:
#     900 - 375.50 = 524.50 (cap 744). Net 751 - 524.50 = 226.50.
#     30% is 67.95, rounded up to 68. Maximum 546 - 68 = 478.
#   FY2027: standard deduction 217 (page 6) -> 743. 900 - 371.50 = 528.50
#     (cap 769, page 6). Net 743 - 528.50 = 214.50. 30% is 64.35, rounded up
#     to 65. Maximum 562 (page 4) - 65 = 497.
CASES = {
    "one person, no income": (1, {}, 298, 306),
    "two people, 1,200 earned, 900 shelter": (
        2,
        {"snap_gross_monthly_earned_income": "1200", "household_shelter_costs_incurred": "900"},
        478,
        497,
    ),
}


@pytest.fixture(scope="module")
def arizona(tmp_path_factory: pytest.TempPathFactory, engine: str) -> dict:
    corpus = corpus_with_fy2027()
    if corpus is None:
        # Modules at other paths than declared must not turn into a silent skip.
        other = sorted((ROOT / "us/policies/usda").rglob("*2027*cola*"))
        assert not other, f"fiscal 2027 modules exist, but not as declared: {other}"
        pytest.skip("the fiscal 2027 SNAP modules (rulespec-us#3979) are not in this tree")
    file = program_for(corpus, "us-az/snap", "2026-09")
    if file is None:
        pytest.skip("no us-az/snap program answers for September 2026")
    from axiom_compose import load_corpus_from_roots

    state = load_corpus_from_roots([corpus])
    spec = yaml.safe_load(file.read_text())
    one_year = [path for path in spec["scope"]["federal"] if path not in PAGES]
    tmp = tmp_path_factory.mktemp("arizona")
    series = join.load_series(ROOT)
    members = [module for s in series for period in s.periods for module in period.modules]
    files = [builder.module_file(corpus, module) for module in members]
    digest = [hashlib.sha256(file.read_bytes()).hexdigest() for file in files]
    built = {"corpus": corpus, "members": members}
    for name, federal in {"today": one_year, "joined": one_year + PAGES, "again": one_year + PAGES}.items():
        program = {**spec, "scope": {**spec["scope"], "federal": federal}}
        built[name] = build(corpus, program, tmp / name, engine, series, state)
    assert [hashlib.sha256(file.read_bytes()).hexdigest() for file in files] == digest
    return built


@pytest.mark.parametrize("size, amounts, fy2026, fy2027", CASES.values(), ids=CASES.keys())
def test_arizona_pays_each_fiscal_year_its_own_amounts(
    arizona, engine, size, amounts, fy2026, fy2027
) -> None:
    def benefit(name: str, month: str):
        outcome, amount = run(engine, arizona[name], month, household(size, **amounts), size, BENEFIT)
        assert outcome == "holds"
        return float(amount)

    assert benefit("joined", "2026-09") == benefit("today", "2026-09") == fy2026
    assert benefit("joined", "2026-10") == benefit("joined", "2027-09") == fy2027
    # The defect: today's program pays fiscal 2026 amounts from October 2026.
    assert benefit("today", "2026-10") == fy2026
    with pytest.raises(RuntimeError, match="version at 2027-10-01"):
        benefit("joined", "2027-10")


def _reads(artifact: Path, outputs: list[str]) -> set[str]:
    """Every supplied input that the outputs reach, over all versions."""
    program = json.loads(artifact.read_text())["program"]
    rules = {rule["name"]: rule for rule in program["derived"]}
    inputs: set[str] = set()
    seen: set[str] = set()
    pending: list = list(outputs)

    def walk(node) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            if node.get("kind") == "input":
                inputs.add(node["name"])
            for value in node.values():
                if isinstance(value, str) and value in rules:
                    pending.append(value)
                walk(value)

    while pending:
        name = pending.pop()
        if name not in seen:
            seen.add(name)
            walk({key: value for key, value in rules[name].items() if key not in ("name", "source")})
    return inputs


def test_the_join_adds_no_supplied_input(arizona) -> None:
    # A name that no rule in scope defines compiles as an input that the
    # caller must supply, without a message.
    today = _reads(arizona["today"], BENEFIT)
    assert len(today) > 50
    assert _reads(arizona["joined"], BENEFIT) == today


def test_the_joined_build_is_deterministic_and_copies_other_modules(arizona) -> None:
    assert arizona["joined"].read_bytes() == arizona["again"].read_bytes()
    (stage,) = arizona["joined"].parent.glob("*.joined/rulespec-us")
    copied = 0
    for file in stage.rglob("*.yaml"):
        relative = file.relative_to(stage)
        if f"{relative.parts[0]}:{'/'.join(relative.with_suffix('').parts[1:])}" in arizona["members"]:
            continue
        assert file.read_bytes() == (arizona["corpus"] / relative).read_bytes()
        copied += 1
    assert copied > 50
