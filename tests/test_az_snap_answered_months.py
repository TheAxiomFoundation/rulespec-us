"""Arizona SNAP: the program keeps its answers for the months that it has now.

A module can be replaced by one with a later start date. The amounts of today
stay right, and the program silently stops answering for the earlier months.
Here each household of ``test_az_snap_household_contract.AGREES`` is asked for
each month of ``MONTHS``, and an answer that is missing fails.

Only an answer is asked for, not an amount: the law of another month can give
another amount. The months are the ones that the program answered on 24 December
2026 with the artifact engine that ``.axiom/workflow-toolchain.toml`` pins.
Another engine can answer for fewer months.

A lost month is right only when the earlier answers were wrong. Then the change
that loses it, or a change before it, adds the month to ``LOST_MONTHS`` with
the reviewed reason. A month on that list that the program answers again fails
too, so the list stays true.
"""

from __future__ import annotations

import calendar
import dataclasses

import pytest
from test_az_snap_household_contract import AGREES, _answer
from test_az_snap_medical_deduction_wiring import compiled  # noqa: F401  (fixture)

MONTHS = [f"2025-{month:02d}" for month in (10, 11, 12)] + [f"2026-{month:02d}" for month in range(1, 13)]

# Month -> the reviewed record that says why the earlier answers were wrong.
LOST_MONTHS: dict[str, str] = {}


def _missing_answers(compiled, month: str) -> list[str]:  # noqa: F811
    year, number = map(int, month.split("-"))
    span = (f"{month}-01", f"{month}-{calendar.monthrange(year, number)[1]:02d}")
    missing = []
    for name, case in AGREES.items():
        try:
            _answer(compiled, dataclasses.replace(case, month=span))
        except pytest.fail.Exception as failed:
            missing.append(f"{name}: {str(failed)[:200]}")
    return missing


@pytest.mark.parametrize("month", MONTHS)
def test_the_month_still_has_an_answer(compiled, month: str) -> None:  # noqa: F811
    missing = _missing_answers(compiled, month)
    if month in LOST_MONTHS:
        assert missing, f"{month} has all its answers again: remove it from LOST_MONTHS"
        return
    assert not missing, f"{month} lost {len(missing)} of {len(AGREES)} answers:\n" + "\n".join(missing)


def test_each_lost_month_has_a_reason() -> None:
    assert set(LOST_MONTHS) <= set(MONTHS)
    assert all(reason.strip() for reason in LOST_MONTHS.values())
