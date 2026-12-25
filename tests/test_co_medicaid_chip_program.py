"""Colorado Medicaid and CHIP: whole households through the joined program.

Each case is one invented household. The expected answer comes from the law,
worked out by hand in the comment next to the case. It is never copied from the
program's output. A case names every output that must hold. All other outputs
must not hold.

Amounts, 2026 poverty guidelines, 48 States, a year:

    1 person: 15,960   2: 21,640   3: 27,320   4: 33,000

Colorado's limits, as shares of the poverty amount, without the 5 points:

    children in Medicaid 142%   pregnancy in Medicaid 195%   parents 68%
    adults 133%                 children in CHIP 260%        pregnancy in CHIP 260%
        (CMS table of State decisions as of December 1, 2023)

The 5 points: 42 USC 1396a(e)(14)(I) puts them on "the upper income limit on
eligibility for such an individual", and 42 CFR 435.603(d)(4) on the group with
the highest limit "in the applicable Title of the Act". So a person gets them
once for Medicaid, at the highest limit that is open to that person, and once
for CHIP. Never at a lower limit.

What stays open: whether Colorado's CHIP limit for pregnancy is 260% or 265%.
Main's CHIP file compares with 260%. Between the two, the program answers no
and ``co_chip_pregnancy_answer_is_open`` holds.

The tests that run the program need axiom-compose and axiom-rules-engine and
skip without them, unless ``AXIOM_REQUIRE_WIRING_EXECUTABLE=1``.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from test_az_snap_medical_deduction_wiring import _engine_binary, _missing, builder, join

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "programs/us-co/medicaid/fy-2027.yaml"
PIPELINE = "us:policies/medicaid/magi_household_income_pipeline"
ROWS = f"{PIPELINE}#relation.medicaid_household_candidate_row_for_applicant"
POVERTY = {1: 15960, 2: 21640, 3: 27320, 4: 33000}
NOVEMBER = ("2026-11-01", "2026-11-30")

VALID = "medicaid_magi_household_runtime_inputs_valid"
CHILD = "co_medicaid_child_group"
PREGNANCY = "co_medicaid_pregnancy_group"
PARENT = "co_medicaid_parent_group"
ADULT = "co_medicaid_adult_group"
BEFORE_STATUS = "co_medicaid_eligible_before_status"
MEDICAID = "co_medicaid_eligible"
CHIP_CHILD = "co_chip_child_eligible"
CHIP_PREGNANCY = "co_chip_pregnant_eligible"
OPEN = "co_chip_pregnancy_answer_is_open"
OUTPUTS = [VALID, CHILD, PREGNANCY, PARENT, ADULT, BEFORE_STATUS, MEDICAID, CHIP_CHILD, CHIP_PREGNANCY, OPEN]


def _medicaid(group: str) -> set[str]:
    return {VALID, group, BEFORE_STATUS, MEDICAID}


# Colorado's own choices. The Medicaid rule (10 CCR 2505-10 8.100) isn't encoded,
# so the caller types them in. The values here are test values, not findings.
CHOICES = {
    # How another pregnant member counts in the family size: exactly one of three.
    "medicaid_state_elects_count_other_pregnant_household_member_as_one": True,
    "medicaid_state_elects_count_other_pregnant_household_member_as_two": False,
    "medicaid_state_elects_count_other_pregnant_household_member_as_self_plus_expected_children": False,
    # Whether students of 19 and 20 count as children in the household rules.
    "medicaid_state_plan_elects_full_time_student_age_21": False,
    # Monthly or yearly income for people who are enrolled already.
    "state_plan_elects_current_monthly_household_income_and_family_size_budget_period": False,
    "state_plan_elects_projected_annual_household_income_and_family_size_budget_period_for_remainder_of_current_calendar_year": False,
    # Whether expected changes of income count.
    "medicaid_agency_elects_paragraph_h_3_future_change_method": False,
    # Whether cash support from the taxpayer who claims the person counts.
    "medicaid_state_option_includes_actually_available_cash_support": False,
    # The higher age of a dependent child in 435.119(c)(2).
    "medicaid_state_elected_435_222_higher_age_as_of_march_23_2010": False,
    # A stricter test than SSI's own for people with SSI, 42 CFR 435.121.
    "section_435_121_allows_other_medicaid_treatment_for_this_person": False,
    # Full Medicaid for children and pregnant women who reside lawfully.
    "state_elected_plan_amendment_for_lawfully_residing_children": True,
    "state_elected_plan_amendment_for_lawfully_residing_pregnant_women": True,
}

# Everything else that the outputs read about the person. A citizen who applies,
# files a tax return, has no children and no other insurance.
FACTS = {
    **CHOICES,
    "medicaid_applicant_age": 30,
    "medicaid_applicant_is_pregnant": False,
    "medicaid_applicant_is_full_time_student": False,
    "medicaid_applicant_is_parent_or_caretaker_relative": False,
    "medicaid_applicant_is_spouse_of_parent_or_caretaker_relative_living_with_them": False,
    "medicaid_applicant_has_dependent_child_living_with_them": False,
    "medicaid_youngest_dependent_child_living_with_applicant_age": 0,
    "medicaid_dependent_child_receives_medicaid": False,
    "medicaid_dependent_child_receives_chip": False,
    "medicaid_dependent_child_has_minimum_essential_coverage": False,
    "medicaid_applicant_is_entitled_to_or_enrolled_in_medicare_part_a_or_b": False,
    "medicaid_applicant_is_eligible_and_enrolled_for_mandatory_medicaid": False,
    # Tax filing.
    "medicaid_applicant_expects_to_file_federal_tax_return": True,
    "medicaid_applicant_expects_to_be_claimed_as_tax_dependent": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_i": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_ii": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_iii": False,
    "cash_support_provided_by_applicant_to_other_candidate": Decimal(0),
    "medicaid_cash_support_state_election_is_known": True,
    "medicaid_cash_support_nominal_amount_determination_is_resolved": True,
    "medicaid_cash_support_exceeds_nominal_amount": False,
    "medicaid_current_month_actually_available_cash_support": Decimal(0),
    "medicaid_projected_annual_actually_available_cash_support": Decimal(0),
    # Family size and poverty amount: set from the case.
    "applicable_family_size": 1,
    "authoritative_fpl_lookup_family_size": 1,
    "annual_federal_poverty_level_for_applicable_family_size": Decimal(15960),
    "authoritative_fpl_lookup_annual_guideline_amount": Decimal(15960),
    "applicable_family_size_fpl_year_region_and_budget_correspondence_attested": True,
    "medicaid_paragraph_b_family_size_computation_is_complete": True,
    "medicaid_paragraph_b_family_size_state_elections_are_known": True,
    # Applying or enrolled.
    "individual_is_applicant_for_medicaid": True,
    "individual_not_receiving_medicaid_benefits_when_eligibility_is_determined": True,
    "individual_is_current_medicaid_beneficiary": False,
    "individual_determined_financially_eligible_using_magi_based_methods": False,
    "medicaid_budget_status_classification_is_resolved": True,
    "medicaid_state_plan_budget_period_election_is_known": True,
    # Which income rules apply, 42 CFR 435.603(c) and (h) to (k).
    "highest_applicable_magi_standard_selection_complete_and_unadjusted": True,
    "medicaid_household_age_state_election_is_known": True,
    "medicaid_household_relation_candidates_are_complete_and_unique": True,
    "medicaid_section_435_119_c_2_state_election_is_known": True,
    "medicaid_state_elected_435_222_higher_age": 19,
    "medicaid_paragraph_h_3_state_method_election_is_known": True,
    "medicaid_paragraph_h_3_future_change_facts_are_resolved": True,
    "medicaid_selected_income_and_family_size_include_elected_verified_paragraph_h_3_adjustment": False,
    "medicaid_paragraph_c_exception_classification_is_resolved": True,
    "medicaid_financial_eligibility_is_being_determined": True,
    "medicaid_paragraph_i_alternative_income_facts_are_resolved": True,
    "medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio": Decimal(0),
    "medicaid_eligibility_does_not_require_agency_income_determination": False,
    "age_is_condition_of_medicaid_eligibility": False,
    "medicaid_eligibility_is_being_determined_on_basis_of_blindness_or_disability": False,
    "medicaid_long_term_care_services_and_supports_eligibility_evaluation": False,
    "medicaid_medicare_cost_sharing_assistance_eligibility_evaluation": False,
    "medicaid_medically_needy_coverage_eligibility_evaluation": False,
    "medicaid_eligibility_being_determined_under_section_435_214": False,
    "medicaid_section_435_214_state_option_elections_are_known": True,
    "medicaid_agency_uses_section_435_214_individual_only_household_option": False,
    "medicaid_agency_uses_section_435_214_count_only_individual_magi_option": False,
    "medicaid_agency_uses_section_435_214_family_size_increase_option": False,
    # Supplemental Security Income, 42 CFR 435.120.
    "person_is_aged_blind_or_disabled": False,
    "person_is_receiving_or_deemed_receiving_ssi": False,
    "person_receives_ssi_pending_final_blindness_or_disability_determination": False,
    "person_receives_ssi_under_resource_disposal_agreement_with_social_security_administration": False,
    "person_receives_benefits_under_section_1619_a": False,
    "person_is_in_section_1619_b_status": False,
    "person_is_qualified_severely_impaired_individual_defined_in_section_1905_q": False,
    # Former foster care, 42 CFR 435.150.
    "person_eligible_and_enrolled_for_mandatory_coverage_under_435_110_through_435_118_or_435_120_through_435_145": False,
    "person_was_in_foster_care_under_state_or_tribe_responsibility_upon_attaining_age_18": False,
    "person_was_enrolled_in_medicaid_under_state_plan_or_1115_demonstration_upon_attaining_age_18": False,
    "person_was_in_foster_care_under_state_or_tribe_responsibility_upon_attaining_higher_foster_care_assistance_end_age": False,
    "person_was_enrolled_in_medicaid_under_state_plan_or_1115_demonstration_upon_attaining_higher_foster_care_assistance_end_age": False,
    # Status, 42 CFR 435.406 and 42 USC 1396b(v)(4) and (5).
    "individual_is_resident_of_state_district_of_columbia_or_united_states_territory": True,
    "person_is_citizen_or_national_of_united_states": True,
    "citizenship_declaration_made_by_individual_or_permitted_declarant": True,
    "citizenship_or_satisfactory_immigration_status_verified_in_accordance_with_section_435_956": True,
    "person_is_qualified_noncitizen_described_in_42_cfr_435_4": False,
    "satisfactory_documentary_evidence_of_qualified_noncitizen_status_provided": False,
    "qualified_noncitizen_status_verified_with_dhs": False,
    "noncitizen_declaration_of_satisfactory_immigration_status_made": False,
    "person_subject_to_five_year_bar_under_8_usc_1613": False,
    "alien_lawfully_admitted_for_permanent_residence_as_immigrant": False,
    "alien_has_cuban_and_haitian_entrant_status": False,
    "individual_lawfully_resides_in_united_states_under_compact_of_free_association": False,
    "individual_lawfully_residing_in_united_states": False,
    # CHIP, 42 USC 1397jj(b).
    "person_meets_chip_immigration_requirement": True,
    "covered_under_group_health_plan": False,
    "covered_under_health_insurance_coverage": False,
    "paragraph_2_displaces_targeted_low_income_child_definition": False,
}

# One row for each person who may be in the household, the applicant included.
# The caller of a real case fills in the same facts for each pair.
ROW_FACTS = {
    "household_row_applicant_age": 30,
    "household_row_applicant_is_full_time_student": False,
    "household_row_applicant_expects_to_file_federal_tax_return": True,
    "household_row_applicant_expects_to_be_claimed_as_tax_dependent": False,
    "household_row_applicant_is_described_in_paragraph_f_2_i": False,
    "household_row_applicant_is_described_in_paragraph_f_2_ii": False,
    "household_row_applicant_is_described_in_paragraph_f_2_iii": False,
    "household_row_age_state_election_is_known": True,
    "household_row_state_plan_elects_full_time_student_age_21": False,
    "household_row_candidate_age": 30,
    "household_row_candidate_is_the_applicant": False,
    "household_row_candidate_is_full_time_student": False,
    "household_row_candidate_lives_with_applicant": True,
    "household_row_candidate_is_applicants_spouse": False,
    "household_row_candidate_is_applicants_child": False,
    "household_row_candidate_is_applicants_parent": False,
    "household_row_candidate_is_applicants_sibling": False,
    "household_row_applicant_expects_to_claim_candidate_as_tax_dependent": False,
    "household_row_candidate_tax_dependency_substantiation_is_resolved": True,
    "household_row_taxpayer_can_reasonably_establish_candidate_as_tax_dependent": False,
    "household_row_candidate_is_in_household_of_taxpayer_claiming_applicant": False,
    "household_row_candidate_is_described_in_paragraph_f_2_i": False,
    "household_row_candidate_is_in_household_of_natural_adopted_or_step_parent": False,
    "household_row_candidate_expected_required_to_file_return_under_6012_a_1": True,
    "household_row_magi_based_income_streams_are_complete": True,
    "household_row_current_month_magi_based_income": Decimal(0),
    "household_row_projected_annual_magi_based_income": Decimal(0),
}


@dataclass(frozen=True)
class Member:
    """Somebody else in the household: relation to the applicant, age, income a month."""

    relation: str
    age: int
    income: str = "0"
    facts: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Household:
    holds: set[str]
    age: int = 30
    size: int = 1  # the family size of 42 CFR 435.603(b), typed in
    income: str = "0"  # the applicant's own income a month
    members: tuple[Member, ...] = ()
    facts: dict = field(default_factory=dict)
    dependent: bool | None = None  # claimed by a parent; by default everybody under 19
    year_income: str | None = None  # the household's income for the year, if not twelve months
    self_row: dict = field(default_factory=dict)
    rows: str = "complete"
    month: tuple[str, str] = NOVEMBER


def _child_with_parents(holds: set[str], income: str, **more: object) -> Household:
    """A child of 8 without income, a parent who earns, a parent who doesn't."""
    more = {"age": 8, "size": 3, **more}
    return Household(holds, members=(Member("parent", 35, income), Member("parent", 36)), **more)


