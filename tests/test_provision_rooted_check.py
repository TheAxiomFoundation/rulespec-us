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

C, U, P = check.COMPOSITION, check.UNCITED, check.PROGRAM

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

UNMARKED = COMPOSITION.replace("  kind: composition\n", "")


def _home(text: str, citation: str = "us/statute/1/2") -> str:
    return text.replace(
        "  summary: Joins two modules.\n",
        f"  summary: Joins two modules.\n  source_verification:\n    corpus_citation_path: {citation}\n",
    )


PROVISION = _home(UNMARKED)
UNCITED_MODULE = UNMARKED.replace(
    "  summary: Joins two modules.\n",
    "  summary: Joins two modules.\n  source_verification:\n    corpus_citation_paths: [us/a/1, us/b/2]\n",
)
IMPORTS_ONLY = "format: rulespec/v1\nmodule:\n  kind: composition\nimports:\n  - us:regulations/1\n"
EXTRA_RULE = "  - name: extra_rule\n    kind: parameter\n    dtype: Money\n"

PROGRAM = """program: us-zz/snap
outputs:
  - snap_benefit
transformations:
  - name: derived_fact
    from: other_fact

  - name: second_fact
    from: third_fact
tests: []
"""

JOIN = "us-zz/policies/join.yaml"
CITED = "us-zz/policies/cited.yaml"
PIPELINE = "us-zz/policies/pipeline.yaml"
JOIN_PROGRAM = "programs/us-zz/snap/fy-2026.yaml"
MOVED = "us-zz/policies/moved.yaml"


def _tree(tmp_path: Path) -> Path:
    policies = tmp_path / "us-zz" / "policies"
    policies.mkdir(parents=True)
    (policies / "join.yaml").write_text(COMPOSITION)
    (policies / "cited.yaml").write_text(PROVISION)
    (policies / "pipeline.yaml").write_text(UNCITED_MODULE)
    (policies / "empty.yaml").write_text(IMPORTS_ONLY)
    (policies / "join.test.yaml").write_text(COMPOSITION)
    (tmp_path / "us-zz" / ".axiom").mkdir()
    (tmp_path / "us-zz" / ".axiom" / "copy.yaml").write_text(COMPOSITION)
    (tmp_path / "programs" / "us-zz" / "snap").mkdir(parents=True)
    (tmp_path / JOIN_PROGRAM).write_text(PROGRAM)
    return tmp_path


def _baselined(tmp_path: Path) -> Path:
    root = _tree(tmp_path)
    assert check.main(["--root", str(root), "--write"]) == 0
    return root


def _baseline(root: Path) -> dict:
    return check.load_baseline(root / check.BASELINE_NAME)


BASE = {C: {JOIN: 2}, U: {PIPELINE: 2}, P: {JOIN_PROGRAM: 2}}


# --- measurement --------------------------------------------------------------


def test_measure_counts_every_rule_by_structure_and_skips_tests_and_manifests(tmp_path):
    assert check.measure(_tree(tmp_path)) == BASE


@pytest.mark.parametrize(
    "text",
    [
        "module: {kind: composition}\nrules: [{name: a, kind: parameter, versions: [{formula: '5'}]}]\n",
        "module: {kind: composition}\nrules: [{name: a}]\n",
        'module: {kind: "compos\\u0069tion"}\nrules: [{name: a, kind: derived}]\n',
        'module: {kind: "compos\\\n  ition"}\nrules: [{name: a, kind: derived}]\n',
        "module: &m\n  kind: composition  # glue\nrules:\n- name: a\n",
    ],
)
def test_any_rule_in_any_composition_spelling_counts(tmp_path, text):
    root = _baselined(tmp_path)
    (root / "us-zz" / "policies" / "other.yaml").write_text(text)
    assert check.measure(root)[C]["us-zz/policies/other.yaml"] == 1
    assert check.main(["--root", str(root)]) == 1


@pytest.mark.parametrize(
    ("verification", "section"),
    [
        ("  source_verification:\n    corpus_citation_path: us/statute/1/2\n", None),
        ("  source_verification:\n    corpus_citation_path: '  '\n", U),
        ("  source_verification:\n    corpus_citation_path: [us/statute/1/2]\n", U),
        ("  source_verification:\n    corpus_citation_paths: [us/a/1]\n", U),
        ("", U),
    ],
)
def test_a_provision_home_is_one_non_empty_citation_path(verification, section):
    text = "module:\n  summary: x\n" + verification + "rules:\n  - name: a\n"
    assert check.module_section("m.yaml", check._load(text, "m"), {}) == section


