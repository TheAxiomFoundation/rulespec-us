"""Eight States' SNAP programs pay the federal amounts of the month's fiscal year.

rulespec-us#1394. The program files keep their name, ``fy-2026.yaml``. They also
list USDA's pages for fiscal 2027, and the build joins the two years by date
(tools/dated_rule_join.py). So September 2026 gets the fiscal 2026 amounts and
October 2026 the new ones. Three States don't yet: see ``WAITING``.

New York's program is ready for the new year and waits only for the validator.
Its households are tested here as if its file listed the pages: see ``TESTED``.

All nine test savings (7 CFR 273.8) and residence (273.3), and say which
households don't have to pass the savings test: see "savings and residence".
The answers are for a household that has an application in hand or is certified,
and for a full month.

What stays last year's in October 2026. The tests pin the benefit that a
household gets from it, in whole dollars, not the amount itself. So a small
change of such an amount can pass unseen:

* The minimum benefit. The programs compute it from the one-person allotment and
  get 24 in both years. USDA prints 25 from October (rulespec-us#1394).
* The States' utility amounts. No State amount for fiscal 2027 is encoded.
* Georgia's homeless shelter deduction. Georgia's manual rule holds its own
  copy, 199. USDA prints 205.66 (rulespec-us#4284).

The household tests compose and compile with axiom-compose and
axiom-rules-engine. They skip without those tools, unless
``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (the program-artifacts workflow).
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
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
}
CURRENT = sorted(set(SPECS) - set().union(*WAITING.values()))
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
    neither exception can outlive its reason.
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
        listed = {state: sorted(newer & reached[state]) for state in sorted(states) if newer & reached[state]}
        assert not listed, f"these States wait because {reason}; take them out of WAITING: {listed}"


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
    "excluded": "snap_income_exclusions",
}
OTHER_WORDS = {
    "us-ga": {
        "shelter": "monthly_allowable_shelter_costs",
        "homeless_claim": "claimed_allowable_shelter_expense_amount",
    },
}
# The seven programs of "savings and residence" ask who is elderly or disabled under a
# name of their own. The name that the federal rule reads is worked out from it.
SAID_AS = {"snap_member_is_elderly_or_disabled": "member_is_elderly_or_disabled"}
# This output says "yes" when the program can't tell whether the household is eligible.
CANT_TELL = "snap_open_for_no_benefit_due"
# New York's categorical route asks separately whether there are earnings.
WITH_EARNINGS = {"us-ny": {"household_has_earned_income_budgeted_for_snap"}}


def _facts_asked(program: dict) -> dict[str, tuple[bool, str]]:
    """Every fact that the two outputs can reach -> is it a yes-or-no fact, and whose fact is it."""
    rules = {rule["name"]: rule for rule in program["derived"]}
    whose: dict[str, str] = {}
    yes_or_no: set[str] = set()
    seen: set[str] = set()
    pending = ["snap_eligible", "snap_benefit"] + [CANT_TELL] * (CANT_TELL in rules)

    def walk(node: object, entity: str) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, entity)
        elif isinstance(node, dict):
            if node.get("kind") in ("input", "input_or_else"):
                assert whose.setdefault(node["name"], entity) == entity, node["name"]
            if node.get("kind") == "comparison":
                sides = [node["left"], node["right"]]
                if any(side["kind"] == "literal" and side["value"]["kind"] == "bool" for side in sides):
                    yes_or_no.update(side["name"] for side in sides if side["kind"] == "input")
            if node.get("kind") in ("count_related", "sum_related"):
                assert "member" in node["relation"], node["relation"]
                entity = "Person"
            for value in node.values():
                if isinstance(value, str) and value in rules:
                    pending.append(value)
                walk(value, entity)

    walk([relation.get("derivation") for relation in program["relations"]], "Person")
    while pending:
        name = pending.pop()
        if name not in seen:
            seen.add(name)
            rule = {key: value for key, value in rules[name].items() if key not in ("name", "source")}
            walk(rule, rule["entity"])
    return {name: (name in yes_or_no, entity) for name, entity in whose.items()}


def _answers(
    engine: str, artifact: Path, state: str, size: int,  # noqa: F811
    amounts: dict[str, int], yes: set[str] = frozenset(), months: tuple[str, ...] = (SEPTEMBER, OCTOBER, NEXT_SEPTEMBER),
    no: set[str] = frozenset(), uncounted: set[str] | None = None, unstated: set[str] = frozenset(),
    first: set[str] = frozenset(), uncounted_no: set[str] = frozenset(), without_list: str | None = None,
    only_in: tuple[str, set[str]] | None = None,
) -> list[tuple[bool | None, float]]:
    """Is the household eligible (None: the program can't tell), and its monthly benefit, in each month.

    ``no``: facts of ``YES`` that don't hold. ``uncounted``: one more person in the
    list of members, who isn't counted in the household's size, with that person's facts;
    ``uncounted_no``: facts of ``YES`` that don't hold for that person.
    ``first``: facts of the first member alone. ``unstated``: facts that the request
    leaves out. ``without_list``: a list of members that it leaves out.
    ``only_in``: one person, and the lists that name them, if not all.
    """
    if state in SAVINGS_STATES:
        yes, first = ({SAID_AS.get(fact, fact) for fact in facts} for facts in (yes, first))
        uncounted = uncounted if uncounted is None else {SAID_AS.get(fact, fact) for fact in uncounted}
    program = json.loads(artifact.read_text())["program"]
    asked = _facts_asked(program)
    words = WORDS | OTHER_WORDS.get(state, {})
    stated = {words[word]: amount for word, amount in amounts.items()}
    yes = set(yes) | (WITH_EARNINGS.get(state, set()) if "earned" in amounts else set())
    of_one = {"p0": (set(first), set()), "uncounted": (uncounted or set(), uncounted_no)}
    unknown = sorted((set(stated) | yes | no | unstated).union(*(a | b for a, b in of_one.values())) - set(asked))
    assert not unknown, f"the program doesn't ask for {unknown}"
    assert all(asked[name][1] == "Person" for a, b in of_one.values() for name in a | b)

    always = {"start": "2026-01-01", "end": "2027-12-31"}
    people = [f"p{number}" for number in range(size)] + (["uncounted"] if uncounted is not None else [])
    values = {**AMOUNTS, "household_size": size, **stated}

    def holds(name: str, entity_id: str) -> bool:
        also, but_not = of_one.get(entity_id, (set(), set()))
        return name in (((yes | YES) - no) | also) - but_not

    inputs = [
        {
            # A household's fact is stated for the household alone, a person's for
            # each person: a fact that a rule reads of the other one is missing.
            "name": f"us:program#input.{name}",
            "entity": entity,
            "entity_id": entity_id,
            "interval": always,
            "value": {"kind": "bool", "value": holds(name, entity_id)}
            if yes_or_no
            else {"kind": "decimal", "value": str(values.get(name, 0))},
        }
        for name, (yes_or_no, entity) in asked.items()
        if name not in unstated
        for entity_id in (["h"] if entity == "Household" else people)
    ]
    relations = [
        {"name": relation["name"], "tuple": [person, "h"], "interval": always}
        for relation in program["relations"]
        if "member" in relation["name"] and relation["arity"] == 2 and not relation.get("derivation")
        and relation["name"] != without_list
        for person in people
        if only_in is None or person != only_in[0] or relation["name"] in only_in[1]
    ]
    assert without_list is None or without_list in {relation["name"] for relation in program["relations"]}
    ids = {rule["name"]: rule.get("id", rule["name"]) for rule in program["derived"]}
    eligible, benefit = ids["snap_eligible"], ids["snap_benefit"]
    cant_tell = [ids[CANT_TELL]] if CANT_TELL in ids else []
    queries = [
        {
            "entity_id": "h",
            "period": {"period_kind": "month", "start": MONTHS[month][0], "end": MONTHS[month][1]},
            "outputs": [eligible, benefit, *cant_tell],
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
        outcomes = [result["outputs"][name]["outcome"] for name in (eligible, *cant_tell)]
        assert set(outcomes) <= {"holds", "not_holds"}, outcomes
        amount = float(result["outputs"][benefit]["value"]["value"])
        if outcomes[1:] == ["holds"]:
            assert (outcomes[0], amount) == ("not_holds", 0), "can't tell, and an answer beside it"
            found.append((None, amount))
        else:
            found.append((outcomes[0] == "holds", amount))
    return found


def _eligible_with_each(engine: str, artifact: Path, state: str, amounts: dict[str, int], facts: list[str]) -> set[str]:  # noqa: F811
    """One person in October 2026, once for each fact with the other answer: "yes", or "no" for one of ``YES``.
    Which facts, alone, make the household eligible."""
    program = json.loads(artifact.read_text())["program"]
    words = WORDS | OTHER_WORDS.get(state, {})
    values = {**AMOUNTS, "household_size": 1, **{words[word]: amount for word, amount in amounts.items()}}
    month = {"start": MONTHS[OCTOBER][0], "end": MONTHS[OCTOBER][1]}
    asked = _facts_asked(program)
    dataset = {
        "inputs": [
            {
                "name": f"us:program#input.{name}", "entity": entity, "entity_id": f"{entity}{number}", "interval": month,
                "value": {"kind": "bool", "value": (name in YES) != (name == fact)}
                if yes_or_no
                else {"kind": "decimal", "value": str(values.get(name, 0))},
            }
            for number, fact in enumerate(facts)
            for name, (yes_or_no, entity) in asked.items()
        ],
        "relations": [
            {"name": relation["name"], "tuple": [f"Person{number}", f"Household{number}"], "interval": month}
            for relation in program["relations"]
            if "member" in relation["name"] and relation["arity"] == 2 and not relation.get("derivation")
            for number in range(len(facts))
        ],
    }
    (eligible,) = [rule.get("id", rule["name"]) for rule in program["derived"] if rule["name"] == "snap_eligible"]
    queries = [
        {"entity_id": f"Household{number}", "period": {"period_kind": "month", **month}, "outputs": [eligible]}
        for number in range(len(facts))
    ]
    ran = subprocess.run(
        [engine, "run-compiled", "--artifact", str(artifact)],
        input=json.dumps({"mode": "explain", "dataset": dataset, "queries": queries}),
        capture_output=True, text=True, timeout=600, check=False,
    )
    if ran.returncode:
        raise RuntimeError(ran.stderr or ran.stdout)
    results = json.loads(ran.stdout)["results"]
    return {fact for fact, result in zip(facts, results, strict=True) if result["outputs"][eligible]["outcome"] == "holds"}


def _benefits(*household, **more) -> list[float]:
    """The monthly benefit in each month. Here 0 means "not eligible": a household that
    is due nothing, or that a program can't tell about, has a test of its own."""
    found = _answers(*household, **more)
    assert all(eligible == (amount > 0) for eligible, amount in found), found
    return [amount for _, amount in found]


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
# size, and here has no income or savings. North Carolina does the same up to 200%
# of poverty (FNS 220.02 E, 220.03 A). In the other States a case states no route.
BAR = "household_member_disqualified_for_intentional_program_violation"
NO_ROUTE = {state: {BAR} if state in ("us-nc", "us-ny") else set() for state in TESTED}
# California's route needs the leaflet and gross income up to 200% of poverty; New
# York's also goes to 200% for a household that pays for care. Florida's needs the
# notice of TANF services (ESS 0610.0501), and North Carolina's goes with every
# application (FNS 220.02 E).
ROUTE_TO_200_PERCENT = {
    "us-ca": {"household_was_issued_pub_275"},
    "us-fl": {"household_all_members_receive_or_authorized_qualifying_tanf_non_cash_assistance"},
    "us-nc": set(),
    "us-ny": {"household_has_out_of_pocket_dependent_care_expenses"},
}
ELDERLY = {"snap_member_is_elderly_or_disabled"}


def _everywhere(september: int, october: int) -> dict:
    return {state: (september, october, set()) for state in TESTED}


def _without_route(september: int, october: int, yes: set[str] = frozenset()) -> dict:
    return {state: (september, october, facts | yes) for state, facts in NO_ROUTE.items()}


CASES = {
    # Sep: 2,000 - 400 - 209 = 1,391; 1,500 - 695.50 = 804.50, limit 744;
    #      net 647; 194.10 -> 195; 546 - 195 = 351
    # Oct: 2,000 - 400 - 217 = 1,383; 1,500 - 691.50 = 808.50, limit 769;
    #      net 614; 184.20 -> 185; 562 - 185 = 377
    "two people at the shelter limit": (
        2, {"earned": 2000, "shelter": 1500}, _everywhere(351, 377),
    ),
    # The gross limit for two is 2,292, then 2,345. New York also takes this
    # household by its route for earnings, up to 150% of poverty (2,644).
    # Sep: New York 2,345 - 469 - 209 = 1,667; shelter limit 744; net 923;
    #      276.90 -> 277; 546 - 277 = 269
    # Oct: 2,345 - 469 - 217 = 1,659; 1,900 - 829.50 is over the limit, 769;
    #      net 890; 267; 562 - 267 = 295
    "two people exactly at the new gross income limit": (
        2, {"earned": 2345, "shelter": 1900}, _without_route(0, 295) | {"us-ny": (269, 295, set())},
    ),
    # New York, Sep: 2,346 - 469.20 - 209 - 744 = 923.80, with whole dollars 924;
    #                277.14 or 277.20 -> 278; 268
    #           Oct: 2,346 - 469.20 - 217 - 769 = 890.80, with whole dollars 891;
    #                267.24 or 267.30 -> 268; 294
    "two people one dollar over the new gross income limit": (
        2, {"earned": 2346, "shelter": 1900}, _without_route(0, 0) | {"us-ny": (268, 294, set())},
    ),
    # The net limit for three is 2,221, then 2,277.
    # Sep: 2,494 - 209 = 2,285, over it. Oct: 2,494 - 217 = 2,277, exactly at it;
    #      683.10 -> 684; 808 - 684 = 124
    "three people exactly at the new net income limit": (3, {"unearned": 2494}, _without_route(0, 124)),
    "three people one dollar over the new net income limit": (3, {"unearned": 2495}, _without_route(0, 0)),
    # Savings: the limit is 3,000 in both years.
    # Sep: 1,000 - 209 = 791; 237.30 -> 238; 298 - 238 = 60
    # Oct: 1,000 - 217 = 783; 234.90 -> 235; 306 - 235 = 71
    "savings one dollar under the limit": (1, {"unearned": 1000, "savings": 2999}, _without_route(60, 71)),
    "savings at the limit": (1, {"unearned": 1000, "savings": 3000}, _without_route(60, 71)),
    "savings one dollar over the limit": (1, {"unearned": 1000, "savings": 3001}, _without_route(0, 0)),
    # The same household when a State's route exempts it from the savings limit.
    # California: the leaflet (PUB 275). New York: income under its 130 percent. The
    # other seven States: "savings and residence" below.
    "savings of 50,000 with California's leaflet or New York's route": (
        1, {"unearned": 1000, "savings": 50000},
        {"us-ca": (60, 71, ROUTE_TO_200_PERCENT["us-ca"]), "us-ny": (60, 71, set())},
    ),
    # Savings with an elderly member: 4,500, then 4,750. There is no gross limit
    # and no shelter limit. 2,701 is over 200% of poverty for one person (2,660), so
    # New York's route for elderly people and North Carolina's would be closed anyway.
    # Sep: 2,701 - 209 = 2,492; 3,300 - 1,246 = 2,054; net 438; 131.40 -> 132; 166
    # Oct: 2,701 - 217 = 2,484; 3,300 - 1,242 = 2,058; net 426; 127.80 -> 128; 178
    **{
        f"an elderly person with savings of {savings:,}": (
            1, {"age": 65, "unearned": 2701, "shelter": 3300, "savings": savings},
            {state: (*expected, ELDERLY) for state in TESTED},
        )
        for savings, expected in {
            4499: (166, 178), 4500: (166, 178), 4501: (0, 178), 4749: (0, 178), 4750: (0, 178), 4751: (0, 0),
        }.items()
    },
    # The four States take 200% of the federal poverty table: for four people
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
            {state: (0, october, ROUTE_TO_200_PERCENT[state]) for state in ("us-ca", "us-fl", "us-nc")},
        )
        for words, earned, october in [("at", 5500, 2), ("one dollar over", 5501, 0)]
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
    # Florida between 130% and 200%: gross limit 3,526, then 3,608, and no net limit,
    # for a household that got the notice (ESS 0610.0501). Without it, 2,700 is over
    # the ordinary gross limit.
    # Sep: 2,700 - 540 - 209 = 1,951; 1,900 - 975.50 is over the limit, 744;
    #      net 1,207; 362.10 -> 363; 546 - 363 = 183
    # Oct: 2,700 - 540 - 217 = 1,943; 1,900 - 971.50 is over the limit, 769;
    #      net 1,174; 352.20 -> 353; 562 - 353 = 209
    "two people in Florida over 130 percent, with the notice": (
        2, {"earned": 2700, "shelter": 1900}, {"us-fl": (183, 209, ROUTE_TO_200_PERCENT["us-fl"])},
    ),
    "two people in Florida over 130 percent, without the notice": (
        2, {"earned": 2700, "shelter": 1900}, {"us-fl": (0, 0, set())},
    ),
    # USDA's homeless shelter deduction, 198.99, then 205.66. In New York's program
    # the amount is a shelter cost. Georgia has a test of its own below.
    # Sep: 1,200 - 240 - 209 - 198.99 = 552.01, with whole dollars 552;
    #      165.60 -> 166; 546 - 166 = 380
    # Oct: 1,200 - 240 - 217 - 205.66 = 537.34, with whole dollars 537;
    #      161.20 or 161.10 -> 162; 562 - 162 = 400
    "two people without a home": (
        2, {"earned": 1200, "homeless_claim": 250}, {"us-al": (380, 400, set()), "us-ca": (380, 400, set())},
    ),
    # No income: the maximum allotment.
    # Sep: 1,789 + 9 x 218 = 3,751. Oct: 1,841 + 9 x 225 = 3,866
    "seventeen people": (17, {}, _everywhere(3751, 3866)),
    # From 18 people one amount, 3,887. The fiscal 2026 rules have no such cap:
    # Sep: 1,789 + 10 x 218 = 3,969, and 1,789 + 11 x 218 = 4,187
    "eighteen people": (18, {}, _everywhere(3969, 3887)),
    "nineteen people": (19, {}, _everywhere(4187, 3887)),
}