def _parent(holds: set[str], income: str, **facts: object) -> Household:
    """A parent of 35 with a child of 8, without a spouse."""
    known = {
        "medicaid_applicant_is_parent_or_caretaker_relative": True,
        "medicaid_applicant_has_dependent_child_living_with_them": True,
        "medicaid_youngest_dependent_child_living_with_applicant_age": 8,
    }
    return Household(holds, age=35, size=2, income=income, members=(Member("child", 8),), facts={**known, **facts})


CHILD_HAS_MEDICAID = {"medicaid_dependent_child_receives_medicaid": True}
PREGNANT = {"medicaid_applicant_is_pregnant": True}
FOREIGN = {
    "person_is_citizen_or_national_of_united_states": False,
    "person_is_qualified_noncitizen_described_in_42_cfr_435_4": True,
    "satisfactory_documentary_evidence_of_qualified_noncitizen_status_provided": True,
    "qualified_noncitizen_status_verified_with_dhs": True,
    "noncitizen_declaration_of_satisfactory_immigration_status_made": True,
    "individual_lawfully_residing_in_united_states": True,
}
GREEN_CARD = {**FOREIGN, "alien_lawfully_admitted_for_permanent_residence_as_immigrant": True}
GREEN_CARD_2_YEARS = {**GREEN_CARD, "person_subject_to_five_year_bar_under_8_usc_1613": True}
FOSTER_CARE = {
    "person_was_in_foster_care_under_state_or_tribe_responsibility_upon_attaining_age_18": True,
    "person_was_enrolled_in_medicaid_under_state_plan_or_1115_demonstration_upon_attaining_age_18": True,
}
ENROLLED = {
    "individual_is_applicant_for_medicaid": False,
    "individual_not_receiving_medicaid_benefits_when_eligibility_is_determined": False,
    "individual_is_current_medicaid_beneficiary": True,
    "individual_determined_financially_eligible_using_magi_based_methods": True,
}
YEARLY = {
    "state_plan_elects_projected_annual_household_income_and_family_size_budget_period_for_remainder_of_current_calendar_year": True
}
MONTHLY = {"state_plan_elects_current_monthly_household_income_and_family_size_budget_period": True}
OTHER_PREGNANT_MEMBER_AS_EXPECTED = {
    "medicaid_state_elects_count_other_pregnant_household_member_as_one": False,
    "medicaid_state_elects_count_other_pregnant_household_member_as_self_plus_expected_children": True,
}

