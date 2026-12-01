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




JOIN = "us-zz/policies/join.yaml"
JOIN_PROGRAM = "programs/us-zz/snap/fy-2026.yaml"
SECOND_RULE = "  - name: second_join\n    kind: derived\n    dtype: Money\n"


def _baseline(root: Path) -> dict:
    return check.load_baseline(root / check.BASELINE_NAME)


def test_a_listed_file_stays_measured_without_its_composition_marker(tmp_path, capsys):
    root = _baselined(tmp_path)
    join = root / JOIN
    # the marker goes, the count stays: the file is still measured and equal
    join.write_text(PROVISION)
    assert check.measure(root, check.listed_compositions(_baseline(root)))[
        "composition_derived_rules"
    ] == {JOIN: 1}
    assert check.main(["--root", str(root)]) == 0
    capsys.readouterr()
    # one more rule without the marker is a rise of that file
    join.write_text(PROVISION + SECOND_RULE)
    assert check.main(["--root", str(root)]) == 1
    assert f"{JOIN}: 2 executable rule(s) in a composition module, the baseline allows 1" in (
        capsys.readouterr().err
    )
    # an unlisted provision module with the same text is not measured
    (root / "us-zz" / "policies" / "provision.yaml").write_text(PROVISION + SECOND_RULE)
    current = check.measure(root, check.listed_compositions(_baseline(root)))
    assert "us-zz/policies/provision.yaml" not in current["composition_derived_rules"]


def test_a_missing_baseline_is_an_error(tmp_path):
    assert check.main(["--root", str(_tree(tmp_path))]) == 2


# --- the baseline is validated ----------------------------------------------

VALID = '{"composition_derived_rules": {"a.yaml": 2}, "program_transformations": {}}'


@pytest.mark.parametrize(
    "text",
    [
        '{"composition_derived_rules": {"a.yaml": NaN}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": Infinity}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": -Infinity}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": 2.0}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": 1e999}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": "2"}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": true}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": null}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": 0}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": -1}, "program_transformations": {}}',
        '{"composition_derived_rules": {"a.yaml": 1, "a.yaml": 9}, "program_transformations": {}}',
        '{"composition_derived_rules": {"": 1}, "program_transformations": {}}',
        '{"composition_derived_rules": [], "program_transformations": {}}',
        '{"composition_derived_rules": {}}',
        '{"composition_derived_rules": {}, "program_transformations": {}, "extra": {}}',
        "[]",
        "not json",
    ],
)
def test_an_invalid_baseline_is_refused(text):
    with pytest.raises(check.InvalidBaseline):
        check.parse_baseline(text)


def test_a_valid_baseline_loads():
    assert check.parse_baseline(VALID) == {
        "composition_derived_rules": {"a.yaml": 2}, "program_transformations": {}
    }


def test_a_nan_allowance_is_exit_code_2_and_not_a_pass(tmp_path):
    root = _baselined(tmp_path)
    (root / check.BASELINE_NAME).write_text(
        '{"composition_derived_rules": {"%s": NaN}, "program_transformations": {}}' % JOIN
    )
    (root / JOIN).write_text(COMPOSITION + SECOND_RULE)
    assert check.main(["--root", str(root)]) == 2


def test_the_measured_mapping_must_equal_the_baseline():
    baseline = {"composition_derived_rules": {"a.yaml": 2}, "program_transformations": {}}
    assert check.mismatches(baseline, baseline) == []
    for current in (
        {"composition_derived_rules": {"a.yaml": 1}, "program_transformations": {}},
        {"composition_derived_rules": {"a.yaml": 3}, "program_transformations": {}},
        {"composition_derived_rules": {"a.yaml": 2}, "program_transformations": {"p.yaml": 1}},
        {"composition_derived_rules": {}, "program_transformations": {}},
    ):
        assert check.mismatches(baseline, current) != []


# --- composition spellings and computed parameters --------------------------


