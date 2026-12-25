"""Every State SNAP program pays the federal amounts of the month's fiscal year.

rulespec-us#1394. The program files keep their name, ``fy-2026.yaml``. They also
list USDA's pages for fiscal 2027, and the build joins the two years by date
(tools/dated_rule_join.py). So September 2026 gets the fiscal 2026 amounts and
October 2026 the new ones.

What stays last year's in October 2026, and is pinned here so that the repair
shows up:

* The minimum benefit. The programs compute it from the one-person allotment,
  which gives 24. USDA prints 25 (rulespec-us#1394).
* The States' utility amounts. No State amount for fiscal 2027 is encoded.
* Georgia's homeless shelter deduction. Georgia's manual rule holds its own
  copy, 199. USDA prints 205.66 (rulespec-us#4284).

The household tests compose and compile with axiom-compose and
axiom-rules-engine. They skip without those tools, unless
``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (the program-artifacts workflow).
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from test_snap_fiscal_year_join import COLA, MONTHS, builder, engine, join  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
SPECS = {path.parts[-3]: path for path in sorted((ROOT / "programs").glob("*/snap/*.yaml"))}
SEPTEMBER, OCTOBER = "2026-09", "2026-10"

# USDA's amounts for the 48 States and D.C. that the arithmetic below uses:
# rule, household size (None: one amount), fiscal 2026, fiscal 2027.
USDA = [
    ("snap_maximum_allotment_table", 1, 298, 306),
    ("snap_maximum_allotment_table", 2, 546, 562),
    ("snap_standard_deduction_48_states_dc_table", 1, 209, 217),
    ("snap_standard_deduction_48_states_dc_table", 2, 209, 217),
    ("snap_maximum_excess_shelter_deduction_48_states_dc", None, 744, 769),
    ("snap_homeless_shelter_deduction", None, 198.99, 205.66),
    ("snap_gross_income_limit_130_percent_fpl_48_states_dc_table", 1, 1696, 1729),
    ("snap_gross_income_limit_130_percent_fpl_48_states_dc_table", 2, 2292, 2345),
    ("snap_net_income_limit_100_percent_fpl_48_states_dc_table", 1, 1305, 1330),
    ("snap_net_income_limit_100_percent_fpl_48_states_dc_table", 2, 1763, 1804),
    ("snap_minimum_allotment_48_states_dc", 1, None, 25),
]


def _module(target: str) -> dict:
    return yaml.safe_load(builder.module_file(ROOT, target).read_text())


def test_the_arithmetic_uses_the_amounts_on_usdas_pages() -> None:
    years = [
        {rule["name"]: rule for target in period.modules for rule in _module(target)["rules"]}
        for period in COLA.periods[:2]
    ]
    for name, size, *expected in USDA:
        for rules, amount in zip(years, expected):
            if amount is None:
                assert name not in rules
                continue
            (version,) = rules[name]["versions"]
            found = version["formula"] if size is None else version["values"][size]
            assert float(found) == amount, name


# --- every program lists every year -------------------------------------------


def test_every_snap_program_reaches_every_year_of_the_series() -> None:
    """Fails when a year joins the series and a SNAP program doesn't list it."""
    assert len(SPECS) >= 11
    declared = {module for period in COLA.periods for module in period.modules}
    missing = {}
    for state, path in SPECS.items():
        spec = yaml.safe_load(path.read_text())
        assert spec["program"] == f"{state}/snap"
        prefixes = {"federal": "us", "state": state}
        pending = [f"{prefixes[scope]}:{item}" for scope, items in spec["scope"].items() for item in items]
        reached: set[str] = set()
        while pending:
            target = join.module_id(pending.pop())
            if target not in reached:
                reached.add(target)
                if builder.module_file(ROOT, target).is_file():
                    pending += _module(target).get("imports") or []
        if declared - reached:
            missing[state] = sorted(declared - reached)
    assert not missing, f"add these modules to the program's federal scope: {missing}"


# --- households ---------------------------------------------------------------


