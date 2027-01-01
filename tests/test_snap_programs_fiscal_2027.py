"""California's SNAP program pays the federal amounts of the month's fiscal year.

rulespec-us#1394. The program file keeps its name, ``fy-2026.yaml``. It also
lists USDA's pages for fiscal 2027, and the build joins the two years by date
(tools/dated_rule_join.py). So September 2026 gets the fiscal 2026 amounts and
October 2026 the new ones. The other States don't yet: see ``WAITING``.

A program whose answers have a last day is another kind (``ENDS``). It has the pages
of its own months and of no other year, so nothing is joined, and it never waits.
Its households aren't tested here.

New York's program is ready for the new year and waits only for the validator.
Its households are tested here as if its file listed the pages: see ``TESTED``.

What stays last year's in October 2026, and is pinned here so that the repair
shows up:

* The minimum benefit. The programs compute it from the one-person allotment,
  which gives 24. USDA prints 25 (rulespec-us#1394).
* The States' utility amounts. No State amount for fiscal 2027 is encoded.

The household tests compose and compile with axiom-compose and
axiom-rules-engine. They skip without those tools, unless
``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (the program-artifacts workflow).
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from test_program_months import days_of
from test_snap_fiscal_year_join import COLA, MONTHS, builder, engine, join  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
SPECS = {path.parts[-3]: path for path in sorted((ROOT / "programs").glob("*/snap/*.yaml"))}
SEPTEMBER, OCTOBER, NEXT_SEPTEMBER = "2026-09", "2026-10", "2027-09"

# These States still pay fiscal 2026 amounts from October 2026 (rulespec-us#1394).
# When the reason is gone, list the pages in the program and take the State out here.
WAITING = {
    # Each has a benefit calculation that the validator checks by compiling it
    # through the State's program. The pinned validator can't join two years by
    # date, so with both years listed it stops at a duplicate parameter. New
    # York's file then fails. Arizona's and Colorado's are waived for another
    # failure, and their waivers no longer match.
    "the pinned validator can't join two years": {"us-az", "us-co", "us-ny"},
    # They never ask for savings. The higher income limits would pay households
    # whose savings are over the limit.
    "the program doesn't test resources (rulespec-us#2871)": {
        "us-al", "us-fl", "us-ga", "us-ma", "us-nc", "us-sc", "us-tn",
    },
}
# The States whose program has a last day -> its first and last day.
ENDS = {state: days for state, path in SPECS.items() if (days := days_of(yaml.safe_load(path.read_text())))}
CURRENT = sorted(set(SPECS) - set(ENDS) - set().union(*WAITING.values()))
# The States with households below. A State that waits is built as its program
# will be: its file with the new years' pages added.
TESTED = sorted({*CURRENT, "us-ny"})

# USDA's amounts for the 48 States and D.C. that the arithmetic below uses:
# rule, household size (None: one amount), fiscal 2026, fiscal 2027.
USDA = [
    ("snap_maximum_allotment_table", 1, 298, 306),
    ("snap_maximum_allotment_table", 2, 546, 562),
    ("snap_maximum_allotment_table", 3, 785, 808),
    ("snap_maximum_allotment_table", 4, 994, 1023),
    ("snap_maximum_allotment_table", 8, 1789, 1841),
    ("snap_maximum_allotment_additional_member", None, 218, 225),
    ("snap_maximum_allotment_cap", None, None, 3887),
    ("snap_standard_deduction_48_states_dc_table", 1, 209, 217),
    ("snap_standard_deduction_48_states_dc_table", 2, 209, 217),
    ("snap_standard_deduction_48_states_dc_table", 3, 209, 217),
    ("snap_standard_deduction_48_states_dc_table", 4, 223, 229),
    ("snap_maximum_excess_shelter_deduction_48_states_dc", None, 744, 769),
    ("snap_homeless_shelter_deduction", None, 198.99, 205.66),
    ("snap_gross_income_limit_130_percent_fpl_48_states_dc_table", 1, 1696, 1729),
    ("snap_gross_income_limit_130_percent_fpl_48_states_dc_table", 2, 2292, 2345),
    ("snap_gross_income_limit_130_percent_fpl_48_states_dc_table", 3, 2888, 2960),
    ("snap_gross_income_limit_130_percent_fpl_48_states_dc_table", 4, 3483, 3575),
    ("snap_net_income_limit_100_percent_fpl_48_states_dc_table", 1, 1305, 1330),
    ("snap_net_income_limit_100_percent_fpl_48_states_dc_table", 2, 1763, 1804),
    ("snap_net_income_limit_100_percent_fpl_48_states_dc_table", 3, 2221, 2277),
    ("snap_net_income_limit_100_percent_fpl_48_states_dc_table", 4, 2680, 2750),
    ("snap_asset_limit_other_households", None, 3000, 3000),
    ("snap_asset_limit_elderly_or_disabled_member", None, 4500, 4750),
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


# --- a program lists every year, or waits for a stated reason -------------------


def test_every_snap_program_reaches_every_year_of_the_series_or_waits() -> None:
    """Fails when a year joins the series and a SNAP program doesn't list it.

    It also fails when a State in ``WAITING`` lists a page of a new year, so
    neither exception can outlive its reason. A program with a last day lists
    pages of every year that it answers for, and of no other one.
    """
    assert len(SPECS) >= 11
    assert CURRENT, "no program is current"
    declared = {module for period in COLA.periods for module in period.modules}
    newer = {module for period in COLA.periods[1:] for module in period.modules}
    reached: dict[str, set[str]] = {}
    for state, path in SPECS.items():
        spec = yaml.safe_load(path.read_text())
        assert spec["program"] == f"{state}/snap"
        prefixes = {"federal": "us", "state": state}
        pending = [f"{prefixes[scope]}:{item}" for scope, items in spec["scope"].items() for item in items]
        reached[state] = set()
        while pending:
            target = join.module_id(pending.pop())
            if target not in reached[state]:
                reached[state].add(target)
                if builder.module_file(ROOT, target).is_file():
                    pending += _module(target).get("imports") or []
    missing = {state: sorted(declared - reached[state]) for state in CURRENT if declared - reached[state]}
    assert not missing, f"add these modules to the program's federal scope: {missing}"
    for reason, states in WAITING.items():
        assert states <= set(SPECS), reason
        waiting = sorted(states - set(ENDS))
        listed = {state: sorted(newer & reached[state]) for state in waiting if newer & reached[state]}
        assert not listed, f"these States wait because {reason}; take them out of WAITING: {listed}"
    wrong = [fault for state, days in ENDS.items() for fault in wrong_years(*days, reached[state])]
    assert not wrong, wrong


def wrong_years(first: str, last: str, reached: set[str]) -> list[str]:
    """The years of ``COLA`` whose pages don't fit a program that answers from ``first`` to ``last``."""
    found = []
    for period in COLA.periods:
        answers = first <= str(period.end) and str(period.start) <= last
        if answers != bool(reached & set(period.modules)):
            found.append(f"{period.label}: the program answers from {first} to {last} and "
                         f"{'lacks its pages' if answers else 'lists its pages'}")
    return found