@pytest.mark.parametrize(("state", "case"), [(state, case) for case in CASES for state in CASES[case][2]])
def test_a_household_before_and_after_october_1_2026(program, engine, state, case) -> None:  # noqa: F811
    size, amounts, states = CASES[case]
    september, october, yes = states[state]
    assert _benefits(engine, program(state), state, size, amounts, yes) == [september, october, october]


def test_every_current_program_has_households() -> None:
    assert {state for *_, states in CASES.values() for state in states} == set(TESTED)
    assert set(CURRENT) <= set(TESTED)


class OneDollarTooHigh(Exception):
    """New York pays 208 at 2,706, and nothing else is wrong."""


@pytest.mark.xfail(
    strict=True, raises=OneDollarTooHigh, reason="the rule multiplies the rounded monthly 1,804 by 1.5, which gives 2,706",
)
def test_new_yorks_150_percent_limit_is_the_states_2705(program, engine) -> None:  # noqa: F811
    # 150% of the poverty guideline for two, 21,640 a year, is 2,705 a month, and
    # New York's table for October 2026 says so (ny.gov/services/apply-snap). One
    # dollar over, there is no benefit. Today the program pays, from October:
    #   2,706 - 541.20 - 217 = 1,947.80; shelter limit 769; net 1,178.80, with whole
    #   dollars 1,179; 353.64 or 353.70 -> 354; 562 - 354 = 208
    # Any other answer fails this test. When the rule is right, take the mark out.
    found = _benefits(engine, program("us-ny"), "us-ny", 2, {"earned": 2706, "shelter": 1900})
    if found == [0, 208, 208]:
        raise OneDollarTooHigh
    assert found == [0, 0, 0]


