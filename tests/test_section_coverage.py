"""Tests for tools/section_coverage.py on a made-up section, offline."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "section_coverage.py"
spec = importlib.util.spec_from_file_location("section_coverage", TOOL)
sc = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sc
spec.loader.exec_module(sc)

S = "us/regulation/99/1/7"
HOME = "us/regulations/99-cfr/1/7"


def _join(*texts: str) -> str:
    return "\n\n".join(texts)


A = "(a) A boat is a thing that floats."
B1, B2 = "(1) A red boat;", "(2) A blue boat."
B = _join("(b) Boats. Only these boats count and no other:", B1, B2, "A boat counts once.")
C1I, C1II = "(i) Its length;", "(ii) Its width."
C1 = _join("(1) The State agency measures:", C1I, C1II)
C2 = "(2) It measures once a year."
C = _join("(c) Measures.", C1, C2)
REST = _join("(d) A paragraph that has no row.", "Editorial Note: made up.")
TEXTS = {
    "": _join(A, B, C, REST),
    "/a": A,
    "/b": B,
    "/b/1": B1,
    "/b/2": B2,
    "/c": C,
    "/c/1": C1,
    "/c/1/i": C1I,
    "/c/1/ii": C1II,
    "/c/2": C2,
}
STORED = ["(a)", "(b)", "(b)(1)", "(b)(2)", "(c)", "(c)(1)", "(c)(1)(i)", "(c)(1)(ii)", "(c)(2)"]


def stored_rows(positions: bool = True) -> list[dict]:
    # The order of the rows in the file isn't the order of the text.
    out = []
    for number, (path, text) in enumerate(TEXTS.items()):
        row = {"citation_path": S + path, "body": text, "ordinal": number, "metadata": {}}
        if path and positions:
            row["metadata"]["char_start"] = TEXTS[""].index(text)
        out.append(row)
    return out[::-1]


def module(cites: str | None = S, extra: str = "", rules: str = "\n  - name: boat\n") -> str:
    source = f"  source_verification:\n    corpus_citation_path: {cites}\n" if cites else ""
    return f"format: rulespec/v1\nmodule:\n  summary: Made up.\n{extra}{source}rules:{rules}"


def defers(*outputs: str) -> str:
    lines = "".join(f"    - output: us:{o}\n      reason: >-\n        Later.\n" for o in outputs)
    return module(extra=f"  deferred_outputs:\n{lines}")


def table(files: dict[str, str], said: str = "", everything: bool = False):
    """The table's (name, state) lines in order, and its problems."""
    names = {(f"{HOME}{n}.yaml" if n[:1] in {"", "/"} else n): text for n, text in files.items()}
    made = sc.Table(
        {row["citation_path"]: row for row in stored_rows()},
        sc.section_files(names.items(), S),
        sc.read_said(said),
        S,
        everything,
    )
    lines = [(name, state) for name, _, _, state in made.lines]
    labels = [name for name, _ in lines]
    assert len(labels) == len(set(labels)), "a line stands there twice"
    rows = [name for name in labels if not name.endswith("]")]
    assert rows == ([n for n in STORED if n in rows] if not everything else STORED)
    return lines, made.problems


REST_SAID = "[1] open It has no row.\n"
SAID = f"(a) nothing A definition.\n(c) open Next run.\n{REST_SAID}"
FILE_B = f"`{HOME}/b.yaml`"


def test_a_settled_section_has_one_line_for_each_statement_and_own_text():
    assert table({"/b": module()}, SAID) == (
        [
            ("(a)", "nothing to compute: A definition."),
            ("(b)", FILE_B),
            ("(b)[1]", "with (b)"),
            ("(b)[2]", "with (b)"),
            ("(c)", "**open**: Next run."),
            ("(c)[1]", "**open**, with (c)"),
            ("[1]", "**open**: It has no row."),
        ],
        [],
    )