def test_a_program_with_a_last_day_has_the_pages_of_its_own_years() -> None:
    first, second = ({period.modules[0]} for period in COLA.periods[:2])
    for days, pages in {("2026-10-01", "2027-09-01"): second, ("2025-10-01", "2026-09-01"): first,
                        ("2026-09-01", "2026-10-01"): first | second}.items():
        assert wrong_years(*days, pages) == []
        for others in (first, second, first | second, set()):
            assert (wrong_years(*days, others) == []) == (others == pages)


# --- households ---------------------------------------------------------------


@pytest.fixture(scope="module")
def program(tmp_path_factory: pytest.TempPathFactory, engine: str) -> Callable[..., Path]:  # noqa: F811
    from axiom_compose import load_corpus_from_roots

    corpus = load_corpus_from_roots([ROOT])
    modules = builder.corpus_modules(ROOT, corpus)
    series = join.load_series(ROOT)
    specs = {ROOT / spec.spec_path: spec for spec in builder.discover_specs(ROOT)}
    newer = {module.split(":", 1)[1] for period in COLA.periods[1:] for module in period.modules}
    built: dict[tuple[str, bool], Path] = {}

    def artifact(state: str, first_year_only: bool = False) -> Path:
        """The State's program with the later years' modules, or without them."""
        key = (state, first_year_only)
        if key not in built:
            out = tmp_path_factory.mktemp(state)
            item = specs[SPECS[state]]
            if first_year_only or state not in CURRENT:
                spec = yaml.safe_load(SPECS[state].read_text())
                federal = [module for module in spec["scope"]["federal"] if module not in newer]
                listed = len(spec["scope"]["federal"]) - len(federal)
                assert listed == (len(newer) if state in CURRENT else 0)
                spec["scope"]["federal"] = federal if first_year_only else federal + sorted(newer)
                (out / "spec.yaml").write_text(yaml.safe_dump(spec, sort_keys=False))
                item = dataclasses.replace(item, spec_path=out / "spec.yaml")
            built[key] = out / "program.compiled.json"
            builder.build_program(
                ROOT, item, out / "program.rulespec.yaml", built[key], corpus, engine, series, modules,
            )
        return built[key]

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
}
AMOUNTS = {
    "federal_minimum_wage": "7.25",
    "federal_or_state_minimum_wage": "7.25",
    "member_age": 30,
    "student_age": 30,
}