# Nothing is due: 30% of net income is more than the maximum allotment, and only one or
# two people have a minimum benefit (7 USC 2017(a)). For three or more the State may
# deny the household, or keep it as eligible without benefits (273.10(e)(2)(iii)).
#   True: it stays eligible. Alabama POE 1004 B, Massachusetts 106 CMR 364.600 (A)
#   False: it is out. California ACL 14-63, North Carolina FNS 220.07
#   None: the program can't tell. Florida's manual doesn't say. South Carolina's denies
#     an application (page 182), but page 51 excepts households with the status
#   not here: the manual closes the case, no rule on file does, and the program still
#     says "eligible", as it did before. Only the amount is tested. Georgia DFCS 3210
#     block 6, New York's SNAP Source Book section 5, Tennessee 24.02 page 12
DUE_NOTHING = {"us-al": True, "us-ma": True, "us-ca": False, "us-nc": False, "us-fl": None, "us-sc": None}


def _due_nothing(found: list, state: str, months: int) -> None:
    """The first ``months`` answers are "not eligible", the others "due nothing"."""
    assert found[:months] == [(False, 0)] * months
    assert [amount for _, amount in found[months:]] == [0] * (3 - months)
    if state in DUE_NOTHING:
        assert [eligible for eligible, _ in found[months:]] == [DUE_NOTHING[state]] * (3 - months)


# Four people, no shelter costs, at 200% of poverty from October (5,500), so over it
# in September (5,360).
#   Oct: 5,500 - 1,100 - 229 = 4,171; 1,251.30, more than 1,023
#        New York, 400 for care: 3,771; 1,131.30, more than 1,023
@pytest.mark.parametrize("state", ROUTE_TO_200_PERCENT)
def test_a_household_that_is_due_nothing_at_200_percent(program, engine, state) -> None:  # noqa: F811
    care = {"care": 400} if state == "us-ny" else {}
    for earned, not_eligible in [(5500, 1), (5501, 3)]:
        amounts = {"earned": earned, "shelter": 0, **care}
        _due_nothing(_answers(engine, program(state), state, 4, amounts, ROUTE_TO_200_PERCENT[state]), state, not_eligible)


@pytest.mark.parametrize("state", ["us-fl", "us-sc"])
def test_an_ordinary_household_always_gets_an_answer(program, engine, state) -> None:  # noqa: F811
    # "Can't tell" is only for three or more who are due nothing. All of these get cash
    # aid or SSI, so no income limit stands in the way.
    #   one or two: always the minimum, 24, when 30% of net income is more
    #   three, 2,833 unearned: Oct 2,833 - 217 = 2,616; 784.80 -> 785; 808 - 785 = 23
    #                          Sep 2,833 - 209 = 2,624; 787.20, more than 785
    #   three, 2,903: Oct 2,686; 805.80 -> 806; 2. 2,911: Oct 2,694; 808.20, more than 808
    # Florida's manual makes 2, 4 or 6 of 1, 3 or 5 (ESS 2610.0106.02); no case here is odd
    # and that small.
    yes = CASH_AID[state]
    for size, unearned, september, october in [
        (1, 0, (True, 298), (True, 306)), (1, 5000, (True, 24), (True, 24)), (2, 5000, (True, 24), (True, 24)),
        (3, 0, (True, 785), (True, 808)), (3, 2833, (None, 0), (True, 23)), (3, 2903, (None, 0), (True, 2)),
        (3, 2911, (None, 0), (None, 0)),
    ]:
        found = _answers(engine, program(state), state, size, {"unearned": unearned}, yes)
        assert found == [september, october, october], (size, unearned)


@pytest.mark.parametrize("state", TESTED)
def test_no_program_answers_after_the_last_published_year(program, engine, state) -> None:  # noqa: F811
    # An open last version would go on paying fiscal 2027 amounts.
    with pytest.raises(RuntimeError, match="version at 2027-10-01"):
        _benefits(engine, program(state), state, 2, {"earned": 2000, "shelter": 1500}, months=("2027-10",))


# --- savings and residence -----------------------------------------------------
#
# Seven States got these tests here (rulespec-us#2871). A household with
# categorical status has no savings limit (7 CFR 273.8(a), 273.2(j)(2)), unless a
# member is disqualified (273.2(j)(2)(vii)): then the ordinary limits hold for
# income and savings. California and New York are tested above.

