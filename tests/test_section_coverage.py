"""Tests for tools/section_coverage.py on a made-up section and release, offline."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "section_coverage.py"
spec = importlib.util.spec_from_file_location("section_coverage", TOOL)
sc = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sc
spec.loader.exec_module(sc)

S = "us/regulation/99/1/7"
HOME = "us/regulations/99-cfr/1/7"
OUTSIDE = "text outside the stored rows"
NOT_FOUND = "not found in the section's text"
LAST_LINE = "This list doesn't say whether the section is whole; a person or a judge does."


def join(*texts: str) -> str:
    return "\n\n".join(texts)


A = "(a) A boat floats."
B1, B2 = "(1) A red boat;", "(2) A blue boat."
B = join("(b) Boats:", B1, B2, "No other boat counts.")
REST = join("(c) No row here.", "(d) Nor here.", "Editorial Note: made up.")
ROWS = {"": join(A, B, REST), "/a": A, "/b": B, "/b/1": B1, "/b/2": B2}


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Trial:
    def __init__(self, folder: Path) -> None:
        self.root, self.corpus = folder / "rulespec-us", folder / "axiom-corpus"
        self.release(
            {"one": self.rows(ROWS), "other": [self.row("us/regulation/99/1/72", "Other.")]}
        )

    def write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def row(self, path: str, body: str, **fields: object) -> dict:
        return {"citation_path": path, "body": body, "ordinal": 0, **fields}

    def rows(self, texts: dict[str, str], **headings: str) -> list[dict]:
        """Rows with their ordinals, in a file order that isn't the section's."""
        made = [
            self.row(S + path, text, ordinal=number, heading=headings.get(path[-1:]))
            for number, (path, text) in enumerate(texts.items())
        ]
        return made[::-1]

    def release(self, files: dict[str, list[dict]], *, escaped: bool = False) -> None:
        artifacts = [{"path": "data/corpus/provisions/us/statute/s.jsonl", "sha256": "0" * 64}]
        for version, rows in files.items():
            text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
            text = text.replace("/", "\\/") if escaped else text
            path = f"data/corpus/provisions/us/regulation/{version}.jsonl"
            self.write(self.corpus / path, text)
            artifacts.append({"path": path, "sha256": sha256(text)})
            lock = {"files": [artifacts[-1]]}
            self.write(
                self.corpus / f".axiom/corpus-locks/us/regulation/{version}.json", json.dumps(lock)
            )
        self.pin({"release": "made-up", "artifacts": artifacts})

    def pin(self, content: dict, name: str = "made-up", digest: str | None = None) -> None:
        digest = digest or sha256(json.dumps(content, sort_keys=True, separators=(",", ":")))
        self.write(self.corpus / f"releases/{name}/{digest}.json", json.dumps({"content": content}))
        keys = (
            f'axiom_corpus_release = "{name}"\naxiom_corpus_release_content_sha256 = "{digest}"\n'
        )
        self.write(self.root / ".axiom/toolchain.toml", f"[toolchain]\n{keys}")

    def rule(self, name: str, *cited: str, plural: bool = False, extra: str = "") -> None:
        cites = f"corpus_citation_path: {cited[0]}" if not plural else ""
        cites = cites or f"corpus_citation_paths: [{', '.join(cited)}]"
        self.write(
            self.root / name,
            f"module:\n{extra}  source_verification:\n    {cites}\nrules: []\n",
        )

    def run(self) -> int:
        return sc.main([S, "--corpus", str(self.corpus), "--root", str(self.root)])


@pytest.fixture
def trial(tmp_path) -> Trial:
    return Trial(tmp_path)


def table(out: str) -> list[list[str]]:
    lines = [line for line in out.splitlines() if line.startswith("| ")]
    return [line[2:-2].split(" | ") for line in lines[2:]]


def place(text: str, body: str = ROWS[""]) -> str:
    start = body.index(text)
    return f"{start + 1} to {start + len(text)}"


def test_rows_stand_once_in_the_order_of_the_section_with_words_length_and_place(trial, capsys):
    assert trial.run() == 0
    out = capsys.readouterr().out
    # Three paragraphs without a row, the reader's case, are one text with its whole length.
    assert table(out) == [
        ["(a)", A, str(len(A)), place(A), "none"],
        ["(b)", " ".join(B.split()), str(len(B)), place(B), "none"],
        ["(b)(1)", B1, str(len(B1)), place(B1), "none"],
        ["(b)(2)", B2, str(len(B2)), place(B2), "none"],
        [OUTSIDE, " ".join(REST.split()), str(len(REST)), place(REST), ""],
    ]
    assert f"### `{S}`: 4 stored rows below it, {len(ROWS['']):,} characters" in out


def test_long_words_are_cut_but_not_the_length(trial, capsys):
    long = "(a) " + "word " * 40 + "| end."
    trial.release({"one": trial.rows({"": long, "/a": long})})
    trial.run()
    (line,) = table(capsys.readouterr().out)
    assert line[1].endswith(" …") and len(line[1]) < 100
    assert line[2] == str(len(long))


def test_repealed_rows_stand_with_their_heading_and_titled_rows_are_found(trial, capsys):
    body = "(e) Repealed. Pub. L. 1. (f) Fleet The fleet counts."
    texts = {"": body, "/e": "", "/f": "The fleet counts.", "/g": ""}
    headings = {"e": "Repealed. Pub. L. 1.", "f": "Fleet", "g": "Reserved"}
    trial.release({"one": trial.rows(texts, **headings)})
    assert trial.run() == 0
    assert table(capsys.readouterr().out) == [
        ["(e)", "no text; heading: Repealed. Pub. L. 1.", "0", "1 to 24", "none"],
        ["(f)", "The fleet counts.", "17", f"26 to {len(body)}", "none"],
        ["(g)", "no text; heading: Reserved", "0", NOT_FOUND, "none"],
    ]


def test_white_space_may_differ_and_a_row_that_is_not_found_stops_nothing(trial, capsys):
    body = "(a) If a boat (1) floats, or (2) sinks. (b) A red boat. (c) End."
    texts = {
        "": body,
        "/a": "(a) If a boat\n\n(1) floats, or\n\n(2)  sinks.",
        "/a/1": "(1) floats,\nor",
        "/b": "(b) A green boat.",
        "/c": "(c) End.",
    }
    trial.release({"one": trial.rows(texts)})
    assert trial.run() == 0
    lines = table(capsys.readouterr().out)
    assert [(line[0], line[3]) for line in lines] == [
        ("(a)", place("(a) If a boat (1) floats, or (2) sinks.", body)),
        ("(a)(1)", place("(1) floats, or", body)),
        ("(b)", NOT_FOUND),
        (OUTSIDE, place("(b) A red boat.", body)),
        ("(c)", place("(c) End.", body)),
    ]


def test_rows_below_a_row_that_is_not_found_stay_before_the_next_one(trial, capsys):
    body = "(a) One. (b) Red. (1) X. (c) Blue. (1) X. (2) Y."
    texts = {"": body, "/a": "(a) One.", "/b": "(b) Green.", "/b/1": "X.", "/b/2": "Y."}
    trial.release({"one": trial.rows(texts | {"/c": "(c) Blue. (1) X. (2) Y."})})
    trial.run()
    places = {line[0]: line[3] for line in table(capsys.readouterr().out)}
    assert places["(b)"] == places["(b)(2)"] == NOT_FOUND
    assert places["(b)(1)"] == place("(1) X.", body)


def test_a_row_is_searched_inside_its_parent_whatever_place_it_claims(trial, capsys):
    body = "(a) X. (b) X."
    rows = trial.rows({"": body, "/a": "(a) X.", "/a/1": "X.", "/b": "(b) X."})
    rows[1]["metadata"] = {"char_start": body.rindex("X.")}
    trial.release({"one": rows})
    trial.run()
    places = {line[0]: line[3] for line in table(capsys.readouterr().out)}
    assert places == {"(a)": "1 to 6", "(a)(1)": "5 to 6", "(b)": "8 to 13"}


def test_files_that_cite_a_row_stand_before_those_that_cite_a_parent_or_a_child(trial, capsys):
    trial.rule(f"{HOME}.yaml", S)
    trial.rule(f"{HOME}/b.yaml", f"{S}/b")
    trial.rule("us/policies/boats/red.yaml", f"{S}/b/1", f"{S}/a", plural=True)
    trial.rule("us-aa/policies/boats/part.yaml", "us/regulation/99/1")
    # The reader's cases: a longer section number, and a place that says another thing.
    trial.rule(f"{HOME}/a.yaml", "us/regulation/99/1/72/a", plural=True)
    trial.rule("us/regulations/99-cfr/1/72.yaml", "us/regulation/99/1/72")
    trial.rule(f"{HOME}/a.test.yaml", f"{S}/a")
    assert trial.run() == 0
    out = capsys.readouterr().out
    red, whole = "`us/policies/boats/red.yaml`", f"`{HOME}.yaml` (parent: the whole section)"
    part, b = "`us-aa/policies/boats/part.yaml` (parent: us/regulation/99/1)", f"`{HOME}/b.yaml`"
    cites = {line[0]: line[4] for line in table(out)}
    assert cites == {
        "(a)": f"{red}, {part}, {whole}",
        "(b)": f"{b}, {part}, {red} (child: (b)(1)), {whole}",
        "(b)(1)": f"{red}, {part}, {whole}, {b} (parent: (b))",
        "(b)(2)": f"{part}, {whole}, {b} (parent: (b))",
        OUTSIDE: "",
    }
    assert (
        f"Files that cite it: `{HOME}.yaml`, {part}, {red} (child: (a)), {red} (child: (b)(1))"
        in out
    )
    assert "/a.yaml" not in out and "72" not in out and ".test.yaml" not in out


def test_each_files_deferrals_are_printed_as_they_stand_in_the_file(trial, capsys):
    first = (
        "  deferred_outputs: # later\n"
        "    - output: us:regulations/99-cfr/1/7/b/9#old_number\n"
        "      reason: >-\n        Not stored,\n        and printed all the same.\n"
    )
    second = "  deferred_outputs:\n  - output: us:policies/boats/red/1#value\n"
    trial.rule(f"{HOME}.yaml", S, extra=first)
    trial.rule("us/policies/boats/red.yaml", f"{S}/a", extra=second)
    trial.rule(f"{HOME}/b.yaml", f"{S}/b")
    assert trial.run() == 0
    out = capsys.readouterr().out
    assert f"\n`{HOME}.yaml`:\n\n```yaml\n{first}```\n" in out
    assert f"\n`us/policies/boats/red.yaml`:\n\n```yaml\n{second}```\n" in out
    assert f"\n`{HOME}/b.yaml`: none\n" in out


def test_the_exit_code_says_only_that_the_list_was_made_and_the_last_line_says_so(trial, capsys):
    assert trial.run() == 0
    assert capsys.readouterr().out.splitlines()[-1] == LAST_LINE


def test_paths_are_compared_after_the_json_is_decoded(trial, capsys):
    trial.run()
    plain = capsys.readouterr().out
    rows = trial.rows(ROWS)
    rows[0]["note"] = "a line separator \u2028 inside a row"
    trial.release({"one": rows, "other": []}, escaped=True)
    assert trial.run() == 0
    assert table(capsys.readouterr().out) == table(plain)


def _another_name(trial: Trial) -> None:
    trial.pin({"release": "another", "artifacts": []})


def _another_form(trial: Trial) -> None:
    trial.pin({"release": "made-up"})


def _another_digest(trial: Trial) -> None:
    trial.pin({"release": "made-up", "artifacts": []}, digest="0" * 64)


def _no_release(trial: Trial) -> None:
    for path in (trial.corpus / "releases/made-up").iterdir():
        path.unlink()


def _a_row_file_emptied(trial: Trial) -> None:
    trial.write(trial.corpus / "data/corpus/provisions/us/regulation/other.jsonl", "")


def _a_row_file_gone(trial: Trial) -> None:
    (trial.corpus / "data/corpus/provisions/us/regulation/other.jsonl").unlink()


def _another_lock(trial: Trial) -> None:
    trial.write(trial.corpus / ".axiom/corpus-locks/us/regulation/other.json", '{"files": []}')


def _the_section_not_stored(trial: Trial) -> None:
    trial.release({"one": trial.rows(ROWS)[:-1]})


def _a_row_twice(trial: Trial) -> None:
    trial.release({"one": trial.rows(ROWS), "two": trial.rows({"/a": A})})


def _a_file_that_is_no_yaml(trial: Trial) -> None:
    trial.write(trial.root / f"{HOME}.yaml", f"module: [{S}\n")


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (_another_name, "isn't the pinned"),
        (_another_digest, "isn't the pinned"),
        (_another_form, "has another form"),
        (_no_release, "can't be read"),
        (_a_row_file_emptied, "other.jsonl or its lock differs"),
        (_a_row_file_gone, "can't be read"),
        (_another_lock, "other.jsonl or its lock differs"),
        (_the_section_not_stored, "has no row"),
        (_a_row_twice, "has two rows"),
        (_a_file_that_is_no_yaml, "isn't readable YAML"),
    ],
)
def test_a_list_that_cannot_be_made_stops_with_a_sentence(trial, capsys, change, words):
    change(trial)
    with pytest.raises(SystemExit) as stopped:
        trial.run()
    assert str(stopped.value.code).startswith("The list can't be made: ")
    assert words in str(stopped.value.code)
    assert capsys.readouterr().out == ""