def test_all_prints_every_stored_row_once_in_the_order_of_the_text():
    assert table({"/b": module()}, SAID, everything=True) == (
        [
            ("(a)", "nothing to compute: A definition."),
            ("(b)", FILE_B),
            ("(b)[1]", "with (b)"),
            ("(b)(1)", "with (b)"),
            ("(b)(2)", "with (b)"),
            ("(b)[2]", "with (b)"),
            ("(c)", "**open**: Next run."),
            ("(c)[1]", "**open**, with (c)"),
            ("(c)(1)", "**open**, with (c)"),
            ("(c)(1)[1]", "**open**, with (c)"),
            ("(c)(1)(i)", "**open**, with (c)"),
            ("(c)(1)(ii)", "**open**, with (c)"),
            ("(c)(2)", "**open**, with (c)"),
            ("[1]", "**open**: It has no row."),
        ],
        [],
    )


@pytest.mark.parametrize("everything", [False, True])
def test_a_paragraph_without_a_state_is_one_problem_and_its_rows_say_so(everything):
    lines, problems = table({}, "(a) nothing No.\n(b) open No.\n" + REST_SAID, everything)
    assert problems == ["(c): no rule file, and the list doesn't name it"]
    of_c = [line for line in lines if line[0].startswith("(c)")]
    assert of_c[:2] == [("(c)", "NOTHING SAID"), ("(c)[1]", "NOTHING SAID, with (c)")]
    assert {state for _, state in of_c[1:]} == {"NOTHING SAID, with (c)"}
    assert len(of_c) == (7 if everything else 2)


@pytest.mark.parametrize("everything", [False, True])
def test_a_deferred_paragraph_needs_its_own_statement(everything):
    files = {"/b": module(), "/c": defers(f"{HOME[3:]}/c/1#measure", f"{HOME[3:]}/c#total")}
    said = "(a) nothing A definition.\n" + REST_SAID
    lines, problems = table(files, said, everything)
    states = dict(lines)
    assert states["(c)"] == f"`{HOME}/c.yaml`; it defers `us:{HOME[3:]}/c#total`"
    assert states["(c)[1]"] == "with (c)"
    assert states["(c)(1)"] == "NOTHING SAID; the file of (c) leaves it out"
    assert states["(c)(1)[1]"] == "NOTHING SAID, with (c)(1)"
    assert problems == [
        "(c)(1): no rule file, and the list doesn't name it; the file of (c) leaves it out"
    ]
    lines, problems = table(files, said + "(c)(1) open Later.\n", everything)
    states = dict(lines)
    assert problems == []
    assert states["(c)(1)"] == "**open**: Later.; the file of (c) leaves it out"
    assert states["(c)(1)[1]"] == "**open**, with (c)(1)"
    if everything:
        assert states["(c)(1)(i)"] == states["(c)(1)(ii)"] == "**open**, with (c)(1)"
        assert states["(c)(2)"] == "with (c)"


def test_the_file_of_a_deferred_paragraph_is_read_like_any_other():
    files = {
        "/b": module(),
        "/c": defers(f"{HOME[3:]}/c/1#measure"),
        "/c/1": defers(f"{HOME[3:]}/c/1/i#length"),
    }
    lines, problems = table(files, "(a) nothing A definition.\n" + REST_SAID)
    assert lines[4:-1] == [
        ("(c)", f"`{HOME}/c.yaml`"),
        ("(c)[1]", "with (c)"),
        ("(c)(1)", f"`{HOME}/c/1.yaml`; the file of (c) leaves it out"),
        ("(c)(1)[1]", "with (c)(1)"),
        ("(c)(1)(i)", "NOTHING SAID; the file of (c)(1) leaves it out"),
    ]
    assert len(problems) == 1


def test_the_nearest_file_decides_what_is_left_out():
    files = {"/b": module(), "/c": defers(f"{HOME[3:]}/c/1/i#length"), "/c/1": module()}
    said = "(a) nothing A definition.\n" + REST_SAID
    lines, problems = table(files, said, everything=True)
    assert (dict(lines)["(c)(1)(i)"], problems) == ("with (c)(1)", [])


@pytest.mark.parametrize("everything", [False, True])
def test_a_file_below_an_open_paragraph_is_shown(everything):
    lines, problems = table({"/b": module(), "/c/1": module()}, SAID, everything)
    states = dict(lines)
    assert problems == []
    assert states["(c)"] == "**open**: Next run."
    assert states["(c)(1)"] == f"`{HOME}/c/1.yaml`"
    assert states["(c)(1)[1]"] == "with (c)(1)"
    assert states.get("(c)(2)") == ("**open**, with (c)" if everything else None)


