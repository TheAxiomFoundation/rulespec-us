"""The ratchet for rules that have no provision as their home (#1153)."""

from __future__ import annotations

import hashlib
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


def _module(*, kind: str = "", home: str | None = None, plural: bool = False, rules: int = 2) -> str:
    lines = ["format: rulespec/v1", "module:", "  summary: A module."]
    if kind:
        lines.append(f"  kind: {kind}")
    if home is not None or plural:
        lines.append("  source_verification:")
        if home is not None:
            lines.append(f"    corpus_citation_path: {home}")
        if plural:
            lines.append("    corpus_citation_paths: [us/a/1, us/b/2]")
    lines.append("imports:\n  - us:statutes/1")
    if rules:
        lines.append("rules:")
        for index in range(rules):
            lines.append(f"  - name: rule_{index}\n    kind: {'parameter' if index % 2 else 'derived'}")
    return "\n".join(lines) + "\n"


GLUE = _module(kind="composition")
PIPELINE = _module(plural=True)
PROVISION = _module(home="us/statute/1/2")


def _program(transformations: int) -> str:
    entries = "".join(f"  - name: t{i}\n    from: s{i}\n" for i in range(transformations))
    return f"program: us-zz/snap\noutputs: [b]\ntransformations:\n{entries}" if entries else "program: x\n"


# --- one file: structure only -------------------------------------------------


@pytest.mark.parametrize(
    ("path", "checked"),
    [
        ("us/policies/a.yaml", True),
        ("us-ca/statutes/x/y.yaml", True),
        ("us/policies/.axiom/glue.yaml", True),          # the engine addresses it
        ("us-ca/regulations/.hidden/deep/a.yaml", True),
        ("us/legislation/a.yaml", True),
        ("programs/us-zz/snap/fy-2026.yaml", True),
        ("us/policies/a.test.yaml", False),             # companion (engine main.rs:715)
        ("us/.axiom/manifest.yaml", False),             # jurisdiction metadata
        ("us-mo/manual/a.yaml", False),                 # not a content root
        ("us/policies/a.yml", False),
        ("tools/x.yaml", False),
        ("US/policies/a.yaml", False),
    ],
)
def test_the_checked_paths_are_the_engine_addressable_modules_and_programs(path, checked):
    assert check.is_checked(path) is checked


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (GLUE, check.Counts(composition=True, homeless=True, rules=2)),
        (PIPELINE, check.Counts(homeless=True, rules=2)),
        (PROVISION, check.Counts(rules=2)),
        (_module(kind="composition", rules=0), check.Counts(composition=True, homeless=True)),
        ('module: {kind: "compos\\u0069tion"}\nrules: [{name: a, kind: parameter}]\n',
         check.Counts(composition=True, homeless=True, rules=1)),
        ("module:\n  summary: |\n    kind: composition\nrules: [{name: a}]\n", check.Counts(homeless=True, rules=1)),
        ("[]\n", check.Counts(homeless=True)),
    ],
)
def test_counts_reads_structure_only(text, expected):
    assert check.counts("us/policies/m.yaml", text) == expected


@pytest.mark.parametrize(
    "home",
    ["'  '", "\"\\t\\n\"", "\"\\u00a0\"", "\"\\u2003\\r\"", "''", "[us/statute/1]", "null", "1"],
)
def test_a_whitespace_or_non_string_citation_is_no_home(home):
    assert check.counts("us/policies/m.yaml", _module(home=home)).homeless


MERGE_HOME = "  {key}: {{source_verification: {{corpus_citation_path: us/statute/42/602}}}}\n"
RULE = "rules:\n- name: program_maximum\n  kind: parameter\n"


@pytest.mark.parametrize("key", ["<<", "!!merge '<<'", "!<tag:yaml.org,2002:merge> '<<'", "!!merge <<"])
def test_a_merge_key_in_a_module_is_refused(key):
    """The engine reads `<<` as an unknown field; PyYAML would merge it into a home."""
    with pytest.raises(check.MergeKey):
        check.counts("us/policies/m.yaml", "module:\n" + MERGE_HOME.format(key=key) + RULE)