SAVINGS_STATES = ("us-al", "us-fl", "us-ga", "us-ma", "us-nc", "us-sc", "us-tn")
ALL_ON_AID = "household_all_members_receive_or_authorized_pa_or_ssi"
# Every member gets cash aid or SSI: no income limit and no savings limit.
CASH_AID = {
    "us-al": {ALL_ON_AID},  # POE 210 A
    "us-fl": {ALL_ON_AID},  # ESS 0610.0501, 2010.0201
    "us-ga": {"member_receives_supplemental_security_income"},  # DFCS 3210 block 2
    "us-ma": {"snap_household_is_categorically_eligible"},  # 106 CMR 365.180 (A)(1) to (3)
    "us-nc": {ALL_ON_AID},  # FNS 220.02 A, C, D
    "us-sc": {"all_members_receive_or_authorized_ssi_benefits"},  # manual 4.1 A to C
    "us-tn": {ALL_ON_AID},  # Policy 24.24 page 1
}
# The household got the State's TANF information or service. Tennessee has no such
# status, so its program doesn't ask. In North Carolina every application carries it.
TANF_SERVICE = {
    "us-al": {"household_all_members_receive_or_authorized_qualifying_tanf_non_cash_assistance"},  # POE 210 B
    "us-fl": {"household_all_members_receive_or_authorized_qualifying_tanf_non_cash_assistance"},  # ESS 0610.0501
    "us-ga": {"member_receives_tanf_community_outreach_services"},  # DFCS 3210 block 4
    "us-ma": {"snap_household_is_categorically_eligible"},  # 106 CMR 365.180 (A)(4) to (6)
    "us-nc": set(),  # FNS 220.02 E
    "us-sc": {"any_member_receives_or_authorized_family_independence_information_referral_services"},  # manual 4.1 D
}
# BAR said about the person (7 CFR 273.11(c)(1)).
DISQUALIFIED_PERSON = {"member_disqualified_for_intentional_program_violation"}
# A person who already takes part elsewhere this month: in another household, or with
# the same one in another county, project area or State (273.3(a)). Massachusetts has a
# rule on file for it (106 CMR 362.100). The others have a plain question.
TAKES_PART_ELSEWHERE = {
    state: {"member_already_participates_in_snap_elsewhere_this_month"} for state in SAVINGS_STATES
} | {"us-ma": {"person_participates_in_more_than_one_household_this_month"}}
# The whole household is out (273.2(j)(2)(vii)(B); South Carolina's manual page 45;
# 106 CMR 367.800(E)): each of these closes both ways in.
WORKFARE = "entire_household_disqualified_for_workfare_noncompliance"
OUT_AS_A_WHOLE = "entire_household_disqualified_from_receiving_snap_benefits"  # for any reason
WHOLE_HOUSEHOLD_OUT = [(state, {fact}) for state in SAVINGS_STATES for fact in (WORKFARE, OUT_AS_A_WHOLE)] + [
    ("us-sc", {"entire_household_institutionalized"}),
    ("us-ma", {
        "head_of_household_voluntarily_quit_job_while_participating", "household_within_head_quit_disqualification_period",
    }),
]
HEAD_SANCTIONED = "household_head_disqualified_for_work_requirement_noncompliance"
# Every bar of 273.2(j)(2)(vii) but the one that puts the whole household out.
BARS = [
    BAR, "household_member_failed_monthly_reporting_requirement", HEAD_SANCTIONED,
    "household_member_ineligible_due_to_drug_felony_fleeing_or_sentence_noncompliance",
]
# Facts that a program file reads and no rule on file reads.
MUST_REQUALIFY = {"household_must_requalify_after_losing_eligibility_through_winnings"}
ON_EAEDC = "all_members_receive_or_authorized_eaedc_benefits"
PLAIN = {OUT_AS_A_WHOLE, "member_is_elderly_or_disabled"}
NO_RULE_READS = {state: PLAIN | TAKES_PART_ELSEWHERE[state] | MUST_REQUALIFY for state in SAVINGS_STATES} | {
    "us-ma": PLAIN | {"snap_household_is_categorically_eligible", ON_EAEDC} | MUST_REQUALIFY,
    "us-nc": PLAIN | TAKES_PART_ELSEWHERE["us-nc"],
    # South Carolina's manual page 45 reads the fact about the whole household.
    "us-sc": {"member_is_elderly_or_disabled"} | TAKES_PART_ELSEWHERE["us-sc"] | MUST_REQUALIFY,
}

# One person, 1,000 unearned: the arithmetic of "savings at the limit".
#   Sep 60, Oct 71
# One person of 65, 2,701 unearned, 3,300 shelter: "an elderly person with savings".
#   Sep 166, Oct 178
# One person, 1,800 unearned, 1,500 shelter: over the gross limit (1,696, then 1,729).
#   Sep: 1,800 - 209 = 1,591; 1,500 - 795.50 = 704.50; net 886.50; 265.95 -> 266; 32
#   Oct: 1,800 - 217 = 1,583; 1,500 - 791.50 = 708.50; net 874.50; 262.35 -> 263; 43
ORDINARY = {"unearned": 1000}
OLD = {"age": 65, "unearned": 2701, "shelter": 3300}
OVER_GROSS = {"unearned": 1800, "shelter": 1500}


def _check(
    engine: str, program: Callable[..., Path], state: str, amounts: dict, yes: set, expected: tuple,  # noqa: F811
    size: int = 1, **more,
) -> None:
    found = _benefits(engine, program(state), state, size, amounts, yes, **more)
    assert found == [expected[0], expected[1], expected[1]]


@pytest.mark.parametrize("state", TESTED)
def test_every_program_asks_for_savings_and_residence(program, state) -> None:
    asked = _facts_asked(json.loads(program(state).read_text())["program"])
    assert {"snap_countable_financial_resources", "household_lives_in_application_state"} <= set(asked)
    # A typed result of the law, where a rule works it out (7 CFR 273.8(a)).
    assert state not in SAVINGS_STATES or "snap_categorically_eligible_for_resource_exemption" not in asked


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_who_the_new_facts_are_about(program, state) -> None:
    asked = _facts_asked(json.loads(program(state).read_text())["program"])
    route = CASH_AID[state] | TANF_SERVICE.get(state, set())
    of_a_person = DISQUALIFIED_PERSON | set(SAID_AS.values()) | TAKES_PART_ELSEWHERE[state] | (route if state == "us-ga" else set())
    of_the_household = set(BARS).union(
        *(facts for other, facts in WHOLE_HOUSEHOLD_OUT if other == state),
        route if state != "us-ga" else set(), MUST_REQUALIFY if state != "us-nc" else set(),
    ) | {
        "snap_countable_financial_resources", "household_lives_in_application_state",
        "household_in_project_area_solely_for_vacation",
    } | ({ON_EAEDC} if state == "us-ma" else set())
    assert {name: asked[name] for name in of_a_person} == dict.fromkeys(of_a_person, (True, "Person"))
    assert {name: asked[name][1] for name in of_the_household} == dict.fromkeys(of_the_household, "Household")


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_the_eligibility_entries_read_rules_or_named_facts(program, state) -> None:
    # A name that no rule in scope defines compiles as a question to the caller,
    # without a message. So a rule that drops out of the scope turns into a fact
    # that nobody states. Each name must be a rule, a parameter, a list, a fact
    # that a rule in scope reads too, or one of NO_RULE_READS.
    spec = yaml.safe_load(SPECS[state].read_text())
    own = {rule["name"]: rule for rule in spec["transformations"]}
    entries = [name for name, rule in own.items() if rule["pattern"] == "derived_formula"]
    assert {"snap_member_eligible", "snap_member_is_elderly_or_disabled", "snap_eligible"} <= set(entries)
    names = {word for name in entries for word in re.findall(r"[a-z]\w+", own[name]["formula"])}
    names -= {"and", "or", "not", "count_where", "member_of_household"}
    prefixes = {"federal": "us", "state": state}
    text, defined = "", set(own)
    pending = [f"{prefixes[scope]}:{item}" for scope, items in spec["scope"].items() for item in items]
    seen: set[str] = set()
    while pending:
        target = join.module_id(pending.pop())
        if target in seen or not builder.module_file(ROOT, target).is_file():
            continue
        seen.add(target)
        module = _module(target)
        pending += module.get("imports") or []
        for rule in module.get("rules") or []:
            defined.add(rule["name"])
            text += " ".join(str(version.get("formula", "")) for version in rule.get("versions") or []) + " "
    read_by_a_rule = set(re.findall(r"\w+", text))
    assert names - defined - read_by_a_rule == NO_RULE_READS[state]


