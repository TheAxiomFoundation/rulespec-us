"""Guard the report against claiming agreement on different cases."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from pr_oracle_validation import compare_reports


def report(first: bool, second: bool) -> dict:
    return {
        "engines": {"versions": {"policyengine_us": "1.767.3"}},
        "cases": [
            {
                "case_id": case_id,
                "concept": "exception",
                "period": "2026-07",
                "inputs": {"age": age},
                "policyengine": True,
                "matched": matched,
            }
            for case_id, age, matched in (("older", 65, first), ("younger", 64, second))
        ],
    }


def test_equal_match_counts_still_show_new_disagreement():
    result = compare_reports(report(True, False), report(False, True))
    assert result["status"] == "regressed"
    assert result["base_matches"] == result["candidate_matches"] == 1
    assert result["new_disagreements"] == result["resolved_disagreements"] == 1


def test_changed_input_is_excluded_from_paired_counts():
    base = report(True, True)
    candidate = report(False, True)
    candidate["cases"][0]["inputs"]["age"] = 66
    result = compare_reports(base, candidate)
    assert result["status"] == "coverage_changed"
    assert result["paired"] == 1
    assert result["new_disagreements"] == 0
    assert result["changed_inputs"] == [("exception", "older")]


def test_oracle_drift_refuses_comparison():
    base = report(True, True)
    candidate = report(True, True)
    candidate["cases"][0]["policyengine"] = False
    with pytest.raises(ValueError, match="Oracle returned different values"):
        compare_reports(base, candidate)