def test_a_merge_key_in_a_program_is_refused():
    """The composer's yaml.safe_load expands it into transformations."""
    text = ("program: us/demo\noutputs: [added]\n<<:\n  transformations:\n"
            "    - {pattern: sum_terms, name: added, terms: []}\n")
    with pytest.raises(check.MergeKey):
        check.counts("programs/us/demo.yaml", text)


def test_a_quoted_double_angle_key_is_a_plain_key_and_no_home():
    text = "module:\n" + MERGE_HOME.format(key="'<<'") + RULE
    assert check.counts("us/policies/m.yaml", text) == check.Counts(homeless=True, rules=1)


@pytest.mark.parametrize(
    "kind", ["derived", "'derived_relation'", "derived_relation", "parameter", "data_relation",
             "source_relation", "anything", None],
)
def test_every_rule_kind_counts_and_a_new_homeless_file_with_one_fails(kind):
    rule = "- name: r\n" + (f"  kind: {kind}\n" if kind else "")
    head = check.counts("us/policies/m.yaml", "module: {summary: x}\nrules:\n" + rule)
    assert head == check.Counts(homeless=True, rules=1)
    assert check.problems_for("us/policies/m.yaml", check.Counts(), head, new=True)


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
    assert check.counts("programs/p.yaml", text).transformations == count


@pytest.mark.parametrize("text", ["a: [1\n", "transformations: {a: 1}\n"])
def test_an_unreadable_file_is_an_error_and_not_zero(text):
    with pytest.raises(check.Unreadable):
        check.counts("programs/p.yaml", text)


C = check.Counts


@pytest.mark.parametrize(
    ("base", "head", "new", "fails"),
    [
        (C(True, True, 3), C(True, True, 3), False, False),     # unchanged
        (C(True, True, 3), C(True, True, 2), False, False),     # fewer
        (C(True, True, 3), C(True, True, 4), False, True),      # more
        (C(True, True, 3), C(False, True, 4), False, True),     # marker removed, more
        (C(True, True, 3), C(False, False, 3), False, False),   # marker gone, home added: same
        (C(True, True, 3), C(False, False, 4), False, True),    # ... but not more
        (C(False, True, 3), C(True, True, 3), False, False),    # marker added: same
        (C(False, True, 3), C(True, True, 4), False, True),
        (C(False, True, 3), C(False, False, 4), False, True),   # home added, more
        (C(False, False, 3), C(False, True, 4), False, True),   # home removed, more
        (C(False, False, 3), C(False, False, 9), False, False), # a provision module grows
        (C(False, False, 3), C(True, False, 4), False, True),   # marker added, more
        (C(True, False, 3), C(False, False, 4), False, True),   # a cited composition drops its marker
        (C(True, False, 3), C(False, False, 3), False, False),
        (C(), C(True, True, 1), True, True),                    # a new composition
        (C(), C(False, True, 1), True, True),                   # a new homeless module
        (C(), C(True, True, 0), True, False),                   # imports only
        (C(), C(False, False, 5), True, False),                 # a new provision module
        (C(True, True, 3), C(), False, False),                  # deleted
    ],
)
def test_the_ratchet_for_one_module(base, head, new, fails):
    assert bool(check.problems_for("us/policies/m.yaml", base, head, new=new)) is fails


@pytest.mark.parametrize(("base", "head", "fails"), [(2, 2, False), (2, 1, False), (2, 3, True), (0, 1, True)])
def test_the_ratchet_for_one_program(base, head, fails):
    problems = check.problems_for("programs/p.yaml", C(transformations=base), C(transformations=head), new=False)
    assert bool(problems) is fails


# --- the diff against a real base commit ---------------------------------------

JOIN, PIPE, CITED, NEW = ("us-zz/policies/join.yaml", "us-zz/policies/pipeline.yaml",
                          "us-zz/policies/cited.yaml", "us-zz/policies/new.yaml")
PROGRAM = "programs/us-zz/snap/fy-2026.yaml"