@pytest.fixture(scope="module")
def program(tmp_path_factory: pytest.TempPathFactory, engine: str) -> Callable[[str], Path]:  # noqa: F811
    from axiom_compose import load_corpus_from_roots

    corpus = load_corpus_from_roots([ROOT])
    modules = builder.corpus_modules(ROOT, corpus)
    series = join.load_series(ROOT)
    specs = {ROOT / spec.spec_path: spec for spec in builder.discover_specs(ROOT)}
    built: dict[str, Path] = {}

    def artifact(state: str) -> Path:
        if state not in built:
            out = tmp_path_factory.mktemp(state)
            built[state] = out / "program.compiled.json"
            builder.build_program(
                ROOT, specs[SPECS[state]], out / "program.rulespec.yaml",
                built[state], corpus, engine, series, modules,
            )
        return built[state]

    return artifact


# A citizen aged 30 who meets the work rules and lives in the State. A fact that
# isn't named here or in the case is "no" or zero: no categorical route, no
# resources, nobody elderly or disabled, not the first month.
YES = {
    "household_lives_in_application_state",
    "member_accepted_bona_fide_suitable_employment_offer_if_offered",
    "member_is_us_citizen",
    "member_participated_in_snap_et_if_assigned",
    "member_participated_in_workfare_if_assigned",
    "member_provided_employment_status_or_availability_information",
    "member_registered_for_work_or_registered_by_state",
    "member_reported_to_referred_suitable_employer_if_referred",
    # Colorado divides by an assessment rate unless the assessor states a value.
    "real_property_actual_value_reported_by_county_assessor",
}
AMOUNTS = {
    "federal_minimum_wage": "7.25",
    "federal_or_state_minimum_wage": "7.25",
    "member_age": 30,
    "student_age": 30,
}
SIZES = ("household_size", "az_utility_allowance_participant_count")

# The case's word -> the program's fact, with the States that use another name.
WORDS = {
    "earned": {"": "snap_gross_monthly_earned_income", "us-co": "snap_countable_earned_income"},
    "unearned": {"": "snap_total_monthly_unearned_income", "us-co": "assistance_payments"},
    "shelter": {"": "household_shelter_costs_incurred", "us-ga": "monthly_allowable_shelter_costs"},
    "homeless_claim": {
        "": "snap_claimed_homeless_shelter_deduction",
        "us-ga": "claimed_allowable_shelter_expense_amount",
    },
}
# New York's categorical route asks separately whether there are earnings.
WITH_EARNINGS = {"us-ny": {"household_has_earned_income_budgeted_for_snap"}}