HOUSEHOLDS = {
    # 435.119(b)(5): 133%. Highest limit open to her, so 138%: 15,960 x 1.38 / 12 = 1,835.40.
    "adult_at_138_percent": Household(_medicaid(ADULT), income="1835.40"),
    "adult_one_cent_more": Household({VALID}, income="1835.41"),
    # 1,200 x 12 / 21,640 = 66.5%. 435.110: 68%. The child has no coverage yet, so
    # 435.119(c)(1) closes the adult group to her.
    "mother_at_67_percent": _parent(_medicaid(PARENT), "1200"),
    # 435.118: 142%.
    "her_child": Household(_medicaid(CHILD), age=8, size=2, members=(Member("parent", 35, "1200"),)),
    # 2,400 x 12 / 21,640 = 133.1%. The child has Medicaid, so the adult group is
    # open and its limit is 138%.
    "mother_at_133_percent_child_covered": _parent(_medicaid(ADULT), "2400", **CHILD_HAS_MEDICAID),
    "her_covered_child": Household(_medicaid(CHILD), age=8, size=2, members=(Member("parent", 35, "2400"),)),
    # 435.119(c)(1): no adult group. 133.1% is above 73% for parents.
    "mother_at_133_percent_child_not_covered": _parent({VALID}, "2400"),
    # 435.118: 142%, with the 5 points 147%: 27,320 x 1.47 / 12 = 3,346.70.
    "child_at_147_percent": _child_with_parents(_medicaid(CHILD), "3346.70"),
    # Above Medicaid, so CHIP: 42 USC 1397jj(b)(1)(C).
    "child_one_cent_more": _child_with_parents({VALID, CHIP_CHILD}, "3346.71"),
    # 4,553 x 12 / 27,320 = 200%. CHIP only without other insurance: 1397jj(b)(1)(C).
    "child_at_200_percent": _child_with_parents({VALID, CHIP_CHILD}, "4553"),
    "child_at_200_percent_employer_plan": _child_with_parents(
        {VALID}, "4553", facts={"covered_under_group_health_plan": True}
    ),
    "child_at_200_percent_own_insurance": _child_with_parents(
        {VALID}, "4553", facts={"covered_under_health_insurance_coverage": True}
    ),
    # 260% and once more 5 points for title XXI: 265%. 6,010: 264.0%. 6,060: 266.2%.
    "child_at_264_percent": _child_with_parents({VALID, CHIP_CHILD}, "6010"),
    "child_at_266_percent": _child_with_parents({VALID}, "6060"),
    # The limit itself: 27,320 x 2.65 / 12 = 6,033.17 (rounded up).
    "child_just_under_265_percent": _child_with_parents({VALID, CHIP_CHILD}, "6033.16"),
    "child_just_over_265_percent": _child_with_parents({VALID}, "6033.17"),
    # Expecting one child, so a family of two: 435.603(b). 435.116: 195%, with the
    # 5 points 200%. 3,570 x 12 / 21,640 = 198.0%.
    "pregnant_at_198_percent": Household(_medicaid(PREGNANCY), age=28, size=2, income="3570", facts=PREGNANT),
    # 4,725 x 12 / 21,640 = 262.0%. CHIP at 265%, nothing at 260%: open.
    "pregnant_at_262_percent": Household({VALID, OPEN}, age=28, size=2, income="4725", facts=PREGNANT),
    # Green card for two years: the five-year bar, 435.406(a)(2). He meets the
    # income test, so the answer before status holds.
    "green_card_2_years": Household({VALID, ADULT, BEFORE_STATUS}, income="1330", facts=GREEN_CARD_2_YEARS),
    "green_card_6_years": Household(_medicaid(ADULT), income="1330", facts=GREEN_CARD),
    # 1396b(v)(5), from October 1, 2026: a refugee is not on the list.
    "refugee": Household({VALID, ADULT, BEFORE_STATUS}, income="1330", facts=FOREIGN),
    # 1396b(v)(4)(A)(ii): the State's option for children sets the bar aside.
    # 3,000 x 12 / 27,320 = 131.8%.
    "child_green_card_2_years": _child_with_parents(_medicaid(CHILD), "3000", facts=GREEN_CARD_2_YEARS),
    # No work, no exemption, February 2027. The work test isn't in this program.
    # 900 x 12 / 15,960 = 67.7%, with the 2026 amount.
    "adult_february_2027": Household(
        _medicaid(ADULT), age=45, income="900", month=("2027-02-01", "2027-02-28")
    ),
    # Barred from the adult group by 435.119(c)(1), so 68% is her highest limit and
    # carries the 5 points: 73%. 21,640 x 0.73 / 12 = 1,316.43 (rounded down).
    "mother_at_73_percent_child_not_covered": _parent(_medicaid(PARENT), "1316.43"),
    # One cent more: above her limit, and below 100% under the tax credit rule. Then
    # 435.603(i) asks for a second method that the program doesn't have. Not determined.
    "mother_one_cent_more_child_not_covered": _parent(set(), "1316.44"),
    # Medicare closes the adult group too: 435.119(b)(3). 1,260 x 12 / 21,640 = 69.9%.
    "father_with_medicare_at_70_percent": _parent(
        _medicaid(PARENT),
        "1260",
        **CHILD_HAS_MEDICAID,
        medicaid_applicant_is_entitled_to_or_enrolled_in_medicare_part_a_or_b=True,
    ),
    # The same income with the adult group open: the 5 points sit on 133%, not on
    # 68%, so he isn't in the parent group but in the adult group.
    "father_without_medicare_at_70_percent": _parent(_medicaid(ADULT), "1260", **CHILD_HAS_MEDICAID),
    # So does enrollment in another mandatory group: 435.119(b)(4). He works and keeps
    # Medicaid under section 1619(b), 435.120.
    "father_in_the_ssi_group_at_70_percent": _parent(
        _medicaid(PARENT),
        "1260",
        **CHILD_HAS_MEDICAID,
        medicaid_applicant_is_eligible_and_enrolled_for_mandatory_medicaid=True,
        person_is_aged_blind_or_disabled=True,
        person_is_in_section_1619_b_status=True,
    ),
    # A married couple with a joint return: both incomes count, 435.603(f)(1), (4).
    # 21,640 x 1.38 / 12 = 2,488.60 = 1,500 + 988.60.
    "couple_two_earners_at_138_percent": Household(
        _medicaid(ADULT), age=50, size=2, income="1500", members=(Member("spouse", 48, "988.60"),)
    ),
    "couple_two_earners_one_cent_more": Household(
        {VALID}, age=50, size=2, income="1500", members=(Member("spouse", 48, "988.61"),)
    ),
    # 22, claimed by the grandmother: 435.603(f)(2)(i), so the household is what
    # (f)(3) says, only he. Her 6,000 doesn't count. 1,000 x 12 / 15,960 = 75.2%.
    "grandson_claimed_by_grandmother": Household(
        _medicaid(ADULT),
        age=22,
        income="1000",
        dependent=True,
        members=(Member("other", 70, "6000"),),
        facts={"medicaid_applicant_is_described_in_paragraph_f_2_i": True},
    ),
    # Medicaid ends at 200% for her: 21,640 x 2 / 12 = 3,606.67 (rounded up). CHIP
    # for pregnancy starts there, 1397ll(d)(2)(B).
    "pregnant_just_under_200_percent": Household(
        _medicaid(PREGNANCY), age=28, size=2, income="3606.66", facts=PREGNANT
    ),
    "pregnant_just_over_200_percent": Household(
        {VALID, CHIP_PREGNANCY}, age=28, size=2, income="3606.67", facts=PREGNANT
    ),
    # Other insurance shuts her out too: 1397ll(d)(2)(C).
    "pregnant_at_231_percent_employer_plan": Household(
        {VALID}, age=28, size=2, income="4166", facts={**PREGNANT, "covered_under_group_health_plan": True}
    ),
    # 21,640 x 2.65 / 12 = 4,778.83. 4,785: 265.3%, no under both readings.
    "pregnant_at_265_3_percent": Household({VALID}, age=28, size=2, income="4785", facts=PREGNANT),
    # 17 and pregnant, two parents, one child expected: four. 7,205 x 12 / 33,000 =
    # 262.0%. Open as a pregnant woman, but in CHIP as a child under 19, to 265%.
    "pregnant_at_17_at_262_percent": Household(
        {VALID, CHIP_CHILD, OPEN},
        age=17,
        size=4,
        members=(Member("parent", 40, "7205"), Member("parent", 41)),
        facts=PREGNANT,
    ),
    # Pregnant, green card for two years: 1396b(v)(4)(A)(i), and only if the State
    # took the option. 3,000 x 12 / 21,640 = 166.4%.
    "pregnant_green_card_2_years": Household(
        _medicaid(PREGNANCY), age=28, size=2, income="3000", facts={**PREGNANT, **GREEN_CARD_2_YEARS}
    ),
    "pregnant_green_card_2_years_no_state_option": Household(
        {VALID, PREGNANCY, BEFORE_STATUS},
        age=28,
        size=2,
        income="3000",
        facts={
            **PREGNANT,
            **GREEN_CARD_2_YEARS,
            "state_elected_plan_amendment_for_lawfully_residing_pregnant_women": False,
            "person_meets_chip_immigration_requirement": False,
        },
    ),
    # 1396b(v)(5)(B)(iv): Compact of Free Association. (iii): Cuban and Haitian entrants.
    "compact_citizen": Household(
        _medicaid(ADULT),
        income="1330",
        facts={**FOREIGN, "individual_lawfully_resides_in_united_states_under_compact_of_free_association": True},
    ),
    "haitian_entrant": Household(
        _medicaid(ADULT), income="1330", facts={**FOREIGN, "alien_has_cuban_and_haitian_entrant_status": True}
    ),
    # 1396b(v)(5)(A) also asks citizens for residence in the United States.
    "citizen_who_lives_abroad": Household(
        {VALID, ADULT, BEFORE_STATUS},
        income="1330",
        facts={"individual_is_resident_of_state_district_of_columbia_or_united_states_territory": False},
    ),
    # 435.120: SSI decides, without an income test here. 435.603(j)(2) takes a person
    # of 66 out of the income rules, so the validity output says no beside the yes.
    "ssi_at_66": Household(
        {BEFORE_STATUS, MEDICAID},
        age=66,
        income="900",
        facts={
            "person_is_aged_blind_or_disabled": True,
            "person_is_receiving_or_deemed_receiving_ssi": True,
            "age_is_condition_of_medicaid_eligibility": True,
        },
    ),
    # 435.150: under 26, no income test. 4,000 x 12 / 15,960 = 300.8%.
    "former_foster_youth_of_24": Household(
        {VALID, BEFORE_STATUS, MEDICAID}, age=24, income="4000", facts=FOSTER_CARE
    ),
    "former_foster_youth_of_26": Household({VALID}, age=26, income="4000", facts=FOSTER_CARE),
    # Enrolled already, uneven income: 3,000 this month (225.6%), 20,000 this year
    # (125.3%). 435.603(h)(2) lets the State choose.
    "enrolled_state_counts_the_year": Household(
        _medicaid(ADULT), income="3000", year_income="20000", facts={**ENROLLED, **YEARLY}
    ),
    "enrolled_state_counts_the_month": Household(
        {VALID}, income="3000", year_income="20000", facts={**ENROLLED, **MONTHLY}
    ),
    # A child of 8 whose mother is pregnant with one child. 435.603(b) lets the State
    # count the mother as one: three, 3,500 x 12 / 27,320 = 153.7%, CHIP. Or as
    # herself and the expected child: four, 127.3%, Medicaid.
    "mother_pregnant_counts_as_one": _child_with_parents({VALID, CHIP_CHILD}, "3500"),
    "mother_pregnant_counts_with_the_expected_child": _child_with_parents(
        _medicaid(CHILD), "3500", size=4, facts=OTHER_PREGNANT_MEMBER_AS_EXPECTED
    ),
    # 1397jj(b)(2)(B): the family can have State employee insurance.
    "child_of_a_state_employee": _child_with_parents(
        {VALID}, "4553", facts={"paragraph_2_displaces_targeted_low_income_child_definition": True}
    ),
    # Nobody's limit is open to an adult of 66 without SSI. 1,500 x 12 / 15,960 = 112.8%.
    "adult_of_66": Household({VALID}, age=66, income="1500"),
}
# Every age group of children has the same limits in Colorado, and 19 ends both programs
# for children: 435.118(a), 1397jj(c)(1). A dependent of 19 has the adult limit of 138%.
for _age in (0, 1, 5, 6, 18):
    HOUSEHOLDS[f"age_{_age}_at_147_percent"] = _child_with_parents(_medicaid(CHILD), "3346.70", age=_age)