class _Repo:
    def __init__(self, root: Path):
        self.root = root
        self.git = check.git_runner(root)
        self.run("init", "-q", "-b", "main")
        for path, text in ((JOIN, GLUE), (PIPE, PIPELINE), (CITED, PROVISION), (PROGRAM, _program(2)),
                           ("us-zz/policies/join.test.yaml", GLUE)):
            self.write(path, text)
        self.base = self.commit("base")

    def run(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    def commit(self, message: str) -> str:
        self.run("add", "-A")
        self.run("commit", "-qm", message, "--allow-empty")
        return check._text(self.git(["rev-parse", "HEAD"])[1]).strip()

    def write(self, path: str, text: str) -> None:
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)

    def problems(self, base: str | None = None) -> list[str]:
        return check.check(self.root, base or self.base, self.git)


@pytest.fixture
def repo(tmp_path):
    return _Repo(tmp_path)


def test_an_unchanged_tree_and_an_unrelated_change_pass(repo):
    assert repo.problems() == []
    repo.write("README.md", "x\n")
    repo.write("us-zz/policies/join.test.yaml", GLUE + "# edited\n")
    assert repo.problems() == []


@pytest.mark.parametrize("path", [JOIN, PIPE])
def test_a_modified_file_may_fall_and_may_not_rise(repo, path):
    repo.write(path, (repo.root / path).read_text().replace("  - name: rule_1\n    kind: parameter\n", ""))
    assert repo.problems() == []
    repo.write(path, (repo.root / path).read_text() + "  - name: extra\n  - name: extra2\n")
    assert [p.split(":")[0] for p in repo.problems()] == [path]


def test_a_raised_transformation_count_fails(repo):
    repo.write(PROGRAM, _program(3))
    assert repo.problems() == [f"{PROGRAM}: 3 transformation(s) and auto-gated output(s); the base has 2. "
                               "A count may fall; it may not rise."]


def test_a_program_file_may_be_what_it_was_before_mains_last_change(repo):
    glue = (repo.root / JOIN).read_text()
    for count in (1, 0):
        repo.write(PROGRAM, _program(count))
        repo.write(JOIN, glue.replace("  - name: rule_1\n    kind: parameter\n", ""))
        fewer = repo.commit(f"{count} left")
    repo.write("README.md", "Main moves on.\n")
    fewer = repo.commit("something else")
    repo.write(PROGRAM, _program(1))
    assert repo.problems(fewer) == []
    # Not what it was before that, nothing in between, and no module.
    for text in (_program(2), _program(1) + "# more\n"):
        repo.write(PROGRAM, text)
        assert [p.split(":")[0] for p in repo.problems(fewer)] == [PROGRAM]
    repo.write(PROGRAM, _program(1))
    repo.write(JOIN, glue)
    assert [p.split(":")[0] for p in repo.problems(fewer)] == [JOIN]


def _assembled(transformations: int, program: str, more: str = "") -> tuple[str, str]:
    """A request and the program that the composer's script writes from it."""
    request = f"program: us-zz/snap\nprogram_file: {program}\n{more}"
    digest = hashlib.sha256(request.encode()).hexdigest()
    head = f"{check.ASSEMBLED}schema v3.\n# Generator: x\n# Slot map sha256: {digest}\n"
    return request, head + _program(transformations)


REQUIRED = {
    "type": "workflows",
    "ruleset_source_type": "Organization",
    "parameters": {
        "workflows": [{"path": check.CHECK, "repository_id": check.CHECKS_REPOSITORY, "sha": "5" * 40}]
    },
}


def test_an_assembled_program_is_not_counted(repo, monkeypatch):
    monkeypatch.setattr(check, "mains_rules", lambda: json.dumps([REQUIRED]).encode())
    request, text = _assembled(3, PROGRAM)
    repo.write(PROGRAM, text)
    assert len(repo.problems()) == 1  # Without its request it is.
    repo.write(check.request_of(PROGRAM), request)
    assert repo.problems() == []
    repo.write(check.request_of(PROGRAM), request + "until: x\n")
    assert len(repo.problems()) == 1


def test_without_a_required_check_an_assembled_program_is_counted(repo, monkeypatch):
    monkeypatch.setattr(check, "mains_rules", lambda: b"[]")
    request, text = _assembled(3, PROGRAM)
    repo.write(check.request_of(PROGRAM), request)
    repo.write(PROGRAM, text)
    (found,) = repo.problems()
    assert found.startswith(f"{PROGRAM}: 3 transformation(s)")
    assert found.endswith(f"And no rule of the organization requires {check.CHECK} of axiom-encode at a full commit.")