@pytest.mark.parametrize(
    "text",
    [
        'module: {kind: "compos\\u0069tion"}\nrules: [{name: new_glue, kind: derived}]\n',
        'module: {kind: "compos\\\n  ition"}\nrules: [{name: new_glue, kind: derived}]\n',
    ],
)
def test_an_escaped_composition_spelling_is_measured(tmp_path, text):
    root = _baselined(tmp_path)
    (root / "us-zz" / "policies" / "escaped.yaml").write_text(text)
    current = check.measure(root, check.listed_compositions(_baseline(root)))
    assert current["composition_derived_rules"]["us-zz/policies/escaped.yaml"] == 1
    assert check.main(["--root", str(root)]) == 1


def _rule(body: str) -> str:
    """A composition with one ``kind: parameter`` rule ``p``; ``body`` is indented 4."""
    return (
        "module:\n  kind: composition\nrules:\n  - name: p\n    kind: parameter\n"
        "    dtype: Money\n" + "".join(f"    {line}\n" for line in body.splitlines())
    )


def _v(formula: str) -> str:
    return f"versions:\n  - effective_from: '2026-01-01'\n    formula: {formula}"


# (case, rule body, executable?, why: axiom-rules-engine 89571cc source line)
ENGINE_CASES = [
    ("quoted int", _v("'8'"), False, "formula.rs:1048 LitInt; :1331 is_literal_expr"),
    ("quoted decimal", _v("'0.50'"), False, "formula.rs:1054 LitFloat"),
    ("underscored int", _v("'1_000'"), False, "formula.rs:225 digits and _"),
    ("plain int", _v("100"), False, "rulespec.rs:4112 number -> text; formula.rs:1048"),
    ("plain hex int", _v("0x10"), False, "serde_yaml visit_int radix 16 -> '16'"),
    ("plain float", _v("0.25"), False, "rulespec.rs:4112 ryu '0.25'"),
    ("plain tiny float", _v("0.000001"), True, "ryu '1e-6': Int then Ident, not one literal"),
    ("plain true", _v("true"), False, "rulespec.rs:4111 bool -> 'true'; formula.rs:126"),
    ("plain TRUE", _v("TRUE"), False, "serde_yaml parse_bool; rulespec.rs:4111"),
    ("quoted True", _v("'True'"), False, "formula.rs:126 True keyword"),
    ("string literal", _v("\"'a label'\""), False, "formula.rs:1056 LitStr"),
    ("escaped string literal", _v("'\"a \\\" b\"'"), False, "formula.rs:281 escapes"),
    ("escaped backslash then text", _v("'\"a \\\\\" b\"'"), True, "formula.rs:281: \\\\ closes early"),
    ("parenthesised literal", _v("'(5)'"), False, "formula.rs:1072 LParen returns inner"),
    ("nested parentheses", _v("'((0.5))'"), False, "formula.rs:1072"),
    ("comment after literal", _v("'5  # five'"), False, "formula.rs:189 comment"),
    ("null entity", "entity: null\n" + _v("'5'"), False, "rulespec.rs:4109 null -> None; formula.rs:1190"),
    ("tilde entity", "entity: ~\n" + _v("'5'"), False, "rulespec.rs:4109"),
    ("table with entity", "entity: Household\nindexed_by: band\nversions:\n"
     "  - effective_from: '2026-01-01'\n    values: {0: 2350, 1: -5}", False,
     "rulespec.rs:2476 is_parameter_table -> stub"),
    ("unknown version key", _v("'8'") + "\n    note: x", False, "rulespec.rs:729 no deny_unknown_fields"),
    ("no body", "", False, "rulespec.rs:2757 MissingFormula: not served"),
    ("rule-level formula ignored", "formula: x + 1\n" + _v("'8'"), False, "rulespec.rs:2412 versions first"),
    ("entity", "entity: Household\n" + _v("'8'"), True, "formula.rs:1190 entity -> derived"),
    ("empty entity", "entity: ''\n" + _v("'8'"), True, "rulespec.rs:4110 Some(\"\")"),
    ("plain on", _v("on"), True, "serde_yaml parse_bool: 'on' is text; formula.rs:1066 Var"),
    ("plain off", _v("off"), True, "as above"),
    ("plain yes", _v("yes"), True, "as above"),
    ("plain no", _v("no"), True, "as above"),
    ("plain y", _v("y"), True, "as above"),
    ("plain n", _v("n"), True, "as above"),
    ("quoted on", _v("'on'"), True, "formula.rs:1066 Var"),
    ("plain null formula", _v("~"), True, "rulespec.rs:4109 None -> MissingFormula (counted)"),
    ("expression", _v("a + b"), True, "formula.rs:1192 not literal"),
    ("literal arithmetic", _v("'1 / 2'"), True, "formula.rs:1192 BinOp"),
    ("negative", _v("'-5'"), True, "formula.rs:971 unary Neg"),
    ("plain negative", _v("-5"), True, "itoa '-5' -> Neg"),
    ("date", _v("2026-01-01"), True, "formula.rs:207 Date token"),
    ("path", _v("'a/b'"), True, "formula.rs:310 Path -> Var"),
    ("unbalanced parentheses", _v("'(5'"), True, "parse error"),
    ("second version computed", _v("'8'") + "\n  - effective_from: '2027-01-01'\n    formula: x * 2",
     True, "formula.rs:1192 all versions"),
    ("rule-level formula only", "formula: x + 1\neffective_from: '2026-01-01'", True,
     "rulespec.rs:2415 rule-level formula"),
    ("nested table value", "indexed_by: band\nversions:\n  - effective_from: '2026-01-01'\n"
     "    values: {0: {nested: 1}}", True, "rulespec.rs:4159 refuses (counted)"),
]