def test_the_word_in_a_summary_or_a_rule_kind_does_not_make_a_composition():
    text = PROVISION.replace("  summary: Joins two modules.\n", "  summary: |\n    kind: composition\n")
    assert not check.is_composition(check._load(text, "m"))
    assert check.module_section("m.yaml", check._load(text, "m"), {}) is None


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("transformations: [{name: added, from: other}]\n", 1),
        ("transformations:\n- name: a\n- name: b\n", 2),
        ("transformations: # note\n  - name: a\n# between\n  - name: b\n", 2),
        ("transformations: []\n", 0),
        ("program: x\n", 0),
    ],
)
def test_transformations_count_in_every_yaml_spelling(text, count):
    assert check.transformation_count(check._load(text, "p")) == count


def test_a_file_that_is_not_yaml_is_an_error_and_not_zero(tmp_path):
    root = _baselined(tmp_path)
    (root / JOIN_PROGRAM).write_text("a: [1\n")
    assert check.main(["--root", str(root)]) == 2
    (root / JOIN_PROGRAM).write_text("transformations: {a: 1}\n")
    assert check.main(["--root", str(root)]) == 2
    (root / JOIN_PROGRAM).write_text(PROGRAM)
    (root / JOIN).write_text("rules: [1\n")
    assert check.main(["--root", str(root)]) == 2


# --- the ratchet: equality with the baseline --------------------------------


def test_an_equal_tree_passes(tmp_path, capsys):
    root = _baselined(tmp_path)
    assert _baseline(root) == BASE
    assert check.main(["--root", str(root)]) == 0
    assert "ok" in capsys.readouterr().out


@pytest.mark.parametrize("path", [JOIN, PIPELINE])
def test_a_higher_rule_count_fails(tmp_path, capsys, path):
    root = _baselined(tmp_path)
    (root / path).write_text((root / path).read_text() + EXTRA_RULE)
    assert check.main(["--root", str(root)]) == 1
    assert f"{path}: 3 rule(s)" in capsys.readouterr().err


def test_a_higher_transformation_count_fails(tmp_path, capsys):
    root = _baselined(tmp_path)
    (root / JOIN_PROGRAM).write_text(PROGRAM.replace("tests: []\n", "  - name: x\n    from: y\n"))
    assert check.main(["--root", str(root)]) == 1
    assert "3 transformation(s)" in capsys.readouterr().err


def test_a_lower_count_must_lower_the_baseline(tmp_path, capsys):
    root = _baselined(tmp_path)
    (root / JOIN).write_text(COMPOSITION.replace("  - name: fixed_rate\n    kind: parameter\n    dtype: Rate\n", ""))
    assert check.main(["--root", str(root)]) == 1
    assert "the tree has 1" in capsys.readouterr().err
    assert check.main(["--root", str(root), "--write"]) == 0
    assert check.main(["--root", str(root)]) == 0
    (root / JOIN).write_text(COMPOSITION)                   # the old allowance is gone
    assert check.main(["--root", str(root)]) == 1


def test_a_removed_file_must_leave_the_baseline(tmp_path):
    root = _baselined(tmp_path)
    (root / JOIN).unlink()
    assert check.main(["--root", str(root)]) == 1
    assert check.main(["--root", str(root), "--write"]) == 0
    assert JOIN not in _baseline(root)[C]


@pytest.mark.parametrize(
    ("text", "section"),
    [(COMPOSITION, C), (UNMARKED, U), (UNCITED_MODULE, U)],
)
def test_a_new_file_with_rules_and_no_home_fails(tmp_path, capsys, text, section):
    root = _baselined(tmp_path)
    (root / "us-zz" / "policies" / "new.yaml").write_text(text)
    assert check.main(["--root", str(root)]) == 1
    assert "us-zz/policies/new.yaml: 2 rule(s)" in capsys.readouterr().err
    assert check.measure(root, check.listed_paths(_baseline(root)))[section]["us-zz/policies/new.yaml"] == 2


def test_a_new_provision_module_passes(tmp_path):
    root = _baselined(tmp_path)
    (root / "us-zz" / "policies" / "new.yaml").write_text(_home(UNMARKED, "us/statute/9"))
    assert check.main(["--root", str(root)]) == 0