# Each program reads its list of members under two names, Georgia under four. A
# request that leaves a list out gets an answer all the same, as if the list were
# empty (tests/test_az_snap_household_contract.py). The caller must give them all.
MEMBERS, MEMBERS_2012_J = "member_of_household", "us:statutes/7/2012/j#relation.member_of_household"
GEORGIA_UNIT, GEORGIA_HOUSEHOLD = (
    f"us-ga:policies/dfcs/snap/3210/block-2#relation.{name}" for name in ("assistance_unit_members", "household_members")
)


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_a_list_of_members_left_out_is_an_empty_list(program, engine, state) -> None:  # noqa: F811
    compiled = json.loads(program(state).read_text())["program"]
    rules = {rule["name"]: rule for rule in compiled["derived"]}
    read, seen, pending = set(), set(), ["snap_eligible", "snap_benefit"]
    while pending:
        name = pending.pop()
        if name in rules and name not in seen:
            seen.add(name)
            text = json.dumps({key: value for key, value in rules[name].items() if key not in ("name", "source", "id")})
            read |= {found for found in re.findall(r'"relation": "([^"]+)"', text)}
            pending += re.findall(r'"([a-z0-9_]+)"', text)
    assert read == {MEMBERS, MEMBERS_2012_J} | ({GEORGIA_UNIT, GEORGIA_HOUSEHOLD} if state == "us-ga" else set())
    # Nobody may take part.
    _check(engine, program, state, ORDINARY, set(), (0, 0), without_list=MEMBERS)
    # Nobody is elderly: the shelter costs are capped, and net income is over the limit.
    #   Sep: 2,701 - 209 - 744 = 1,748. Oct: 2,701 - 217 - 769 = 1,715
    _check(engine, program, state, OLD, ELDERLY, (0, 0), without_list=MEMBERS_2012_J)
    if state == "us-ga":
        for route, lost in [(CASH_AID, GEORGIA_UNIT), (TANF_SERVICE, GEORGIA_HOUSEHOLD)]:
            _check(engine, program, state, OVER_GROSS, route[state], (32, 43))
            _check(engine, program, state, OVER_GROSS, route[state], (0, 0), without_list=lost)


def test_who_is_in_georgias_assistance_unit(program, engine) -> None:  # noqa: F811
    # Two people with 1,000 of unearned income and savings of 5,000 that belong to the
    # second one. Only the first gets SSI, so there is no status and no benefit. A list
    # of the assistance unit without the second one reads as "everybody is on SSI":
    #   Sep: 1,000 - 209 = 791; 238; 546 - 238 = 308. Oct: 783; 235; 562 - 235 = 327
    # Nothing in the program can see that a list is short. The caller must give it whole.
    household = ("us-ga", ORDINARY | {"savings": 5000}, set())
    one_on_ssi = {"size": 2, "first": CASH_AID["us-ga"]}
    _check(engine, program, *household, (0, 0), **one_on_ssi)
    other_lists = {MEMBERS, MEMBERS_2012_J, GEORGIA_HOUSEHOLD}
    _check(engine, program, *household, (308, 327), **one_on_ssi, only_in=("p1", other_lists))
    # A person who may not take part isn't in the unit (3210 block 4). A member on SSI
    # beside a noncitizen who isn't keeps the status, if the unit's list leaves that one out.
    beside = {"first": CASH_AID["us-ga"], "uncounted": set(), "uncounted_no": {"member_is_us_citizen"}}
    _check(engine, program, *household, (60, 71), **beside, only_in=("uncounted", other_lists))
    _check(engine, program, *household, (0, 0), **beside)


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_cash_aid_or_ssi_lifts_the_savings_and_income_limits(program, engine, state) -> None:  # noqa: F811
    _check(engine, program, state, ORDINARY | {"savings": 50000}, CASH_AID[state], (60, 71))
    _check(engine, program, state, OLD | {"savings": 50000}, CASH_AID[state] | ELDERLY, (166, 178))
    _check(engine, program, state, OVER_GROSS, CASH_AID[state], (32, 43))


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_a_household_on_cash_aid_or_ssi_that_is_due_nothing(program, engine, state) -> None:  # noqa: F811
    # Three people, 5,000 unearned: over every income limit, North Carolina's 200% of
    # poverty too (2 x 2,221 = 4,442, then 2 x 2,277 = 4,554).
    # Sep: 5,000 - 209 = 4,791; 1,437.30, more than 785
    # Oct: 5,000 - 217 = 4,783; 1,434.90, more than 808
    _due_nothing(_answers(engine, program(state), state, 3, {"unearned": 5000}, CASH_AID[state]), state, 0)
    _due_nothing(_answers(engine, program(state), state, 3, {"unearned": 5000}), state, 3)


@pytest.mark.parametrize("state", TANF_SERVICE)
def test_the_states_tanf_service_lifts_the_savings_limit(program, engine, state) -> None:  # noqa: F811
    # A status that the State chose to give (7 CFR 273.2(j)(2)(ii)). Without the
    # service the same household is over the limit ("savings one dollar over").
    _check(engine, program, state, ORDINARY | {"savings": 50000}, TANF_SERVICE[state], (60, 71))


def test_alabama_does_not_guess_the_tanf_service(program, engine) -> None:  # noqa: F811
    # The program can't know who got the service. "No" means the ordinary savings
    # limit, and a request without the fact stops: no silent refusal.
    household = ("us-al", 1, ORDINARY | {"savings": 50000})
    assert _benefits(engine, program("us-al"), *household) == [0, 0, 0]
    with pytest.raises(RuntimeError, match="missing input"):
        _benefits(engine, program("us-al"), *household, unstated=TANF_SERVICE["us-al"])


def test_alabamas_tanf_service_leaves_the_income_limits(program, engine) -> None:  # noqa: F811
    # POE 210 B: "must continue to meet the remaining food assistance eligibility
    # criteria", with 130% of poverty for a household like this one.
    _check(engine, program, "us-al", OVER_GROSS, TANF_SERVICE["us-al"], (0, 0))


def test_alabamas_service_for_elderly_members(program, engine) -> None:  # noqa: F811
    # An elderly member who may take part has no gross limit, and the service lifts
    # the savings limit. An elderly noncitizen who may not take part changes nothing.
    amounts, service = OVER_GROSS | {"savings": 50000}, TANF_SERVICE["us-al"]
    noncitizen = {"uncounted": ELDERLY, "uncounted_no": {"member_is_us_citizen"}}
    _check(engine, program, "us-al", amounts, service, (32, 43), first=ELDERLY)
    _check(engine, program, "us-al", amounts, set(), (0, 0), first=ELDERLY)
    _check(engine, program, "us-al", amounts, service, (0, 0), **noncitizen)


@pytest.mark.parametrize(
    ("unearned", "september", "october"), [(2292, 144, 170), (2293, 0, 169), (2345, 0, 154), (2346, 0, 0)],
)
def test_south_carolinas_service_goes_up_to_usdas_130_percent(program, engine, unearned, september, october) -> None:  # noqa: F811
    # Manual 4.1 D. For two people USDA prints 2,292, then 2,345. 1.3 times the
    # rounded poverty line, 1,763, would be 2,291.90. All at the shelter limit:
    # Sep: 2,292 - 209 - 744 = 1,339; 401.70 -> 402; 546 - 402 = 144
    # Oct: 2,292 - 217 - 769 = 1,306; 391.80 -> 392; 562 - 392 = 170
    #      2,293: net 1,307; 392.10 -> 393; 169
    #      2,345: net 1,359; 407.70 -> 408; 154
    amounts = {"unearned": unearned, "shelter": 1900, "savings": 50000}
    found = _benefits(engine, program("us-sc"), "us-sc", 2, amounts, TANF_SERVICE["us-sc"])
    assert found == [september, october, october]


