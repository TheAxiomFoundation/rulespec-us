"""Tests for tools/policyengine_runtime_bump.py (no network)."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS = REPO_ROOT / "tools"
PIN = REPO_ROOT / ".axiom" / "policyengine-runtime.toml"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bump = _load("policyengine_runtime_bump", TOOLS / "policyengine_runtime_bump.py")
pin_test = _load(
    "test_policyengine_runtime_pin",
    Path(__file__).with_name("test_policyengine_runtime_pin.py"),
)

A = "a" * 40
B = "b" * 40
C = "c" * 40
CANDIDATE = {
    "policyengine_us": "2.95.0",
    "policyengine_core": "3.34.4",
    "git_commit": B,
}


def pyproject(version: str) -> str:
    return f'[project]\nname = "policyengine-us"\nversion = "{version}"\n'


def run(outputs, **coverage):
    return {
        "schema": bump.ORACLE_RUN_SCHEMA,
        "runtime": {
            "git_commit": A,
            "policyengine_us": "2.94.7",
            "policyengine_core": "3.34.2",
        },
        "coverage": {
            "comparable": len(outputs),
            "setup_errors": 0,
            "adapter_errors": 0,
            **coverage,
        },
        "outputs": outputs,
    }


def out(legal_id, value, verdict="match", expected=298, test="t1", period="2026-01"):
    return {
        "legal_id": legal_id,
        "test": test,
        "period": period,
        "expected": expected,
        "policyengine": value,
        "verdict": verdict,
    }


X = "us:policies/usda/snap/fy-2026-cola/maximum-allotments#snap_maximum_allotment_table"
Y = "us:statutes/7/2014/e/2/B#snap_earned_income_deduction_rate"


def test_release_commit_picks_the_bump_commit_with_the_version():
    commits = [
        {"sha": C, "message": "Update PolicyEngine US"},
        {"sha": B, "message": "Update PolicyEngine US"},
        {"sha": A, "message": "Add something (#1)"},
    ]
    versions = {C: "2.95.1", B: "2.95.0", A: "2.95.0"}
    assert (
        bump.release_commit(commits, "2.95.0", lambda sha: pyproject(versions[sha]))
        == B
    )


def test_release_commit_refuses_none_or_two():
    commits = [
        {"sha": B, "message": "Update PolicyEngine US"},
        {"sha": C, "message": "Update PolicyEngine US"},
    ]
    with pytest.raises(bump.BumpError, match="found 0"):
        bump.release_commit(commits, "9.9.9", lambda sha: pyproject("2.95.0"))
    with pytest.raises(bump.BumpError, match="found 2"):
        bump.release_commit(commits, "2.95.0", lambda sha: pyproject("2.95.0"))


def test_release_commit_refuses_a_malformed_sha():
    with pytest.raises(bump.BumpError, match="malformed"):
        bump.release_commit(
            [{"sha": "B" * 40, "message": "Update PolicyEngine US"}],
            "1.0.0",
            lambda s: "",
        )


def test_locked_core_version_needs_exactly_one():
    lock = '[[package]]\nname = "policyengine-core"\nversion = "3.34.2"\n'
    assert bump.locked_core_version(lock) == "3.34.2"
    with pytest.raises(bump.BumpError):
        bump.locked_core_version(
            lock + '[[package]]\nname = "policyengine-core"\nversion = "3.33.1"\n'
        )


def test_rendered_pin_has_the_admitted_shape_and_round_trips():
    text = bump.render_pin(CANDIDATE)
    assert pin_test.pin_problems(text.encode()) == []
    assert bump.read_pin(text) == B
    assert "version is 2.95.0" in text and "policyengine-core 3.34.4" in text


def test_committed_pin_is_what_the_tool_renders():
    # The weekly bump commits only the pin file, so read the version pair from
    # the pin's own comment instead of naming a release here.
    text = PIN.read_text()
    commit = bump.read_pin(text)
    named = re.search(
        r"version\s+is\s+(\d+\.\d+\.\d+)\s+\(uv\.lock:\s+policyengine-core\s+"
        r"(\d+\.\d+\.\d+)\)",
        text.replace("#", " "),
    )
    assert named, text
    assert text == bump.render_pin(
        {
            "git_commit": commit,
            "policyengine_us": named.group(1),
            "policyengine_core": named.group(2),
        }
    )


@pytest.mark.parametrize(
    "field,value",
    [("git_commit", "B" * 40), ("policyengine_us", "2.95"), ("policyengine_core", "x")],
)
def test_render_pin_refuses_malformed_candidates(field, value):
    with pytest.raises(bump.BumpError):
        bump.render_pin({**CANDIDATE, field: value})


def test_compare_lists_moved_value_new_mismatch_added_and_removed():
    current = run([out(X, 298), out(Y, 0.2), out(X, 546, test="t2")])
    candidate = run([out(X, 300, "mismatch"), out(Y, 0.2), out(X, 546, test="t3")])
    diff = bump.compare(current, candidate)
    assert [d["after"]["policyengine"] for d in diff["changed"]] == [300]
    assert [d["test"] for d in diff["added"]] == ["t3"]
    assert [d["test"] for d in diff["removed"]] == ["t2"]
    assert diff["compared"] == 2
    body = bump.render_body(current, candidate, diff)
    assert (
        "| changed | " + X + " | t1 | 2026-01 | 298 | 298 | 300 | match | mismatch |"
        in body
    )
    assert "| added |" in body and "| removed |" in body


def test_compare_lists_a_verdict_change_with_equal_value():
    diff = bump.compare(run([out(Y, 0.2)]), run([out(Y, 0.2, "mismatch")]))
    assert len(diff["changed"]) == 1


def test_identical_runs_list_nothing():
    diff = bump.compare(run([out(Y, 0.2)]), run([out(Y, 0.2)]))
    assert diff["changed"] == diff["added"] == diff["removed"] == []
    assert "|---|" not in bump.render_body(run([]), run([]), diff)


@pytest.mark.parametrize(
    "coverage", [{"setup_errors": 1}, {"adapter_errors": 2}, {"comparable": 0}]
)
def test_blocked_candidate_is_not_proposed(coverage):
    with pytest.raises(bump.BumpError):
        bump.compare(run([out(Y, 0.2)]), run([out(Y, 0.2)], **coverage))
    with pytest.raises(bump.BumpError):
        bump.compare(run([out(Y, 0.2)], **coverage), run([out(Y, 0.2)]))


def test_wrong_schema_and_repeated_outputs_are_refused():
    with pytest.raises(bump.BumpError, match="schema"):
        bump.compare({**run([out(Y, 0.2)]), "schema": "x"}, run([out(Y, 0.2)]))
    with pytest.raises(bump.BumpError, match="repeats"):
        bump.compare(run([out(Y, 0.2), out(Y, 0.3)]), run([out(Y, 0.2)]))


def test_report_command_exits_3_when_blocked(tmp_path):
    (tmp_path / "c.json").write_text(json.dumps(run([out(Y, 0.2)])))
    (tmp_path / "n.json").write_text(json.dumps(run([out(Y, 0.2)], setup_errors=1)))
    code = bump.main(
        [
            "report",
            str(tmp_path / "c.json"),
            str(tmp_path / "n.json"),
            "--body",
            str(tmp_path / "b.md"),
        ]
    )
    assert code == 3 and not (tmp_path / "b.md").exists()


def test_pin_command_rewrites_only_an_admitted_pin(tmp_path):
    (tmp_path / "cand.json").write_text(json.dumps(CANDIDATE))
    pin = tmp_path / "pin.toml"
    pin.write_text(PIN.read_text())
    assert bump.main(["pin", str(tmp_path / "cand.json"), str(pin)]) == 0
    assert bump.read_pin(pin.read_text()) == B
    pin.write_text("[other]\n")
    assert bump.main(["pin", str(tmp_path / "cand.json"), str(pin)]) == 3


def test_a_small_value_move_with_the_same_verdict_is_listed():
    # A move inside the oracle's match tolerance still changes what PE says.
    diff = bump.compare(run([out(X, 298)]), run([out(X, 298.5)]))
    assert [d["after"]["policyengine"] for d in diff["changed"]] == [298.5]


def test_read_pin_refuses_another_schema():
    text = PIN.read_text().replace("pin/v1", "pin/v2")
    with pytest.raises(bump.BumpError, match="admitted shape"):
        bump.read_pin(text)