@pytest.mark.parametrize(
    "request_text", ["- x\n", "a: [\n", "x\n", "a: 1\n", "<<: {program_file: p}\n", "program_file: [p]\n"]
)
def test_a_request_that_does_not_name_the_program_changes_nothing(request_text):
    digest = hashlib.sha256(request_text.encode()).hexdigest()
    text = f"{check.ASSEMBLED}schema v3.\n# Slot map sha256: {digest}\n{_program(3)}"
    assert not check.is_assembled(PROGRAM, text, request_text)


def test_only_a_program_file_with_its_own_request_is_assembled():
    request, text = _assembled(3, PROGRAM)
    assert check.is_assembled(PROGRAM, text, request)
    assert not check.is_assembled(PROGRAM, None, request)
    assert not check.is_assembled("programs/us-zz/snap/other.yaml", text, request)
    assert not check.is_assembled("us-zz/policies/a.yaml", *reversed(_assembled(3, "us-zz/policies/a.yaml")))
    # The sha256 stands at the top, not somewhere in the file.
    assert not check.is_assembled(PROGRAM, text.replace("# Slot", "# x\n# x\n# x\n# Slot"), request)


def test_auto_gate_outputs_count_as_emitted_rules(repo):
    """The reviewer's us-ut TANF case: auto-gating adds one uncited wrapper rule."""
    repo.write(PROGRAM, _program(2) + "auto_gate_outputs: [t0]\n")
    assert check.counts(PROGRAM, (repo.root / PROGRAM).read_text()).transformations == 3
    assert repo.problems()
    repo.write(PROGRAM, _program(1) + "auto_gate_outputs: [t0]\n")
    assert repo.problems() == []


def test_a_merge_key_in_a_changed_file_is_a_problem(repo):
    repo.write(NEW, "module:\n" + MERGE_HOME.format(key="!!merge '<<'") + RULE)
    repo.write(PROGRAM, _program(1) + "<<: {transformations: [{name: x}]}\n")
    assert repo.problems() == [
        f"{PROGRAM}: merge keys are not allowed in module or program files; write the mapping out.",
        f"{NEW}: merge keys are not allowed in module or program files; write the mapping out.",
    ]


def test_a_deletion_or_an_empty_file_needs_no_base_contents(repo):
    broken = "us-zz/policies/broken.yaml"
    repo.write(broken, "rules: [\n")
    repo.base = repo.commit("a broken base file")
    (repo.root / broken).unlink()
    assert repo.problems() == []
    repo.write(broken, "rules: []\n")
    assert repo.problems() == []
    repo.write(broken, _module(plural=True, rules=1))
    with pytest.raises(check.Unreadable):          # a positive count needs the base
        repo.problems()


def test_twelve_thousand_long_paths_stay_within_the_argument_limit(tmp_path):
    paths = [f"us-zz/policies/{'x' * 170}/r{i}.yaml" for i in range(12000)]
    for path in paths:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    text = _module(plural=True, rules=1)
    for path in paths:
        (tmp_path / path).write_text(text)
    calls = []

    def git(args, input=None):
        calls.append((list(args), input))
        if args[0] == "diff":
            return 0, "\0".join(paths).encode()
        if args[0] == "ls-files":
            return 0, b""
        if args[0] == "ls-tree":
            return 0, "\0".join(paths).encode()
        if args[0] == "cat-file":
            body = text.encode()
            return 0, b"".join(b"%s blob %d\n%s\n" % (b"0" * 40, len(body), body)
                               for _ in input.splitlines())
        return 1, b""

    assert check.check(tmp_path, "a" * 40, git) == []
    assert max(len("".join(args)) for args, _ in calls) < 1000
    assert [args[0] for args, _ in calls] == ["diff", "ls-files", "ls-tree", "cat-file"]


@pytest.mark.parametrize("text", [GLUE, PIPELINE, _module()])
def test_an_added_file_with_rules_and_no_home_fails_committed_or_untracked(repo, text):
    repo.write(NEW, text)
    assert any(p.startswith(f"{NEW}: 2 rule(s)") and "a new file" in p for p in repo.problems())
    repo.commit("add")
    assert repo.problems()


