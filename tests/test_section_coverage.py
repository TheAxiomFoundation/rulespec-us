"""Tests for tools/section_coverage.py on made-up sections, offline."""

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
LEAD = "(b) Boats. Only these boats count and no other boat counts:"
ONE = "(1) A red boat;"
TWO = "(2) A blue boat."
CLOSE = "A boat under (b) counts once."
B = "\n\n".join([LEAD, ONE, TWO, CLOSE])
A = "(a) A boat is a thing that floats."
C = "(c) A paragraph that has no row."
NOTE = "Editorial Note: made up."
BODY = "\n\n".join([A, B, C, NOTE])


def rows(**spans: bool) -> list[dict]:
    texts = {S: BODY, f"{S}/a": A, f"{S}/b": B, f"{S}/b/1": ONE, f"{S}/b/2": TWO}
    out = []
    for number, (path, text) in enumerate(texts.items()):
        row = {"citation_path": path, "body": text, "ordinal": number, "metadata": {}}
        if path != S and spans.get("spans", True):
            row["metadata"]["char_start"] = BODY.index(text)
        out.append(row)
    return out


class Trial:
    def __init__(self, folder: Path) -> None:
        self.corpus, self.root = folder / "corpus", folder / "rulespec-us"
        self.write(self.root / ".axiom/toolchain.toml", '[toolchain]\naxiom_corpus_release = "r"\n')
        self.write(self.root / "us/statutes/99/1.yaml", module("us/statute/99/1"))
        scopes = [
            {"jurisdiction": "us", "document_class": kind, "version": version}
            for kind, version in (("regulation", "v1"), ("regulation", "absent"), ("statute", "s"))
        ]
        self.write(self.corpus / "manifests/releases/r.json", json.dumps({"scopes": scopes}))
        self.store(rows())

    def write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def store(self, records: list[dict]) -> None:
        name = "data/corpus/provisions/us/regulation/v1.jsonl"
        text = "".join(json.dumps(row) + "\n" for row in records)
        self.write(self.corpus / name, text)
        lock = {"files": [{"path": name, "sha256": hashlib.sha256(text.encode()).hexdigest()}]}
        self.write(self.corpus / ".axiom/corpus-locks/us/regulation/v1.json", json.dumps(lock))

    def rule(self, name: str, cites: str = S, extra: str = "") -> None:
        self.write(self.root / f"{HOME}{name}.yaml", module(cites, extra))

    def run(self, capsys, said: str, *flags: str) -> tuple[int, dict[str, str], str]:
        self.write(self.corpus.parent / "said.txt", said)
        code = sc.main(
            [S, "--corpus", str(self.corpus), "--root", str(self.root)]
            + ["--said", str(self.corpus.parent / "said.txt"), *flags]
        )
        out = capsys.readouterr().out
        cells = [
            line.strip("| ").split(" | ") for line in out.splitlines() if line[:3] in ("| (", "| [")
        ]
        return code, {cell[0]: cell[-1] for cell in cells}, out


def module(cites: str, extra: str = "") -> str:
    return (
        "format: rulespec/v1\nmodule:\n"
        f"{extra}  source_verification:\n    corpus_citation_path: {cites}\nrules: []\n"
    )


@pytest.fixture
def trial(tmp_path, monkeypatch) -> Trial:
    monkeypatch.setitem(sys.modules, "axiom_encode", None)
    return Trial(tmp_path)


SAID = "(a) nothing A definition.\n[1] open It has no row.\n"


def test_a_settled_section_passes_and_names_every_line(trial, capsys):
    trial.rule("/b")
    code, lines, out = trial.run(capsys, SAID)
    assert code == 0
    assert lines == {
        "(a)": "nothing to compute: A definition.",
        "(b)": f"`{HOME}/b.yaml`",
        "(b)[1]": "with (b)",
        "(b)[2]": "with (b)",
        "[1]": "**open**: It has no row.",
    }
    assert "Not settled" not in out
    assert "1 other `us/regulation` row files of the release weren't there to read" in out


def test_text_that_no_row_holds_is_one_line_with_its_words_and_length(trial, capsys):
    trial.rule("/b")
    _, _, out = trial.run(capsys, SAID)
    piece = f"{C}\n\n{NOTE}"
    assert f"| [1] | {C} {NOTE} | {len(piece)} | " in out