HOUSEHOLDS["age_19_at_147_percent"] = _child_with_parents({VALID}, "3346.70", age=19, dependent=True)

# One wrong or missing fact each. An invalid case has no income share, and the
# pipeline then gives 0, which is under every limit. So nothing may hold, for people
# far above every limit and for people who would qualify.
WRONG = {
    "poverty_amount_differs_from_the_table": {"authoritative_fpl_lookup_annual_guideline_amount": Decimal(15650)},
    "poverty_amount_is_zero": {
        "annual_federal_poverty_level_for_applicable_family_size": Decimal(0),
        "authoritative_fpl_lookup_annual_guideline_amount": Decimal(0),
    },
    "poverty_amount_is_negative": {
        "annual_federal_poverty_level_for_applicable_family_size": Decimal(-15960),
        "authoritative_fpl_lookup_annual_guideline_amount": Decimal(-15960),
    },
    "family_size_is_zero": {"applicable_family_size": 0, "authoritative_fpl_lookup_family_size": 0},
    "family_size_differs_from_the_table": {"authoritative_fpl_lookup_family_size": 7},
    "poverty_amount_not_attested": {
        "applicable_family_size_fpl_year_region_and_budget_correspondence_attested": False
    },
    "family_size_not_complete": {"medicaid_paragraph_b_family_size_computation_is_complete": False},
    "state_choice_on_pregnant_members_not_known": {
        "medicaid_paragraph_b_family_size_state_elections_are_known": False
    },
    "no_choice_on_pregnant_members": {
        "medicaid_state_elects_count_other_pregnant_household_member_as_one": False
    },
    "two_choices_on_pregnant_members": {
        "medicaid_state_elects_count_other_pregnant_household_member_as_two": True
    },
    "highest_limit_not_settled": {"highest_applicable_magi_standard_selection_complete_and_unadjusted": False},
    "household_not_complete": {"medicaid_household_relation_candidates_are_complete_and_unique": False},
    "age_choice_not_known": {"medicaid_household_age_state_election_is_known": False},
    "applying_and_enrolled": {"individual_is_current_medicaid_beneficiary": True},
    "enrolled_without_a_state_choice": ENROLLED,
    "enrolled_with_two_state_choices": {**ENROLLED, **YEARLY, **MONTHLY},
    "exception_not_settled": {"medicaid_paragraph_c_exception_classification_is_resolved": False},
}
WRONG_ROWS = {
    "income_not_complete": {"self_row": {"household_row_magi_based_income_streams_are_complete": False}},
    "ages_differ": {"self_row": {"household_row_applicant_age": 31, "household_row_candidate_age": 31}},
    "no_household_rows": {"rows": "none"},
    "applicant_twice": {"rows": "applicant twice"},
}
PEOPLE = {
    "child": lambda income: _child_with_parents(set(), income),
    "pregnant": lambda income: Household(set(), age=28, size=2, income=income, facts=PREGNANT),
    "parent": lambda income: _parent(set(), income),
    "adult": lambda income: Household(set(), income=income),
}
INCOMES = {"low": "700", "high": "14000"}