def test_an_added_provision_module_and_a_deleted_composition_pass(repo):
    repo.write(NEW, _module(home="us/statute/5"))
    (repo.root / JOIN).unlink()
    assert repo.problems() == []


def test_a_hidden_subdirectory_module_is_checked(repo):
    """The reviewer's case: a data_relation glue file under us-zz/policies/.axiom/."""
    repo.write("us-zz/policies/.axiom/glue.yaml", (
        "format: rulespec/v1\nmodule: {summary: Applicant relation}\nrules:\n"
        "- name: applicant_person\n  kind: data_relation\n  data_relation: {arity: 1, arguments: [Person]}\n"
    ))
    assert repo.problems() == [
        "us-zz/policies/.axiom/glue.yaml: 1 rule(s) in a module without a provision home; a new file. "
        "Put each rule in the module of the provision that states it."
    ]


@pytest.mark.parametrize(("rules", "fails"), [(2, False), (1, False), (3, True)])
def test_adding_the_marker_to_an_existing_homeless_module(repo, rules, fails):
    repo.write(PIPE, _module(kind="composition", plural=True, rules=rules))
    assert bool(repo.problems()) is fails


@pytest.mark.parametrize(
    ("text", "fails"),
    [
        (_module(home="us/statute/9"), False),            # composition re-homed, same count
        (_module(home="us/statute/9", rules=3), True),     # ... and one more
        (_module(rules=2), False),                         # marker removed only
        (_module(rules=3), True),
    ],
)
def test_removing_the_marker_or_adding_a_home_keeps_the_class(repo, text, fails):
    repo.write(JOIN, text)
    assert bool(repo.problems()) is fails


def test_removing_the_home_of_a_provision_module_may_not_add_rules(repo):
    repo.write(CITED, _module(plural=True, rules=2))
    assert repo.problems() == []
    repo.write(CITED, _module(plural=True, rules=3))
    assert repo.problems()


def test_the_reviewer_rename_without_a_home_fails_and_with_a_home_passes(repo):
    (repo.root / JOIN).unlink()
    repo.write("us-zz/policies/moved.yaml", (
        "format: rulespec/v1\n"
        "module: {summary: Moved., source_verification: {corpus_citation_paths: [a/1, b/2]}}\n"
        "rules: [{name: rule_0, kind: derived}, {name: rule_1, kind: parameter}]\n"
    ))
    assert repo.problems()
    repo.write("us-zz/policies/moved.yaml", _module(home="us/statute/5"))
    assert repo.problems() == []


def test_concurrent_reductions_merge_into_a_passing_tree(repo):
    """Two branches each remove a different rule from the same composition."""
    five = _module(kind="composition", rules=5).replace("\n  - name:", "\n\n\n  - name:")
    repo.write(JOIN, five)
    repo.base = repo.commit("five rules")
    repo.run("checkout", "-q", "-b", "a")
    repo.write(JOIN, five.replace("  - name: rule_0\n    kind: derived\n", ""))
    assert repo.problems() == []
    repo.commit("drop rule_0")
    repo.run("checkout", "-q", "main")
    repo.run("checkout", "-q", "-b", "b")
    repo.write(JOIN, five.replace("  - name: rule_4\n    kind: derived\n", ""))
    assert repo.problems() == []
    repo.commit("drop rule_4")
    repo.run("merge", "-q", "--no-edit", "a")
    assert check.counts(JOIN, (repo.root / JOIN).read_text()).rules == 3
    assert repo.problems() == []


def test_a_push_with_a_zero_before_compares_with_the_first_parent(repo, tmp_path):
    repo.write(JOIN, _module(kind="composition", rules=3))
    head = repo.commit("raise")
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"before": "0" * 40}))
    env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_PATH": str(event)}
    resolution = check.resolve_base(env, repo.git)
    assert resolution.sha == repo.base and head != repo.base
    assert repo.problems(resolution.sha)


