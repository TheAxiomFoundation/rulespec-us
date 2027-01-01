"""The list of old files that new files replace one paragraph at a time.

axiom-encode reads ``.axiom/paragraph-replacements.yaml`` and leaves the listed pairs out
of two checks (docs/paragraph-replacements.md there). It can't say which file is older, and
the list of a pull request counts at once. So each change of the list is compared with its
base here: an entry comes in only while the old file stands on the base as the entry says,
and the new one doesn't stand there yet. If the old file is repaired later, its entry gets
the new sha256 in the same change.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

import pytest
import yaml
from test_extend_program_years import ROOT, Files, sha256, years

# isort: split
# test_extend_program_years puts tools on the import path.
import open_sections as tool

LIST = ".axiom/paragraph-replacements.yaml"
FORMAT = "axiom-paragraph-replacements/v1"
LAW_FILE = re.compile(r"[a-z0-9_-]+(?:/(?!\.)[\w.-]+)+(?<!\.test)\.yaml", re.ASCII)
DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
ISSUE = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/issues/[1-9][0-9]*", re.ASCII)


def need(condition: object, what: str) -> None:
    if not condition:
        raise tool.ListError(f"{LIST}: {what}")


def entries(tree: years.Tree) -> dict[str, dict]:
    """The entries by the path of the old file. None without a list. ``ListError`` says what's wrong."""
    text = tree.text(LIST)
    if text is None:
        return {}
    data = tool.loaded(text, LIST, years.builder._SpecLoader)
    need(isinstance(data, dict) and set(data) == {"format", "replacements"}, "it needs format and replacements")
    need(data["format"] == FORMAT and isinstance(data["replacements"], dict), f"it needs format: {FORMAT} and entries")
    for old, entry in data["replacements"].items():
        need(isinstance(old, str) and LAW_FILE.fullmatch(old), f"{old!r} isn't the path of a law file")
        keys = {"sha256", "issue", "paragraphs"}
        need(isinstance(entry, Mapping) and set(entry) == keys, f"{old} needs sha256, issue and paragraphs")
        need(DIGEST.fullmatch(str(entry["sha256"])), f"{old} needs the sha256 of the file")
        need(ISSUE.fullmatch(str(entry["issue"])), f"{old} needs the address of an issue")
        new, below = entry["paragraphs"], old.removesuffix(".yaml") + "/"
        need(isinstance(new, list) and new and all(isinstance(path, str) for path in new), f"{old} needs paragraphs")
        need(len(set(new)) == len(new), f"{old} has a paragraph twice")
        for path in new:
            need(LAW_FILE.fullmatch(path) and path.startswith(below), f"{path} isn't a law file below {below}")
    return data["replacements"]


def pairs(listed: Mapping[str, dict]) -> set[tuple[str, str]]:
    return {(old, new) for old, entry in listed.items() for new in entry["paragraphs"]}


def problems(base: years.Tree, head: years.Tree) -> list[str]:
    """What speaks against the list after a change from ``base`` to ``head``."""
    try:
        listed = entries(head)
    except tool.ListError as error:
        return [str(error)]
    try:
        before = entries(base)
    except tool.ListError:  # A list that doesn't load leaves nothing out, so each entry is new.
        before = {}
    found = []
    for old, entry in listed.items():
        text = head.text(old)
        if text is None:
            found.append(f"{LIST}: {old} is gone, so its entry has to go")
        elif sha256(text) != entry["sha256"]:
            found.append(f"{LIST}: {old} has another sha256. Whoever changes the file changes its entry too")
        elif old in before and before[old]["sha256"] != entry["sha256"] and text == base.text(old):
            found.append(f"{LIST}: {old} doesn't change here, so its entry can't get another sha256")
    for old, new in sorted(pairs(listed) - pairs(before)):
        text = base.text(old)
        if text is None or sha256(text) != listed[old]["sha256"]:
            found.append(f"{LIST}: {old} doesn't stand on main with this sha256, so it can't be listed yet")
        if base.text(new) is not None:
            found.append(f"{LIST}: {new} stands on main already, so it can't be listed as a file to come")
    return list(dict.fromkeys(found))


def test_the_list_of_this_change() -> None:
    changes, note = years.changes_to_check(ROOT, os.environ)
    if not changes:
        pytest.skip(note)
    found = [item for base, head in changes for item in problems(years.Commit(ROOT, base), head)]
    assert not found, "\n".join(found)


# --- the same questions about small trees ---------------------------------------

OLD, A, B = (f"us/regulations/7-cfr/900/{name}.yaml" for name in ("1", "1/a", "1/b"))
ISSUE_URL = "https://github.com/an-owner/rulespec-us/issues/1"


def written(*paragraphs: object, old: object = OLD, text: str = "old", **other: object) -> str:
    entry = {"sha256": sha256(text), "issue": ISSUE_URL, "paragraphs": list(paragraphs)} | other
    return yaml.safe_dump({"format": FORMAT, "replacements": {old: entry}})


@pytest.fixture
def main() -> Files:
    return Files({OLD: "old"})


def changed(tree: Files, **texts: str | None) -> Files:
    new = {**tree, **{globals()[name]: text for name, text in texts.items()}}
    return Files({path: text for path, text in new.items() if text is not None})


def test_an_entry_comes_first_and_its_files_follow(main) -> None:
    listed = changed(main, LIST=written(A, B))
    assert problems(main, main) == [] == problems(main, listed)
    with_a = changed(listed, A="a")
    assert problems(listed, with_a) == [] == problems(with_a, changed(with_a, A="another", B="b"))
    # The entry may also lose a file, or go.
    assert problems(with_a, changed(with_a, LIST=written(A))) == [] == problems(with_a, changed(with_a, LIST=None))