def test_a_paragraph_without_a_statement_fails(trial, capsys):
    code, lines, out = trial.run(capsys, SAID)
    assert code == 1
    assert lines["(b)"] == "NOTHING SAID"
    assert "- (b): no rule file, and the list doesn't name it" in out


def test_words_of_a_whole_list_need_a_statement_when_the_list_is_in_parts(trial, capsys):
    trial.rule("/b/1")
    code, lines, _ = trial.run(capsys, SAID + "(b)(2) open Next run.\n")
    assert code == 1
    assert (lines["(b)"], lines["(b)[1]"], lines["(b)[2]"]) == ("in parts:", *["NOTHING SAID"] * 2)
    said = (
        SAID + f"(b)(2) open Next run.\n(b)[1] {HOME}/b/1.yaml Its condition.\n(b)[2] open Later.\n"
    )
    code, lines, _ = trial.run(capsys, said)
    assert code == 0
    assert lines["(b)[1]"] == f"`{HOME}/b/1.yaml`: Its condition."
    assert lines["(b)[2]"] == "**open**: Later."


def test_the_list_can_open_the_words_of_a_list_that_a_file_holds(trial, capsys):
    trial.rule("/b")
    code, lines, _ = trial.run(capsys, SAID + "(b)[2] open The file doesn't hold it.\n")
    assert (code, lines["(b)[2]"]) == (0, "**open**: The file doesn't hold it.")


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("(z) open No such paragraph.", "(z) stands in the list, but the table has no such line"),
        ("(b) open It has a file.", "(b) has a rule file and also stands in the list"),
        (f"(b)[1] {HOME}/x.yaml No such file.", "is neither open, nothing nor a rule file"),
    ],
)
def test_a_statement_that_does_not_fit_fails(trial, capsys, line, message):
    trial.rule("/b")
    code, _, out = trial.run(capsys, SAID + line + "\n")
    assert code == 1
    assert message in out


@pytest.mark.parametrize("line", ["(b) open", "b open Reason.", "(a) open Twice."])
def test_a_line_of_the_list_that_cannot_be_read_stops(trial, capsys, line):
    with pytest.raises(SystemExit):
        trial.run(capsys, SAID + line + "\n")


def test_a_file_for_a_whole_paragraph_needs_no_piece_as_a_state(trial, capsys):
    trial.rule("/b/1")
    code, _, out = trial.run(
        capsys, f"(a) {HOME}/b/1.yaml No.\n[1] open No row.\n(b) open Later.\n"
    )
    assert code == 1
    assert f"- (a): `{HOME}/b/1.yaml` is neither open, nothing nor a rule file" in out


def test_a_paragraph_that_its_file_leaves_out_needs_its_own_statement(trial, capsys):
    extra = (
        "  deferred_outputs:\n"
        "    - output: us:regulations/99-cfr/1/7/b/2#blue_boat\n      reason: >-\n        Later.\n"
        "    - output: us:regulations/99-cfr/1/7/b#boat_total\n"
    )
    trial.rule("/b", extra=extra)
    code, lines, _ = trial.run(capsys, SAID)
    assert code == 1
    assert lines["(b)"] == f"`{HOME}/b.yaml`; it defers `boat_total`"
    assert lines["(b)(2)"] == "NOTHING SAID"
    code, lines, _ = trial.run(capsys, SAID + "(b)(2) open Next run.\n")
    assert (code, lines["(b)(2)"]) == (0, "**open**: Next run. (left out by the file of (b))")


def test_a_file_without_rules_holds_nothing(trial, capsys):
    trial.rule("/b", extra="  status: deferred\n")
    code, lines, out = trial.run(capsys, SAID)
    assert (code, lines["(b)"]) == (1, "NOTHING SAID")
    assert "has the status deferred: it holds nothing" in out


def test_the_file_of_the_whole_section_holds_nothing_in_the_table(trial, capsys):
    trial.rule("")
    code, lines, out = trial.run(capsys, SAID)
    assert (code, lines["(b)"]) == (1, "NOTHING SAID")
    assert f"Files of the whole section, not counted below: `{HOME}.yaml`." in out