@pytest.mark.parametrize(("case", "body", "executable", "why"), ENGINE_CASES,
                         ids=[case[0] for case in ENGINE_CASES])
def test_parameter_classification_matches_the_engine(case, body, executable, why):
    assert check.composition_rule_names(_rule(body)) == (["p"] if executable else [])


def test_yaml_scalars_are_typed_like_serde_yaml():
    assert check._load("a: on\nb: yes\nc: true\nd: ~\ne: 2026-01-01\nf: 017\ng: '5'\nh: 5\n", "x") == {
        "a": "on", "b": "yes", "c": True, "d": None, "e": "2026-01-01", "f": "017", "g": "5", "h": 5,
    }


def test_relabelling_derived_rules_as_parameters_does_not_lower_the_count(tmp_path):
    root = _baselined(tmp_path)
    (root / JOIN).write_text(COMPOSITION.replace("    kind: derived\n", "    kind: parameter\n"))
    assert check.measure(root)["composition_derived_rules"] == {JOIN: 1}
    assert check.main(["--root", str(root)]) == 0


# --- the base revision -------------------------------------------------------

BASE = {"composition_derived_rules": {JOIN: 1}, "program_transformations": {JOIN_PROGRAM: 2}}
MOVED = "us-zz/policies/moved.yaml"


def _state(base=BASE, added=(), changed=(), vanished=None):
    return check.BaseState(base, frozenset(added), frozenset(changed), vanished or {})


def _home(text: str, citation: str) -> str:
    return text.replace(
        "  summary: Joins two modules.\n",
        f"  summary: Joins two modules.\n  source_verification:\n    corpus_citation_path: {citation}\n",
    )


def test_a_baseline_may_not_allow_more_than_the_base_revision():
    base = {"composition_derived_rules": {"a.yaml": 2}, "program_transformations": {"p.yaml": 1}}
    lower = {"composition_derived_rules": {"a.yaml": 1}, "program_transformations": {}}
    assert check.compare_with_base(base, base) == []
    assert check.compare_with_base(base, lower) == []
    higher = {"composition_derived_rules": {"a.yaml": 3}, "program_transformations": {"p.yaml": 1}}
    added = {"composition_derived_rules": {"a.yaml": 2, "b.yaml": 1}, "program_transformations": {"p.yaml": 1, "q.yaml": 1}}
    assert len(check.compare_with_base(base, higher)) == 1
    assert len(check.compare_with_base(base, added)) == 2