# The case's word -> the program's fact.
WORDS = {
    "age": "member_age",
    "earned": "snap_gross_monthly_earned_income",
    "unearned": "snap_total_monthly_unearned_income",
    "care": "snap_allowable_monthly_dependent_care_expenses",
    "shelter": "household_shelter_costs_incurred",
    "homeless_claim": "snap_claimed_homeless_shelter_deduction",
    "savings": "snap_countable_financial_resources",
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
    amounts: dict[str, int], yes: set[str] = frozenset(), months: tuple[str, ...] = (SEPTEMBER, OCTOBER, NEXT_SEPTEMBER),
) -> list[float]:
    """The monthly benefit in each month; 0 when the household is not eligible."""
    program = json.loads(artifact.read_text())["program"]
    asked = _facts_asked(program)
    stated = {WORDS[word]: amount for word, amount in amounts.items()}
    yes = set(yes) | (WITH_EARNINGS.get(state, set()) if "earned" in amounts else set())
    unknown = sorted((set(stated) | yes) - set(asked))
    assert not unknown, f"the program doesn't ask for {unknown}"

    always = {"start": "2026-01-01", "end": "2027-12-31"}
    people = [f"p{number}" for number in range(size)]
    values = {**AMOUNTS, "household_size": size, **stated}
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


@pytest.mark.parametrize("state", TESTED)
def test_the_new_year_adds_no_question(program, state) -> None:
    # `_benefits` answers "no" or zero to a fact that a case doesn't state, so a
    # new question would pass unseen. A name that no rule in scope defines also
    # compiles as such a question, without a message.
    before = _facts_asked(json.loads(program(state, first_year_only=True).read_text())["program"])
    after = _facts_asked(json.loads(program(state).read_text())["program"])
    assert len(before) > 50
    assert after == before


# The arithmetic of 7 CFR 273.10(e) by hand, from the amounts in ``USDA``. No
# program output is used. Income - 20% of earnings - standard deduction (- care
# costs) = A. Shelter costs - half of A, up to the shelter limit = B. A - B = net
# income. 30% of it, rounded up; maximum allotment - that = benefit. The incomes
# are chosen so that rounding to dollars or keeping cents gives the same benefit.
# From October the amounts hold until September 2027, so each case checks both.
#
# A case: household size, amounts, and for each State the benefit in September
# 2026, the one from October, and the facts that are "yes".