def _spec() -> dict:
    return yaml.safe_load(SPEC.read_text())


def _joins() -> dict[str, dict]:
    return {item["name"]: item for item in _spec()["transformations"]}


def _module(target: str) -> Path:
    jurisdiction, path = target.split("#")[0].split(":", 1)
    return ROOT / jurisdiction / f"{path}.yaml"


def _modules_in_scope() -> set[str]:
    scope = _spec()["scope"]
    todo = [f"us:{path}" for path in scope["federal"]] + [f"us-co:{path}" for path in scope["state"]]
    seen: set[str] = set()
    while todo:
        target = todo.pop().split("#")[0]
        if target not in seen:
            seen.add(target)
            todo += (yaml.safe_load(_module(target).read_text()) or {}).get("imports") or []
    return seen


def test_every_eligibility_output_is_marked_incomplete() -> None:
    spec = _spec()
    assert spec["outputs"] == OUTPUTS
    # Only the validity output is a finished answer.
    assert spec["acknowledged_incomplete"] == [name for name in OUTPUTS if name != VALID]


def test_the_work_test_is_not_in_the_program() -> None:
    modules = _modules_in_scope()
    left_out = {"us:statutes/42/1396a/a/10", "us:statutes/42/1396a/xx"}
    left_out |= {f"us:regulations/42-cfr/435/{number}" for number in range(550, 564)}
    assert not modules & left_out
    assert "community_engagement" not in SPEC.read_text()