def test_dropping_the_marker_and_the_baseline_entry_does_not_let_a_file_escape(tmp_path):
    root = _baselined(tmp_path)
    (root / JOIN).write_text(PROVISION + SECOND_RULE)
    candidate = {"composition_derived_rules": {}, "program_transformations": BASE["program_transformations"]}
    (root / check.BASELINE_NAME).write_text(json.dumps(candidate))  # the entry is deleted by hand
    assert check.main(["--root", str(root)]) == 0                # the candidate alone passes
    current = check.measure(root, check.listed_compositions(candidate, BASE))
    assert current["composition_derived_rules"] == {JOIN: 2}
    problem = check.compare_with_base(BASE, candidate, current)
    assert len(problem) == 1 and "the base baseline lists this file" in problem[0]
    assert any("not in the baseline" in p for p in check.check_against_base(root, candidate, _state()))


def test_a_base_listed_file_may_leave_when_gone_or_empty(tmp_path):
    root = _baselined(tmp_path)
    (root / JOIN).write_text(IMPORTS_ONLY.replace("  kind: composition\n", ""))
    assert check.main(["--root", str(root), "--write"]) == 0
    assert check.check_against_base(root, _baseline(root), _state()) == []
    (root / JOIN).unlink()
    assert check.check_against_base(root, _baseline(root), _state()) == []


class _Repo:
    """A temporary git repository: the base commit holds the check and a baseline."""

    def __init__(self, root: Path):
        self.root = _baselined(root)
        (root / "tools").mkdir()
        (root / check.CHECK_NAME).write_text("# the check\n")
        self.git = check.git_runner(root)
        self.run("init", "-q")
        self.base = self.commit("base")

    def run(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t",
                        *args], check=True, capture_output=True)

    def commit(self, message: str) -> str:
        self.run("add", "-A")
        self.run("commit", "-qm", message, "--allow-empty")
        return self.git(["rev-parse", "HEAD"])[1].strip()

    def write(self, path: str, text: str) -> None:
        (self.root / path).write_text(text)

    def problems(self, *, regenerate: bool = True) -> list[str]:
        if regenerate:
            assert check.main(["--root", str(self.root), "--write"]) == 0
        self.commit("candidate")
        state = check.load_base_state(self.base, self.git, self.root)
        return check.check_against_base(self.root, _baseline(self.root), state)


@pytest.fixture
def repo(tmp_path):
    return _Repo(tmp_path)


def test_an_unchanged_candidate_passes_against_its_base(repo):
    assert repo.problems() == []


def test_a_raised_count_with_a_matching_baseline_fails_against_the_base(repo):
    repo.write(JOIN, COMPOSITION + SECOND_RULE)
    problems = repo.problems()
    assert any("the baseline allows 2" in p and "base revision allows 1" in p for p in problems)


def test_a_new_composition_with_a_matching_baseline_fails_against_the_base(repo):
    repo.write("us-zz/policies/other.yaml", COMPOSITION.replace("joined_total", "other_total"))
    problems = repo.problems()
    assert any("us-zz/policies/other.yaml: the baseline adds this file" in p for p in problems)
    assert any("no module.source_verification.corpus_citation_path" in p for p in problems)


def test_a_raised_transformation_count_fails_against_the_base(repo):
    repo.write(JOIN_PROGRAM, PROGRAM.replace("tests: []\n", "  - name: x\n    from: y\n"))
    assert any("base revision allows 2" in p for p in repo.problems())


def test_a_rewritten_move_does_not_escape(repo):
    """The reviewer's case: move, drop the marker, rewrite as flow YAML, add a rule."""
    (repo.root / JOIN).unlink()
    repo.write(MOVED, (
        "format: rulespec/v1\n"
        "module: {summary: Moved., source_verification: {corpus_citation_paths: [a/1, b/2]}}\n"
        "rules: [{name: joined_total, kind: derived, dtype: Money, versions: "
        "[{effective_from: '2026-01-01', formula: a + b}]}, {name: ninth, kind: derived}]\n"
    ))
    problems = repo.problems()
    assert any(p.startswith(f"{MOVED}: 2 executable rule(s)") and "not in the baseline" in p
               for p in problems)
    assert any(p.startswith(f"{MOVED}: a new module") for p in problems)