# The facts that lift the savings limit, each on its own. Georgia and South Carolina
# name kinds of cash aid (DFCS 3210 block 2; manual page 44). In North Carolina the
# household is over 200% of poverty, or its application alone would do.
LIFTS_THE_SAVINGS_LIMIT = {
    "us-al": CASH_AID["us-al"] | TANF_SERVICE["us-al"] | {"household_all_members_receive_or_authorized_tanf_cash_assistance"},
    "us-fl": CASH_AID["us-fl"] | TANF_SERVICE["us-fl"] | {"household_all_members_receive_or_authorized_tanf_cash_assistance"},
    "us-ga": CASH_AID["us-ga"] | TANF_SERVICE["us-ga"] | {
        "member_receives_tanf", "member_receives_work_support_payments",
        "member_authorized_to_receive_tanf_community_outreach_services",
    },
    "us-ma": CASH_AID["us-ma"],
    "us-nc": CASH_AID["us-nc"] | {
        "individual_authorized_for_work_first_employment_services_working_low_income_families",
        "individual_authorized_for_work_first_employment_services_non_custodial_parents",
    },
    "us-sc": CASH_AID["us-sc"] | TANF_SERVICE["us-sc"] | {
        "all_members_receive_or_authorized_tanf_cash", "all_members_receive_or_authorized_tanf_and_or_ssi_benefits",
    },
    "us-tn": CASH_AID["us-tn"],
}


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_no_other_fact_lifts_the_savings_limit(program, engine, state) -> None:  # noqa: F811
    # One person with savings of 50,000 and one answer turned round at a time, for every
    # yes-or-no fact that the program asks. Tennessee has no status from a TANF service
    # (Policy 24.24), so only cash aid or SSI is left there.
    amounts = (OVER_GROSS | {"unearned": 2701} if state == "us-nc" else ORDINARY) | {"savings": 50000}
    asked = _facts_asked(json.loads(program(state).read_text())["program"])
    facts = sorted(name for name, (yes_or_no, _) in asked.items() if yes_or_no)
    assert len(facts) > 60 and YES <= set(facts)
    found = _eligible_with_each(engine, program(state), state, amounts, facts)
    assert found == LIFTS_THE_SAVINGS_LIMIT[state]


@pytest.mark.parametrize(
    ("state", "status"),
    [(state, status) for status in (CASH_AID, TANF_SERVICE) for state in status],
    ids=lambda value: value if isinstance(value, str) else "cash aid" if value is CASH_AID else "TANF service",
)
def test_a_disqualified_member_brings_the_ordinary_limits_back(program, engine, state, status) -> None:  # noqa: F811
    # "Under no circumstances" categorically eligible: 7 CFR 273.2(j)(2)(vii)(A).
    # A member who may take part, and a disqualified person who isn't counted in the
    # size. The income and the savings stated here are that person's: they count in
    # full (273.11(c)(1)(i)). Those of a member on cash aid or SSI don't count
    # (273.8(e)(17)). Whether those of a member who only has the State's service
    # count is open: Alabama's 801, Georgia's 3210 block 5 and South Carolina's 4.2 leave
    # them out.
    facts = status[state] | {BAR}
    for amounts, elderly, expected in [
        (ORDINARY | {"savings": 3000}, set(), (60, 71)), (ORDINARY | {"savings": 3001}, set(), (0, 0)),
        (OLD | {"savings": 4750}, ELDERLY, (0, 178)), (OVER_GROSS, set(), (0, 0)),
    ]:
        _check(engine, program, state, amounts, facts, expected, uncounted=DISQUALIFIED_PERSON, first=elderly)


@pytest.mark.parametrize("bar", BARS)
@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_every_federal_bar_ends_the_status(program, engine, state, bar) -> None:  # noqa: F811
    # 273.2(j)(2)(vii)(A), (C) and (D). South Carolina's manual page 45 names the
    # primary informant where the federal rule names the head (273.1(d)(2)).
    _check(engine, program, state, ORDINARY | {"savings": 3001}, CASH_AID[state], (60, 71))
    _check(engine, program, state, ORDINARY | {"savings": 3001}, CASH_AID[state] | {bar}, (0, 0))
    _check(engine, program, state, ORDINARY | {"savings": 3000}, CASH_AID[state] | {bar}, (60, 71))


@pytest.mark.parametrize(("state", "facts"), WHOLE_HOUSEHOLD_OUT, ids=lambda value: value if isinstance(value, str) else min(value))
def test_a_household_that_is_wholly_out_gets_nothing_on_either_way_in(program, engine, state, facts) -> None:  # noqa: F811
    for amounts, route in [(ORDINARY, set()), (ORDINARY | {"savings": 50000}, CASH_AID[state])]:
        _check(engine, program, state, amounts, route, (60, 71))
        _check(engine, program, state, amounts, route | facts, (0, 0))


@pytest.mark.parametrize("state", ["us-fl", "us-ma"])
def test_the_others_get_benefits_again_after_the_heads_sanction(program, engine, state) -> None:  # noqa: F811
    # ESS 1410.1915, 106 CMR 367.800(E). A head who failed the work rules stands in the
    # list beside a member who may take part. While the household is out nobody gets
    # anything. Afterwards the member does, and the head's own sanction goes on.
    head = {"member_sanctioned_for_noncompliance_with_work_requirement_of_section_273_7"}
    after, during = {HEAD_SANCTIONED}, {OUT_AS_A_WHOLE}
    if state == "us-ma":
        after = after | {"head_of_household_voluntarily_quit_job_while_participating"}
        during = {"household_within_head_quit_disqualification_period"}
    for amounts, afterwards in [(ORDINARY, (60, 71)), (ORDINARY | {"savings": 3001}, (0, 0))]:
        _check(engine, program, state, amounts, CASH_AID[state] | after | during, (0, 0), uncounted=head)
        _check(engine, program, state, amounts, CASH_AID[state] | after, afterwards, uncounted=head)
    # The head alone gets nothing afterwards either.
    _check(engine, program, state, ORDINARY, after | head, (0, 0))


def test_a_head_who_refuses_to_register_ends_a_first_application_in_florida(program, engine) -> None:  # noqa: F811
    # ESS 1410.1915: "deny the application", for everybody and without a sanction period.
    # Two others, 2,320 of earnings: over September's gross limit, 2,292, under October's.
    #   Oct: 2,320 - 464 - 217 = 1,639; 1,900 - 819.50 is over the limit, 769; net 870;
    #        261; 562 - 261 = 301
    amounts = {"earned": 2320, "shelter": 1900}
    refuses = {"size": 2, "uncounted": set(), "uncounted_no": {"member_registered_for_work_or_registered_by_state"}}
    _check(engine, program, "us-fl", amounts, {HEAD_SANCTIONED}, (0, 301), **refuses)
    _check(engine, program, "us-fl", amounts, {HEAD_SANCTIONED, OUT_AS_A_WHOLE}, (0, 0), **refuses)


def test_massachusetts_own_cash_aid_keeps_the_status(program, engine) -> None:  # noqa: F811
    # A household wholly on EAEDC: a disqualified member is only left out (273.2(j)(4)(iv),
    # 106 CMR 365.180 (C)(2)). A head's work failure ends the status ((j)(4)(v), (C)(1)).
    amounts, status = ORDINARY | {"savings": 50000}, CASH_AID["us-ma"]
    beside = {"uncounted": DISQUALIFIED_PERSON}
    _check(engine, program, "us-ma", amounts, status | {ON_EAEDC, BAR}, (60, 71), **beside)
    _check(engine, program, "us-ma", amounts, status | {BAR}, (0, 0), **beside)
    _check(engine, program, "us-ma", amounts, status | {ON_EAEDC, HEAD_SANCTIONED}, (0, 0), **beside)
    _check(engine, program, "us-ma", amounts, {ON_EAEDC, BAR}, (0, 0), **beside)


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_a_disqualified_person_is_not_an_eligible_member(program, engine, state) -> None:  # noqa: F811
    # Nobody is left (7 CFR 273.1(b)(7), 273.11(c)(1)).
    _check(engine, program, state, ORDINARY, {BAR} | DISQUALIFIED_PERSON, (0, 0))
    # This person stands in the list beside a member who may take part.
    _check(engine, program, state, ORDINARY, {BAR}, (60, 71), uncounted=DISQUALIFIED_PERSON)


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_the_other_rules_on_persons_still_hold(program, engine, state) -> None:  # noqa: F811
    # Each program states its rules on persons in one new entry. An ineligible student
    # (7 CFR 273.5) and a person who didn't register for work (273.7) may not take part,
    # with cash aid or SSI too (273.2(j)(2)(ix)). A member beside them keeps the benefit.
    student = {"enrolled_at_least_half_time", "enrolled_in_college_or_university_degree_program"}
    not_registered = {"member_registered_for_work_or_registered_by_state"}
    for route in (set(), CASH_AID[state]):
        _check(engine, program, state, ORDINARY, route | student, (0, 0))
        _check(engine, program, state, ORDINARY, route, (0, 0), no=not_registered)
        _check(engine, program, state, ORDINARY, route, (60, 71), uncounted=student, uncounted_no=not_registered)


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_nobody_takes_part_twice_in_one_month(program, engine, state) -> None:  # noqa: F811
    # 273.3(a). Only that person is out: a member beside them keeps the benefit. The
    # State's status doesn't lift this rule (273.2(j)(2)(xi)).
    elsewhere = TAKES_PART_ELSEWHERE[state]
    for route in (set(), CASH_AID[state]):
        _check(engine, program, state, ORDINARY, route | elsewhere, (0, 0))
        _check(engine, program, state, ORDINARY, route, (60, 71), uncounted=elsewhere)
    if state == "us-ma":
        exempt = {"person_is_exempt_resident_of_shelter_for_battered_women_and_children"}
        _check(engine, program, state, ORDINARY, elsewhere | exempt, (60, 71))
        _check(engine, program, state, ORDINARY, {"person_participates_in_more_than_one_state_this_month"}, (0, 0))