def _facts_asked(program: dict) -> dict[str, bool]:
    """Every fact that the two outputs can reach -> is it a yes-or-no fact."""
    rules = {rule["name"]: rule for rule in program["derived"]}
    asked: dict[str, bool] = {}
    seen: set[str] = set()
    pending = ["snap_eligible", "snap_benefit"]

    def walk(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            if node.get("kind") in ("input", "input_or_else"):
                asked.setdefault(node["name"], False)
            if node.get("kind") == "comparison":
                sides = [node["left"], node["right"]]
                if any(side["kind"] == "literal" and side["value"]["kind"] == "bool" for side in sides):
                    asked.update({side["name"]: True for side in sides if side["kind"] == "input"})
            for value in node.values():
                if isinstance(value, str) and value in rules:
                    pending.append(value)
                walk(value)

    walk([relation.get("derivation") for relation in program["relations"]])
    while pending:
        name = pending.pop()
        if name not in seen:
            seen.add(name)
            walk({key: value for key, value in rules[name].items() if key not in ("name", "source")})
    return asked


def _benefits(
    engine: str, artifact: Path, state: str, size: int,  # noqa: F811
    amounts: dict[str, int], yes: set[str] = frozenset(), months: tuple[str, ...] = (SEPTEMBER, OCTOBER),
) -> list[float]:
    """The monthly benefit in each month; 0 when the household is not eligible."""
    program = json.loads(artifact.read_text())["program"]
    asked = _facts_asked(program)
    stated = {WORDS[word].get(state, WORDS[word][""]): amount for word, amount in amounts.items()}
    yes = set(yes) | (WITH_EARNINGS.get(state, set()) if "earned" in amounts else set())
    unknown = sorted((set(stated) | yes) - set(asked))
    assert not unknown, f"the program doesn't ask for {unknown}"

    always = {"start": "2026-01-01", "end": "2027-12-31"}
    people = [f"p{number}" for number in range(size)]
    values = {**AMOUNTS, **dict.fromkeys(SIZES, size), **stated}
    inputs = [
        {
            # The engine finds a fact by its name and the entity's id, so each
            # fact is stated for the household and for each person.
            "name": f"us:program#input.{name}",
            "entity": "Household" if entity == "h" else "Person",
            "entity_id": entity,
            "interval": always,
            "value": {"kind": "bool", "value": name in yes | YES}
            if yes_or_no
            else {"kind": "decimal", "value": str(values.get(name, 0))},
        }
        for name, yes_or_no in asked.items()
        for entity in ["h", *people]
    ]
    relations = [
        {"name": relation["name"], "tuple": [person, "h"], "interval": always}
        for relation in program["relations"]
        if "member" in relation["name"] and relation["arity"] == 2 and not relation.get("derivation")
        for person in people
    ]
    ids = {rule["name"]: rule.get("id", rule["name"]) for rule in program["derived"]}
    eligible, benefit = ids["snap_eligible"], ids["snap_benefit"]
    queries = [
        {
            "entity_id": "h",
            "period": {"period_kind": "month", "start": MONTHS[month][0], "end": MONTHS[month][1]},
            "outputs": [eligible, benefit],
        }
        for month in months
    ]
    ran = subprocess.run(
        [engine, "run-compiled", "--artifact", str(artifact)],
        input=json.dumps({"mode": "explain", "dataset": {"inputs": inputs, "relations": relations}, "queries": queries}),
        capture_output=True, text=True, timeout=600, check=False,
    )
    if ran.returncode:
        raise RuntimeError(ran.stderr or ran.stdout)
    found = []
    for result in json.loads(ran.stdout)["results"]:
        amount = float(result["outputs"][benefit]["value"]["value"])
        outcome = result["outputs"][eligible]["outcome"]
        assert outcome == ("holds" if amount else "not_holds"), (outcome, amount)
        found.append(amount)
    return found


# The arithmetic of 7 CFR 273.10(e) by hand, from the amounts in ``USDA``. No
# program output is used. Each line: income - 20% of earnings - standard
# deduction = A; shelter costs - half of A, rounded, up to the shelter limit = B;
# A - B = net income; 30% of it, rounded up; maximum allotment - that = benefit.
#
# "two people at the shelter limit": 2,000 earned, 1,500 shelter.
#   Sep: 2,000 - 400 - 209 = 1,391; 1,500 - 695.50 = 804.50, limit 744;
#        net 647; 194.10 -> 195; 546 - 195 = 351
#   Oct: 2,000 - 400 - 217 = 1,383; 1,500 - 691.50 = 808.50, limit 769;
#        net 614; 184.20 -> 185; 562 - 185 = 377
# "two people between the two income limits": 2,320 earned, 1,500 shelter.
#   Sep: 2,320 is over the gross limit of 2,292: not eligible.
#   Oct: 2,320 is under 2,345; 2,320 - 464 - 217 = 1,639;
#        1,500 - 819.50 = 680.50 -> 681; net 958; 287.40 -> 288; 562 - 288 = 274
#   In North Carolina and New York this household is also eligible in September,
#   by a categorical route: 200% of poverty is 2 x 1,763 = 3,526, and 150% for a
#   household with earnings is 1.5 x 1,763 = 2,644.50.
#   Sep: 2,320 - 464 - 209 = 1,647; 1,500 - 823.50 = 676.50 -> 677; net 970;
#        291; 546 - 291 = 255
CASES = {
    "two people at the shelter limit": ({"earned": 2000, "shelter": 1500}, 351, 377, {}),
    "two people between the two income limits": (
        {"earned": 2320, "shelter": 1500}, 0, 274, {"us-nc": 255, "us-ny": 255},
    ),
}


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("state", SPECS)
def test_a_household_before_and_after_october_1_2026(program, engine, state, case) -> None:  # noqa: F811
    amounts, september, october, elsewhere = CASES[case]
    expected = [elsewhere.get(state, september), october]
    assert _benefits(engine, program(state), state, 2, amounts) == expected


@pytest.mark.parametrize("state", SPECS)
def test_no_program_answers_after_the_last_published_year(program, engine, state) -> None:  # noqa: F811
    # An open last version would go on paying fiscal 2027 amounts.
    with pytest.raises(RuntimeError, match="version at 2027-10-01"):
        _benefits(engine, program(state), state, 2, {"earned": 2000, "shelter": 1500}, months=("2027-10",))


# --- what stays last year's in October 2026 -----------------------------------


@pytest.mark.parametrize("state", SPECS)
def test_the_minimum_benefit_is_one_dollar_short_from_october(program, engine, state) -> None:  # noqa: F811
    # One person, 1,500 unearned. Net 1,291, then 1,283: both under the limit,
    # and 30% is more than the maximum allotment. So the minimum benefit is
    # paid: 8% of 298 = 23.84 -> 24, and 8% of 306 = 24.48 -> 24. USDA prints
    # 25. When the rules read the printed amount, change the second 24 to 25.
    assert _benefits(engine, program(state), state, 1, {"unearned": 1500}) == [24, 24]


# Two people, 1,200 earned, 100 shelter and the State's allowance for a heating
# bill. A is 1,200 - 240 - 209 = 751, then 743; half is 375.50, then 371.50.
#               costs      Sep                          Oct
#   AZ 323      423    47.50 ->  48, 703, 211, 335    51.50 ->  52, 691, 208, 354
#   CA 663      763   387.50 -> 388, 363, 109, 437   391.50 -> 392, 351, 106, 456
#   CO 594      694   318.50 -> 319, 432, 130, 416   322.50 -> 323, 420, 126, 436
#   MA 914    1,014   638.50 -> 639, 112,  34, 512   642.50 -> 643, 100,  30, 532
#   NY 877      977   601.50 -> 602, 149,  45, 501   605.50 -> 606, 137,  42, 520
# (excess shelter costs, net income, 30% of it, benefit; NY outside the city and
# Long Island). The other six programs read no State utility amount. When a
# State's amount for October 2026 is encoded, its second amount changes.
UTILITY = {
    "us-az": (
        335, 354,
        {
            "budgetary_unit_billed_separately_for_utility_expenses",
            "budgetary_unit_has_verified_allowable_utility_expenses",
            "budgetary_unit_obligated_to_pay_allowable_utility_expenses",
            "budgetary_unit_obligated_to_pay_heating_or_cooling_expense_separately_from_rent_or_mortgage_on_regular_basis",
        },
    ),
    "us-ca": (437, 456, {"household_has_heating_and_cooling_costs_separate_from_rent_or_mortgage"}),
    "us-co": (
        416, 436, {"household_incurred_or_anticipated_heating_or_cooling_costs_separate_from_rent_or_mortgage"},
    ),
    "us-ma": (512, 532, {"household_incurs_heating_or_cooling_expenses_separately_from_rent_or_mortgage"}),
    "us-ny": (
        501, 520, {"household_incurred_or_anticipated_heating_or_cooling_costs_separate_from_rent_or_mortgage"},
    ),
}


@pytest.mark.parametrize("state", UTILITY)
def test_the_states_utility_amounts_stay_last_years(program, engine, state) -> None:  # noqa: F811
    *expected, heating_bill = UTILITY[state]
    found = _benefits(engine, program(state), state, 2, {"earned": 1200, "shelter": 100}, heating_bill)
    assert found == expected


# Two people, 1,200 earned, in a homeless shelter that they pay.
#   Alabama takes the federal deduction, 198.99 -> 199, then 205.66 -> 206.
#     Sep: 1,200 - 240 - 209 - 199 = 552; 165.60 -> 166; 546 - 166 = 380
#     Oct: 1,200 - 240 - 217 - 206 = 537; 161.10 -> 162; 562 - 162 = 400
#   Georgia gives its own 199 in both months, to a household that claims less.
#     Oct: 1,200 - 240 - 217 - 199 = 544; 163.20 -> 164; 562 - 164 = 398
HOMELESS = {
    "us-al": (250, 380, 400, set()),
    "us-ga": (
        150, 380, 398,
        {
            "head_primary_nighttime_residence_is_supervised_homeless_shelter",
            "household_not_receiving_free_shelter_throughout_month",
            "household_reports_payments_to_homeless_shelter",
            "shelter_expense_verified_by_third_party",
        },
    ),
}


@pytest.mark.parametrize("state", HOMELESS)
def test_georgia_keeps_its_own_homeless_shelter_deduction(program, engine, state) -> None:  # noqa: F811
    claim, *expected, facts = HOMELESS[state]
    found = _benefits(engine, program(state), state, 2, {"earned": 1200, "homeless_claim": claim}, facts)
    assert found == expected