@pytest.mark.parametrize(
    ("path", "edited", "section"),
    [
        (JOIN, UNMARKED, C),                           # the marker goes
        (JOIN, PROVISION, C),                          # the marker goes and a citation comes
        (PIPELINE, PROVISION, U),                      # an uncited module gains a citation
    ],
)
def test_a_listed_file_stays_in_its_section(tmp_path, capsys, path, edited, section):
    root = _baselined(tmp_path)
    (root / path).write_text(edited)
    assert check.measure(root, check.listed_paths(_baseline(root)))[section][path] == 2
    assert check.main(["--root", str(root)]) == 0
    capsys.readouterr()
    (root / path).write_text(edited + EXTRA_RULE)
    assert check.main(["--root", str(root)]) == 1
    assert f"{path}: 3 rule(s)" in capsys.readouterr().err and "the baseline allows 2" in "".join(
        check.mismatches(_baseline(root), check.measure(root, check.listed_paths(_baseline(root))))
    )
    # an unlisted file with the same text is not in a section
    (root / "us-zz" / "policies" / "fresh.yaml").write_text(PROVISION)
    assert "us-zz/policies/fresh.yaml" not in str(check.measure(root, check.listed_paths(_baseline(root))))


def test_write_and_the_check_share_one_measurement(tmp_path):
    root = _baselined(tmp_path)
    (root / JOIN).write_text(PROVISION + EXTRA_RULE)
    assert check.main(["--root", str(root), "--write"]) == 0
    assert _baseline(root)[C][JOIN] == 3
    assert check.main(["--root", str(root)]) == 0


def test_a_missing_baseline_is_an_error(tmp_path):
    assert check.main(["--root", str(_tree(tmp_path))]) == 2


# --- the baseline is validated ----------------------------------------------


def _baseline_text(composition: str) -> str:
    return '{"composition_rules": %s, "uncited_module_rules": {}, "program_transformations": {}}' % composition


@pytest.mark.parametrize(
    "text",
    [
        _baseline_text('{"a.yaml": NaN}'),
        _baseline_text('{"a.yaml": Infinity}'),
        _baseline_text('{"a.yaml": -Infinity}'),
        _baseline_text('{"a.yaml": 2.0}'),
        _baseline_text('{"a.yaml": 1e999}'),
        _baseline_text('{"a.yaml": "2"}'),
        _baseline_text('{"a.yaml": true}'),
        _baseline_text('{"a.yaml": null}'),
        _baseline_text('{"a.yaml": 0}'),
        _baseline_text('{"a.yaml": -1}'),
        _baseline_text('{"a.yaml": 1, "a.yaml": 9}'),
        _baseline_text('{"": 1}'),
        _baseline_text("[]"),
        '{"composition_rules": {}, "program_transformations": {}}',
        '{"composition_derived_rules": {}, "uncited_module_rules": {}, "program_transformations": {}}',
        _baseline_text("{}")[:-1] + ', "extra": {}}',
        "[]",
        "not json",
    ],
)
def test_an_invalid_baseline_is_refused(text):
    with pytest.raises(check.InvalidBaseline):
        check.parse_baseline(text)


def test_a_valid_baseline_loads():
    assert check.parse_baseline(_baseline_text('{"a.yaml": 2}')) == {C: {"a.yaml": 2}, U: {}, P: {}}


def test_an_invalid_baseline_is_exit_code_2(tmp_path):
    root = _baselined(tmp_path)
    (root / check.BASELINE_NAME).write_text(_baseline_text('{"%s": NaN}' % JOIN))
    assert check.main(["--root", str(root)]) == 2
    assert check.main(["--root", str(root), "--write"]) == 2


# --- the base revision -------------------------------------------------------


def test_a_baseline_may_not_allow_more_than_the_base_revision():
    lower = {C: {JOIN: 1}, U: {}, P: {}}
    assert check.compare_with_base(BASE, BASE) == []
    assert check.compare_with_base(BASE, lower) == []
    higher = {C: {JOIN: 3}, U: {PIPELINE: 3}, P: {JOIN_PROGRAM: 2}}
    added = {C: {JOIN: 2, "b.yaml": 1}, U: {PIPELINE: 2, "c.yaml": 1}, P: {JOIN_PROGRAM: 2, "q.yaml": 1}}
    assert len(check.compare_with_base(BASE, higher)) == 2
    assert len(check.compare_with_base(BASE, added)) == 3