def test_a_move_that_keeps_the_provision_home_is_charged_to_the_old_allowance(repo):
    repo.write(JOIN, _home(COMPOSITION, "us/x/1"))
    repo.base = repo.commit("base with a cited composition")
    (repo.root / JOIN).unlink()
    repo.write(MOVED, _home(PROVISION, "us/x/1") + SECOND_RULE)
    (repo.root / check.BASELINE_NAME).write_text(json.dumps(
        {"composition_derived_rules": {MOVED: 2}, "program_transformations": {JOIN_PROGRAM: 2}}
    ))
    problems = repo.problems(regenerate=False)
    assert any(f"{JOIN}: its continuation(s) hold 2" in p for p in problems)
    repo.write(MOVED, _home(PROVISION, "us/x/1"))
    (repo.root / check.BASELINE_NAME).write_text(json.dumps(
        {"composition_derived_rules": {MOVED: 1}, "program_transformations": {JOIN_PROGRAM: 2}}
    ))
    assert repo.problems(regenerate=False) == []


def test_moving_glue_rules_into_a_provision_module_retires_the_allowance(repo):
    (repo.root / JOIN).unlink()
    repo.write("us-zz/policies/provision.yaml", _home(PROVISION, "us/x/9"))
    assert repo.problems() == []
    assert _baseline(repo.root)["composition_derived_rules"] == {}


def test_a_new_uncited_module_with_executable_rules_fails(repo):
    repo.write("us-zz/policies/glue.yaml", PROVISION.replace("joined_total", "fresh_total"))
    problems = repo.problems()
    assert problems == [
        "us-zz/policies/glue.yaml: a new module with 1 executable rule(s) and no "
        "module.source_verification.corpus_citation_path; put each rule in the "
        "module of the provision that states it."
    ]
    repo.write("us-zz/policies/glue.yaml", _home(PROVISION.replace("joined_total", "fresh_total"), "us/x/2"))
    assert repo.problems() == []


class FakeGit:
    """Answers git commands from a table; anything else fails."""

    def __init__(self, commits=(), trees=None, files=None, diff=""):
        self.commits = dict(commits)  # ref -> sha
        self.trees = trees or {}      # sha -> set of paths
        self.files = files or {}      # "sha:path" -> text
        self.diff = diff
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:3] == ["rev-parse", "--verify", "--quiet"]:
            ref = args[3].removesuffix("^{commit}")
            return (0, self.commits[ref] + "\n") if ref in self.commits else (1, "")
        if args[0] == "ls-tree":
            sha, path = args[3], args[5]
            if sha not in self.trees:
                return 128, ""
            return 0, (path + "\n") if path in self.trees[sha] else ""
        if args[0] == "show":
            return (0, self.files[args[1]]) if args[1] in self.files else (128, "")
        if args[0] == "diff":
            return 0, self.diff
        return 1, ""


SHA_A = "a" * 40
SHA_B = "b" * 40