# No categorical route, so all the federal limits apply (7 CFR 273.8 (a), (b) and
# 273.9 (a)). California: the household didn't get the leaflet (PUB 275) that opens
# its route. New York makes nearly every household under its income limits
# categorically eligible, but none with a member disqualified for an intentional
# program violation (18 NYCRR 387.14 (a)(5)(ii)). That member isn't counted in the
# size, and here has no income or savings.
NO_ROUTE = {
    "us-ca": set(),
    "us-ny": {"household_member_disqualified_for_intentional_program_violation"},
}
# California's route needs the leaflet and gross income up to 200% of poverty; New
# York's also goes to 200% for a household that pays for care.
ROUTE_TO_200_PERCENT = {
    "us-ca": {"household_was_issued_pub_275"},
    "us-ny": {"household_has_out_of_pocket_dependent_care_expenses"},
}
ELDERLY = {"snap_member_is_elderly_or_disabled"}


def _without_route(september: int, october: int, yes: set[str] = frozenset()) -> dict:
    return {state: (september, october, facts | yes) for state, facts in NO_ROUTE.items()}


CASES = {
    # Sep: 2,000 - 400 - 209 = 1,391; 1,500 - 695.50 = 804.50, limit 744;
    #      net 647; 194.10 -> 195; 546 - 195 = 351
    # Oct: 2,000 - 400 - 217 = 1,383; 1,500 - 691.50 = 808.50, limit 769;
    #      net 614; 184.20 -> 185; 562 - 185 = 377
    "two people at the shelter limit": (
        2, {"earned": 2000, "shelter": 1500}, {"us-ca": (351, 377, set()), "us-ny": (351, 377, set())},
    ),
    # The gross limit for two is 2,292, then 2,345. New York also takes this
    # household by its route for earnings, up to 150% of poverty (2,644).
    # Sep: New York 2,345 - 469 - 209 = 1,667; shelter limit 744; net 923;
    #      276.90 -> 277; 546 - 277 = 269
    # Oct: 2,345 - 469 - 217 = 1,659; 1,900 - 829.50 is over the limit, 769;
    #      net 890; 267; 562 - 267 = 295
    "two people exactly at the new gross income limit": (
        2, {"earned": 2345, "shelter": 1900}, {"us-ca": (0, 295, set()), "us-ny": (269, 295, set())},
    ),
    # New York, Sep: 2,346 - 469.20 - 209 - 744 = 923.80; 277.14 -> 278; 268
    #           Oct: 2,346 - 469.20 - 217 - 769 = 890.80; 267.24 -> 268; 294
    "two people one dollar over the new gross income limit": (
        2, {"earned": 2346, "shelter": 1900}, {"us-ca": (0, 0, set()), "us-ny": (268, 294, set())},
    ),
    # The net limit for three is 2,221, then 2,277.
    # Sep: 2,494 - 209 = 2,285, over it. Oct: 2,494 - 217 = 2,277, exactly at it;
    #      683.10 -> 684; 808 - 684 = 124
    "three people exactly at the new net income limit": (3, {"unearned": 2494}, _without_route(0, 124)),
    "three people one dollar over the new net income limit": (3, {"unearned": 2495}, _without_route(0, 0)),
    # Savings: the limit is 3,000 in both years.
    # Sep: 1,000 - 209 = 791; 237.30 -> 238; 298 - 238 = 60
    # Oct: 1,000 - 217 = 783; 234.90 -> 235; 306 - 235 = 71
    "savings at the limit": (1, {"unearned": 1000, "savings": 3000}, _without_route(60, 71)),
    "savings one dollar over the limit": (1, {"unearned": 1000, "savings": 3001}, _without_route(0, 0)),
    # Savings with an elderly member: 4,500, then 4,750. There is no gross limit
    # and no shelter limit. 2,701 is over 200% of poverty for one person (2,660), so
    # New York's route for elderly people would be closed anyway.
    # Sep: 2,701 - 209 = 2,492; 3,300 - 1,246 = 2,054; net 438; 131.40 -> 132; 166
    # Oct: 2,701 - 217 = 2,484; 3,300 - 1,242 = 2,058; net 426; 127.80 -> 128; 178
    **{
        f"an elderly person with savings of {savings:,}": (
            1, {"age": 65, "unearned": 2701, "shelter": 3300, "savings": savings},
            {"us-ca": (*expected, ELDERLY), "us-ny": (*expected, ELDERLY)},
        )
        for savings, expected in {4500: (166, 178), 4501: (0, 178), 4750: (0, 178), 4751: (0, 0)}.items()
    },
    # Both States take 200% of the federal poverty table: for four people
    # 2 x 2,680 = 5,360, then 2 x 2,750 = 5,500.
    # Oct: 5,500 - 1,100 - 229 = 4,171; shelter limit 769; net 3,402;
    #      1,020.60 -> 1,021; 1,023 - 1,021 = 2
    #      New York, 400 for care: net 3,002; 900.60 -> 901; 1,023 - 901 = 122
    **{
        f"four people {words} 200 percent of poverty": (
            4, {"earned": earned, "shelter": 2900, "care": 400},
            {"us-ny": (0, new_york, ROUTE_TO_200_PERCENT["us-ny"])},
        )
        for words, earned, new_york in [("at", 5500, 122), ("one dollar over", 5501, 0)]
    },
    **{
        f"four people without care costs {words} 200 percent of poverty": (
            4, {"earned": earned, "shelter": 2900},
            {"us-ca": (0, california, ROUTE_TO_200_PERCENT["us-ca"])},
        )
        for words, earned, california in [("at", 5500, 2), ("one dollar over", 5501, 0)]
    },
    # New York, earnings: 150% of poverty. The State's own table for October 2026
    # has 2,705 for two people; 2,706 is below.
    # Oct: 2,705 - 541 - 217 = 1,947; shelter limit 769; net 1,178; 353.40 -> 354; 208
    "two earners at New York's 150 percent": (
        2, {"earned": 2705, "shelter": 1900}, {"us-ny": (0, 208, set())},
    ),
    "two earners two dollars over New York's 150 percent": (
        2, {"earned": 2707, "shelter": 1900}, {"us-ny": (0, 0, set())},
    ),
    # New York, nobody elderly, no earnings, no care costs: 130% of poverty, for one
    # person 1.3 x 1,305 = 1,696.50, then 1.3 x 1,330 = 1,729. The route exempts the
    # household from the savings limit (18 NYCRR 387.14 (a)(5)(i) and (e)).
    # Oct: 1,729 - 217 = 1,512; 1,700 - 756 = 944, limit 769; net 743;
    #      222.90 -> 223; 306 - 223 = 83
    **{
        f"one person with savings of 5,000 {words} New York's 130 percent": (
            1, {"unearned": unearned, "shelter": 1700, "savings": 5000}, {"us-ny": (0, october, set())},
        )
        for words, unearned, october in [("at", 1729, 83), ("one dollar over", 1730, 0)]
    },
    # USDA's homeless shelter deduction, 198.99, then 205.66. California only: in
    # New York's program the amount is a shelter cost.
    # Sep: 1,200 - 240 - 209 - 198.99 = 552.01; 165.60 -> 166; 546 - 166 = 380
    # Oct: 1,200 - 240 - 217 - 205.66 = 537.34; 161.20 -> 162; 562 - 162 = 400
    "two people without a home": (
        2, {"earned": 1200, "homeless_claim": 250}, {"us-ca": (380, 400, set())},
    ),
    # No income: the maximum allotment.
    # Sep: 1,789 + 9 x 218 = 3,751. Oct: 1,841 + 9 x 225 = 3,866
    "seventeen people": (17, {}, {"us-ca": (3751, 3866, set()), "us-ny": (3751, 3866, set())}),
    # From 18 people one amount, 3,887. The fiscal 2026 rules have no such cap, so
    # September (None) isn't checked.
    "eighteen people": (18, {}, {"us-ca": (None, 3887, set()), "us-ny": (None, 3887, set())}),
    "nineteen people": (19, {}, {"us-ca": (None, 3887, set()), "us-ny": (None, 3887, set())}),
}