def test_a_file_elsewhere_holds_the_paragraph_that_it_cites(trial, capsys):
    trial.write(trial.root / "us/policies/boats/red.yaml", module(f"{S}/b"))
    trial.write(trial.root / "us/policies/boats/red.test.yaml", module(f"{S}/a"))
    trial.write(trial.root / "us/policies/boats/other.yaml", module(f"{S}7/a"))
    code, lines, _ = trial.run(capsys, SAID)
    assert (code, lines["(b)"]) == (0, "`us/policies/boats/red.yaml`")


def test_a_file_at_a_place_without_a_row_or_with_another_citation_fails(trial, capsys):
    trial.rule("/b")
    trial.rule("/c")
    trial.rule("/a", cites="us/regulation/99/2")
    code, _, out = trial.run(capsys, "[1] open It has no row.\n")
    assert code == 1
    assert f"`{HOME}/c.yaml` stands at (c), which has no stored row" in out
    assert f"`{HOME}/a.yaml` stands at {S}/a but cites us/regulation/99/2" in out


def test_all_prints_every_stored_row(trial, capsys):
    trial.rule("/b")
    code, lines, _ = trial.run(capsys, SAID, "--all")
    assert code == 0
    assert [k for k in lines if k.startswith("(b)")] == [
        "(b)",
        "(b)[1]",
        "(b)(1)",
        "(b)(2)",
        "(b)[2]",
    ]


def test_rows_without_a_position_are_found_by_their_text(trial, capsys):
    trial.rule("/b")
    before = trial.run(capsys, SAID, "--all")[1]
    trial.store(rows(spans=False))
    assert trial.run(capsys, SAID, "--all")[1] == before


def test_a_row_that_is_not_in_the_section_text_stops(trial, capsys):
    records = rows()
    records[3]["body"] = "(1) A green boat;"
    trial.store(records)
    with pytest.raises(SystemExit, match="isn't at its place"):
        trial.run(capsys, SAID)


def test_a_row_file_that_differs_from_its_lock_stops(trial, capsys):
    path = trial.corpus / "data/corpus/provisions/us/regulation/v1.jsonl"
    path.write_text(path.read_text() + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="differs from its lock"):
        trial.run(capsys, SAID)


def test_a_section_that_the_release_does_not_hold_stops(trial, capsys):
    trial.store(rows()[1:])
    with pytest.raises(SystemExit, match="has no row"):
        trial.run(capsys, SAID)


def test_the_encoders_checks_report_clashes_of_names(trial, capsys, monkeypatch):
    trial.rule("")
    trial.rule("/b")
    seen = []

    def children(text, *, rules_file, policy_repo_path):
        seen.append((rules_file.relative_to(trial.root).as_posix(), policy_repo_path.name))
        return ["Child fragment re-encoded: boats"] if rules_file.name == "7.yaml" else []

    def placement(text, *, rules_file):
        assert rules_file.is_file() and not rules_file.is_relative_to(trial.root)
        return ["Upstream placement violation: rule `x`", "another check's words"]

    pipeline = types.ModuleType("validator_pipeline")
    pipeline.find_child_fragment_reencoding_issues = children
    pipeline.find_upstream_placement_issues = placement
    pipeline.find_sibling_rule_name_collision_issues = lambda text, rules_file: []
    harness = types.ModuleType("axiom_encode.harness")
    harness.validator_pipeline = pipeline
    package = types.ModuleType("axiom_encode")
    package.harness, package.__version__ = harness, "9.9"
    for name, value in {"axiom_encode": package, "axiom_encode.harness": harness}.items():
        monkeypatch.setitem(sys.modules, name, value)
    code, _, out = trial.run(capsys, SAID)
    assert code == 1
    assert seen == [(f"{HOME}.yaml", "us"), (f"{HOME}/b.yaml", "us")]
    assert "compared by axiom-encode 9.9 in 2 files" in out
    assert f"- `{HOME}.yaml`: Child fragment re-encoded: boats" in out
    assert out.count("Upstream placement violation") == 2
    assert "another check's words" not in out


def test_without_the_encoder_the_table_says_that_names_were_not_compared(trial, capsys):
    trial.rule("/b")
    assert "not compared, `axiom_encode` isn't installed here" in trial.run(capsys, SAID)[2]