def _ci(tmp_path, event, payload, **extra):
    path = tmp_path / "event.json"
    path.write_text(json.dumps(payload))
    return {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": event, "GITHUB_EVENT_PATH": str(path), **extra}


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        ("pull_request", {"pull_request": {"base": {"sha": SHA_A}}}),
        ("merge_group", {"merge_group": {"base_sha": SHA_A}}),
        ("push", {"before": SHA_A}),
    ],
)
def test_ci_events_resolve_their_immutable_base(tmp_path, event, payload):
    git = FakeGit({SHA_A: SHA_A, "origin/main": SHA_B, "HEAD^": SHA_B})
    env = _ci(tmp_path, event, payload, PROVISION_ROOTED_BASE_REF="origin/main")
    assert check.resolve_base(env, git).sha == SHA_A


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        ("pull_request", {"pull_request": {"base": {"sha": SHA_A}}}),
        ("merge_group", {"merge_group": {"base_sha": SHA_A}}),
        ("push", {"before": SHA_A}),
    ],
)
def test_ci_fails_closed_when_the_base_commit_cannot_be_read(tmp_path, event, payload):
    git = FakeGit({"origin/main": SHA_B, "HEAD^": SHA_B})
    with pytest.raises(check.BaseUnavailable):
        check.resolve_base(_ci(tmp_path, event, payload), git)


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        ("pull_request", {"pull_request": {"base": {}}}),
        ("pull_request", {}),
        ("merge_group", {"merge_group": {"base_sha": "0" * 40}}),
        ("merge_group", {"merge_group": {"base_sha": "main"}}),
        ("pull_request_target", {"pull_request": {"base": {"sha": SHA_A}}}),
        ("", {}),
    ],
)
def test_ci_fails_closed_without_a_usable_base(tmp_path, event, payload):
    git = FakeGit({SHA_A: SHA_A, "main": SHA_B, "HEAD^": SHA_B, "origin/main": SHA_B})
    with pytest.raises(check.BaseUnavailable):
        check.resolve_base(_ci(tmp_path, event, payload), git)


def test_ci_fails_closed_without_an_event_payload():
    env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push"}
    with pytest.raises(check.BaseUnavailable):
        check.resolve_base(env, FakeGit({"HEAD^": SHA_B}))


@pytest.mark.parametrize("before", ["0" * 40, None])
def test_a_push_without_before_falls_back_to_the_first_parent(tmp_path, before):
    payload = {"before": before} if before else {}
    assert check.resolve_base(_ci(tmp_path, "push", payload), FakeGit({"HEAD^": SHA_B})).sha == SHA_B
    with pytest.raises(check.BaseUnavailable):
        check.resolve_base(_ci(tmp_path, "push", payload), FakeGit({}))


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_schedule_and_dispatch_skip_with_a_reason(tmp_path, event):
    resolution = check.resolve_base(_ci(tmp_path, event, {}), FakeGit({"origin/main": SHA_B}))
    assert resolution.sha is None and event in resolution.reason


def test_outside_ci_the_explicit_ref_then_origin_main_then_skip():
    git = FakeGit({"base-ref": SHA_A, "origin/main": SHA_B})
    assert check.resolve_base({"PROVISION_ROOTED_BASE_REF": "base-ref"}, git).sha == SHA_A
    assert check.resolve_base({}, git).sha == SHA_B
    assert check.resolve_base({"GITHUB_ACTIONS": "false"}, git).sha == SHA_B
    assert check.resolve_base({}, FakeGit({})).sha is None
    with pytest.raises(check.BaseUnavailable):
        check.resolve_base({"PROVISION_ROOTED_BASE_REF": "missing"}, git)


def test_the_base_baseline_is_read_and_validated():
    text = json.dumps(BASE)
    git = FakeGit(trees={SHA_A: {check.BASELINE_NAME, check.CHECK_NAME}},
                  files={f"{SHA_A}:{check.BASELINE_NAME}": text})
    assert check.read_base_baseline(SHA_A, git) == BASE
    git.files[f"{SHA_A}:{check.BASELINE_NAME}"] = text.replace("2", "NaN")
    with pytest.raises(check.BaseUnavailable):
        check.read_base_baseline(SHA_A, git)
    del git.files[f"{SHA_A}:{check.BASELINE_NAME}"]
    with pytest.raises(check.BaseUnavailable):
        check.read_base_baseline(SHA_A, git)


def test_bootstrap_only_when_the_base_lacks_the_check_too():
    assert check.read_base_baseline(SHA_A, FakeGit(trees={SHA_A: {"README.md"}})) is None
    with pytest.raises(check.BaseUnavailable):   # the check exists, the baseline was deleted
        check.read_base_baseline(SHA_A, FakeGit(trees={SHA_A: {check.CHECK_NAME}}))
    with pytest.raises(check.BaseUnavailable):   # git cannot read the tree
        check.read_base_baseline(SHA_A, FakeGit(trees={}))


