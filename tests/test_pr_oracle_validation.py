"""Guard the report against claiming agreement on different cases."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from pr_oracle_validation import compare_reports, suite_sources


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


def test_changed_inputs_cannot_mask_a_regression():
    base = report(True, True)
    candidate = report(False, True)
    candidate["cases"][1]["inputs"]["age"] = 63
    result = compare_reports(base, candidate)
    assert result["status"] == "regressed"
    assert result["blockers"] == ["unexplained_regression", "changed_inputs"]
    assert result["unexplained_new_disagreements"] == [
        {"concept": "exception", "case_id": "older"}
    ]


def test_even_an_empty_candidate_fails_for_lost_coverage():
    base = report(True, True)
    candidate = {**base, "cases": []}
    result = compare_reports(base, candidate)
    assert result["blockers"] == ["missing_pairs"]
    assert result["missing_pairs"] == [("exception", "older"), ("exception", "younger")]


@pytest.mark.parametrize("disposition", ["explained_residual", "axiom_encoding_gap"])
def test_disposition_applies_only_to_its_case_and_output(disposition):
    base = report(True, True)
    candidate = report(False, False)
    candidate["mismatches"] = [
        {
            "concept": "exception",
            "case_id": "older",
            "disposition": {"id": "reviewed", "disposition": disposition},
        }
    ]
    result = compare_reports(base, candidate)
    assert result["new_disagreements"] == 2
    assert result["dispositioned_new_disagreements"] == [
        {"concept": "exception", "case_id": "older", "disposition": "reviewed"}
    ]
    assert result["unexplained_new_disagreements"] == [
        {"concept": "exception", "case_id": "younger"}
    ]
    assert result["blockers"] == ["unexplained_regression"]


def test_suite_scope_follows_transitive_imports_and_companion_fixtures(
    tmp_path, monkeypatch
):
    files = {
        "us/regulations/root.yaml": "imports: [us:regulations/middle]",
        "us/regulations/middle.yaml": "imports: [us-vt:policies/leaf#part]",
        "us-vt/policies/leaf.yaml": """
module:
  source_verification:
    corpus_citation_paths: [legacy]
""",
    }
    monkeypatch.setattr(
        "pr_oracle_validation.read_at", lambda _repo, _revision, path: files.get(path)
    )
    paths, legacy = suite_sources(tmp_path, "candidate", ["us/regulations/root.yaml"])
    assert paths == set(files) | {
        name.removesuffix(".yaml") + ".test.yaml" for name in files
    }
    assert legacy