@pytest.mark.parametrize(("state", "case"), [(state, case) for case in CASES for state in CASES[case][2]])
def test_a_household_before_and_after_october_1_2026(program, engine, state, case) -> None:  # noqa: F811
    size, amounts, states = CASES[case]
    september, october, yes = states[state]
    expected = {SEPTEMBER: september, OCTOBER: october, NEXT_SEPTEMBER: october}
    if september is None:
        del expected[SEPTEMBER]
    found = _benefits(engine, program(state), state, size, amounts, yes, tuple(expected))
    assert dict(zip(expected, found)) == expected


def test_every_current_program_has_households() -> None:
    assert {state for *_, states in CASES.values() for state in states} == set(TESTED)
    assert set(CURRENT) <= set(TESTED)


@pytest.mark.xfail(strict=True, reason="the rule multiplies the rounded monthly 1,804 by 1.5, which gives 2,706")
def test_new_yorks_150_percent_limit_is_the_states_2705(program, engine) -> None:  # noqa: F811
    # 150% of the poverty guideline for two, 21,640 a year, is 2,705 a month, and
    # New York's table for October 2026 says so (ny.gov/services/apply-snap). One
    # dollar over, there is no benefit.
    assert _benefits(engine, program("us-ny"), "us-ny", 2, {"earned": 2706, "shelter": 1900}) == [0, 0, 0]