def test_an_unreadable_base_fails_closed(repo):
    repo.write(JOIN, GLUE + "# edited\n")
    with pytest.raises(check.Unreadable):
        repo.problems("f" * 40)


def test_main_exit_codes(repo, capsys):
    root = ["--root", str(repo.root)]
    assert check.main([*root, "--base", repo.base]) == 0
    repo.write(NEW, GLUE)
    assert check.main([*root, "--base", repo.base]) == 1
    assert check.main([*root, "--base", "no-such-ref"]) == 2
    repo.write(JOIN, "rules: [1\n")
    assert check.main([*root, "--base", repo.base]) == 2
    (repo.root / JOIN).write_text(GLUE)
    capsys.readouterr()
    assert check.main([*root, "--report"]) == 0
    assert json.loads(capsys.readouterr().out)["totals"]["composition_rules"] == 4  # JOIN and NEW


def test_report_totals_every_addressable_file(repo):
    repo.write("us-zz/policies/.axiom/glue.yaml", GLUE)
    assert check.report(repo.root) == {
        "totals": {"composition_rules": 4, "homeless_module_rules": 2, "program_emitted_rules": 2},
        "files": {"composition_rules": 2, "homeless_module_rules": 1, "program_emitted_rules": 1},
    }


# --- the base revision of the event --------------------------------------------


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
    with pytest.raises(check.Unreadable):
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
    with pytest.raises(check.Unreadable):
        check.resolve_base(_ci(tmp_path, event, payload), git)


def test_ci_fails_closed_without_an_event_payload():
    env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push"}
    with pytest.raises(check.Unreadable):
        check.resolve_base(env, FakeGit({"HEAD^": SHA_B}))


@pytest.mark.parametrize("before", ["0" * 40, None])
def test_a_push_without_before_falls_back_to_the_first_parent(tmp_path, before):
    payload = {"before": before} if before else {}
    assert check.resolve_base(_ci(tmp_path, "push", payload), FakeGit({"HEAD^": SHA_B})).sha == SHA_B
    with pytest.raises(check.Unreadable):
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
    with pytest.raises(check.Unreadable):
        check.resolve_base({"PROVISION_ROOTED_BASE_REF": "missing"}, git)


# --- the repository ------------------------------------------------------------


def test_the_repository_holds_no_more_unhomed_rules_than_its_base():
    """CI: the event's base commit; an unreadable base fails (not caught)."""
    git = check.git_runner(ROOT)
    resolution = check.resolve_base(os.environ, git)
    if resolution.sha is None:
        pytest.skip(resolution.reason)
    assert check.check(ROOT, resolution.sha, git) == []


def test_auto_gate_outputs_must_be_a_list():
    with pytest.raises(check.Unreadable):
        check.counts("programs/p.yaml", "auto_gate_outputs: t0\n")


def test_a_missing_base_blob_fails_closed():
    def git(args, input=None):
        return 0, b"%s:us/policies/a.yaml missing\n" % (b"a" * 40)

    with pytest.raises(check.Unreadable):
        check.read_base(git, "a" * 40, ["us/policies/a.yaml"])


@pytest.mark.parametrize(
    "path", ["programs/us/review-demo/fy-\n2026.yaml", "us-zz/policies/glue\n.yaml", "us-zz/policies/a\tb.yaml"],
)
def test_a_control_character_in_a_changed_name_is_refused(repo, path):
    """The reviewer's case: a newline hides a program from a line-based check."""
    repo.write(path, _program(1) if path.startswith("programs/") else GLUE)
    assert repo.problems() == [f"{path!r}: a control character in a file name under a checked root is not allowed."]
    repo.commit("add")
    assert repo.problems()


def test_a_batch_gives_each_file_its_own_base(repo):
    """Different blob sizes and classes; the forbidden increase is in a later file."""
    a, b = "us-zz/policies/a.yaml", "us-zz/policies/b.yaml"
    repo.write(a, _module(kind="composition", rules=3))
    repo.write(b, _module(plural=True, rules=1))
    repo.base = repo.commit("a and b")
    repo.write(a, _module(kind="composition", rules=3) + "# edited\n")
    repo.write(b, _module(plural=True, rules=2))
    assert [p.split(":")[0] for p in repo.problems()] == [b]