@pytest.mark.parametrize(("path", "section", "edited"), [(JOIN, C, PROVISION), (PIPELINE, U, PROVISION)])
def test_dropping_a_base_listed_entry_while_rules_remain_fails(tmp_path, path, section, edited):
    root = _baselined(tmp_path)
    (root / path).write_text(edited)
    candidate = json.loads(json.dumps(BASE))
    del candidate[section][path]
    (root / check.BASELINE_NAME).write_text(json.dumps(candidate))  # the entry is deleted by hand
    assert check.main(["--root", str(root)]) == 0                    # the candidate alone passes
    problems = check.check_against_base(root, candidate, BASE)
    assert any("the base baseline lists this file and it still holds 2" in p for p in problems)
    assert any(f"{path}: 2 rule(s)" in p and "not in the baseline" in p for p in problems)


def test_a_base_listed_file_may_leave_when_gone_or_empty(tmp_path):
    root = _baselined(tmp_path)
    (root / JOIN).write_text(IMPORTS_ONLY)
    (root / PIPELINE).unlink()
    assert check.main(["--root", str(root), "--write"]) == 0
    assert check.check_against_base(root, _baseline(root), BASE) == []


class _Repo:
    """A temporary git repository whose base commit holds the check and a baseline."""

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

    def problems(self) -> list[str]:
        """Regenerate the baseline with --write, commit, compare with the base commit."""
        assert check.main(["--root", str(self.root), "--write"]) == 0
        self.commit("candidate")
        base = check.read_base_baseline(self.base, self.git)
        return check.check_against_base(self.root, _baseline(self.root), base)


@pytest.fixture
def repo(tmp_path):
    return _Repo(tmp_path)


def test_an_unchanged_candidate_passes_against_its_base(repo):
    assert repo.problems() == []


@pytest.mark.parametrize("path", [JOIN, PIPELINE])
def test_a_raised_count_with_a_regenerated_baseline_fails_against_the_base(repo, path):
    repo.write(path, (repo.root / path).read_text() + EXTRA_RULE)
    assert any(f"{path}: the baseline allows 3" in p and "base revision allows 2" in p
               for p in repo.problems())


def test_a_raised_transformation_count_fails_against_the_base(repo):
    repo.write(JOIN_PROGRAM, PROGRAM.replace("tests: []\n", "  - name: x\n    from: y\n"))
    assert any("base revision allows 2" in p for p in repo.problems())


@pytest.mark.parametrize("text", [COMPOSITION, UNMARKED, UNCITED_MODULE])
def test_a_new_file_with_a_regenerated_baseline_fails_against_the_base(repo, text):
    repo.write("us-zz/policies/new.yaml", text)
    problems = repo.problems()
    baseline = _baseline(repo.root)
    section = C if text is COMPOSITION else U
    assert "us-zz/policies/new.yaml" in baseline[section]
    assert any("us-zz/policies/new.yaml: the baseline adds this file" in p for p in problems)


def test_a_rewritten_move_without_a_home_is_refused(repo):
    """The reviewer's rename: move, drop the marker, rewrite as flow YAML, regenerate."""
    (repo.root / JOIN).unlink()
    repo.write(MOVED, (
        "format: rulespec/v1\n"
        "module: {summary: Moved., source_verification: {corpus_citation_paths: [a/1, b/2]}}\n"
        "rules: [{name: joined_total, kind: derived}, {name: fixed_rate, kind: parameter}]\n"
    ))
    problems = repo.problems()
    assert any(f"{MOVED}: the baseline adds this file (2 rule(s) in a module without" in p
               for p in problems)


def test_a_move_into_a_module_with_a_home_is_re_homing_and_passes(repo):
    """The same move with one provision citation retires the composition allowance."""
    (repo.root / JOIN).unlink()
    repo.write(MOVED, _home(UNMARKED, "us/statute/5"))
    assert repo.problems() == []
    assert _baseline(repo.root)[C] == {}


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
    assert check.mismatches(baseline, check.measure(ROOT, check.listed_paths(baseline))) == []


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
    base = check.read_base_baseline(resolution.sha, git)
    if base is None:
        pytest.skip(f"bootstrap: {resolution.reason} holds neither the check nor a baseline")
    assert check.check_against_base(ROOT, _baseline(ROOT), base) == []