def test_words_of_a_whole_list_need_a_state_when_the_list_is_in_parts():
    files, rest = {"/b/1": module()}, SAID + "(b)(2) open Next run.\n"
    lines, problems = table(files, rest)
    assert lines[1:6] == [
        ("(b)", "in parts"),
        ("(b)[1]", "NOTHING SAID"),
        ("(b)(1)", f"`{HOME}/b/1.yaml`"),
        ("(b)(2)", "**open**: Next run."),
        ("(b)[2]", "NOTHING SAID"),
    ]
    assert problems == ["(b)[1]: the list doesn't name it", "(b)[2]: the list doesn't name it"]
    said = rest + f"(b)[1] {HOME}/b/1.yaml Its condition.\n(b)[2] open Later.\n"
    lines, problems = table(files, said)
    assert problems == []
    assert dict(lines)["(b)[1]"] == f"`{HOME}/b/1.yaml`: Its condition."


def test_the_list_can_open_the_words_of_a_list_that_a_file_holds():
    lines, problems = table({"/b": module()}, SAID + "(b)[2] open The file lacks it.\n")
    assert (dict(lines)["(b)[2]"], problems) == ("**open**: The file lacks it.", [])


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (module(rules=" []\n"), "has no rules"),
        (module(extra="  status: deferred\n", rules=" []\n"), "has the status deferred"),
        (module(cites="us/regulation/99/2"), "cites us/regulation/99/2"),
    ],
)
def test_a_file_that_holds_nothing_leaves_its_paragraph_unsettled(text, why):
    note = f"`{HOME}/b.yaml` stands here but {why}"
    lines, problems = table({"/b": text}, SAID)
    assert dict(lines)["(b)"] == f"NOTHING SAID; {note}"
    assert problems == [f"(b): no rule file, and the list doesn't name it; {note}"]
    lines, problems = table({"/b": text}, SAID + "(b) open Later.\n")
    assert (dict(lines)["(b)"], problems) == (f"**open**: Later.; {note}", [])
    # The file above doesn't cover it either.
    lines, problems = table({"/b": module(), "/b/2": text}, SAID)
    assert dict(lines)["(b)(2)"].startswith("NOTHING SAID; ")
    assert len(problems) == 1


def test_a_comment_in_the_yaml_hides_no_deferral():
    text = defers(f"{HOME[3:]}/b/2#blue").replace("outputs:", "outputs: # later")
    lines, problems = table({"/b": text}, SAID)
    assert dict(lines)["(b)(2)"] == "NOTHING SAID; the file of (b) leaves it out"
    assert len(problems) == 1


def test_a_deferral_to_a_paragraph_without_a_row_is_an_error_and_no_line():
    said = SAID + "(b)(3) open Old number.\n"
    lines, problems = table({"/b": defers(f"{HOME[3:]}/b/3#green")}, said, everything=True)
    assert "(b)(3)" not in dict(lines)
    assert problems == [
        "(b)(3) stands in the list, but the table has no such line",
        f"`{HOME}/b.yaml` defers `us:{HOME[3:]}/b/3#green`, but (b)(3) has no stored row",
    ]


def test_the_file_of_the_whole_section_holds_no_paragraph_and_no_piece():
    lines, problems = table({"": module()}, SAID)
    assert dict(lines)["(b)"] == "NOTHING SAID"
    assert len(problems) == 1
    said = SAID.replace("[1] open", f"[1] {HOME}.yaml") + "(b) open Later.\n"
    lines, problems = table({"": module()}, said)
    assert dict(lines)["[1]"] == "NOTHING SAID"
    assert problems[0].startswith(f"[1]: `{HOME}.yaml` is neither open, nothing nor the rule file")


def test_a_file_elsewhere_holds_the_paragraph_that_it_cites():
    files = {
        "us/policies/boats/red.yaml": module(f"{S}/b"),
        "us/policies/boats/other.yaml": module(f"{S}7/a"),
    }
    lines, problems = table(files, SAID)
    assert (dict(lines)["(b)"], problems) == ("`us/policies/boats/red.yaml`", [])


