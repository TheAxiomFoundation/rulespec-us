"""Arizona SNAP: whole households through the composed program.

Each case is one invented household. The expected amount comes from the law and
the published fiscal year 2026 tables, computed by hand in the comment next to
the case. It is never copied from the program's output.

Nine known differences between the program and the law are here as strict
expected failures. Each has two amounts: the CORRECT amount, which is the
expectation, and ``defect_gives``, the amount that the named defect leads to.
Only an answer equal to ``defect_gives`` counts as the known difference. The
correct answer fails the strict mark, and then the mark must be removed. Every
other answer, a program that does not compile and a rejected input fail the test.

A fix can add an input. ``test_every_input_is_listed`` then fails. Add the
input to ``SLOTS`` and also set it in the cases that need it: a fact about
double participation in D1, a good reason in D6, excluded earnings in D8.

Published amounts, October 2025 to September 2026, 48 States:

    maximum allotment   1: 298   2: 546   3: 785   4: 994   8: 1,789
                        each further person: 218
    minimum benefit     24, for one or two people
    standard deduction  1 to 3 people: 209   4: 223
    shelter limit       744, no elderly or disabled member
    gross income limit  1: 1,696   2: 2,292   3: 2,888   4: 3,483
    net income limit    1: 1,305   2: 1,763   3: 2,221   4: 2,680
    resource limit      3,000, no elderly or disabled member
        (USDA FY 2026 COLA memorandum and income eligibility standards)
    Arizona heating and cooling utility allowance   1 to 3 people: 323   4: 438
        (Arizona manual FAA6, utility allowance current amount)

Order of the calculation, 7 CFR 273.10(e)(1)(i) and (e)(2)(ii)(A): gross income;
minus 20 percent of the earnings; minus the standard deduction; minus the
medical and dependent care deductions; minus the shelter costs above half of
the remaining income. Benefit: maximum allotment minus 30 percent of the net
income, with the 30 percent rounded up to a whole dollar. The incomes are chosen
so that no result depends on a State rounding option for cents.

The tests need axiom-compose and axiom-rules-engine and skip without them,
unless ``AXIOM_REQUIRE_WIRING_EXECUTABLE=1``.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from test_az_snap_medical_deduction_wiring import compiled  # noqa: F401  (fixture)

MEMBER_RELATIONS = (
    "us:statutes/7/2012/j#relation.member_of_household",
    "us:policies/usda/snap/state-plan-composition#relation.member_of_household",
)

# Every input that the two outputs can read in fiscal year 2026.
SLOTS: dict[str, dict[str, tuple[str, ...]]] = {
    "Household": {
        "us-az:policies/des/faa5/na-categorical-eligibility/categorical-eligibility-benefit-calculation": (
            "budgetary_unit_is_considered_for_na_expanded_categorical_eligibility",
            "budgetary_unit_is_na_basic_categorically_eligible",
        ),
        "us-az:policies/des/faa5/na-eligibility-and-benefit-determination/fy-2026-benefit-calculation": (
            "household_shelter_costs_incurred",
        ),
        "us-az:policies/des/faa5/na-medical-expenses-and-deduction/medical-deduction": (
            "deceased_participant_would_have_been_eligible_in_month_expense_was_billed",
            "medical_expenses_belong_to_and_are_billed_to_elderly_or_disabled_participant",
            "monthly_combined_out_of_pocket_medical_expenses",
            "participant_is_eligible_for_and_receiving_ssi",
            "remaining_budgetary_unit_participants_are_legally_responsible_for_bill",
            "ssi_recipient_expenses_incurred_from_later_of_na_application_or_ssi_eligibility_begin_date",
            "verified_out_of_pocket_medical_expenses",
        ),
        "us-az:policies/des/faa5/na-utility-expenses-and-allowances/utility-allowance-eligibility": (
            "budgetary_unit_billed_separately_for_utility_expenses",
            "budgetary_unit_has_participant_who_is_elderly_or_has_disability",
            "budgetary_unit_has_verified_allowable_utility_expenses",
            "budgetary_unit_heating_or_cooling_expenses_exceed_energy_assistance_payments",
            "budgetary_unit_obligated_to_pay_allowable_utility_expenses",
            "budgetary_unit_obligated_to_pay_at_least_two_non_heating_or_non_cooling_utility_expenses",
            "budgetary_unit_obligated_to_pay_heating_or_cooling_expense_separately_from_rent_or_mortgage_on_regular_basis",
            "budgetary_unit_obligated_to_pay_only_telephone_expense",
            "budgetary_unit_received_liheap_payment",
            "liheap_annual_payment_amount",
            "liheap_payment_received_in_application_month_or_lookback_period",
        ),
        "us-az:policies/des/faa6/utility-allowance-current-amount": (
            "az_utility_allowance_participant_count",
        ),
        "us:policies/usda/snap/fy-2026-cola/deductions": (
            "household_size",
        ),
        "us:policies/usda/snap/fy-2026-cola/income-eligibility-standards": (
            "household_size",
        ),
        "us:policies/usda/snap/fy-2026-cola/maximum-allotments": (
            "household_size",
        ),
        "us:policies/usda/snap/state-plan-composition": (
            "household_initial_month",
            "snap_initial_month_prorated_allotment",
        ),
        "us:regulations/7-cfr/273/10": (
            "household_initial_month",
            "household_size",
            "snap_allowable_monthly_child_support_payments",
            "snap_claimed_homeless_shelter_deduction",
            "snap_gross_monthly_earned_income",
            "snap_income_exclusions",
            "snap_total_monthly_unearned_income",
            "state_agency_rounds_thirty_percent_net_income_up",
        ),
        "us:regulations/7-cfr/273/3": (
            "household_contains_individual_participating_in_more_than_one_household_or_project_area",
            "household_in_project_area_solely_for_vacation",
            "household_lives_in_application_state",
            "resident_of_battered_women_and_children_shelter_and_prior_abusive_household_member",
        ),
        "us:regulations/7-cfr/273/8": (
            "snap_categorically_eligible_for_resource_exemption",
            "snap_countable_financial_resources",
        ),
    },
    "Person": {
        "us:regulations/7-cfr/273/24": (
            "member_abawd_monthly_work_hours",
            "member_abawd_weekly_work_hours",
            "member_age",
            "member_combines_work_and_work_program_20_hours_weekly",
            "member_covered_by_abawd_time_limit_waiver",
            "member_has_additional_three_month_abawd_eligibility",
            "member_is_california_indian",
            "member_is_indian_or_urban_indian",
            "member_is_parent_or_household_member_responsible_for_dependent_child",
            "member_is_pregnant",
            "member_medically_certified_physically_or_mentally_unfit_for_employment",
            "member_participates_in_abawd_work_program_20_hours_weekly",
            "member_participates_in_abawd_workfare_program",
            "member_regained_abawd_eligibility",
            "member_youngest_dependent_child_age",
            "snap_abawd_countable_months_in_three_year_period",
        ),
        "us:regulations/7-cfr/273/4": (
            "alien_status_documentation_missing_or_unwilling",
            "member_has_eligibility_based_on_earlier_less_rigorous_alien_status",
            "member_has_eligible_military_connection",
            "member_is_amerasian_immigrant",
            "member_is_american_indian_born_in_canada_or_recognized_indian_tribe_member",
            "member_is_cuban_or_haitian_entrant",
            "member_is_hmong_or_highland_laotian_qualifying_person_or_family_member",
            "member_is_lawful_permanent_resident",
            "member_is_lawfully_residing_in_united_states_under_compact_of_free_association",
            "member_is_qualified_alien_with_forty_qualifying_quarters",
            "member_is_under_age_eighteen",
            "member_is_us_citizen",
            "member_is_us_noncitizen_national",
            "member_receives_blindness_or_disability_benefits",
            "member_subsequently_adjusted_to_more_limited_alien_status",
            "member_was_lawfully_residing_on_1996_08_22_and_born_on_or_before_1931_08_22",
            "qualified_alien_five_year_status_period_met",
        ),
        "us:regulations/7-cfr/273/5": (
            "adequate_child_care_unavailable_to_attend_class_and_meet_student_work_requirement",
            "assigned_or_placed_in_higher_education_through_qualifying_employment_training_program",
            "enrolled_at_least_half_time",
            "enrolled_in_business_technical_trade_or_vocational_school_requiring_high_school_diploma",
            "enrolled_in_college_or_university_degree_program",
            "enrolled_through_jobs_or_successor_program",
            "federal_minimum_wage",
            "known_student_refused_work_study_assignment",
            "responsible_for_care_of_dependent_child_under_twelve",
            "responsible_for_care_of_dependent_household_member_age_six_to_under_twelve",
            "responsible_for_care_of_dependent_household_member_under_age_six",
            "single_parent_enrolled_full_time_in_higher_education",
            "single_parent_household_condition_satisfied",
            "state_agency_averaged_student_work_hours_meet_twenty_per_week",
            "student_age",
            "student_anticipates_working_in_work_study",
            "student_currently_being_trained_by_employer",
            "student_paid_employment_hours_per_week",
            "student_participating_in_on_the_job_training_program",
            "student_participating_in_state_or_federally_financed_work_study",
            "student_physically_or_mentally_unfit",
            "student_receives_tanf",
            "student_self_employment_hours_per_week",
            "student_self_employment_weekly_earnings",
            "work_study_approved_at_snap_application",
            "work_study_approved_for_school_term",
            "work_study_exemption_period_active",
        ),
        "us:regulations/7-cfr/273/6": (
            "member_has_documentary_or_collateral_evidence_of_ssn_application_or_every_effort",
            "member_later_provided_ssn_ending_disqualification",
            "member_refused_or_failed_to_provide_or_apply_for_ssn",
            "member_ssn_application_filed_pending_state_agency_notification",
            "member_unable_to_obtain_documents_required_for_ssn_application_with_caseworker_assistance_needed",
            "state_agency_fault_in_ssn_application_processing",
        ),
        "us:regulations/7-cfr/273/7": (
            "alaska_subsistence_hunts_or_fishes_30_hours_weekly",
            "federal_or_state_minimum_wage",
            "member_accepted_bona_fide_suitable_employment_offer_if_offered",
            "member_age",
            "member_age_16_or_17_is_not_household_head_or_attends_school_or_training_half_time",
            "member_participated_in_snap_et_if_assigned",
            "member_participated_in_workfare_if_assigned",
            "member_physically_or_mentally_unfit_for_employment",
            "member_provided_employment_status_or_availability_information",
            "member_receiving_or_applying_for_unemployment_compensation_and_complying",
            "member_registered_for_work_or_registered_by_state",
            "member_regular_participant_in_drug_or_alcohol_treatment",
            "member_reported_to_referred_suitable_employer_if_referred",
            "member_responsible_for_dependent_child_under_six_or_incapacitated_person",
            "member_snap_work_requirements_waived_due_to_pending_ssi_joint_application",
            "member_student_enrolled_at_least_half_time_and_student_eligible",
            "member_subject_to_and_complying_with_title_iv_work_requirement",
            "member_voluntarily_quit_or_reduced_work_below_30_hours_without_good_cause",
            "member_weekly_wages",
            "member_weekly_work_hours",
            "migrant_or_seasonal_farmworker_under_contract_to_begin_employment_within_30_days",
        ),
        "us:statutes/7/2012/j": (
            "snap_member_is_elderly_or_disabled",
        ),
    },
    "Payment": {
        "us-az:policies/des/faa5/dependent-care-expense/na-dependent-care": (
            "adult_day_care_or_day_services",
            "after_school_care",
            "at_risk_youth_program",
            "billed_dependent_care_expense_amount",
            "billed_for_dependent_care",
            "care_provided_out_of_home",
            "care_recipient_age",
            "care_recipient_is_dependent_child",
            "care_recipient_is_incapacitated_adult",
            "cost_paid_by_another_participant_in_case",
            "cost_paid_by_in_kind_benefit",
            "cost_paid_by_reimbursement",
            "cost_paid_by_third_party",
            "cost_paid_by_vendor_payment",
            "cost_paid_to_facility_or_provider_for_dependent_child_education",
            "expense_is_medical_expense",
            "expense_portion_allowed_as_educational_expense",
            "informal_care_arrangement",
            "mandatory_provider_to_school_shuttle_fee",
            "mandatory_separate_activity_or_meal_fee",
            "necessary_to_attend_ged_classes",
            "necessary_to_attend_high_school",
            "necessary_to_attend_training_or_pursue_education_to_prepare_for_employment",
            "necessary_to_participate_in_na_employment_and_training",
            "necessary_to_seek_accept_or_continue_employment",
            "parent_is_not_actively_looking_for_work",
            "parent_is_not_working",
            "parent_meets_na_work_requirement_exemption_and_is_not_work_registrant",
            "parent_of_dependent_child_is_in_home",
            "parent_physically_capable_of_caring_for_dependent",
            "provider_billed_fee_for_care_not_provided_due_to_illness_or_vacation",
            "recurring_registration_fee_prorated_monthly_amount",
            "registration_fee_is_recurring",
            "required_copayment",
            "required_registration_fee",
            "special_needs_care",
        ),
    },
}
INTEGERS = {
    "az_utility_allowance_participant_count",
    "care_recipient_age",
    "household_size",
    "member_age",
    "member_youngest_dependent_child_age",
    "snap_abawd_countable_months_in_three_year_period",
    "student_age",
}
DECIMALS = {
    "billed_dependent_care_expense_amount",
    "federal_minimum_wage",
    "federal_or_state_minimum_wage",
    "household_shelter_costs_incurred",
    "liheap_annual_payment_amount",
    "member_abawd_monthly_work_hours",
    "member_abawd_weekly_work_hours",
    "member_weekly_wages",
    "member_weekly_work_hours",
    "monthly_combined_out_of_pocket_medical_expenses",
    "recurring_registration_fee_prorated_monthly_amount",
    "snap_allowable_monthly_child_support_payments",
    "snap_claimed_homeless_shelter_deduction",
    "snap_countable_financial_resources",
    "snap_gross_monthly_earned_income",
    "snap_income_exclusions",
    "snap_initial_month_prorated_allotment",
    "snap_total_monthly_unearned_income",
    "student_paid_employment_hours_per_week",
    "student_self_employment_hours_per_week",
    "student_self_employment_weekly_earnings",
    "verified_out_of_pocket_medical_expenses",
}

# A citizen aged 30 who meets the work rules, lives in Arizona and has no money.
PERSON_FACTS = {
    "member_age": 30,
    "student_age": 30,
    "federal_or_state_minimum_wage": "7.25",
    "federal_minimum_wage": "7.25",
    "member_is_us_citizen": True,
    "member_registered_for_work_or_registered_by_state": True,
    "member_participated_in_snap_et_if_assigned": True,
    "member_participated_in_workfare_if_assigned": True,
    "member_provided_employment_status_or_availability_information": True,
    "member_reported_to_referred_suitable_employer_if_referred": True,
    "member_accepted_bona_fide_suitable_employment_offer_if_offered": True,
}
HOUSEHOLD_FACTS = {
    "household_lives_in_application_state": True,
    "state_agency_rounds_thirty_percent_net_income_up": True,
}

EARNED = "snap_gross_monthly_earned_income"
UNEARNED = "snap_total_monthly_unearned_income"
SHELTER = "household_shelter_costs_incurred"
DISABLED = "snap_member_is_elderly_or_disabled"
EXPANDED = {"budgetary_unit_is_considered_for_na_expanded_categorical_eligibility": True}


@dataclass(frozen=True)
class Household:
    benefit: str
    eligible: bool = True
    people: tuple[dict, ...] = ({},)
    facts: dict = field(default_factory=dict)
    care: dict = field(default_factory=dict)
    month: tuple[str, str] = ("2026-01-01", "2026-01-31")
    defect_gives: str | None = None  # known differences only; "0" means not eligible


class KnownDifference(AssertionError):
    """The program gave the amount that the named defect leads to."""


def _child(age: int, **facts: object) -> dict:
    return {"member_age": age, "student_age": age, "member_is_under_age_eighteen": True, **facts}


def _heating_bill() -> dict:
    return {
        "budgetary_unit_billed_separately_for_utility_expenses": True,
        "budgetary_unit_obligated_to_pay_allowable_utility_expenses": True,
        "budgetary_unit_has_verified_allowable_utility_expenses": True,
        "budgetary_unit_obligated_to_pay_heating_or_cooling_expense_separately_from_rent_or_mortgage_on_regular_basis": True,
    }


def _medical(costs: str, verified: str) -> dict:
    return {
        "medical_expenses_belong_to_and_are_billed_to_elderly_or_disabled_participant": True,
        "monthly_combined_out_of_pocket_medical_expenses": costs,
        "verified_out_of_pocket_medical_expenses": verified,
    }


def _work(hours_week: int, hours_month: int, wages_week: str, months_used: int) -> dict:
    return {
        "member_weekly_work_hours": hours_week,
        "member_abawd_weekly_work_hours": hours_week,
        "member_abawd_monthly_work_hours": hours_month,
        "member_weekly_wages": wages_week,
        "snap_abawd_countable_months_in_three_year_period": months_used,
    }


ELDERLY = {"member_age": 70, "student_age": 70, DISABLED: True}
CHILD_CARE = {
    "billed_for_dependent_care": True,
    "billed_dependent_care_expense_amount": "300",
    "care_recipient_is_dependent_child": True,
    "care_recipient_age": 10,
    "necessary_to_seek_accept_or_continue_employment": True,
}


def _value(name: str, value: object) -> dict:
    if name in INTEGERS:
        assert type(value) is int, name
        return {"kind": "integer", "value": value}
    if name in DECIMALS:
        return {"kind": "decimal", "value": str(value)}
    assert type(value) is bool, name
    return {"kind": "bool", "value": value}


def _answer(compiled, case: Household) -> tuple[bool, Decimal]:  # noqa: F811
    binary, artifact, _ = compiled
    interval = {"start": case.month[0], "end": case.month[1]}
    size = len(case.people)
    sizes = {
        "household_size": size,
        "az_utility_allowance_participant_count": size,
        "budgetary_unit_has_participant_who_is_elderly_or_has_disability": any(p.get(DISABLED) for p in case.people),
    }
    entities = [("Household", "h", {**sizes, **HOUSEHOLD_FACTS, **case.facts}), ("Payment", "h", case.care)]
    entities += [("Person", f"p{i}", {**PERSON_FACTS, **person}) for i, person in enumerate(case.people)]

    inputs = []
    for entity, entity_id, facts in entities:
        slots = SLOTS[entity]
        unknown = set(facts) - {name for names in slots.values() for name in names}
        assert not unknown, f"facts that no {entity} rule reads: {sorted(unknown)}"
        for module, names in slots.items():
            for name in names:
                default = 0 if name in INTEGERS | DECIMALS else False
                inputs.append(
                    {
                        "name": f"{module}#input.{name}",
                        "entity": entity,
                        "entity_id": entity_id,
                        "interval": interval,
                        "value": _value(name, facts.get(name, default)),
                    }
                )
    relations = [
        {"name": relation, "tuple": [f"p{i}", "h"], "interval": interval}
        for relation in MEMBER_RELATIONS
        for i in range(size)
    ]
    ids = {
        rule["name"]: rule.get("id", rule["name"])
        for rule in json.loads(artifact.read_text())["program"]["derived"]
        if rule["name"] in ("snap_eligible", "snap_benefit")
    }
    period = {"period_kind": "month", **interval}
    request = {
        "mode": "explain",
        "dataset": {"inputs": inputs, "relations": relations},
        "queries": [{"entity_id": "h", "period": period, "outputs": list(ids.values())}],
    }
    ran = subprocess.run(
        [str(binary), "run-compiled", "--artifact", str(artifact)],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        timeout=600,
    )
    if ran.returncode != 0:
        pytest.fail(f"the engine gave no answer: {ran.stderr or ran.stdout}")
    outputs = json.loads(ran.stdout)["results"][0]["outputs"]
    outcome = outputs[ids["snap_eligible"]]["outcome"]
    if outcome not in ("holds", "not_holds"):
        pytest.fail(f"snap_eligible is {outcome}")
    return outcome == "holds", Decimal(str(outputs[ids["snap_benefit"]]["value"]["value"]))


AGREES = {
    # No income: the maximum allotment for one person.
    "one_person_no_income": Household("298"),
    # 8-person amount plus one further person: 1,789 + 218 = 2,007.
    "nine_people_no_income": Household("2007", people=({},) * 9),
    # Gross 1,101. 20% of 1,000 = 200. 1,101 - 200 - 209 = 692. Half = 346.
    # Shelter 500 - 346 = 154. Net 692 - 154 = 538. 30% = 161.4 -> 162.
    # 298 - 162 = 136.
    "earnings_and_rent": Household("136", facts={EARNED: "1000", UNEARNED: "101", SHELTER: "500"}),
    # Same income. Shelter 300 + 323 = 623; 623 - 346 = 277. Net 415.
    # 30% = 124.5 -> 125. 298 - 125 = 173.
    "heating_bill_gives_the_utility_allowance": Household(
        "173", facts={EARNED: "1000", UNEARNED: "101", SHELTER: "300", **_heating_bill()}
    ),
    # Gross 2,101. 20% of 2,000 = 400. 2,101 - 400 - 223 = 1,478. Half = 739.
    # Shelter 600 + 438 = 1,038; 1,038 - 739 = 299. Net 1,179.
    # 30% = 353.7 -> 354. 994 - 354 = 640.
    "four_people_get_the_higher_utility_allowance": Household(
        "640", people=({},) * 4, facts={EARNED: "2000", UNEARNED: "101", SHELTER: "600", **_heating_bill()}
    ),
    # 2,101 - 400 - 209 = 1,492. Half = 746. Shelter 1,600 - 746 = 854, limited
    # to 744 (7 CFR 273.9(d)(6)(ii)). Net 748. 30% = 224.4 -> 225. 785 - 225 = 560.
    "shelter_limit": Household("560", people=({},) * 3, facts={EARNED: "2000", UNEARNED: "101", SHELTER: "1600"}),
    # Same household with a member aged 70: no limit. Net 1,492 - 854 = 638.
    # 30% = 191.4 -> 192. 785 - 192 = 593.
    "no_shelter_limit_with_an_elderly_member": Household(
        "593", people=(ELDERLY, {}, {}), facts={EARNED: "2000", UNEARNED: "101", SHELTER: "1600"}
    ),
    # Net 1,209 - 209 = 1,000. 30% = 300, more than 298. The minimum for one or
    # two people is 24 (7 CFR 273.10(e)(2)(ii)(C)).
    "minimum_benefit": Household("24", facts={UNEARNED: "1209"}),
    # Gross 1,696 is at the limit. 1,696 - 209 = 1,487. Half = 743.50. Shelter
    # 1,500 - 743.50 = 756.50, limited to 744. Net 743. 30% = 222.9 -> 223.
    # 298 - 223 = 75.
    "gross_income_at_the_limit": Household("75", facts={UNEARNED: "1696", SHELTER: "1500"}),
    # One dollar more: not eligible (7 CFR 273.9(a)(1)).
    "gross_income_over_the_limit": Household("0", eligible=False, facts={UNEARNED: "1697", SHELTER: "1500"}),
    # Resources at the limit of 3,000, and one dollar more (7 CFR 273.8(b)). The
    # household is not in expanded categorical eligibility, which has no such test.
    "resources_at_the_limit": Household("298", facts={"snap_countable_financial_resources": "3000"}),
    "resources_over_the_limit": Household("0", eligible=False, facts={"snap_countable_financial_resources": "3001"}),
    # Costs 300, all proved: 300 - 35 = 265. 1,200 - 209 - 265 = 726. Half = 363,
    # more than the rent of 300. 30% of 726 = 217.8 -> 218. 298 - 218 = 80.
    "medical_costs_all_proved": Household(
        "80", people=(ELDERLY,), facts={UNEARNED: "1200", SHELTER: "300", **_medical("300", "300")}
    ),
    # 20% of 1,500 = 300. 1,500 - 300 - 209 - 300 = 691. Half = 345.50, more than
    # the rent of 300. 30% of 691 = 207.3 -> 208. 546 - 208 = 338.
    "child_care": Household("338", people=({}, _child(10)), facts={EARNED: "1500", SHELTER: "300"}, care=CHILD_CARE),
    # Applied on April 16: 298 x 15 / 30 = 149. April has 30 days, so the 30-day
    # month and the exact month give the same amount (7 CFR 273.10(a)(1)(ii)).
    # The caller supplies the prorated amount.
    "first_month": Household(
        "149",
        facts={"household_initial_month": True, "snap_initial_month_prorated_allotment": "149"},
        month=("2026-04-01", "2026-04-30"),
    ),
    # Applied on April 30: 298 x 1 / 30 = 9.93 -> 9. A first month under 10 is
    # not paid (7 CFR 273.10(a)(1)(iii)(C), (e)(2)(ii)(B)).
    "first_month_under_ten_dollars": Household(
        "0",
        facts={"household_initial_month": True, "snap_initial_month_prorated_allotment": "9"},
        month=("2026-04-01", "2026-04-30"),
    ),
    # The only member also gets SNAP elsewhere: not eligible (7 CFR 273.3(a)).
    "one_person_in_two_households": Household(
        "0",
        eligible=False,
        facts={"household_contains_individual_participating_in_more_than_one_household_or_project_area": True},
    ),
    # Four months used, no work, no exemption, no waived area, not in the three
    # additional months (7 CFR 273.24(b)).
    "work_time_limit_reached": Household("0", eligible=False, people=(_work(0, 0, "0", 4),)),
    # 20 hours a week, 80 in the month, meet the requirement (7 CFR
    # 273.24(a)(1)(i)). The monthly earnings are a stated fact.
    # 600 - 120 - 209 = 271; half = 135.50; 500 - 135.50 = 364.50; net 0.
    "work_time_limit_met_by_80_hours": Household(
        "298", people=(_work(20, 80, "150", 4),), facts={EARNED: "600", SHELTER: "500"}
    ),
    # Expanded categorical eligibility until February 2026: 185 percent, one person
    # 2,413 (Arizona manual FAA6, expanded categorical eligibility standard).
    # 2,400 - 209 = 2,191; half = 1,095.50; shelter 404.50; net 1,786.50. 30% is
    # more than 298, so the minimum of 24 applies.
    "expanded_categorical_february": Household(
        "24", facts={UNEARNED: "2400", SHELTER: "1500", **EXPANDED}, month=("2026-02-01", "2026-02-28")
    ),
    # 2,500 is over 2,413 and under the 2,610 that starts in March.
    "expanded_categorical_february_over_the_limit": Household(
        "0", eligible=False, facts={UNEARNED: "2500", SHELTER: "1500", **EXPANDED}, month=("2026-02-01", "2026-02-28")
    ),
}


def _differs(identifier: str, reason: str, case: Household):
    return pytest.param(
        case,
        id=identifier,
        marks=pytest.mark.xfail(strict=True, raises=KnownDifference, reason=f"{identifier}: {reason}"),
    )


DIFFERS = [
    # 7 CFR 273.3(a): no person may take part in more than one household. The
    # other two stay eligible: 546. The size is entered as 2, so D9 does not hide
    # a fix of this rule.
    _differs(
        "D1",
        "one member in two households bars all members",
        Household(
            "546",
            people=({},) * 3,
            facts={
                "household_contains_individual_participating_in_more_than_one_household_or_project_area": True,
                "household_size": 2,
                "az_utility_allowance_participant_count": 2,
            },
            defect_gives="0",
        ),
    ),
    # 7 CFR 273.7(b)(1)(vii), 7 USC 2015(d)(2)(E): 30 x the FEDERAL minimum wage =
    # 217.50 a week. 300 a week is more, so the person is exempt.
    # 20% of 1,290 = 258. 1,290 - 258 - 209 = 823. Half = 411.50. Shelter
    # 900 - 411.50 = 488.50. Net 334.50. 30% = 100.35 -> 101. 298 - 101 = 197.
    # 15.15 is an example of a State wage above the Federal wage. An exempt person
    # does not have to register. Two rules read the wage, and both must change.
    _differs(
        "D2",
        "the 30-hour earnings test accepts a State minimum wage",
        Household(
            "197",
            people=(
                {
                    **_work(15, 60, "300", 4),
                    "federal_or_state_minimum_wage": "15.15",
                    "member_registered_for_work_or_registered_by_state": False,
                },
            ),
            facts={EARNED: "1290", SHELTER: "900"},
            defect_gives="0",
        ),
    ),
    # Arizona manual FAA5 categorical eligibility blocks 5 and 8, FAA6 200 percent
    # standard: 200% from March 1, 2026; one person 2,610. Gross 2,500 is under
    # it. 2,500 - 209 = 2,291; half = 1,145.50; shelter 354.50; net 1,936.50. 30%
    # is more than 298, so the minimum of 24 applies.
    _differs(
        "D3",
        "the categorical income limit stays at 185 percent after February 2026",
        Household(
            "24",
            facts={UNEARNED: "2500", SHELTER: "1500", **EXPANDED},
            month=("2026-04-01", "2026-04-30"),
            defect_gives="0",
        ),
    ),
    # Arizona manual FAA5 medical expenses block 14: at least 35.01 proved gives
    # the standard deduction of 145. 1,000 - 209 - 145 = 646. Half = 323, more
    # than the rent. 30% = 193.8 -> 194. 298 - 194 = 104. Without a deduction:
    # 791; 30% = 237.3 -> 238; 298 - 238 = 60. The module test for
    # rulespec-us#2390 pins the same defect and changes with it.
    _differs(
        "D4",
        "no medical deduction when only a part of the costs is proved",
        Household(
            "104",
            people=(ELDERLY,),
            facts={UNEARNED: "1000", SHELTER: "300", **_medical("300", "100")},
            defect_gives="60",
        ),
    ),
    # Arizona manual FAA5 medical expenses block 6, 7 CFR 273.9(d)(4): attendant
    # care that is a medical cost is deducted once, as a medical cost.
    # 1,500 - 300 - 209 - 265 = 726. Half = 363, more than the rent.
    # 30% = 217.8 -> 218. 546 - 218 = 328. Deducted twice: 726 - 300 = 426; half =
    # 213; shelter 87; net 339; 101.7 -> 102; 546 - 102 = 444.
    _differs(
        "D5",
        "care of a disabled child is deducted twice",
        Household(
            "328",
            people=({}, _child(10, **{DISABLED: True})),
            facts={EARNED: "1500", SHELTER: "300", **_medical("300", "300")},
            care={**CHILD_CARE, "expense_is_medical_expense": True},
            defect_gives="444",
        ),
    ),
    # 7 CFR 273.24(b)(2): a person who would have worked 20 hours a week and
    # missed some for good cause, such as illness, meets the requirement if the
    # absence is temporary. The program has no input for
    # good cause, so the case cannot state it yet: set it here when it can.
    # Net 0, as in work_time_limit_met_by_80_hours: 298.
    _differs(
        "D6",
        "no good cause for missed work hours",
        Household(
            "298", people=(_work(15, 60, "150", 4),), facts={EARNED: "600", SHELTER: "500"}, defect_gives="0"
        ),
    ),
    # 7 USC 2012(u)(2)(I): the increase for further people stops at 200 percent of
    # the four-person amount. 1,789 + 2 x 994 = 3,777; 10 x 218 would be 2,180,
    # more than 1,988. Without the limit: 1,789 + 2,180 = 3,969.
    _differs(
        "D7",
        "no limit on the maximum allotment for 18 people",
        Household("3777", people=({},) * 18, defect_gives="3969"),
    ),
    # 7 CFR 273.9(d)(2), 7 USC 2014(e)(2)(A): excluded earnings get no earned
    # income deduction. The student's 400 is excluded (7 CFR 273.9(c)(7)).
    # 800 - 209 = 591. 30% = 177.3 -> 178. 546 - 178 = 368. With 20% of 400 = 80
    # deducted: 511; 153.3 -> 154; 546 - 154 = 392.
    _differs(
        "D8",
        "excluded earnings get the 20 percent deduction",
        Household(
            "368",
            people=({}, _child(16)),
            facts={EARNED: "400", "snap_income_exclusions": "400", UNEARNED: "800"},
            defect_gives="392",
        ),
    ),
    # 7 CFR 273.11(c)(2)(iv): a member who reached the work time limit is not
    # included in the household size. One eligible member without income: 298.
    # The program itself decides who is refused, so the caller gives the number of
    # all members, 2, which leads to 546.
    _differs(
        "D9",
        "a refused member still counts in the household size",
        Household("298", people=({}, _work(0, 0, "0", 4)), defect_gives="546"),
    ),
]


def _facts_read(program: dict) -> tuple[set[str], set[str]]:
    """The inputs and relations that the two outputs can reach in 2026."""
    rules = {rule["name"]: rule for rule in program["derived"]}
    inputs, relations, seen, todo = set(), set(), set(), ["snap_eligible", "snap_benefit"]

    def walk(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            if (node.get("effective_to") or "9999") < "2026":
                return
            if "relation" in node:
                relations.add(node["relation"])
            if node.get("kind") in ("input", "input_or_else"):
                inputs.add(node["name"].rpartition("#input.")[2])
            elif node.get("kind") == "derived":
                todo.append(node["name"].rpartition("#")[2])
            for item in node.values():
                walk(item)

    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            walk(rules[name])
    return inputs, relations


def test_every_input_is_listed(compiled) -> None:  # noqa: F811
    """The engine reports a missing input only when a case reaches it, and a missing relation never."""
    _, artifact, _ = compiled
    listed = {name for slots in SLOTS.values() for names in slots.values() for name in names}
    read, relations = _facts_read(json.loads(artifact.read_text())["program"])
    assert relations == set(MEMBER_RELATIONS)
    assert read == listed, f"new: {sorted(read - listed)}; gone: {sorted(listed - read)}; see the module docstring"


@pytest.mark.parametrize("case", AGREES.values(), ids=AGREES)
def test_household_gets_the_amount_the_law_gives(compiled, case: Household) -> None:  # noqa: F811
    assert _answer(compiled, case) == (case.eligible, Decimal(case.benefit))


@pytest.mark.parametrize("case", DIFFERS)
def test_known_difference(compiled, case: Household) -> None:  # noqa: F811
    answer = _answer(compiled, case)
    if answer == (case.defect_gives != "0", Decimal(case.defect_gives)):
        raise KnownDifference(f"program: {answer}; law: {case.benefit}")
    if answer != (case.eligible, Decimal(case.benefit)):
        pytest.fail(f"neither the law nor the known defect: {answer}; law: {case.benefit}")