def test_the_base_state_lists_changes_without_rename_detection():
    git = FakeGit(trees={SHA_A: {check.BASELINE_NAME}},
                  files={f"{SHA_A}:{check.BASELINE_NAME}": json.dumps(BASE)},
                  diff=f"A\0{MOVED}\0M\0us-zz/policies/b.yaml\0D\0us-zz/policies/c.yaml\0"
                       "A\0us-zz/policies/d.test.yaml\0A\0README.md\0")
    with pytest.raises(check.BaseUnavailable):          # JOIN is listed, gone, and unreadable
        check.load_base_state(SHA_A, git, Path("/nonexistent"))
    git.files[f"{SHA_A}:{JOIN}"] = COMPOSITION
    state = check.load_base_state(SHA_A, git, Path("/nonexistent"))
    assert state.added == {MOVED}
    assert state.changed == {MOVED, "us-zz/policies/b.yaml"}
    assert state.vanished == {JOIN: check.Vanished(frozenset({"joined_total"}), None)}
    assert ["diff", "--no-ext-diff", "--no-color", "--no-renames", "-z", "--name-status",
            SHA_A, "HEAD"] in git.calls


def test_base_resolution_with_a_real_repository(tmp_path):
    def run(*args):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t",
                        *args], check=True, capture_output=True)

    git = check.git_runner(tmp_path)
    run("init", "-q")
    (tmp_path / "README.md").write_text("x\n")
    run("add", "-A")
    run("commit", "-qm", "before the check")
    first = git(["rev-parse", "HEAD"])[1].strip()
    assert check.read_base_baseline(first, git) is None               # bootstrap
    _baselined(tmp_path)
    (tmp_path / "tools").mkdir()
    (tmp_path / check.CHECK_NAME).write_text("# the check\n")
    run("add", "-A")
    run("commit", "-qm", "add the check")
    second = git(["rev-parse", "HEAD"])[1].strip()
    assert check.read_base_baseline(second, git) == _baseline(tmp_path)
    (tmp_path / check.BASELINE_NAME).unlink()
    run("add", "-A")
    run("commit", "-qm", "drop the baseline")
    third = git(["rev-parse", "HEAD"])[1].strip()
    with pytest.raises(check.BaseUnavailable):
        check.read_base_baseline(third, git)
    env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push",
           "GITHUB_EVENT_PATH": str(tmp_path / "missing.json")}
    with pytest.raises(check.BaseUnavailable):
        check.resolve_base(env, git)


# --- the repository ------------------------------------------------------------


def test_the_repository_equals_its_baseline():
    baseline = _baseline(ROOT)
    current = check.measure(ROOT, check.listed_compositions(baseline))
    assert check.mismatches(baseline, current) == []


def test_the_baseline_allows_no_more_than_the_base_revision():
    """A pull request cannot raise its own allowance or drop a listed file.

    In CI the base commit comes from the event; an unreadable base fails
    (``BaseUnavailable`` is not caught). ``schedule``/``workflow_dispatch``
    carry no change, and the change that adds this check has no base baseline.
    """
    git = check.git_runner(ROOT)
    resolution = check.resolve_base(os.environ, git)
    if resolution.sha is None:
        pytest.skip(resolution.reason)
    state = check.load_base_state(resolution.sha, git, ROOT)
    if state is None:
        pytest.skip(f"bootstrap: {resolution.reason} holds neither the check nor a baseline")
    problems = check.check_against_base(ROOT, _baseline(ROOT), state)
    assert problems == []


def test_a_changed_existing_uncited_module_is_not_new_glue(repo):
    """159 executable modules on main cite several sources; editing one is not a new file."""
    legacy = "us-zz/policies/legacy.yaml"
    repo.write(legacy, PROVISION.replace("joined_total", "legacy_total"))
    repo.base = repo.commit("base with an uncited provision module")
    repo.write(legacy, PROVISION.replace("joined_total", "legacy_total").replace("a + b", "a + b + 1"))
    assert repo.problems() == []