# Only the person who may not take part is elderly or disabled: 3,000 is the savings
# limit and the gross income limit holds (7 CFR 273.8(b), 273.9(a), 271.2). Alabama's
# 1102 A and Georgia's 3400 block 4 say so; in the other States it is our best reading.
# The person's facts, the facts of YES that they lack, and what the household states.
# The person who takes part elsewhere: TAKES_PART_ELSEWHERE.
NOT_A_MEMBER = {
    "disqualified for a violation": (DISQUALIFIED_PERSON, set(), {BAR}),
    "an ineligible noncitizen": (set(), {"member_is_us_citizen"}, set()),
    "without a Social Security number": ({"member_refused_or_failed_to_provide_or_apply_for_ssn"}, set(), set()),
    "takes part elsewhere": (None, set(), set()),
}


@pytest.mark.parametrize("who", NOT_A_MEMBER)
@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_only_an_elderly_person_who_may_take_part_lifts_a_limit(program, engine, state, who) -> None:  # noqa: F811
    of_the_person, not_theirs, of_the_household = NOT_A_MEMBER[who]
    beside = {"uncounted": ELDERLY | (of_the_person or TAKES_PART_ELSEWHERE[state]), "uncounted_no": not_theirs}
    # North Carolina: with a bar, or the 200% route of every application is open.
    facts = of_the_household | NO_ROUTE[state]
    _check(engine, program, state, ORDINARY | {"savings": 3000}, facts, (60, 71), **beside)
    _check(engine, program, state, ORDINARY | {"savings": 3001}, facts, (0, 0), **beside)
    # Gross 1,730 is over 1,729. Without the test it would pay, because net is
    #   Sep: 1,730 - 209 = 1,521; 1,300 - 760.50 = 539.50; 981.50, under 1,305
    #   Oct: 1,730 - 217 = 1,513; 1,300 - 756.50 = 543.50; 969.50, under 1,330
    _check(engine, program, state, {"unearned": 1730, "shelter": 1300}, facts, (0, 0), **beside)
    # Beside an elderly member who may take part, both limits are lifted.
    _check(engine, program, state, OLD | {"savings": 4500}, facts, (166, 178), first=ELDERLY, **beside)
    _check(engine, program, state, OLD | {"savings": 4751}, facts, (0, 0), first=ELDERLY, **beside)


@pytest.mark.parametrize("who", NOT_A_MEMBER)
@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_whose_age_lifts_the_cap_on_the_shelter_deduction(program, engine, state, who) -> None:  # noqa: F811
    # Only a household with an elderly or disabled member has no cap (273.9(d)(6)(ii)). A
    # noncitizen who may not take part, a person without a number and one who takes part
    # elsewhere are no members (273.1(b)(7); Alabama's 1102 B, North Carolina's 340.12 B).
    # A person disqualified under 273.11(c)(1) keeps the household's deductions as they
    # were: our best reading (340.12 C).
    #   Sep: 1,500 - 209 = 1,291; 1,900 - 645.50 = 1,254.50. With the cap, 744: net 547;
    #        164.10 -> 165; 133. Without: net 36.50; 10.95 -> 11; 287
    #   Oct: 1,500 - 217 = 1,283; 1,900 - 641.50 = 1,258.50. With the cap, 769: net 514;
    #        154.20 -> 155; 151. Without: net 24.50; 7.35 -> 8; 298
    of_the_person, not_theirs, of_the_household = NOT_A_MEMBER[who]
    beside = {"uncounted": ELDERLY | (of_the_person or TAKES_PART_ELSEWHERE[state]), "uncounted_no": not_theirs}
    amounts, facts = {"unearned": 1500, "shelter": 1900}, of_the_household | NO_ROUTE[state]
    expected = (287, 298) if of_the_person == DISQUALIFIED_PERSON else (133, 151)
    _check(engine, program, state, amounts, facts, expected, **beside)
    _check(engine, program, state, amounts, facts, (287, 298), first=ELDERLY, **beside)
    # Six people, 4,800 unearned, 3,100 shelter. The gross limit is 4,675, then 4,806, the
    # net limit from October 3,697, the standard deduction for six 308.
    #   Oct: 4,800 - 308 = 4,492; 3,100 - 2,246 = 854. With the cap, 769: net 3,723, over it.
    #        Without: net 3,638; 1,091.40 -> 1,092; 1,463 - 1,092 = 371
    expected = (0, 371) if of_the_person == DISQUALIFIED_PERSON else (0, 0)
    _check(engine, program, state, {"unearned": 4800, "shelter": 3100}, facts, expected, size=6, **beside)


class CountsTheDisqualifiedPerson(Exception):
    """The savings limit for elderly people is used, and nothing else is wrong."""


@pytest.mark.xfail(
    strict=True, raises=CountsTheDisqualifiedPerson,
    reason="these two programs still read the federal rule, which counts the disqualified people too",
)
@pytest.mark.parametrize("state", sorted(set(TESTED) - set(SAVINGS_STATES)))
def test_a_disqualified_elderly_person_does_not_raise_the_savings_limit(program, engine, state) -> None:  # noqa: F811
    # The rule of the test above, in California and New York. New York's program asks
    # only whether the household has a disqualified member.
    barred = ELDERLY if state == "us-ny" else ELDERLY | DISQUALIFIED_PERSON
    household = ORDINARY | {"savings": 3001}
    found = _benefits(engine, program(state), state, 1, household, NO_ROUTE[state], uncounted=barred)
    if found == [60, 71, 71]:
        raise CountsTheDisqualifiedPerson
    assert found == [0, 0, 0]


@pytest.mark.parametrize("state", SAVINGS_STATES)
def test_a_household_that_does_not_live_in_the_state_gets_nothing(program, engine, state) -> None:  # noqa: F811
    # 7 CFR 273.3(a). Categorical status doesn't lift this rule (273.2(j)(2)(xi)).
    for yes in (set(), CASH_AID[state]):
        _check(engine, program, state, ORDINARY, yes, (60, 71))
        _check(engine, program, state, ORDINARY, yes, (0, 0), no={"household_lives_in_application_state"})
        _check(engine, program, state, ORDINARY, yes | {"household_in_project_area_solely_for_vacation"}, (0, 0))


# Two people, 3,700 earned, 1,500 for care, 1,800 shelter. 3,700 is over the gross
# limits (2,292, then 2,345) and over 200% of poverty (3,526, then 3,608).
#   Sep: 3,700 - 740 - 209 - 1,500 = 1,251; 1,800 - 625.50 is over the limit, 744;
#        net 507; 152.10 -> 153; 546 - 153 = 393
#   Oct: 3,700 - 740 - 217 - 1,500 = 1,243; 1,800 - 621.50 is over the limit, 769;
#        net 474; 142.20 -> 143; 562 - 143 = 419
OVER_200_PERCENT = {"earned": 3700, "care": 1500, "shelter": 1800, "savings": 50000}
WORK_FIRST = "individual_authorized_for_work_first_employment_services"


@pytest.mark.parametrize("group", ["working_low_income_families", "non_custodial_parents"])
def test_north_carolinas_work_first_service_has_no_income_limit(program, engine, group) -> None:  # noqa: F811
    # FNS 220.02 B, 220.05 A, 220.06 A 8. The first of the two has the service, the
    # other one doesn't. A person who may not take part is in no FNS unit (210.05), so
    # their service gives the others no status.
    one = {"size": 2, "first": {f"{WORK_FIRST}_{group}"}}
    _check(engine, program, "us-nc", OVER_200_PERCENT, set(), (393, 419), **one)
    _check(engine, program, "us-nc", OVER_200_PERCENT, {BAR}, (0, 0), **one)
    _check(engine, program, "us-nc", OVER_200_PERCENT, set(), (0, 0), size=2)
    noncitizen = {"uncounted": {f"{WORK_FIRST}_{group}"}, "uncounted_no": {"member_is_us_citizen"}}
    _check(engine, program, "us-nc", OVER_200_PERCENT, set(), (0, 0), size=2, **noncitizen)