def test_an_entry_can_come_with_its_files(main) -> None:
    assert problems(main, changed(main, LIST=written(A), A="a")) == []


def test_a_file_that_stands_on_main_cannot_be_listed(main) -> None:
    there = changed(main, A="a")
    reason = f"{LIST}: {A} stands on main already, so it can't be listed as a file to come"
    assert problems(there, changed(there, LIST=written(A, B))) == [reason]
    listed = changed(there, LIST=written(B))
    assert problems(listed, changed(listed, LIST=written(A, B))) == [reason]


def test_the_old_file_has_to_stand_on_main_as_it_is(main) -> None:
    for before in (Files(), changed(main, OLD="older")):
        (reason,) = problems(before, changed(main, LIST=written(A)))
        assert reason == f"{LIST}: {OLD} doesn't stand on main with this sha256, so it can't be listed yet"


@pytest.fixture
def landed(main) -> Files:
    """The old file, its entry, and one of the two new files."""
    return changed(main, LIST=written(A, B), A="a")


def test_an_entry_goes_with_its_old_file(landed) -> None:
    gone = f"{LIST}: {OLD} is gone, so its entry has to go"
    assert problems(landed, changed(landed, OLD=None)) == [gone]
    assert problems(landed, changed(landed, OLD=None, LIST=None)) == []


OTHER = f"{LIST}: {OLD} has another sha256. Whoever changes the file changes its entry too"


def test_a_repair_of_the_old_file_changes_its_entry(landed) -> None:
    assert problems(landed, changed(landed, OLD="repaired")) == [OTHER]
    for paragraphs in ((A, B), (B, A), (A,)):
        entry = written(*paragraphs, text="repaired")
        assert problems(landed, changed(landed, OLD="repaired", LIST=entry)) == []
    # Or the entry goes, and the two checks look at the pair again.
    assert problems(landed, changed(landed, OLD="repaired", LIST=None)) == []


def test_a_sha256_does_not_change_without_its_file(landed) -> None:
    assert problems(landed, changed(landed, LIST=written(A, B, text="repaired"))) == [OTHER]
    another = changed(landed, OLD="repaired", LIST=written(A, B, text="something else"))
    assert problems(landed, another) == [OTHER]
    # Somebody forgot the entry. It doesn't come back without a change of the file.
    forgotten = changed(landed, OLD="repaired")
    (reason,) = problems(forgotten, changed(forgotten, LIST=written(A, B, text="repaired")))
    assert reason == f"{LIST}: {OLD} doesn't change here, so its entry can't get another sha256"
    assert problems(forgotten, changed(forgotten, LIST=None)) == []


@pytest.mark.parametrize("there", [True, False])
def test_no_new_file_comes_in_with_a_repair(landed, there) -> None:
    c = A.replace("a.yaml", "c.yaml")
    before = Files({**landed, **({c: "c"} if there else {})})
    found = problems(before, changed(before, OLD="repaired", LIST=written(A, B, c, text="repaired")))
    assert f"{OLD} doesn't stand on main with this sha256" in found[0]
    assert len(found) == 1 + there and (not there or f"{c} stands on main already" in found[1])


WRONG = {
    "an empty file": "",
    "a list": "[a]",
    "each key twice": written(A) + written(A),
    "no yaml": "a: [",
    "a value that can't be built": written(A) + "note: !!bool tru\n",
    "a key more at the top": written(A) + "note: x\n",
    "another format": written(A).replace("/v1", "/v2"),
    "no mapping": f"format: {FORMAT}\nreplacements: [x]\n",
    "another kind of old file": written(A, old="1.yaml"),
    "a number as old file": written(A, old=5),
    "a key less": f"format: {FORMAT}\nreplacements: {{{OLD}: {{sha256: x}}}}\n",
    "an entry that is a word": f"format: {FORMAT}\nreplacements: {{{OLD}: x}}\n",
    "a key more": written(A, note="x"),
    "a short digest": written(A, sha256="0" * 63),
    "no issue": written(A, issue="later"),
    "no paragraph": written(),
    "a word as paragraphs": written(paragraphs=A),
    "a paragraph twice": written(A, A),
    "a file elsewhere": written("us/regulations/7-cfr/901/a.yaml"),
    "the old file itself": written(OLD),
    "a companion test": written(A.replace(".yaml", ".test.yaml")),
    "a way up": written("us/regulations/7-cfr/900/1/../2.yaml"),
    "a number": written(5),
}


@pytest.mark.parametrize("name", WRONG)
def test_a_list_in_another_form_is_refused(main, name) -> None:
    (reason,) = problems(main, changed(main, LIST=WRONG[name]))
    assert reason.startswith(f"{LIST}: ")


def test_after_a_list_that_does_not_load_each_entry_is_new(main) -> None:
    broken = changed(main, LIST="[", A="a")
    assert "already" in problems(broken, changed(broken, LIST=written(A)))[0]


def test_axiom_encode_reads_the_same_lists() -> None:
    reader = pytest.importorskip("axiom_encode.harness.paragraph_replacements")
    assert reader.PARAGRAPH_REPLACEMENTS == LIST
    assert reader.read_replacements(written(A, B).encode()) == entries(Files({LIST: written(A, B)}))
    for text in WRONG.values():
        with pytest.raises(reader.ReplacementsError):
            reader.read_replacements(text.encode())