def test_a_file_of_a_paragraph_without_a_row_is_an_error():
    _, problems = table({"/b": module(), "/d": module()}, SAID)
    assert problems == [f"`{HOME}/d.yaml` belongs to (d), which has no stored row"]


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ("(z) open No row.", "(z) stands in the list, but the table has no such line"),
        ("(a)[1] open No rows.", "(a)[1] stands in the list, but the table has no such line"),
        ("(b) open It has a file.", "(b) has a rule file and also stands in the list"),
        (f"(b)(1) {HOME}/b.yaml No.", f"(b)(1): `{HOME}/b.yaml` is neither open nor nothing"),
    ],
)
def test_a_line_of_the_list_that_does_not_fit_is_an_error(line, problem):
    assert table({"/b": module()}, f"{SAID}{line}\n")[1] == [problem]


@pytest.mark.parametrize("line", ["(b) open", "b open Reason.", "(a) open Twice."])
def test_a_line_of_the_list_that_cannot_be_read_stops(line):
    with pytest.raises(SystemExit):
        sc.read_said(f"{SAID}{line}\n")


def test_a_rule_file_that_is_no_yaml_stops():
    with pytest.raises(SystemExit, match="can't be read as YAML"):
        table({"/b": "module: [\n"}, SAID)


class Trial:
    """The same section on disk, for the whole command."""

    def __init__(self, folder: Path) -> None:
        self.corpus, self.root = folder / "corpus", folder / "rulespec-us"
        self.said = folder / "said.txt"
        self.write(self.said, SAID)
        self.write(self.root / ".axiom/toolchain.toml", '[toolchain]\naxiom_corpus_release = "r"\n')
        self.write(self.root / "us/statutes/99/1.yaml", module("us/statute/99/1"))
        scopes = [
            {"jurisdiction": "us", "document_class": kind, "version": version}
            for kind, version in (("regulation", "v1"), ("regulation", "absent"), ("statute", "s"))
        ]
        self.write(self.corpus / "manifests/releases/r.json", json.dumps({"scopes": scopes}))
        self.store(stored_rows())

    def write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def store(self, records: list[dict]) -> None:
        name = "data/corpus/provisions/us/regulation/v1.jsonl"
        text = "".join(json.dumps(row) + "\n" for row in records)
        self.write(self.corpus / name, text)
        lock = {"files": [{"path": name, "sha256": hashlib.sha256(text.encode()).hexdigest()}]}
        self.write(self.corpus / ".axiom/corpus-locks/us/regulation/v1.json", json.dumps(lock))

    def run(self, *flags: str) -> int:
        folders = ["--corpus", str(self.corpus), "--root", str(self.root)]
        return sc.main([S, *folders, "--said", str(self.said), *flags])


@pytest.fixture
def trial(tmp_path, monkeypatch) -> Trial:
    monkeypatch.setitem(sys.modules, "axiom_encode", None)
    made = Trial(tmp_path)
    made.write(made.root / f"{HOME}/b.yaml", module())
    made.write(made.root / f"{HOME}/b.test.yaml", module(rules=" []\n"))
    return made


def test_the_command_prints_the_table_and_ends_with_what_it_does_not_prove(trial, capsys):
    trial.write(trial.root / f"{HOME}.yaml", module())
    assert trial.run() == 0
    out = capsys.readouterr().out
    assert f"| [1] | {' '.join(REST.split())} | {len(REST)} | **open**: It has no row. |" in out
    assert f"which hold nothing here: `{HOME}.yaml`." in out
    assert "1 other `us/regulation` row files of the release weren't there to read" in out
    assert "not compared, `axiom_encode` isn't installed here" in out
    assert "Rows that only have the state of the paragraph above them are left out." in out
    assert "Not settled" not in out
    assert out.endswith(sc.LIMITS + "\n")


def test_the_command_fails_and_says_why_before_the_limits(trial, capsys):
    trial.write(trial.said, "(a) nothing A definition.\n")
    assert trial.run("--all") == 1
    out = capsys.readouterr().out
    assert "- (c): no rule file, and the list doesn't name it\n- [1]: the list doesn't" in out
    assert "are left out" not in out
    assert out.endswith(sc.LIMITS + "\n")