def test_every_join_starts_with_the_status_rule() -> None:
    # 42 USC 1396b(v)(5) applies from October 1, 2026.
    assert {str(item["effective_from"]) for item in _spec()["transformations"]} == {"2026-10-01"}


def test_no_join_answers_a_state_choice() -> None:
    joins = _joins()
    assert not set(CHOICES) & set(joins)


def test_the_join_replaces_no_rule_of_a_module() -> None:
    # The engine and the composer would take the program's rule instead of the law's.
    rules = {
        rule["name"]: target
        for target in _modules_in_scope()
        for rule in (yaml.safe_load(_module(target).read_text()) or {}).get("rules") or []
    }
    assert not set(_joins()) & set(rules)


def test_colorado_limits_leave_room_for_one_shared_income_share() -> None:
    """One income share, less 5 points or not, feeds all Medicaid groups.

    That is right only while no two of the limits differ by 5 points or less: else a
    person could pass a lower limit with the 5 points of the highest.
    """
    path = _module("us-co:policies/cms/colorado-medicaid-chip-bhp-eligibility-levels")
    limits = {
        rule["name"]: Decimal(str(rule["versions"][-1]["formula"]).strip())
        for rule in yaml.safe_load(path.read_text())["rules"]
        if rule["kind"] == "parameter"
    }
    medicaid = sorted({value for name, value in limits.items() if "_medicaid_" in name})
    assert medicaid == [Decimal("0.68"), Decimal("1.33"), Decimal("1.42"), Decimal("1.95")]
    assert all(high - low > Decimal("0.05") for low, high in zip(medicaid, medicaid[1:]))
    # 435.119 has its own 133%, which the pipeline compares with the highest limit.
    adult = {rule["name"]: rule for rule in yaml.safe_load(_module("us:regulations/42-cfr/435/119").read_text())["rules"]}
    federal = adult["adult_group_income_limit_fpl_ratio"]["versions"][-1]["formula"]
    assert limits["colorado_adult_medicaid_expansion_fpl_limit"] == Decimal(str(federal).strip())