@pytest.mark.parametrize("state", TESTED)
def test_no_program_answers_after_the_last_published_year(program, engine, state) -> None:  # noqa: F811
    # An open last version would go on paying fiscal 2027 amounts.
    with pytest.raises(RuntimeError, match="version at 2027-10-01"):
        _benefits(engine, program(state), state, 2, {"earned": 2000, "shelter": 1500}, months=("2027-10",))


# --- what stays last year's in October 2026 -----------------------------------


@pytest.mark.parametrize("state", TESTED)
def test_the_minimum_benefit_is_one_dollar_short_from_october(program, engine, state) -> None:  # noqa: F811
    # One person, 1,500 unearned. Net 1,291, then 1,283: both under the limit,
    # and 30% is more than the maximum allotment. So the minimum benefit is
    # paid: 8% of 298 = 23.84 -> 24, and 8% of 306 = 24.48 -> 24. USDA prints
    # 25. When the rules read the printed amount, change the last two 24 to 25.
    assert _benefits(engine, program(state), state, 1, {"unearned": 1500}) == [24, 24, 24]


# Two people, 1,001 unearned, 100 shelter and the State's allowance for a heating
# bill. A is 1,001 - 209 = 792, then 784; half is 396, then 392.
#               costs   Sep                    Oct
#   CA 663      763   367, 425, 128, 418     371, 413, 124, 438
#   NY 877      977   581, 211,  64, 482     585, 199,  60, 502
# (excess shelter costs, net income, 30% of it, benefit; NY outside the city and
# Long Island). When a State's amount for October 2026 is encoded, its second
# amount changes.
UTILITY = {
    "us-ca": (418, 438, {"household_has_heating_and_cooling_costs_separate_from_rent_or_mortgage"}),
    "us-ny": (
        482, 502, {"household_incurred_or_anticipated_heating_or_cooling_costs_separate_from_rent_or_mortgage"},
    ),
}


@pytest.mark.parametrize("state", UTILITY)
def test_the_states_utility_amounts_stay_last_years(program, engine, state) -> None:  # noqa: F811
    september, october, heating_bill = UTILITY[state]
    found = _benefits(engine, program(state), state, 2, {"unearned": 1001, "shelter": 100}, heating_bill)
    assert found == [september, october, october]