def test_north_carolinas_service_that_can_be_anticipated(program, engine) -> None:  # noqa: F811
    # FNS 220.06 A 8: "If authorization can be reasonably anticipated, consider the FNS
    # unit categorically eligible." If not, the regular rules.
    pending = {"pending_work_first_employment_services_application"}
    anticipated = {"work_first_employment_services_authorization_can_be_reasonably_anticipated"}
    _check(engine, program, "us-nc", OVER_200_PERCENT, pending | anticipated, (393, 419), size=2)
    _check(engine, program, "us-nc", OVER_200_PERCENT, pending | anticipated | {BAR}, (0, 0), size=2)
    _check(engine, program, "us-nc", OVER_200_PERCENT, pending, (0, 0), size=2)
    _check(engine, program, "us-nc", OVER_200_PERCENT, anticipated, (0, 0), size=2)


def test_north_carolina_bars_the_status_after_a_loss_through_winnings(program, engine) -> None:  # noqa: F811
    # FNS 390.20 C 1: the unit applies again under the regular limits. C 2: if any member
    # of the unit has moved out since, normal rules hold for both parts, the status too.
    applies_again = {"fns_unit_reapplies_after_losing_eligibility_due_to_lottery_gambling_winnings"}
    moved_out = {"member_of_fns_unit_that_lost_eligibility_due_to_lottery_gambling_winnings_moved_out"}
    service = {"size": 2, "first": {f"{WORK_FIRST}_non_custodial_parents"}}
    for household, more, status in [
        (ORDINARY | {"savings": 3001}, {}, (60, 71)),
        (ORDINARY | {"savings": 5000}, {}, (60, 71)),
        (OVER_200_PERCENT, service, (393, 419)),
    ]:
        _check(engine, program, "us-nc", household, set(), status, **more)
        _check(engine, program, "us-nc", household, applies_again, (0, 0), **more)
        _check(engine, program, "us-nc", household, applies_again | moved_out, status, **more)
    _check(engine, program, "us-nc", ORDINARY | {"savings": 3000}, applies_again, (60, 71))


@pytest.mark.parametrize("state", sorted(set(SAVINGS_STATES) - {"us-nc"}))
def test_a_loss_through_winnings_bars_the_status(program, engine, state) -> None:  # noqa: F811
    # 273.11(r)(1), 7 USC 2015(s)(2): until the household has qualified again under the
    # ordinary limits. After that, or when it isn't that household any more, the answer is
    # "no" and the status helps again. North Carolina has rules on file: the test above.
    for status in [routes[state] for routes in (CASH_AID, TANF_SERVICE) if state in routes]:
        _check(engine, program, state, ORDINARY | {"savings": 3001}, status, (60, 71))
        _check(engine, program, state, ORDINARY | {"savings": 3001}, status | MUST_REQUALIFY, (0, 0))
        _check(engine, program, state, ORDINARY | {"savings": 3000}, status | MUST_REQUALIFY, (60, 71))
        _check(engine, program, state, OLD | {"savings": 4751}, status | MUST_REQUALIFY, (0, 0), first=ELDERLY)
    if state == "us-fl":
        # 2,700 is over the gross limit for two: "two people in Florida over 130 percent".
        over_130_percent = {"earned": 2700, "shelter": 1900}
        _check(engine, program, state, over_130_percent, status, (183, 209), size=2)
        _check(engine, program, state, over_130_percent, status | MUST_REQUALIFY, (0, 0), size=2)


# Income that 273.9(c) excludes doesn't count against a limit (273.10(e)(1)(i)(A)).
# What is left is exactly at the State's limit from October, over it in September.
#   NC, one, 2,660 = 2 x 1,330. 2,660 - 217 = 2,443; 2,400 - 1,221.50 is over the
#       limit, 769; net 1,674; 502.20, more than 306: the minimum
#   FL, two, 3,608 = 2 x 1,804. 3,608 - 217 = 3,391; 3,900 - 1,695.50 is over the
#       limit, 769; net 2,622; 786.60, more than 562: the minimum
#   SC, two, 2,345: 154, as in the test of the service's limit
#   the others, one, 1,729 = the gross limit. 1,729 - 217 = 1,512; 1,300 - 756 = 544;
#       net 968; 290.40 -> 291; 306 - 291 = 15, so the minimum
EXCLUDED = {
    "us-nc": (1, 2660, 2400, 9000, set(), 24),
    "us-fl": (2, 3608, 3900, 9000, TANF_SERVICE["us-fl"], 24),
    "us-sc": (2, 2345, 1900, 9000, TANF_SERVICE["us-sc"], 154),
    **{state: (1, 1729, 1300, 3000, set(), 24) for state in ("us-al", "us-ga", "us-ma", "us-tn")},
}


@pytest.mark.parametrize("state", EXCLUDED)
def test_excluded_income_does_not_count_against_a_limit(program, engine, state) -> None:  # noqa: F811
    size, counted, shelter, savings, facts, october = EXCLUDED[state]
    amounts = {"unearned": counted + 1000, "shelter": shelter, "savings": savings}
    _check(engine, program, state, amounts | {"excluded": 1000}, facts, (0, october), size=size)
    _check(engine, program, state, amounts | {"excluded": 999}, facts, (0, 0), size=size)


# --- what stays last year's in October 2026 -----------------------------------


@pytest.mark.parametrize("state", TESTED)
def test_the_minimum_benefit_is_one_dollar_short_from_october(program, engine, state) -> None:  # noqa: F811
    # One person, 1,500 unearned. Net 1,291, then 1,283: both under the limit,
    # and 30% is more than the maximum allotment. So the minimum benefit is
    # paid: 8% of 298 = 23.84 -> 24, and 8% of 306 = 24.48 -> 24. The two are the
    # same in dollars, so this can't show which year's allotment is behind them.
    # USDA prints 25. When the rules read the printed amount, change the last two.
    assert _benefits(engine, program(state), state, 1, {"unearned": 1500}) == [24, 24, 24]


# Two people, 1,001 unearned, 100 shelter and the State's allowance for a heating
# bill. A is 1,001 - 209 = 792, then 784; half is 396, then 392.
#               costs   Sep                    Oct
#   CA 663      763   367, 425, 128, 418     371, 413, 124, 438
#   MA 914    1,014   618, 174,  53, 493     622, 162,  49, 513
#   NY 877      977   581, 211,  64, 482     585, 199,  60, 502
# (excess shelter costs, net income, 30% of it, benefit; NY outside the city and
# Long Island). The other six programs read no State utility amount. When a
# State's amount for October 2026 is encoded, its second amount rises by about 45
# cents for each dollar. Three dollars or more always show here, one or two may not.
UTILITY = {
    "us-ca": (418, 438, {"household_has_heating_and_cooling_costs_separate_from_rent_or_mortgage"}),
    "us-ma": (493, 513, {"household_incurs_heating_or_cooling_expenses_separately_from_rent_or_mortgage"}),
    "us-ny": (
        482, 502, {"household_incurred_or_anticipated_heating_or_cooling_costs_separate_from_rent_or_mortgage"},
    ),
}


@pytest.mark.parametrize("state", UTILITY)
def test_the_states_utility_amounts_stay_last_years(program, engine, state) -> None:  # noqa: F811
    september, october, heating_bill = UTILITY[state]
    found = _benefits(engine, program(state), state, 2, {"unearned": 1001, "shelter": 100}, heating_bill)
    assert found == [september, october, october]


def test_georgia_keeps_its_own_homeless_shelter_deduction(program, engine) -> None:  # noqa: F811
    # Two people, 1,200 earned, in a homeless shelter that they pay. Georgia gives
    # its own 199 in both months to a household that claims less.
    # Sep: 1,200 - 240 - 209 - 199 = 552; 165.60 -> 166; 546 - 166 = 380
    # Oct: 1,200 - 240 - 217 - 199 = 544; 163.20 -> 164; 562 - 164 = 398
    facts = {
        "head_primary_nighttime_residence_is_supervised_homeless_shelter",
        "household_not_receiving_free_shelter_throughout_month",
        "household_reports_payments_to_homeless_shelter",
        "shelter_expense_verified_by_third_party",
    }
    found = _benefits(engine, program("us-ga"), "us-ga", 2, {"earned": 1200, "homeless_claim": 150}, facts)
    assert found == [380, 398, 398]