def test_rows_without_a_position_are_found_by_their_text(trial, capsys):
    trial.run("--all")
    table_before = [line for line in capsys.readouterr().out.splitlines() if line[:1] == "|"]
    trial.store(stored_rows(positions=False))
    trial.run("--all")
    assert [
        line for line in capsys.readouterr().out.splitlines() if line[:1] == "|"
    ] == table_before


def test_a_row_that_is_not_in_the_section_text_stops(trial):
    records = stored_rows()
    next(row for row in records if row["body"] == B1)["body"] = "(1) A green boat;"
    trial.store(records)
    with pytest.raises(SystemExit, match="isn't at its place"):
        trial.run()


def test_a_row_file_that_differs_from_its_lock_stops(trial):
    path = trial.corpus / "data/corpus/provisions/us/regulation/v1.jsonl"
    path.write_text(path.read_text() + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="differs from its lock"):
        trial.run()


def test_a_section_that_the_release_does_not_hold_stops(trial):
    trial.store([row for row in stored_rows() if row["citation_path"] != S])
    with pytest.raises(SystemExit, match="has no row"):
        trial.run()


def test_the_encoders_three_checks_run_on_the_files_of_the_section(trial, capsys, monkeypatch):
    trial.write(trial.root / f"{HOME}/b/1.yaml", module())
    trial.write(trial.root / "us/policies/boats/red.yaml", module(f"{S}/c"))
    trial.write(trial.root / "us/policies/boats/red/other.yaml", module("us/regulation/99/2"))
    ran = {"children": [], "placement": [], "sibling": []}

    def children(text, *, rules_file, policy_repo_path):
        ran["children"].append(rules_file.relative_to(trial.root).as_posix())
        assert policy_repo_path == trial.root.resolve() / "us"
        # Like the encoder: every file below the file, whatever it cites.
        return [
            f"Child fragment re-encoded: also used by `{p.relative_to(policy_repo_path)}`"
            for p in sorted(rules_file.with_suffix("").rglob("*.yaml"))
        ]

    def placement(text, *, rules_file):
        assert rules_file.is_file() and not rules_file.is_relative_to(trial.root)
        ran["placement"].append(rules_file.name)
        return [f"Upstream placement violation: {rules_file.name}", "another check's words"]

    def sibling(text, rules_file):
        assert rules_file.is_file() and not rules_file.is_relative_to(trial.root)
        ran["sibling"].append(rules_file.name)
        return [f"Sibling rule name collision: {rules_file.name}"]

    pipeline = types.ModuleType("validator_pipeline")
    pipeline.find_child_fragment_reencoding_issues = children
    pipeline.find_upstream_placement_issues = placement
    pipeline.find_sibling_rule_name_collision_issues = sibling
    harness = types.ModuleType("axiom_encode.harness")
    harness.validator_pipeline = pipeline
    package = types.ModuleType("axiom_encode")
    package.harness, package.__version__ = harness, "9.9"
    for name, value in {"axiom_encode": package, "axiom_encode.harness": harness}.items():
        monkeypatch.setitem(sys.modules, name, value)

    trial.write(trial.said, "(a) nothing A definition.\n" + REST_SAID)
    assert trial.run() == 1
    out = capsys.readouterr().out
    red = "us/policies/boats/red.yaml"
    assert ran["children"] == [red, f"{HOME}/b.yaml", f"{HOME}/b/1.yaml"]
    assert ran["placement"] == ran["sibling"] == ["red.yaml", "b.yaml", "1.yaml"]
    clashes = out.split("**Name clashes**\n\n")[1].split("\n\n")[0].splitlines()
    want = []
    for file in ran["children"]:
        if file == f"{HOME}/b.yaml":
            child = f"{HOME}/b/1.yaml".removeprefix("us/")
            want.append(f"- `{file}`: Child fragment re-encoded: also used by `{child}`")
        want.append(f"- `{file}`: Upstream placement violation: {Path(file).name}")
        want.append(f"- `{file}`: Sibling rule name collision: {Path(file).name}")
    assert clashes == want
    assert "compared by axiom-encode 9.9 in 3 files" in out
    assert "Not settled" not in out