@dataclass(frozen=True)
class Program:
    binary: Path
    artifact: Path
    inputs: dict[str, list[str]]  # short name -> its names in a request
    outputs: dict[str, str]  # short name -> id


def _program(binary: Path, artifact: Path) -> Program:
    compiled = json.loads(artifact.read_text())["program"]
    ids = {rule["name"]: rule.get("id", rule["name"]) for rule in compiled["derived"] if rule["name"] in OUTPUTS}
    return Program(binary, artifact, _request_names(_facts_read(compiled)), ids)


@pytest.fixture(scope="module")
def program(tmp_path_factory: pytest.TempPathFactory) -> Program:
    try:
        import axiom_compose as compose
    except ImportError:
        _missing("axiom_compose is not importable")
    binary = _engine_binary()
    if binary is None:
        _missing("no axiom-rules-engine binary (set AXIOM_RULES_ENGINE_BIN)")
    folder = tmp_path_factory.mktemp("co-medicaid")
    artifact = folder / "co-medicaid.compiled.json"
    builder.build_program(
        ROOT,
        next(item for item in builder.discover_specs(ROOT) if ROOT / item.spec_path == SPEC),
        folder / "co-medicaid.rulespec.yaml",
        artifact,
        compose.load_corpus_from_roots([ROOT]),
        str(binary),
        join.load_series(ROOT),
    )
    return _program(binary, artifact)


