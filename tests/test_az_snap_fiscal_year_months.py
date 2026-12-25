"""Arizona SNAP: every month of fiscal year 2026 keeps its answers.

A module can be replaced by one with a later start date. The household contract
asks only for the months that its cases name, mostly February. The other months
can break in two ways:

* A parameter with a later start has no value for the earlier month, and the
  program gives no answer.
* A derived rule with one version has no start date in the compiled program of
  the artifact engine that ``.axiom/workflow-toolchain.toml`` pins. Its new
  formula then also answers the earlier month. The contract finds this too,
  where the formula moves an answer of its own months.

So each household of ``test_az_snap_household_contract.AGREES`` is computed for
each month from October 2025 to September 2026, and must get the amount that
the contract states. The published amounts and the rules that these households
need are the same in all twelve months, with one exception, ``UNTIL``. The
regular amounts are the expected ones for November 2025 too.

A change can be right, when the earlier answers were wrong. Then the change
adds the household to ``DEPARTURES`` under each month, with the reviewed
reason. The list must be exact: a household on it that gets the contract's
answer again fails too.
"""

from __future__ import annotations

import calendar
import dataclasses
from decimal import Decimal

import pytest
from test_az_snap_household_contract import AGREES, _answer
from test_az_snap_medical_deduction_wiring import compiled  # noqa: F401  (fixture)

MONTHS = [f"2025-{month:02d}" for month in (10, 11, 12)] + [f"2026-{month:02d}" for month in range(1, 10)]

# The last month in which the law gives the household the contract's answer. The
# expanded limit is 200 percent from March 2026 (known difference D3).
UNTIL = {"expanded_categorical_february_over_the_limit": "2026-02"}

# Month -> household -> the reviewed record that says why the answer changed.
DEPARTURES: dict[str, dict[str, str]] = {}


def _departures(compiled, month: str) -> dict[str, str]:  # noqa: F811
    year, number = map(int, month.split("-"))
    span = (f"{month}-01", f"{month}-{calendar.monthrange(year, number)[1]:02d}")
    found = {}
    for name, case in AGREES.items():
        if month > UNTIL.get(name, month):
            continue
        try:
            eligible, benefit = _answer(compiled, dataclasses.replace(case, month=span))
        except pytest.fail.Exception as failed:
            found[name] = str(failed)[:200]
            continue
        if (eligible, benefit) != (case.eligible, Decimal(case.benefit)):
            found[name] = f"eligible {eligible}, {benefit}; the contract says eligible {case.eligible}, {case.benefit}"
    return found


@pytest.mark.parametrize("month", MONTHS)
def test_each_month_gives_the_contracts_answer(compiled, month: str) -> None:  # noqa: F811
    found = _departures(compiled, month)
    listed = DEPARTURES.get(month, {})
    new = [f"{name}: {found[name]}" for name in found if name not in listed]
    assert not new, f"{month}: {len(new)} of {len(AGREES)} households changed or lost their answer:\n" + "\n".join(new)
    gone = sorted(set(listed) - set(found))
    assert not gone, f"{month}: remove from DEPARTURES, the contract's answer is back: {gone}"


def test_each_departure_names_a_household_and_a_reason() -> None:
    assert set(DEPARTURES) <= set(MONTHS)
    for listed in DEPARTURES.values():
        assert set(listed) <= set(AGREES)
        assert all(reason.strip() for reason in listed.values())


def test_the_exception_names_a_household() -> None:
    assert set(UNTIL) <= set(AGREES)
