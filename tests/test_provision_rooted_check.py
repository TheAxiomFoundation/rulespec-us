"""The ratchet for rules that have no provision as their home (#1153)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "provision_rooted_check", ROOT / "tools" / "provision_rooted_check.py"
)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

COMPOSITION = """format: rulespec/v1
module:
  kind: composition
  summary: Joins two modules.
imports:
  - us:regulations/1
rules:
  - name: joined_total
    kind: derived
    dtype: Money
    versions:
      - effective_from: '2026-01-01'
        formula: a + b
  - name: fixed_rate
    kind: parameter
    dtype: Rate
"""

PROVISION = COMPOSITION.replace("  kind: composition\n", "")

IMPORTS_ONLY = """format: rulespec/v1
module:
  kind: composition
  summary: Imports only.
imports:
  - us:regulations/1
"""

PROGRAM = """program: us-zz/snap
outputs:
  - snap_benefit
scope:
  federal:
    - regulations/1
transformations:
  - name: derived_fact
    from: other_fact

  - name: second_fact
    from: third_fact
tests: []
"""


def _tree(tmp_path: Path, composition: str = COMPOSITION, program: str = PROGRAM) -> Path:
    (tmp_path / "us-zz" / "policies").mkdir(parents=True)
    (tmp_path / "us-zz" / "policies" / "join.yaml").write_text(composition)
    (tmp_path / "us-zz" / "policies" / "join.test.yaml").write_text(COMPOSITION)
    (tmp_path / "us-zz" / ".axiom").mkdir()
    (tmp_path / "us-zz" / ".axiom" / "copy.yaml").write_text(COMPOSITION)
    (tmp_path / "programs" / "us-zz" / "snap").mkdir(parents=True)
    (tmp_path / "programs" / "us-zz" / "snap" / "fy-2026.yaml").write_text(program)
    return tmp_path


def _baselined(tmp_path: Path) -> Path:
    root = _tree(tmp_path)
    assert check.main(["--root", str(root), "--write"]) == 0
    return root


def test_a_composition_counts_its_derived_rules_and_not_its_parameters():
    assert check.composition_rule_names(COMPOSITION) == ["joined_total"]


@pytest.mark.parametrize(
    "text",
    [
        "module: {kind: composition}\nrules:\n  - name: joined_total\n    kind: derived\n",
        'module:\n  kind: "composition"\nrules:\n  - name: joined_total\n    kind: "derived"\n',
        "module:\n  kind: composition  # glue\nrules:\n- kind: derived\n  name: joined_total\n",
        "module:\n# note\n  summary: x\n  kind: composition\nrules: [{name: joined_total, kind: derived}]\n",
        "module: &m\n  kind: composition\nrules:\n  - &r\n    name: joined_total\n    kind: derived\n",
    ],
)
def test_other_yaml_spellings_of_a_composition_rule_count(text):
    assert check.composition_rule_names(text) == ["joined_total"]


def test_a_derived_relation_counts():
    text = COMPOSITION.replace("    kind: derived\n", "    kind: derived_relation\n")
    assert check.composition_rule_names(text) == ["joined_total"]


def test_a_nested_name_list_inside_a_rule_is_not_a_rule():
    text = COMPOSITION.replace(
        "        formula: a + b\n",
        "        formula: a + b\n    metadata:\n      atoms:\n        - name: inner\n          kind: derived\n",
    )
    assert check.composition_rule_names(text) == ["joined_total"]


def test_a_provision_module_and_an_imports_only_composition_hold_none():
    assert check.composition_rule_names(PROVISION) is None
    assert check.composition_rule_names(IMPORTS_ONLY) == []


def test_the_word_in_a_summary_or_a_rule_kind_does_not_make_a_composition():
    summary = PROVISION.replace(
        "  summary: Joins two modules.\n",
        "  summary: |\n    Replaces the former glue module:\n    kind: composition\n",
    )
    assert check.composition_rule_names(summary) is None
    rule_kind = PROVISION.replace("    kind: derived", "    kind: composition")
    assert check.composition_rule_names(rule_kind) is None


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("transformations: [{name: added, from: other}]\n", 1),
        ("transformations:\n    - name: added\n      from: other\n", 1),
        ("transformations:\n- name: a\n- name: b\n", 2),
        ("transformations: # note\n  - name: a\n# between\n  - name: b\n", 2),
        ("transformations:\n  - {name: a}", 1),
        ("transformations: []\n", 0),
        ("program: x\n", 0),
    ],
)
def test_transformations_count_in_every_yaml_spelling(text, count):
    assert check.transformation_count(text) == count


def test_a_file_that_is_not_yaml_is_an_error_and_not_zero(tmp_path):
    root = _baselined(tmp_path)
    (root / "programs" / "us-zz" / "snap" / "fy-2026.yaml").write_text("a: [1\n")
    assert check.main(["--root", str(root)]) == 2
    with pytest.raises(check.UnreadableFile):
        check.transformation_count("transformations: {a: 1}\n")


def test_measure_skips_tests_and_manifest_folders(tmp_path):
    assert check.measure(_tree(tmp_path)) == {
        "composition_derived_rules": {"us-zz/policies/join.yaml": 1},
        "program_transformations": {"programs/us-zz/snap/fy-2026.yaml": 2},
    }


def test_an_equal_tree_passes(tmp_path, capsys):
    root = _baselined(tmp_path)
    assert check.main(["--root", str(root)]) == 0
    assert "ok" in capsys.readouterr().out


def test_a_lower_count_must_lower_the_baseline(tmp_path, capsys):
    """A fall is allowed, but the allowance is retired with it."""
    root = _baselined(tmp_path)
    program = root / "programs" / "us-zz" / "snap" / "fy-2026.yaml"
    program.write_text(PROGRAM.replace("  - name: second_fact\n    from: third_fact\n", ""))
    baseline = json.loads((root / check.BASELINE_NAME).read_text())
    current = check.measure(root, check.listed_compositions(baseline))
    assert check.compare(baseline, current) == []          # 2 -> 1 is not a rise
    assert len(check.stale(baseline, current)) == 1
    assert check.main(["--root", str(root)]) == 1
    assert "the tree has 1" in capsys.readouterr().err
    assert check.main(["--root", str(root), "--write"]) == 0
    assert check.main(["--root", str(root)]) == 0
    program.write_text(PROGRAM)                             # the old allowance is gone
    assert check.main(["--root", str(root)]) == 1


def test_a_removed_file_must_leave_the_baseline(tmp_path):
    root = _baselined(tmp_path)
    (root / "us-zz" / "policies" / "join.yaml").unlink()
    assert check.main(["--root", str(root)]) == 1


def test_a_higher_count_fails(tmp_path, capsys):
    root = _baselined(tmp_path)
    more = COMPOSITION + "  - name: second_join\n    kind: derived\n    dtype: Money\n"
    (root / "us-zz" / "policies" / "join.yaml").write_text(more)
    assert check.main(["--root", str(root)]) == 1
    assert "the baseline allows 1" in capsys.readouterr().err


def test_a_new_composition_with_rules_fails(tmp_path, capsys):
    root = _baselined(tmp_path)
    (root / "us-zz" / "policies" / "other.yaml").write_text(COMPOSITION)
    assert check.main(["--root", str(root)]) == 1
    errors = capsys.readouterr().err
    assert "us-zz/policies/other.yaml" in errors and "not in the baseline" in errors


def test_a_new_program_file_with_a_transformation_fails(tmp_path, capsys):
    root = _baselined(tmp_path)
    (root / "programs" / "us-zz" / "tanf").mkdir()
    (root / "programs" / "us-zz" / "tanf" / "fy-2026.yaml").write_text(PROGRAM)
    assert check.main(["--root", str(root)]) == 1
    assert "programs/us-zz/tanf/fy-2026.yaml" in capsys.readouterr().err


def test_a_higher_transformation_count_fails(tmp_path, capsys):
    root = _baselined(tmp_path)
    program = root / "programs" / "us-zz" / "snap" / "fy-2026.yaml"
    program.write_text(PROGRAM.replace("tests: []", "").replace(
        "  - name: second_fact", "  - name: added_fact\n    from: x\n\n  - name: second_fact"
    ))
    assert check.main(["--root", str(root)]) == 1
    assert "3 transformation(s)" in capsys.readouterr().err


def test_a_listed_file_stays_measured_without_its_composition_marker(tmp_path):
    root = _baselined(tmp_path)
    more = PROVISION + "  - name: second_join\n    kind: derived\n    dtype: Money\n"
    (root / "us-zz" / "policies" / "join.yaml").write_text(more)
    assert check.main(["--root", str(root)]) == 1
    # an unlisted provision module with the same text is not measured
    (root / "us-zz" / "policies" / "provision.yaml").write_text(more)
    baseline = json.loads((root / check.BASELINE_NAME).read_text())
    current = check.measure(root, check.listed_compositions(baseline))
    assert "us-zz/policies/provision.yaml" not in current["composition_derived_rules"]


def test_a_missing_baseline_is_an_error(tmp_path):
    assert check.main(["--root", str(_tree(tmp_path))]) == 2


def test_a_baseline_may_not_allow_more_than_the_base_revision():
    base = {"composition_derived_rules": {"a.yaml": 2}, "program_transformations": {"p.yaml": 1}}
    lower = {"composition_derived_rules": {"a.yaml": 1}, "program_transformations": {}}
    assert check.compare_with_base(base, base) == []
    assert check.compare_with_base(base, lower) == []
    higher = {"composition_derived_rules": {"a.yaml": 3}, "program_transformations": {"p.yaml": 1}}
    added = {"composition_derived_rules": {"a.yaml": 2, "b.yaml": 1}, "program_transformations": {"p.yaml": 1, "q.yaml": 1}}
    assert len(check.compare_with_base(base, higher)) == 1
    assert len(check.compare_with_base(base, added)) == 2


def test_the_repository_equals_its_baseline():
    baseline = json.loads((ROOT / check.BASELINE_NAME).read_text())
    current = check.measure(ROOT, check.listed_compositions(baseline))
    assert check.compare(baseline, current) == []
    assert check.stale(baseline, current) == []


def _base_baseline() -> dict | None:
    """The baseline of the protected base revision; ``None`` when it has none."""
    for ref in (os.environ.get("PROVISION_ROOTED_BASE_REF"), "origin/main"):
        if not ref:
            continue
        known = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            capture_output=True, text=True,
        )
        if known.returncode:
            continue
        shown = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{ref}:{check.BASELINE_NAME}"],
            capture_output=True, text=True,
        )
        return json.loads(shown.stdout) if shown.returncode == 0 else None
    raise LookupError("no base revision")


def test_the_baseline_allows_no_more_than_the_base_revision():
    """A pull request cannot raise its own allowance.

    Until the base revision holds a baseline (the pull request that adds this
    check) there is nothing to compare with.
    """
    try:
        base = _base_baseline()
    except LookupError:
        if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
            pytest.fail("origin/main is not available; the base baseline cannot be read")
        pytest.skip("no base revision in this checkout")
    if base is None:
        pytest.skip("the base revision has no baseline yet")
    baseline = json.loads((ROOT / check.BASELINE_NAME).read_text())
    assert check.compare_with_base(base, baseline) == []