def _facts_read(compiled: dict) -> set[str]:
    """The inputs that the outputs can reach, by short name."""
    rules = {rule["name"]: rule for rule in compiled["derived"]}
    inputs: set[str] = set()
    seen: set[str] = set()
    todo = list(OUTPUTS)

    def walk(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            if node.get("kind") in ("input", "input_or_else"):
                inputs.add(node["name"].rpartition("#input.")[2])
            elif node.get("kind") == "derived":
                todo.append(node["name"].rpartition("#")[2])
            for item in node.values():
                walk(item)

    # Relations carry their conditions apart from the rules that use them.
    walk(compiled.get("relations"))
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            walk(rules[name])
    return inputs


def _request_names(facts: set[str]) -> dict[str, list[str]]:
    """A request names a fact by a module that reads it. Give it under every one."""
    names: dict[str, list[str]] = {fact: [] for fact in sorted(facts)}
    for target in sorted(_modules_in_scope()):
        words = set()
        for rule in (yaml.safe_load(_module(target).read_text()) or {}).get("rules") or []:
            for version in rule.get("versions") or []:
                words |= set(re.findall(r"[a-z][a-z0-9_]*", str(version.get("formula", ""))))
        for fact in facts & words:
            names[fact].append(f"{target}#input.{fact}")
    assert all(names.values()), [fact for fact, found in names.items() if not found]
    return names


def test_every_fact_is_listed(program) -> None:
    """What the caller types in: the lists above, no more and no less.

    So no choice of the State has a hidden answer.
    """
    assert set(program.inputs) == set(FACTS) | set(ROW_FACTS)


def _value(value: object) -> dict:
    if isinstance(value, bool):
        return {"kind": "bool", "value": value}
    if isinstance(value, int):
        return {"kind": "integer", "value": value}
    return {"kind": "decimal", "value": str(value)}


def _rows(case: Household, facts: dict) -> list[dict]:
    age, dependent = case.age, facts["medicaid_applicant_expects_to_be_claimed_as_tax_dependent"]
    other_taxpayer = facts["medicaid_applicant_is_described_in_paragraph_f_2_i"]
    same = {
        "household_row_applicant_age": age,
        "household_row_applicant_expects_to_file_federal_tax_return": not dependent,
        "household_row_applicant_expects_to_be_claimed_as_tax_dependent": dependent,
        "household_row_applicant_is_described_in_paragraph_f_2_i": other_taxpayer,
        "household_row_candidate_is_in_household_of_taxpayer_claiming_applicant": dependent,
    }
    year = Decimal(case.year_income) if case.year_income else Decimal(case.income) * 12
    rows = [
        {
            **ROW_FACTS,
            **same,
            "household_row_candidate_age": age,
            "household_row_candidate_is_the_applicant": True,
            "household_row_candidate_is_described_in_paragraph_f_2_i": other_taxpayer,
            "household_row_candidate_is_in_household_of_natural_adopted_or_step_parent": age < 19,
            "household_row_candidate_expected_required_to_file_return_under_6012_a_1": age >= 19,
            "household_row_current_month_magi_based_income": Decimal(case.income),
            "household_row_projected_annual_magi_based_income": year,
            **case.self_row,
        }
    ]
    for member in case.members:
        child = member.relation == "child"
        rows.append(
            {
                **ROW_FACTS,
                **same,
                "household_row_candidate_age": member.age,
                "household_row_candidate_is_applicants_spouse": member.relation == "spouse",
                "household_row_candidate_is_applicants_child": child,
                "household_row_candidate_is_applicants_parent": member.relation == "parent",
                "household_row_applicant_expects_to_claim_candidate_as_tax_dependent": child,
                "household_row_taxpayer_can_reasonably_establish_candidate_as_tax_dependent": child,
                "household_row_candidate_is_in_household_of_natural_adopted_or_step_parent": child,
                "household_row_candidate_expected_required_to_file_return_under_6012_a_1": not child,
                "household_row_current_month_magi_based_income": Decimal(member.income),
                "household_row_projected_annual_magi_based_income": Decimal(member.income) * 12,
                **member.facts,
            }
        )
    if case.rows == "applicant twice":
        rows.append(dict(rows[0]))
    return [] if case.rows == "none" else rows


def _facts(case: Household) -> dict:
    dependent = case.age < 19 if case.dependent is None else case.dependent
    month = Decimal(case.income) + sum(Decimal(member.income) for member in case.members)
    year = Decimal(case.year_income) if case.year_income else month * 12
    amount = POVERTY[case.size]
    facts = {
        **FACTS,
        "medicaid_applicant_age": case.age,
        "applicable_family_size": case.size,
        "authoritative_fpl_lookup_family_size": case.size,
        "annual_federal_poverty_level_for_applicable_family_size": Decimal(amount),
        "authoritative_fpl_lookup_annual_guideline_amount": Decimal(amount),
        # The tax credit rule, 26 CFR 1.36B-1(e), gives the same income in these cases.
        "medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio": round(year / amount, 6),
        "medicaid_applicant_expects_to_file_federal_tax_return": not dependent,
        "medicaid_applicant_expects_to_be_claimed_as_tax_dependent": dependent,
        **case.facts,
    }
    assert set(facts) == set(FACTS), sorted(set(facts) - set(FACTS))
    return facts


def _ask(program: Program, cases: dict[str, Household], drop: str | None = None) -> subprocess.CompletedProcess:
    """One request for all cases: each has an applicant and rows of its own."""
    interval = {"start": "2026-01-01", "end": "2027-12-31"}
    inputs, relations, queries = [], [], []
    for key, case in cases.items():
        facts = _facts(case)
        people = {key: facts, **{f"{key}/{i}": row for i, row in enumerate(_rows(case, facts))}}
        for entity, known in people.items():
            inputs += [
                {
                    "name": full,
                    "entity": "Person",
                    "entity_id": entity,
                    "interval": interval,
                    "value": _value(value),
                }
                for name, value in known.items()
                for full in program.inputs[name]
                if name != drop
            ]
            if entity != key:
                relations.append({"name": ROWS, "tuple": [entity, key], "interval": interval})
        period = {"period_kind": "month", "start": case.month[0], "end": case.month[1]}
        queries.append({"entity_id": key, "period": period, "outputs": [program.outputs[name] for name in OUTPUTS]})
    request = {"mode": "explain", "dataset": {"inputs": inputs, "relations": relations}, "queries": queries}
    return subprocess.run(
        [str(program.binary), "run-compiled", "--artifact", str(program.artifact)],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        timeout=600,
    )


def _answers(program: Program, cases: dict[str, Household]) -> dict[str, set[str]]:
    """The outputs that hold, for each case."""
    ran = _ask(program, cases)
    if ran.returncode != 0:
        pytest.fail(f"the engine gave no answer: {ran.stderr or ran.stdout}")
    names = {full: name for name, full in program.outputs.items()}
    answers = {}
    for result in json.loads(ran.stdout)["results"]:
        outcomes = {names[full]: output["outcome"] for full, output in result["outputs"].items()}
        assert set(outcomes) == set(OUTPUTS)
        assert set(outcomes.values()) <= {"holds", "not_holds"}, outcomes
        answers[result["entity_id"]] = {name for name, outcome in outcomes.items() if outcome == "holds"}
    assert set(answers) == set(cases)
    return answers


def _holds(program: Program, case: Household) -> set[str]:
    return _answers(program, {"case": case})["case"]


@pytest.mark.parametrize("case", HOUSEHOLDS.values(), ids=HOUSEHOLDS)
def test_household_gets_the_answer_the_law_gives(program, case: Household) -> None:
    assert _holds(program, case) == case.holds


def _invalid_cases(case: Household) -> dict[str, Household]:
    cases = {name: _with(case, facts=facts) for name, facts in WRONG.items()}
    return {**cases, **{name: _with(case, **change) for name, change in WRONG_ROWS.items()}}


@pytest.mark.parametrize("income", INCOMES.values(), ids=INCOMES)
@pytest.mark.parametrize("person", PEOPLE.values(), ids=PEOPLE)
def test_an_invalid_input_never_passes_a_limit(program, person, income: str) -> None:
    """The same people are valid without the wrong fact, so it is the fact that decides."""
    assert VALID in _holds(program, person(income))
    cases = _invalid_cases(person(income))
    assert _answers(program, cases) == dict.fromkeys(cases, set())


def _with(case: Household, facts: dict | None = None, **change: object) -> Household:
    known = {name: getattr(case, name) for name in case.__dataclass_fields__}
    return Household(**{**known, **change, "facts": {**case.facts, **(facts or {})}})


def test_income_under_the_tax_credit_rule_is_needed_above_the_highest_limit(program) -> None:
    # 435.603(i). 27,320 x 5 / 12 = 11,383.33: without that income the case is not
    # determined, and no limit is passed. The same for a child at 200%.
    unknown = {"medicaid_paragraph_i_alternative_income_facts_are_resolved": False}
    assert _holds(program, _child_with_parents(set(), "11383", facts=unknown)) == set()
    assert _holds(program, _child_with_parents(set(), "4553", facts=unknown)) == set()


def test_an_impossible_age_opens_no_group(program) -> None:
    # 435.150 asks for foster care at 18, so nobody under 18 can meet it.
    assert _holds(program, Household(set(), age=-1, income="0", facts=FOSTER_CARE)) == set()
    # 17, a parent earns 6,000: 6,000 x 12 / 21,640 = 332.7%, above every limit.
    young = Household(set(), age=17, size=2, members=(Member("parent", 40, "6000"),), facts=FOSTER_CARE)
    assert _holds(program, young) == {VALID}


@pytest.mark.parametrize(
    "name",
    [
        "medicaid_state_elects_count_other_pregnant_household_member_as_one",
        "medicaid_state_elects_count_other_pregnant_household_member_as_two",
        "medicaid_state_elects_count_other_pregnant_household_member_as_self_plus_expected_children",
        "medicaid_state_plan_elects_full_time_student_age_21",
        "medicaid_agency_elects_paragraph_h_3_future_change_method",
    ],
)
def test_a_choice_that_every_case_reads_has_no_default(program, name: str) -> None:
    ran = _ask(program, {"case": _child_with_parents(set(), "4553")}, drop=name)
    assert ran.returncode != 0
    assert name in ran.stderr + ran.stdout


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="the engine drops the start date of a rule with one version, so September gets October's rules",
)
def test_a_refugee_still_gets_medicaid_in_september_2026(program) -> None:
    # 42 USC 1396b(v)(5) applies "beginning on October 1, 2026".
    september = _with(HOUSEHOLDS["refugee"], month=("2026-09-01", "2026-09-30"))
    assert _holds(program, september) == _medicaid(ADULT)
