"""The ratchet for rules that have no provision as their home (#1153)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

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


def test_a_composition_counts_its_derived_rules_and_not_its_parameters():
    assert check.composition_rule_names(COMPOSITION) == ["joined_total"]


def test_a_rules_list_at_column_zero_counts_the_same():
    flat = "\n".join(
        line[2:] if line.startswith("  ") and not line.startswith("  kind: composition") and not line.startswith("  summary") and not line.startswith("  - us:") else line
        for line in COMPOSITION.splitlines()
    )
    assert "\n- name: joined_total" in flat
    assert check.composition_rule_names(flat) == ["joined_total"]


def test_a_nested_name_list_inside_a_rule_is_not_a_rule():
    text = COMPOSITION.replace(
        "        formula: a + b\n",
        "        formula: a + b\n    metadata:\n      atoms:\n        - name: inner\n          kind: derived\n",
    )
    assert check.composition_rule_names(text) == ["joined_total"]


def test_a_provision_module_and_an_imports_only_composition_hold_none():
    assert check.composition_rule_names(PROVISION) is None
    assert check.composition_rule_names(IMPORTS_ONLY) == []


def test_a_rule_kind_named_composition_does_not_make_a_composition_module():
    text = PROVISION.replace("    kind: derived", "    kind: composition")
    assert check.composition_rule_names(text) is None


def test_measure_skips_tests_and_manifest_folders(tmp_path):
    assert check.measure(_tree(tmp_path)) == {
        "composition_derived_rules": {"us-zz/policies/join.yaml": 1},
        "program_transformations": {"programs/us-zz/snap/fy-2026.yaml": 2},
    }


def test_equal_and_lower_counts_pass_and_a_lower_count_is_noted(tmp_path):
    root = _tree(tmp_path)
    assert check.main(["--root", str(root), "--write"]) == 0
    assert check.main(["--root", str(root)]) == 0
    (root / "us-zz" / "policies" / "join.yaml").write_text(IMPORTS_ONLY)
    baseline = json.loads((root / check.BASELINE_NAME).read_text())
    current = check.measure(root)
    assert check.compare(baseline, current) == []
    assert check.stale(baseline, current) == ["us-zz/policies/join.yaml: baseline 1, now 0"]
    assert check.main(["--root", str(root)]) == 0


def test_a_higher_count_fails(tmp_path, capsys):
    root = _tree(tmp_path)
    check.main(["--root", str(root), "--write"])
    more = COMPOSITION + "  - name: second_join\n    kind: derived\n    dtype: Money\n"
    (root / "us-zz" / "policies" / "join.yaml").write_text(more)
    assert check.main(["--root", str(root)]) == 1
    assert "the baseline allows 1" in capsys.readouterr().err


def test_a_new_composition_with_rules_and_a_new_transformation_fail(tmp_path, capsys):
    root = _tree(tmp_path)
    check.main(["--root", str(root), "--write"])
    (root / "us-zz" / "policies" / "other.yaml").write_text(COMPOSITION)
    program = root / "programs" / "us-zz" / "snap" / "fy-2026.yaml"
    program.write_text(PROGRAM.replace("tests: []", "") .replace(
        "  - name: second_fact", "  - name: added_fact\n    from: x\n\n  - name: second_fact"
    ))
    assert check.main(["--root", str(root)]) == 1
    errors = capsys.readouterr().err
    assert "us-zz/policies/other.yaml" in errors and "not in the baseline" in errors
    assert "3 transformation(s)" in errors


def test_a_missing_baseline_is_an_error(tmp_path):
    assert check.main(["--root", str(_tree(tmp_path))]) == 2


def test_the_repository_is_within_its_baseline():
    baseline = json.loads((ROOT / check.BASELINE_NAME).read_text())
    assert check.compare(baseline, check.measure(ROOT)) == []
