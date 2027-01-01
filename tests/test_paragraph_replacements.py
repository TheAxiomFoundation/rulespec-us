"""The list of old files that new files replace one paragraph at a time.

What ``.axiom/paragraph-replacements.yaml`` does stands in axiom-encode,
docs/paragraph-replacements.md. Nothing there can say which file is older, and the list of
a pull request counts at once. So each change of the list is compared with its base here:
a pair comes in only while the old file stands on the base as the entry says, and the new
one doesn't stand there yet. It may also come back as it stood in an earlier list, so that
a change can be undone. It leaves only when one of its files is gone. If the old file is
repaired, its entry gets the new sha256 in the same change, or had it before as
``next_sha256``.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Iterable, Iterator, Mapping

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
        keys, named = {"sha256", "issue", "paragraphs"}, isinstance(entry, Mapping)
        need(named and set(entry) - {"next_sha256"} == keys, f"{old} needs sha256, issue and paragraphs")
        need(DIGEST.fullmatch(str(entry["sha256"])), f"{old} needs the sha256 of the file")
        if "next_sha256" in entry:
            other = DIGEST.fullmatch(str(entry["next_sha256"])) and entry["next_sha256"] != entry["sha256"]
            need(other, f"{old} needs another sha256 under next_sha256, or no such key")
        need(ISSUE.fullmatch(str(entry["issue"])), f"{old} needs the address of an issue")
        new, below = entry["paragraphs"], old.removesuffix(".yaml") + "/"
        need(isinstance(new, list) and new and all(isinstance(path, str) for path in new), f"{old} needs paragraphs")
        need(len(set(new)) == len(new), f"{old} has a paragraph twice")
        for path in new:
            need(LAW_FILE.fullmatch(path) and path.startswith(below), f"{path} isn't a law file below {below}")
    return data["replacements"]


def pairs(listed: Mapping[str, dict]) -> set[tuple[str, str]]:
    return {(old, new) for old, entry in listed.items() for new in entry["paragraphs"]}


def digests(entry: Mapping) -> set[str]:
    """Those of the old file for which the entry counts."""
    return {entry[key] for key in ("sha256", "next_sha256") if key in entry}


def stood(old: str, new: str, digest: str, lists: Iterable[years.Tree]) -> bool:
    """Whether one of these lists had the pair with this sha256."""
    for tree in lists:
        try:
            entry = entries(tree).get(old)
        except tool.ListError:
            continue
        if entry and digest in digests(entry) and new in entry["paragraphs"]:
            return True
    return False


def lists_before(base: years.Commit) -> Iterator[years.Commit]:
    """Main after each change of the list, the last one first."""
    for sha in years.git(base.root, "rev-list", "--first-parent", base.sha, "--", LIST).split():
        yield years.Commit(base.root, sha)


def problems(base: years.Tree, head: years.Tree, earlier: Callable[[], Iterable[years.Tree]] = tuple) -> list[str]:
    """What speaks against the list after a change from ``base`` to ``head``.

    ``earlier`` gives the trees with the lists that main had before.
    """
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
        elif sha256(text) not in digests(entry):
            found.append(f"{LIST}: {old} has another sha256. Whoever changes the file changes its entry too")
        elif old in before and sha256(text) not in digests(before[old]) and text == base.text(old):
            found.append(f"{LIST}: {old} doesn't change here, so its entry can't get another sha256")
    for old, new in sorted(pairs(before) - pairs(listed)):
        if head.text(old) is not None and head.text(new) is not None:
            found.append(f"{LIST}: {old} and {new} both stand, so the pair stays in the list")
    for old, new in sorted(pairs(listed) - pairs(before)):
        text, entry = head.text(old), listed[old]
        if text is not None and stood(old, new, sha256(text), earlier()):
            continue
        # Only an entry that stands on main already counts for the next sha256 too.
        counts = digests(entry) if old in before else {entry["sha256"]}
        if text is None or text != base.text(old) or sha256(text) not in counts:
            found.append(f"{LIST}: {old} doesn't stand on main with this sha256, so it can't be listed yet")
        if base.text(new) is not None:
            found.append(f"{LIST}: {new} stands on main already, so it can't be listed as a file to come")
    return list(dict.fromkeys(found))


def test_the_list_of_this_change() -> None:
    changes, note = years.changes_to_check(ROOT, os.environ)
    if not changes:
        pytest.skip(note)
    found = []
    for base, head in changes:
        before = years.Commit(ROOT, base)
        found += problems(before, head, lambda before=before: lists_before(before))
    assert not found, "\n".join(found)


# --- the same questions about small trees ---------------------------------------

OLD, A, B, C = (f"us/regulations/7-cfr/900/{name}.yaml" for name in ("1", "1/a", "1/b", "1/c"))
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
    # The entry may lose a file that doesn't stand yet.
    assert problems(with_a, changed(with_a, LIST=written(A))) == []


def test_a_pair_leaves_the_list_only_with_one_of_its_files(main) -> None:
    both = changed(main, LIST=written(A, B), A="a", B="b")
    stays = [f"{LIST}: {OLD} and {new} both stand, so the pair stays in the list" for new in (A, B)]
    assert problems(both, changed(both, LIST=None)) == stays
    assert problems(both, changed(both, LIST=written(B))) == stays[:1]
    assert problems(both, changed(both, LIST=written(B), A=None)) == []
    assert problems(both, changed(both, LIST=None, OLD=None)) == []
    # Also not with a repair.
    repaired = changed(both, OLD="repaired", LIST=written(A, text="repaired"))
    assert problems(both, repaired) == stays[1:]


def test_a_pair_may_come_back_as_it_stood_in_an_earlier_list(main) -> None:
    both = changed(main, LIST=written(A), A="a")
    gone = changed(both, LIST=None, OLD=None)
    assert len(problems(gone, both)) == 2
    lists = (changed(main, LIST="["), changed(main, LIST=written(B)), both)
    assert problems(gone, both, lambda: lists) == []
    # Not with another sha256, and not with another file.
    other = changed(both, OLD="other", LIST=written(A, text="other"))
    assert len(problems(gone, other, lambda: lists)) == 2
    with_c = changed(both, LIST=written(A, C))
    (reason,) = problems(gone, with_c, lambda: lists)
    assert f"{OLD} doesn't stand on main" in reason


def test_git_gives_the_earlier_lists_of_main(tmp_path) -> None:
    def git(*args: str) -> str:
        who = ("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
        ran = subprocess.run(["git", "-C", str(tmp_path), *who, *args], capture_output=True, text=True, check=True)
        return ran.stdout.strip()

    def commit(**texts: str | None) -> years.Commit:
        for name, text in texts.items():
            file = tmp_path / globals()[name]
            file.parent.mkdir(parents=True, exist_ok=True)
            file.unlink() if text is None else file.write_text(text)
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "change")
        return years.Commit(tmp_path, git("rev-parse", "HEAD"))

    git("init", "-q", "--template=", "-b", "main")
    commit(OLD="old")
    commit(LIST=written(A), A="a")
    # A list that only a branch had doesn't count, only what its merge brought to main.
    git("switch", "-q", "-c", "side")
    only_there = commit(LIST=written(A, B))
    merged = commit(LIST=written(A, C))
    git("switch", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "merge", "side")
    gone = commit(OLD=None, LIST=None)
    found = [entries(tree) for tree in lists_before(gone)]
    assert found == [{}, entries(merged), entries(Files({LIST: written(A)}))]
    assert entries(only_there) not in found
    git("revert", "-n", "HEAD")
    back = commit()
    assert problems(gone, back, lambda: lists_before(gone)) == []
    # The list of the change itself is no earlier one.
    assert [entries(tree) for tree in lists_before(gone)] == found
    years._reader(tmp_path).communicate()  # Ends the Git process for this repository.
    years._reader.cache_clear()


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


def test_a_sha256_does_not_change_without_its_file(landed) -> None:
    assert problems(landed, changed(landed, LIST=written(A, B, text="repaired"))) == [OTHER]
    another = changed(landed, OLD="repaired", LIST=written(A, B, text="something else"))
    assert problems(landed, another) == [OTHER]
    # Main has a repair without its entry. Only undoing it helps.
    forgotten = changed(landed, OLD="repaired")
    for entry in (written(A, B, text="repaired"), written(A, B, next_sha256=sha256("repaired"))):
        (reason,) = problems(forgotten, changed(forgotten, LIST=entry))
        assert reason == f"{LIST}: {OLD} doesn't change here, so its entry can't get another sha256"
    assert problems(forgotten, changed(forgotten, OLD="old")) == []


def test_a_signed_run_can_repair_the_old_file(landed) -> None:
    """The entry names the repaired file first. It may stay so until somebody changes it."""
    repaired = sha256("repaired")
    named = changed(landed, LIST=written(A, B, next_sha256=repaired))
    assert problems(landed, named) == []
    after = changed(named, OLD="repaired")
    assert problems(named, after) == [] == problems(after, changed(after, B="b"))
    assert problems(after, named) == []  # Undone.
    assert problems(named, changed(named, OLD="something else")) == [OTHER]
    # Then it gets the place of the first one.
    renewed = changed(after, LIST=written(A, B, text="repaired"))
    assert problems(after, renewed) == []
    assert problems(named, changed(named, LIST=written(A, B, text="repaired"))) == [OTHER]
    assert problems(after, changed(after, LIST=written(A, B))) == [OTHER]
    # And it can be undone after that too, with the entry.
    assert problems(renewed, after) == [] == problems(renewed, named)


def test_an_entry_that_waits_for_a_repair_takes_further_files(landed) -> None:
    repaired = sha256("repaired")
    named = changed(landed, LIST=written(A, B, next_sha256=repaired))
    more = written(A, B, C, next_sha256=repaired)
    assert problems(named, changed(named, LIST=more)) == []
    after = changed(named, OLD="repaired")
    assert problems(after, changed(after, LIST=more)) == []
    # A first entry has the sha256 that the file has on main.
    first = Files({OLD: "old"})
    (reason,) = problems(first, changed(first, LIST=written(A, text="x", next_sha256=sha256("old"))))
    assert f"{OLD} doesn't stand on main with this sha256" in reason


def test_a_closed_section_comes_back_only_as_it_was(main) -> None:
    both = changed(main, LIST=written(A), A="a")
    gone = changed(both, LIST=None, OLD=None)
    named = written(A, next_sha256=sha256("repaired"))
    back = changed(both, OLD="repaired", LIST=named)
    assert len(problems(gone, back, lambda: (both,))) == 2
    # An earlier list may have named the repair.
    assert problems(gone, back, lambda: (both, changed(both, LIST=named))) == []


NOT_YET = f"{LIST}: {OLD} doesn't stand on main with this sha256, so it can't be listed yet"


def test_a_named_repair_brings_no_further_file(landed) -> None:
    entry = written(A, B, C, next_sha256=sha256("repaired"))
    assert problems(landed, changed(landed, OLD="repaired", LIST=entry)) == [NOT_YET]


def test_a_named_repair_does_not_come_with_the_first_entry(main) -> None:
    entry = written(A, next_sha256=sha256("repaired"))
    assert problems(main, changed(main, OLD="repaired", LIST=entry)) == [NOT_YET]


@pytest.mark.parametrize("there", [True, False])
def test_no_new_file_comes_in_with_a_repair(landed, there) -> None:
    before = changed(landed, C="c" if there else None)
    found = problems(before, changed(before, OLD="repaired", LIST=written(A, B, C, text="repaired")))
    assert f"{OLD} doesn't stand on main with this sha256" in found[0]
    assert len(found) == 1 + there and (not there or f"{C} stands on main already" in found[1])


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
    "a short next digest": written(A, next_sha256="0" * 63),
    "two next digests": written(A, next_sha256=["0" * 64, "1" * 64]),
    "no next digest": written(A, next_sha256=None),
    "the same digest twice": written(A, next_sha256=sha256("old")),
    "a next digest and a key more": written(A, next_sha256="0" * 64, note="x"),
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
    for text in (written(A, B), written(A, B, next_sha256="0" * 64)):
        assert reader.read_replacements(text.encode()) == entries(Files({LIST: text}))
    for text in WRONG.values():
        with pytest.raises(reader.ReplacementsError):
            reader.read_replacements(text.encode())
