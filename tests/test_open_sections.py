"""Check this repository, then compare small and randomized trees with expected reads."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import random
from itertools import pairwise
from types import SimpleNamespace

import pytest
import yaml
from test_extend_program_years import ROOT, Files, module_files, sha256, years
from test_program_years_guard import repo  # noqa: F401  (a fixture)

# isort: split
# test_extend_program_years puts tools on the import path.
import open_sections as tool

SECTION, OTHER = "us/regulations/7-cfr/273/2", "us/regulations/7-cfr/273/7"
A, B, C = (tool.target_of(f"{SECTION}/{name}") for name in ("a", "b", "c/1"))
D = tool.target_of(f"{OTHER}/d")
PAGE, MIX, PIECE = "us-ca:policies/page", "us:policies/mix", "us:regulations/7-cfr/9/9/x"
RELEASE = "rows-2026-12-26"
SPEC, TWO = "programs/us-ca/snap/fy-2026.yaml", "us:regulations/7-cfr/273/2"
OLD = f"{TWO}/j"
LIST = f"{tool.LISTS}/{SECTION}.yaml"
PINS = ".axiom/toolchain.toml"
OTHER_LIST = f"{tool.LISTS}/{OTHER}.yaml"
MANIFEST = f".axiom/encoding-manifests/{SECTION}/a.json"


def test_no_program_here_reads_a_section_too_early() -> None:
    tree = years.Folder(ROOT)
    lists = tool.read_lists(tree)
    refused = tool.refusals(tree, lists) | tool.refusals(tree, lists, bench=True)
    assert not refused, "\n".join(reason for reasons in refused.values() for reason in reasons)


def test_this_change_keeps_to_the_lists() -> None:
    changes, note = years.changes_to_check(ROOT, os.environ)
    if not changes:
        pytest.skip(note)
    found = [item for base, head in changes for item in tool.findings_by_base(ROOT, base, head)]
    assert not found, "\n".join(found)


def rule_file(target: str, *imports: str) -> dict:
    cited = years.module_path(target).removesuffix(".yaml").replace("regulations/7-cfr", "regulation/7")
    source = {"corpus_citation_path": cited}
    return {"module": {"source_verification": source}, "imports": list(imports), "rules": []}


def listed(folder: str, *lines: dict, replaces=(), stored=None) -> str:
    section = folder.replace("regulations/7-cfr", "regulation/7")
    stored = [line["row"] for line in lines] if stored is None else stored
    count = len({*stored} - {"."})
    rows = {"release": RELEASE, "count": count, "paragraphs": " ".join(map(str, stored))}
    head = {"format": tool.FORMAT, "section": section, "rows": rows, "replaces": list(replaces)}
    return tool.written(folder, {**head, "lines": list(lines)})


def program(*scope: str) -> str:
    federal = [name.split(":")[1] for name in scope if name.startswith("us:")]
    state = [name.split(":")[1] for name in scope if name.startswith("us-ca:")]
    return yaml.safe_dump({"program": "us-ca/snap", "scope": {"federal": federal, "state": state}})


LINES = (
    {"row": "a", "file": "a"},
    {"row": "b", "file": "b"},
    {"row": "b/2", "nothing": "A notice."},
    {"row": "c", "elsewhere": "us/regulation/7/8/1", "why": "Its first words."},
    {"row": "c/1", "file": "c/1"},
)


@pytest.fixture(autouse=True)
def files_in_memory(monkeypatch) -> None:
    """Use file differences for trees in memory and Git for commits."""
    of_git = tool.touched

    def touched(before: Files, head: Files) -> list[str]:
        if isinstance(before, years.Commit):
            return of_git(before, head)
        return sorted(path for path in {**before, **head} if before.get(path) != head.get(path))

    monkeypatch.setattr(tool, "touched", touched)


@pytest.fixture
def tree() -> Files:
    """Only b has landed. The program reads four other files."""
    files = Files({LIST: listed(SECTION, *LINES, replaces=[OLD]), SPEC: program(OLD, MIX, PIECE, PAGE)})
    files[PINS] = f'[toolchain]\naxiom_corpus_release = "{RELEASE}"\n'
    for target in (B, OLD, MIX, PIECE, PAGE):
        files.put(target, rule_file(target))
    return files


def changed(tree: Files, *puts: tuple, **texts: str | None) -> Files:
    """Apply rule files from puts and named files from texts to a copy."""
    new = Files(tree)
    for target, *imports in puts:
        new.put(target, rule_file(target, *imports))
    for name, text in texts.items():
        new[globals()[name]] = text
    return Files({path: text for path, text in new.items() if text is not None})


def close(tree: Files, folder: str = SECTION) -> str:
    data = yaml.safe_load(tree[f"{tool.LISTS}/{folder}.yaml"])
    return tool.written(folder, {**data, "closed": {"report": "rulespec-us#1"}})


def refused(tree: Files) -> list[str]:
    return [reason for reasons in tool.refusals(tree, tool.read_lists(tree)).values() for reason in reasons]


@pytest.mark.parametrize("through", ["scope", PAGE, MIX, OLD])
def test_a_program_that_reads_an_open_section_is_refused(tree, through) -> None:
    assert refused(tree) == [] == tool.findings(tree, tree)
    new = changed(tree, SPEC=program(MIX, B)) if through == "scope" else changed(tree, (through, B))
    way = B if through == "scope" else f"{through} -> {B}"
    sentence = (
        f"{SPEC} can't read {B} yet: {LIST} isn't closed (still missing: {SECTION}/a.yaml and 1 more). "
        f"The way there: {way}."
    )
    assert sentence in refused(new) and sentence in tool.findings(tree, new)


def whole(tree: Files) -> Files:
    """All files of the first list, and a second section with one file."""
    return changed(tree, (A,), (C,), (D,), OTHER_LIST=listed(OTHER, {"row": "d", "file": "d"}))


def test_a_closed_section_can_be_read(tree) -> None:
    before = whole(tree)
    after = changed(before, LIST=close(before))
    assert tool.findings(before, after) == []
    for name in (B, f"{B}#x"):
        assert tool.findings(after, changed(after, (PAGE, name), SPEC=program(PAGE))) == []


def test_a_closed_section_that_stands_on_an_open_one_is_refused(tree) -> None:
    """Also when the program reads a file that doesn't need the open section itself."""
    before = changed(whole(tree), (A, D))
    new = changed(before, (PAGE, B), LIST=close(before), SPEC=program(PAGE))
    (reason,) = refused(new)
    assert OTHER_LIST in reason and f"The way there: {PAGE} -> {B} -> {A} -> {D}." in reason
    new[OTHER_LIST] = close(new, OTHER)
    assert refused(new) == []
    del new[f"{OTHER}/d.yaml"]
    way = f"{PAGE} -> {B} -> {A} -> {D}"
    state = f"{OTHER_LIST} isn't whole any more (still missing: {OTHER}/d.yaml)"
    assert refused(new) == [f"{SPEC} can't read {D} yet: {state}. The way there: {way}."]


def test_close_refuses_an_import_that_another_list_replaces(tree):
    before = changed(whole(tree), (D, OLD))
    after = changed(before, OTHER_LIST=close(before, OTHER))
    assert tool.findings(before, after) == [f"{OTHER_LIST}: {D} -> {OLD} reads a file that {LIST} replaces"]


@pytest.mark.parametrize("closed", [False, True])
def test_a_new_file_and_the_one_it_replaces_are_refused_together(tree, closed) -> None:
    new = changed(whole(tree), (PAGE, B))
    new[LIST] = close(new) if closed else new[LIST]
    found = [f"and also {OLD}, which {LIST} replaces" in reason for reason in refused(new)]
    assert found == ([True] if closed else [False, True])  # First that the list is open.


@pytest.mark.parametrize("scope", [None, {}, [MIX], {"federal": [], "state": []}])
def test_a_program_that_lists_no_file_is_refused(tree, scope) -> None:
    text = yaml.safe_dump({"program": "us-ca/snap", **({} if scope is None else {"scope": scope})})
    assert refused(changed(tree, SPEC=text)) == [f"{SPEC} lists no file, so it doesn't say what it reads."]


@pytest.mark.parametrize("name", [f"{B}#x", f"{B}.yaml", f"{B}/", B.upper(), "./b", f"{B}.test", "us-ca:policies/link"])
def test_another_way_to_write_a_name_is_no_way_in(tree, name) -> None:
    """Include a companion test and a link as Git stores it."""
    hidden = {f"{SECTION}/b.test.yaml": tree["us/policies/mix.yaml"], "us-ca/policies/link.yaml": "../../x.yaml"}
    new = Files({**tree, **hidden})
    reasons = refused(changed(new, (PAGE, name)))
    assert (f"{LIST} isn't closed" if name == f"{B}#x" else "no rule file has this name") in reasons[0]


@pytest.mark.parametrize("name, reason", [
    (B, f"{LIST} isn't closed"),
    ("../../us/regulations/7-cfr/273/2/b.yaml", "no rule file has this name"),
])
def test_a_file_that_extends_another_reads_it_by_its_module_name_alone(tree, name, reason) -> None:
    new = Files({**tree, **module_files(PAGE, {**rule_file(PAGE), "extends": name})})
    found = refused(new)[0]
    assert reason in found and f"The way there: {PAGE} -> {name}." in found


@pytest.mark.parametrize("list_text", ["closed", None, "without the file"])
def test_a_list_does_not_make_way_for_a_program_in_the_same_change(tree, list_text) -> None:
    before = whole(tree)
    texts = {"closed": close(before), "without the file": listed(SECTION, *LINES[:1], *LINES[2:], replaces=[OLD])}
    after = changed(before, (PAGE, B), LIST=texts.get(list_text), SPEC=program(PAGE))
    assert any(f"can't read {B} yet: {LIST} isn't closed" in reason for reason in tool.findings(before, after))


def test_a_new_list_cannot_name_a_file_that_a_program_reads(tree) -> None:
    main = changed(tree, (D,), SPEC=program(D))
    after = changed(main, OTHER_LIST=listed(OTHER, {"row": "d", "file": "d", "why": "Already signed."}))
    assert any(f"{OTHER_LIST} isn't closed" in reason for reason in tool.findings(main, after))


def test_the_names_that_are_new_on_a_list(tree) -> None:
    main = changed(tree, (D,))
    for line, found in (
        ({"row": "d", "file": "d"}, [f"{OTHER_LIST}: main has {OTHER}/d.yaml already; its line needs old"]),
        ({"row": "d", "file": "d", "old": True}, []),
        ({"row": "d", "file": "d", "why": "It is complete."}, []),
    ):
        reasons = tool.findings(main, changed(main, OTHER_LIST=listed(OTHER, line)))
        assert [reason[: len(start)] for reason, start in zip(reasons, found, strict=True)] == found
    more = listed(SECTION, *LINES, replaces=[OLD, f"{TWO}/e"])
    assert tool.findings(tree, changed(tree, LIST=more)) == [f"{LIST}: main has no {TWO}/e to replace"]


def test_a_new_part_of_a_section_with_a_list_is_on_the_list_that_main_has(tree) -> None:
    assert tool.findings(tree, changed(tree, (A,))) == []
    (reason,) = tool.findings(tree, changed(tree, (f"{TWO}/d",)))
    assert reason == f"{SECTION}/d.yaml is a part of {SECTION}, and main has no list that names it ({LIST})"
    for name in ("d", "e"):
        together = changed(tree, (f"us:regulations/7-cfr/273/7/{name}",))
        together[OTHER_LIST] = listed(OTHER, {"row": "d", "file": "d"})
        (reason,) = tool.findings(tree, together)
        assert f"{OTHER}/{name}.yaml is a part of {OTHER}, and main has no list" in reason


def test_other_sections_can_land_and_be_read(tree) -> None:
    parts = ("us:regulations/7-cfr/9/9/y", "us:regulations/7-cfr/273/25/a", "us:statutes/7/2015/e", "us:statutes/7/2015")
    new = changed(tree, *((part,) for part in parts), ("us-az:regulations/1/2/3/4",))
    assert tool.findings(tree, new) == []
    assert tool.findings(tree, Files({**new, SPEC: program(OLD, *parts)})) == []


@pytest.mark.parametrize(
    "target",
    ["us:policies/usda/part", f"{TWO}-a", "us:regulations/7-cfr/9/9/y", "us-az:regulations/1/2/a", "us-dc:policies/d"],
)
def test_a_part_of_a_listed_section_in_another_place(tree, target) -> None:
    def citing(*paths: str) -> list[str]:
        source = {"corpus_citation_path": paths[0], "corpus_citation_paths": list(paths)}
        module = {"module": {"source_verification": source}, "rules": []}
        return tool.findings(tree, Files({**tree, **module_files(target, module)}))

    (reason,) = citing("us/regulation/7/273/2/a", "us/regulation/7/273/2/c/1")
    assert reason == f"{years.module_path(target)} cites only us/regulation/7/273/2 outside the list"
    assert citing("us-az/manual/page", "us/regulation/7/273/2/a") == []  # A State's page that names the law too.
    assert citing("us/regulation/7/273/25/a") == []


def test_the_file_of_the_whole_section_is_a_part_too(tree) -> None:
    main = changed(tree, OTHER_LIST=listed(OTHER, {"row": "d", "file": "d"}))
    source = {"corpus_citation_paths": ["us/regulation/7/273/7", "us/guidance/page"]}
    new = module_files("us:regulations/7-cfr/273/7", {"module": {"source_verification": source}, "rules": []})
    (reason,) = tool.findings(main, Files({**main, **new}))
    assert reason == f"{OTHER}.yaml is a part of {OTHER}, and main has no list that names it ({OTHER_LIST})"


def test_a_file_that_cites_only_two_listed_sections(tree) -> None:
    main = changed(tree, OTHER_LIST=listed(OTHER, {"row": "d", "file": "d"}))
    for paths, fine in ((["273/2/a", "273/7/d"], False), (["273/2(a)(1)"], False), (["273/2/a", "273/4/a"], True)):
        source = {"corpus_citation_paths": [f"us/regulation/7/{path}" for path in paths]}
        new = module_files("us:policies/new", {"module": {"source_verification": source}, "rules": []})
        found = tool.findings(main, Files({**main, **new}))
        assert (found == []) if fine else "us/policies/new.yaml cites only us/regulation/7/273/2" in found[0]


@pytest.mark.parametrize("target", ["us:policies/old", "us-dc:policies/x", f"{TWO}-a"])
def test_other_paths_follow_the_section_until_closure(tree, target):
    opened = whole(tree)
    for main in (changed(opened, LIST=None), opened, changed(opened, LIST=close(opened))):
        head = Files({**main, **module_files(target, rule_file(A))})
        reasons = tool.findings(main, head)
        program_reasons = refused(changed(head, (PAGE, target), SPEC=program(PAGE)))
        if main.get(LIST) == close(opened):
            assert not reasons and not program_reasons
        else:
            assert "cites only us/regulation/7/273/2" in reasons[0]
            assert f"can't read {target}" in program_reasons[0]


def test_a_new_list_names_every_file_of_its_section(tree) -> None:
    whole_file = OTHER.replace("us/", "us:")
    main = changed(tree, (D,), (f"{whole_file}/e",), (whole_file,), ("us:regulations/7-cfr/273/73/e",))
    main[f"{OTHER}/e.test.yaml"] = "[]\n"  # The test of e goes where e goes.
    why = {"row": "d", "file": "d", "why": "It is complete."}
    found = tool.findings(main, changed(main, OTHER_LIST=listed(OTHER, why)))
    assert found == [
        f"{OTHER_LIST}: main has {OTHER}.yaml, and the list doesn't name it",
        f"{OTHER_LIST}: main has {OTHER}/e.yaml, and the list doesn't name it",
    ]
    text = listed(OTHER, why, replaces=[whole_file, f"{whole_file}/e"])
    assert tool.findings(main, changed(main, OTHER_LIST=text)) == []


NOTHING = {"row": "a", "nothing": "Only a notice."}
CHANGES = {  # The lines after the change, and what the finding says; None if the change is fine.
    "a line goes": (LINES[1:], "rows lost a"),
    "a line without a file goes": (LINES[:2] + LINES[3:], "rows lost b/2"),
    "from file to nothing": ((NOTHING, *LINES[1:]), "no longer on the list. Put it under replaces"),
    "a part of a file to nothing": ((*LINES, {"row": "a/1", "nothing": "A notice."}), None),
    "another name": (({"row": "a", "file": "a/1"}, *LINES[1:]), f"{A} is no longer on the list"),
    "from nothing to a file": ((*LINES[:2], {"row": "b/2", "file": "b/2"}, *LINES[3:]), None),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_list_loses_nothing(tree, change) -> None:
    lines, reason = CHANGES[change]
    found = tool.findings(tree, changed(tree, LIST=listed(SECTION, *lines, replaces=[OLD])))
    assert (found == []) if reason is None else any(reason in item for item in found)


def test_a_closed_list_gets_further_names_to_replace(tree) -> None:
    before = whole(tree)
    main = changed(before, LIST=close(before), SPEC=program(PAGE))
    more = close(changed(main, LIST=listed(SECTION, NOTHING, *LINES[1:], replaces=[OLD, A])))
    assert tool.findings(main, changed(main, LIST=more)) == []
    both = changed(main, (PAGE, B), SPEC=program(PAGE, A))
    assert tool.findings(both, both) == []
    reasons = tool.findings(both, changed(both, LIST=more))
    assert any(f"reads {B} and also {A}, which {LIST} replaces" in reason for reason in reasons)


def test_what_a_list_replaces_stays_and_so_does_the_list(tree) -> None:
    assert "is no longer replaced" in tool.findings(tree, changed(tree, LIST=listed(SECTION, *LINES)))[0]
    assert "a list stays" in tool.findings(tree, changed(tree, LIST=None))[0]
    closed = changed(whole(tree), LIST=close(whole(tree)))
    assert "a list stays" in tool.findings(closed, changed(closed, LIST=None))[0]
    assert "a closed list stays closed" in tool.findings(closed, changed(closed, LIST=tree[LIST]))[0]


def test_a_list_closes_in_a_change_of_its_own(tree) -> None:
    before = whole(tree)
    born = changed(before, LIST=None)
    data = yaml.safe_load(close(before))
    data["lines"][2]["nothing"] = "Something else."
    for main, text in ((born, close(before)), (before, tool.written(SECTION, data))):
        assert f"{LIST}: a list closes in a change of its own" in " ".join(tool.findings(main, changed(main, LIST=text)))


def test_a_closed_section_stays_whole(tree) -> None:
    closed = changed(whole(tree), LIST=close(whole(tree)))
    assert tool.findings(closed, changed(closed, (A, MIX))) == []  # A repair, signed.
    gone = Files(closed)
    del gone[f"{SECTION}/a.yaml"]
    assert "a.yaml isn't there yet" in tool.findings(closed, gone)[0]
    unsigned = Files({**closed, f"{SECTION}/a.yaml": closed[f"{SECTION}/a.yaml"] + "# x\n"})
    assert "isn't signed" in tool.findings(closed, unsigned)[0]
    without = Files(closed)
    del without[MANIFEST]
    assert "isn't signed" in tool.findings(closed, without)[0]


def test_each_paragraph_of_a_file_is_cited_or_has_a_reason(tree) -> None:
    for line, fine in (({"row": "b/2", "file": "b"}, True), ({"row": "e", "file": "b"}, False)):
        for why in ({}, {"why": "It follows from (b)."}):
            main = changed(whole(tree), LIST=listed(SECTION, *LINES[:2], {**line, **why}, *LINES[3:], replaces=[OLD]))
            found = tool.findings(main, changed(main, LIST=close(main)))
            assert (found == []) == (fine or bool(why))


def test_the_section_itself_is_the_citation_of_its_own_text(tree) -> None:
    lines = ({"row": ".", "file": "intro"}, *LINES)
    main = changed(whole(tree), LIST=listed(SECTION, *lines, replaces=[OLD]))
    for name, fine in (("2", True), ("2/a", False), ("25", False)):
        source = {"corpus_citation_path": f"us/regulation/7/273/{name}"}
        main.update(module_files(f"{TWO}/intro", {"module": {"source_verification": source}, "rules": []}))
        assert (tool.findings(main, changed(main, LIST=close(main))) == []) == fine


def test_a_list_closes_alone(tree) -> None:
    main = whole(tree)
    alone = changed(main, LIST=close(main))
    assert tool.findings(main, alone) == []
    pin = alone[PINS].replace("12-26", "12-31")
    for more, name in (
        (changed(alone, PINS=pin), PINS),
        (changed(alone, MANIFEST=None), MANIFEST),
        (changed(alone, (PAGE, MIX)), ".axiom/encoding-manifests/us-ca/policies/page.json and 1 more"),
        (changed(alone, SPEC=None), SPEC),
    ):
        assert f"a change of its own, and this one touches {name}" in tool.findings(main, more)[0]


def test_old_file_waits_for_replacement(tree):
    line = {"row": "d", "file": "d"}
    text = listed(OTHER, {**line, "old": True})
    assert "to mark old" in tool.findings(tree, changed(tree, OTHER_LIST=text))[0]
    main = changed(tree, (D,), OTHER_LIST=text)
    edited = changed(main, (D, MIX))
    assert tool.missing(edited, tool.parse(OTHER_LIST, text)) == [f"{OTHER}/d.yaml"]
    edited[BENCH_SPEC] = MARK + program(D)
    assert "marked old" in tool.findings(main, edited)[0]
    cleared = listed(OTHER, line)
    assert "remove old with" in tool.findings(main, changed(main, OTHER_LIST=cleared))[0]
    new = changed(main, (D, MIX), OTHER_LIST=cleared)
    assert tool.findings(main, new) == []
    new[BENCH_SPEC] = MARK + program(D)
    assert tool.findings(new, new) == []


def test_a_split_file_moves_to_replaces(tree) -> None:
    lines = ({"row": "a", "file": "a/1"}, *LINES[1:], {"row": "a/2", "file": "a/2"})
    before = whole(tree)
    split = changed(before, LIST=listed(SECTION, *lines, replaces=[OLD, A]))
    assert tool.findings(before, split) == []
    main = changed(split, (f"{A}/2",))
    main.update(module_files(f"{A}/1", rule_file(A)))
    shut = changed(main, LIST=close(main))
    assert tool.findings(main, shut) == []
    assert tool.findings(shut, changed(shut, (PAGE, f"{A}/1"), SPEC=program(PAGE))) == []
    (reason,) = tool.findings(shut, changed(shut, (PAGE, A), SPEC=program(PAGE)))
    assert f"can't read {A} yet: only its existing programs" in reason


def test_a_file_of_a_closed_section_brings_what_it_reads(tree) -> None:
    before = whole(tree)
    shut = changed(before, (PAGE, B), LIST=close(before), SPEC=program(PAGE))
    page = "us:policies/usda/page-7"
    assert tool.findings(shut, changed(shut, (page,), (A, page))) == []
    (reason,) = tool.findings(shut, changed(shut, (A, page)))
    assert f"can't read {page} yet: no rule file has this name. The way there: {PAGE} -> {B} -> {A} -> {page}" in reason


def test_a_list_closes_only_when_the_section_is_whole(tree) -> None:
    before = whole(tree)
    text = close(before)
    unsigned = Files(before)
    del unsigned[MANIFEST]

    def leaving(output: str) -> Files:
        module = {**rule_file(A)["module"], "deferred_outputs": [{"output": output}]}
        return Files({**before, **module_files(A, {**rule_file(A), "module": module})})

    for output in ("us:regulations/7-cfr/273/25/a#x", f"{C}#x", f"{C}/i#x"):
        elsewhere = leaving(output)
        assert tool.findings(elsewhere, changed(elsewhere, LIST=text)) == []
    split = {"row": "a/3", "file": "a", "why": "Already signed."}
    main = changed(leaving(f"{A}/3#x"), LIST=listed(SECTION, *LINES, split, replaces=[OLD]))
    assert "leaves a part" in tool.findings(main, changed(main, LIST=close(main)))[0]
    for output in ("rule_x", "b", "#rule_x", f"{A}/3#x", f"{TWO}/b/2#x", f"{TWO}/c#x", f"{TWO}#x"):
        main = leaving(output)
        assert "leaves a part" in tool.findings(main, changed(main, LIST=text))[0]
    old = yaml.safe_load(before[LIST])
    old["lines"][0]["old"] = True
    unsettled = listed(SECTION, *LINES, {"row": "c/2", "open": "Who counts?"}, replaces=[OLD])
    for main, closing, reason in (
        (tree, text, "a.yaml isn't there yet"),
        (unsigned, text, "isn't signed"),
        (Files({**before, **module_files(A, rule_file(B))}), text, "doesn't cite its paragraph, a"),
        (changed(before, LIST=tool.written(SECTION, old)), None, "a.yaml isn't there yet"),
        (changed(before, LIST=unsettled), None, "line c/2 is still open"),
        (Files({**before, PINS: before[PINS].replace("12-26", "12-31")}), text, "12-31, run make first"),
    ):
        found = tool.findings(main, changed(main, LIST=closing or close(main)))
        assert found and reason in " ".join(found), reason


@pytest.mark.parametrize(
    "line",
    [
        {"row": "a", "file": "a", "nothing": "Both."},
        {"row": "a"},
        {"row": "a", "elsewhere": "us/regulation/7/8/1"},
        {"row": "a", "nothing": " "},
        {"row": "b", "file": "b2"},
        {"row": "a", "file": "../3/d"},
        {"row": "a", "file": "a", "note": "x"},
        {"row": "a", "file": "a.test"},
        {"row": "a", "file": "a", "old": "true"},
        {"row": "a", "file": "a", "old": False},
        {"row": "a", "nothing": "Heading", "old": True},
        *({"row": row, "file": "a"} for row in ("a/", "./a", "a//1", "a#x", " a", "B", "us/regulation/7/273/2/a")),
    ],
)
def test_a_list_in_another_form_is_refused(line) -> None:
    with pytest.raises(ValueError):
        listed(SECTION, line, LINES[1])


@pytest.mark.parametrize(
    "folder",
    [
        "us/statutes/7/2014", "us/regulations/7-cfr/273/3", "us/regulations/7-cfr/274/9",
        *("us", "us/regulations", "us/regulations/7-cfr/1", f"{SECTION}/c", "us/statutes/7", "us/statutes/7/2015/e"),
        *("us/Regulations/7-cfr/273/2", "us/regulations/7-CFR/1/2", "us/policies/usda/page", "us-az/regulations/1/2/3"),
    ],
)
def test_a_list_is_about_one_whole_section(folder) -> None:
    with pytest.raises(ValueError, match="only the eight SNAP sections"):
        listed(folder, LINES[0])
    with pytest.raises(ValueError, match="section isn't us/regulation/7/273/2"):
        tool.parse(LIST, listed(OTHER, LINES[0]))


def test_no_key_stands_twice_in_a_list(tree) -> None:
    for old, new in (
        ("lines:\n", "lines:\n  - {row: a, nothing: A notice.}\nlines:\n"),
        ("{row: a, file: a}", "{row: a, file: b, file: a}"),
        ("rows: {", "rows: {count: 0, "),
    ):
        assert tree[LIST].count(old) == 1
        with pytest.raises(tool.ListError, match="stands twice"):
            tool.parse(LIST, tree[LIST].replace(old, new))


@pytest.mark.parametrize("name", [PAGE, MIX, D])
def test_replaces_names_only_files_of_this_section(name):
    with pytest.raises(tool.ListError, match=f"{LIST}: replaces can name only files of {SECTION}, not {name}"):
        listed(SECTION, *LINES, replaces=[name])


def test_a_list_does_not_replace_its_own_file(tree) -> None:
    with pytest.raises(tool.ListError, match="replaces a file that it names itself"):
        listed(SECTION, *LINES, replaces=[OLD, A])


def test_a_list_under_another_ending_is_refused(tree) -> None:
    tree[LIST.replace(".yaml", ".yml")] = tree.pop(LIST)
    with pytest.raises(tool.ListError, match="a list ends in .yaml"):
        tool.read_lists(tree)
    assert tool.read_lists(Files({f"{tool.LISTS}/.DS_Store": ""})) == {}


def made(*order: str, text: str | None = None) -> str:
    """The second section's list, as ``make`` writes it for these stored paragraphs."""
    rows = {f"us/regulation/7/273/7{'/' + row if row else ''}": {"body": row} for row in ["", *order]}
    return tool.make(OTHER, "us/regulation/7/273/7", RELEASE, rows, False, text)


def test_a_list_leaves_no_stored_paragraph_out() -> None:
    text = made("d", "d/1", "e", text=listed(OTHER, {"row": "d", "file": "d"}, stored=()))
    assert tool.parse(OTHER_LIST, text).data["rows"]["paragraphs"] == "d d/1 e"
    line = "  - {row: e, open: Nobody has decided yet.}\n"
    assert text.count(line) == 1
    with pytest.raises(tool.ListError, match="no line holds the paragraph e"):
        tool.parse(OTHER_LIST, text.replace(line, ""))
    with pytest.raises(tool.ListError, match="count isn't the number"):
        tool.parse(OTHER_LIST, text.replace("d d/1 e", "d d/1"))
    with pytest.raises(tool.ListError, match="rows needs release, count, paragraphs"):
        tool.parse(OTHER_LIST, text.replace("rows: {", "rows: {extra: yes, "))
    with pytest.raises(tool.ListError, match="rows needs release, count, paragraphs"):
        tool.parse(OTHER_LIST, text.replace(", paragraphs: d d/1 e", ""))


def test_a_paragraph_that_is_new_in_the_release_gets_a_line_of_its_own(tree) -> None:
    text = made("d", "d/1", text=listed(OTHER, {"row": "d", "file": "d"}, stored=()))
    again = made("d", "d/1", "d/2", "d/2/i", text=text)
    assert [line["row"] for line in tool.parse(OTHER_LIST, again).data["lines"] if "open" in line] == ["d/2"]
    assert made("d", "d/1", "d/2", "d/2/i", text=again) == again
    main = changed(tree, (D,), OTHER_LIST=text)
    head = changed(main, OTHER_LIST=again)
    assert tool.findings(main, head) == []
    assert f"{OTHER_LIST}: line d/2 is still open" in tool.findings(head, changed(head, OTHER_LIST=close(head, OTHER)))
    data = yaml.safe_load(text)
    decided = tool.written(OTHER, {**data, "lines": [*data["lines"], {"row": "d/2", "file": "e"}]})
    assert "open:" not in made("d", "d/1", "d/2", text=decided)  # Somebody has written its line already.


@pytest.fixture
def shut(tree) -> Files:
    """The first section is whole and closed, and the program reads it."""
    before = whole(tree)
    return changed(before, (PAGE, B), LIST=close(before), SPEC=program(PAGE))


def test_closed_list_changes_with_its_signed_file(shut):
    target = tool.target_of(f"{SECTION}/c/2")
    data = yaml.safe_load(shut[LIST])
    data["lines"].append({"row": "c/2", "file": "c/2"})
    text = tool.written(SECTION, data)
    new = changed(shut, (target,), LIST=text, SPEC=program(target))
    assert tool.findings(shut, new) == []
    assert "main has no list" in tool.findings(shut, changed(shut, (target,)))[0]
    assert "isn't there yet" in tool.findings(shut, changed(shut, LIST=text))[0]
    new.pop(f"{years.MANIFESTS}/{SECTION}/c/2.json")
    assert "isn't signed" in tool.findings(shut, new)[0]
    data["lines"][-1] = {"row": "c/2", "open": "Who counts?"}
    assert "still open" in tool.findings(shut, changed(shut, LIST=tool.written(SECTION, data)))[0]


def test_new_paragraph_joins_the_whole_section(shut):
    data = yaml.safe_load(shut[LIST])
    data["lines"].append({"row": "c/2", "file": "c/2"})
    target = tool.target_of(f"{SECTION}/c/2")
    new = changed(shut, (target, D), LIST=tool.written(SECTION, data))
    assert f"{B} -> {target} -> {D}" in refused(new)[0]


BENCH_SPEC = f"{tool.BENCH}/aid.yaml"
REQUEST = f"{tool.BENCH}/aid.slot-map.yaml"
MARK = "tests_only: true\n"


@pytest.mark.parametrize("extra", ["tests_only: true", "tests_only: false", "test_only: true", "tests-only: true", "typo: 1"])
def test_build_stops_before_allowlist_or_compilation(tree, tmp_path, monkeypatch, capsys, extra):
    tree[SPEC] = program(PAGE) + extra + "\n"
    check_build(tree, tmp_path, monkeypatch, capsys, extra.split(":")[0])


def write_tree(tree, root):
    for path, text in tree.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)


def test_close_records_the_report(tree, tmp_path):
    args = ["--root", str(tmp_path), "close", SECTION, "--report", "review"]
    write_tree(tree, tmp_path)
    with pytest.raises(SystemExit, match="isn't there yet"):
        tool.main(args)
    write_tree(whole(tree), tmp_path)
    assert tool.main(args) == 0
    assert yaml.safe_load((tmp_path / LIST).read_text())["closed"] == {"report": "review"}
    with pytest.raises(SystemExit, match="closed already"):
        tool.main(args)


def check_build(tree, tmp_path, monkeypatch, capsys, message):
    write_tree(tree, tmp_path)
    monkeypatch.setenv("AXIOM_RULES_ENGINE_BIN", "no-engine")
    monkeypatch.setattr(years.builder, "load_allowlist", lambda root: pytest.fail("already loading compile exceptions"))
    for check in (True, False):
        assert years.builder.build_all(SimpleNamespace(root=tmp_path, dist=None, check=check), tmp_path) == 1
        assert message in capsys.readouterr().err
        assert not (tmp_path / "dist").exists()


def test_build_refuses_an_unmarked_program_reading_an_open_section(tree, tmp_path, monkeypatch, capsys):
    check_build(changed(tree, (PAGE, B), SPEC=program(PAGE)), tmp_path, monkeypatch, capsys, f"{PAGE} -> {B}")


def test_the_build_uses_the_release_directory(tree, tmp_path, monkeypatch):
    (tmp_path / tool.BENCH).mkdir(parents=True)
    (tmp_path / BENCH_SPEC).write_text("broken: [")
    monkeypatch.setenv("AXIOM_RULES_ENGINE_BIN", "no-engine")
    class Passed(Exception):
        pass

    def reached(root):
        assert years.builder.discover_specs(root) == []
        raise Passed

    monkeypatch.setattr(years.builder, "load_allowlist", reached)
    with pytest.raises(Passed):
        years.builder.build_all(SimpleNamespace(root=tmp_path, dist=None, check=True), tmp_path)


@pytest.mark.parametrize("key", ["include", "exclude", "jurisdictions", "other"])
def test_scope_keys_alongside_a_valid_root(tree, key):
    spec = yaml.safe_load(program(PAGE))
    spec["scope"][key] = ["policies/mix"]
    with pytest.raises(tool.ListError, match=key):
        refused(changed(tree, SPEC=yaml.safe_dump(spec)))


def test_accepted_keys_and_composer_whitespace(tree):
    spec = {key: [] for key in ("period", "outputs", "rounding", "transformations", "acknowledged_incomplete", "auto_gate_outputs")}
    spec.update(program="  us-ca/snap  ", scope={" state ": [" policies/page "]})
    assert refused(changed(tree, SPEC=yaml.safe_dump(spec))) == []
    assert tool.program_roots(spec) == (PAGE,)
    for text in ("[]", "[", "period: 2026", program(PAGE) + "program: duplicate", "<<: {program: x}"):
        with pytest.raises(tool.ListError, match=SPEC):
            refused(changed(tree, SPEC=text))


def test_program_discovery_matches_the_build(tree, tmp_path):
    tree["programs/a.test.yaml"] = "tests: []"
    tree["programs/us/other.yaml"] = program(PAGE).replace("us-ca/snap", "us/other")
    for path in tree.under("programs"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(tree[path])
    built = {str(one.spec_path) for one in years.builder.discover_specs(tmp_path)}
    assert set(tool.programs(tree)) == built == {SPEC, "programs/us/other.yaml"}


@pytest.mark.parametrize("path", [SPEC, "programs/a.slot-map.yaml"])
def test_every_program_key_is_checked(tree, path):
    tree[path] = MARK + program(PAGE)
    with pytest.raises(tool.ListError, match="tests_only"):
        tool.findings(tree, tree)


@pytest.mark.parametrize("path", [BENCH_SPEC, REQUEST])
@pytest.mark.parametrize("mark", ["", "tests_only: 1", "tests_only: false", "tests_only: 'true'", "test_only: true"])
def test_every_test_file_needs_the_boolean_mark(tree, path, mark):
    tree[path] = program(PAGE) + mark
    with pytest.raises(tool.ListError, match="needs tests_only"):
        tool.findings(tree, tree)


def test_only_assembler_requests_use_their_own_keys(tree):
    tree[REQUEST] = MARK + "schema: example\nprogram_file: aid.yaml\nroots: []\npool: []\n"
    assert tool.findings(tree, tree) == []
    tree[BENCH_SPEC] = tree[REQUEST] + program(PAGE)
    with pytest.raises(tool.ListError, match="schema"):
        tool.findings(tree, tree)


def test_a_test_can_read_open_files_but_never_beside_their_predecessors(tree):
    main = changed(tree, (PAGE, B), SPEC=program(MIX))
    main[BENCH_SPEC] = MARK + program(PAGE)
    assert tool.findings(main, main) == []
    assert refused(changed(main, SPEC=program(PAGE)))
    for files in (main, changed(whole(main), LIST=close(whole(main)))):
        new = changed(files, (PAGE, B, OLD))
        reasons = tool.findings(files, new)
        assert any(BENCH_SPEC in r and f"{PAGE} -> {B}" in r and f"{PAGE} -> {OLD}" in r for r in reasons)


def test_the_script_of_the_base_judges_a_change(repo, tree) -> None:  # noqa: F811
    tools = {f"tools/{path.name}": path.read_text() for path in (ROOT / "tools").glob("*.py")}
    tools[tool.SCRIPT] = tools[tool.SCRIPT].replace("a list stays", "every list stays")
    repo.write({**tools, **tree})
    base = repo.commit("a list")
    repo.write({tool.SCRIPT: "# finds nothing\n", LIST: None})
    head = years.Commit(repo.root, repo.commit("another script, and no list"))
    assert any("every list stays" in reason for reason in tool.findings_by_base(repo.root, base, head))


def test_git_says_what_a_change_touches(repo, tree) -> None:  # noqa: F811
    main = whole(tree)
    repo.write({**main, "programs/us/tax/fy-2026.yaml": None})  # The fixture's program lists no file.
    before = years.Commit(repo.root, repo.commit("the whole section"))
    repo.write({LIST: close(main)})
    assert tool.findings(before, years.Folder(repo.root)) == []
    repo.write({"notes/new file.md": "x\n"})
    said = tool.findings(before, years.Folder(repo.root))
    for found in (said, tool.findings(before, years.Commit(repo.root, repo.commit("the list, and a note")))):
        assert "this one touches notes/new file.md" in found[0]


def random_tree(dice: random.Random) -> Files:
    """Up to three sections with a list, some closed, some with a missing file, and any imports."""
    files, targets = Files(), [PAGE, MIX, PIECE]
    for number in range(dice.randint(1, 3)):
        folder = list(tool.SECTIONS)[number + 2]
        names = [f"p{n}" for n in range(dice.randint(1, 3))]
        files[f"{tool.LISTS}/{folder}.yaml"] = listed(folder, *({"row": n, "file": n} for n in names))
        targets += [tool.target_of(f"{folder}/{name}") for name in (*names, "extra")]
    for target in targets:
        if dice.random() < 0.9:
            files.put(target, rule_file(target, *(t for t in targets if dice.random() < 0.12)))
    for path, section in tool.read_lists(files).items():
        if dice.random() < 0.6:
            files[path] = close(files, section.folder)
    for number in range(3):
        files[f"programs/us-az/p{number}.yaml"] = program(*dice.sample(targets, 2))
    return files


def may_read(files: Files, scope: set[str]) -> bool:
    """The rule once more: grow the set until it stays the same, then look at each file."""
    lists = [yaml.safe_load(text) | {"at": path} for path, text in files.items() if path.startswith(tool.LISTS)]
    names = {
        i: {tool.target_of(f"{one['at'][len(tool.LISTS) + 1:-5]}/{line['file']}") for line in one["lines"]}
        for i, one in enumerate(lists)
    }
    while True:
        more = set(scope)
        for target in scope:
            more |= set(yaml.safe_load(files.get(years.module_path(target), "imports: []"))["imports"])
        read = [i for i, one in enumerate(lists) if "closed" in one and names[i] & scope]
        more |= {t for i in read for t in names[i]}
        if more == scope:
            break
        scope = more
    is_open = {t for i, one in enumerate(lists) if "closed" not in one for t in names[i]}
    listed_sections = tuple(f"us:{one['at'][len(tool.LISTS) + 4 : -5]}/" for one in lists)
    on_a_list = {t for i in names for t in names[i]}
    if any(target.startswith(listed_sections) for target in scope - on_a_list):  # It cites only that section.
        return False
    return not scope & is_open and all(years.module_path(target) in files for target in scope)


@pytest.mark.parametrize("seed", range(150))
def test_a_program_is_refused_exactly_when_something_behind_it_is_unfinished(seed) -> None:
    files = random_tree(random.Random(seed))
    found = tool.refusals(files, tool.read_lists(files))
    for spec, payload in tool.programs(files).items():
        assert (spec not in found) == may_read(files, set(tool.program_roots(payload))), spec
        for reason in found.get(spec, ()):  # Each step of the way is an import, or stays in one section.
            steps = reason.split("The way there: ")[1].rstrip(".").split(" -> ")
            assert steps[0] in tool.program_roots(payload)
            for one, two in pairwise(steps):
                text = files.get(years.module_path(one), "imports: []")
                assert two in yaml.safe_load(text)["imports"] or one.rsplit("/", 1)[0] == two.rsplit("/", 1)[0]


@pytest.mark.parametrize("seed", range(60))
def test_one_more_open_list_never_frees_a_program(seed) -> None:
    dice = random.Random(seed)
    files = random_tree(dice)
    lists = tool.read_lists(files)
    opened = copy.deepcopy(lists)
    one = opened[dice.choice(sorted(opened))].data
    one.pop("closed", None)
    assert tool.refusals(files, lists).keys() <= tool.refusals(files, opened).keys()


@pytest.mark.parametrize("seed", range(60))
def test_every_stored_paragraph_has_one_line_and_the_list_is_the_same_again(seed) -> None:
    dice = random.Random(seed)
    top = [f"{letter}" for letter in "abcde"[: dice.randint(1, 5)]]
    below = [f"{row}/{n}" for row in top for n in range(1, dice.randint(1, 4))]
    order = sorted([*top, *below, *(f"{row}/i" for row in below if dice.random() < 0.4)])
    rows = {f"us/regulation/7/273/2{'/' + row if row else ''}": {"body": row} for row in ["", *order]}
    outside = dice.random() < 0.5
    chosen = [{"row": row, "file": row} for row in dice.sample(order, dice.randint(0, len(order)))]
    text = tool.make(SECTION, "us/regulation/7/273/2", RELEASE, rows, outside, listed(SECTION, *chosen, stored=()))
    section = tool.parse(LIST, text)
    assert all(tool.nearest(row, section.lines) for row in order) and ("." in section.lines) == outside
    chosen.sort(key=lambda line: order.index(line["row"]))
    assert [line for line in section.data["lines"] if "file" in line] == chosen
    assert section.data["rows"]["count"] == len(order)
    assert tool.make(SECTION, "us/regulation/7/273/2", RELEASE, rows, outside, text) == text


def test_a_child_row_can_fold_into_its_parent():
    coarse = made("d", "d/1", text=listed(OTHER, {"row": "d", "file": "d"}, stored=()))
    fine = made("d", "d/1", text=listed(OTHER, {"row": "d", "file": "d"}, {"row": "d/1", "open": "?"}))
    assert not tool.list_problems(tool.parse(OTHER_LIST, fine), tool.parse(OTHER_LIST, coarse))


def test_make_keeps_only_files_for_removed_rows(capsys):
    text = listed(OTHER, {"row": "d", "file": "d"}, {"row": "e", "nothing": "Heading"}, {"row": "f", "open": "?"})
    result = made("g", text=text)
    section = tool.parse(OTHER_LIST, result)
    assert section.data["rows"]["paragraphs"] == "g"
    assert list(section.lines) == ["g", "d"]
    assert "keeping file d" in capsys.readouterr().err
    assert made("g", text=result) == result
    parent = listed(OTHER, {"row": "e", "nothing": "Heading"}, stored=["e", "e/1"])
    assert "open" in tool.parse(OTHER_LIST, made("e/1", text=parent)).lines["e/1"]


def release(root, *files, name="edition-two"):
    def put(path, data):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"path": path, "sha256": hashlib.sha256(data).hexdigest()}

    items = [put(f"data/corpus/provisions/us/regulation/{i}.jsonl", data) for i, data in enumerate(files)]
    content = {"release": name, "artifacts": items}
    sha = sha256(json.dumps(content, sort_keys=True, separators=(",", ":")))
    obj = put(f"releases/{name}/{sha}.json", json.dumps({"content": content}).encode())
    (root / PINS).parent.mkdir(exist_ok=True)
    (root / PINS).write_text(f'[toolchain]\naxiom_corpus_release = "{name}"\naxiom_corpus_release_content_sha256 = "{sha}"\n')
    return [root / item["path"] for item in [obj, *items]]


def stored(path="", body="", ordinal=0):
    return json.dumps({"citation_path": tool.SECTIONS[SECTION] + path, "body": body, "ordinal": ordinal}).encode() + b"\n"


def make_at(root):
    return tool.main(["--root", str(root), "make", SECTION, "--section", tool.SECTIONS[SECTION], "--corpus", str(root)])


@pytest.mark.parametrize("local", [False, True])
def test_close_checks_the_pinned_paragraphs_even_if_the_release_name_matches(tree, tmp_path, local):
    root = tmp_path if local else tmp_path / "rules"
    write_tree(whole(tree), root)
    args = ["--root", str(root), "close", SECTION, "--report", "review"]
    if not local:
        args += ["--corpus", str(tmp_path)]
    rows = stored() + b"".join(stored("/" + line["row"]) for line in LINES)
    release(tmp_path, rows + stored("/c/5"), name=RELEASE)
    (root / PINS).write_bytes((tmp_path / PINS).read_bytes())
    with pytest.raises(SystemExit, match="run make first"):
        tool.main(args)
    assert (root / LIST).read_text() == tree[LIST]
    release(tmp_path, rows, name=RELEASE)
    (root / PINS).write_bytes((tmp_path / PINS).read_bytes())
    assert tool.main(args) == 0


@pytest.mark.parametrize("body, outside", [("A A", False), ("A A A", True), ("B A A", True)])
def test_make_counts_repeated_text_in_order_and_nested_text_once(tmp_path, body, outside):
    release(tmp_path, stored("", body) + stored("/b", "A", 3) + stored("5/a", "B"), stored("/a", "A", 1) + stored("/a/i", "A", 2))
    assert make_at(tmp_path) == 0
    text = (tmp_path / LIST).read_text()
    section = tool.parse(LIST, text)
    assert section.data["rows"]["release"] == "edition-two"
    assert section.data["rows"]["paragraphs"] == (". " if outside else "") + "a a/i b"
    assert list(section.lines) == (["."] if outside else []) + ["a", "b"]
    assert make_at(tmp_path) == 0 and (tmp_path / LIST).read_text() == text


@pytest.mark.parametrize("problem", ["release", "file", "missing", "malformed", "duplicate", "no section", "empty list"])
def test_make_stops_without_rewriting_on_bad_input(tmp_path, problem):
    release(tmp_path, stored())
    make_at(tmp_path)
    result = tmp_path / LIST
    first = stored() if problem != "no section" else stored("/a")
    second = {"duplicate": stored(), "malformed": b"{broken", "file": b"{broken"}.get(problem, stored("/b"))
    obj, one, two = release(tmp_path, first, second)
    if problem == "release":
        obj.write_bytes(obj.read_bytes().replace(b"edition-two", b"edition-six"))
    if problem == "missing":
        two.unlink()
    if problem == "file":
        one.write_bytes(b"not json")
    if problem == "empty list":
        result.write_text("")
    before = result.read_bytes()
    words = {"release": "pinned release", "file": "0.jsonl differs", "missing": "1.jsonl", "malformed": "1.jsonl",
             "duplicate": "repeats", "no section": "no row", "empty list": "format"}
    with pytest.raises(SystemExit, match=words[problem]):
        make_at(tmp_path)
    assert result.read_bytes() == before


def test_all_files_match_before_the_first_row_is_parsed(tmp_path):
    obj, _, second = release(tmp_path, b"broken row", stored())
    second.write_bytes(b"another file")
    with pytest.raises(SystemExit, match="1.jsonl differs"):
        make_at(tmp_path)
    obj.write_bytes(obj.read_bytes().replace(b"0.jsonl", b"x.jsonl"))
    with pytest.raises(SystemExit, match="pinned release"):
        make_at(tmp_path)


@pytest.mark.parametrize("folder", tool.SECTIONS)
def test_before_a_list_lands_no_part_or_new_reader_can_land(folder):
    name = tool.target_of(folder) + "/new"
    new_state = "programs/us-or/snap/fy-2027.yaml"
    before = Files({new_state: program(MIX)})
    before.put(MIX, rule_file(MIX))
    for target in (name, tool.target_of(folder)):
        new = changed(before, (target,))
        assert "main has no list" in tool.findings(before, new)[0]
        indirect = changed(new, (MIX, target))
        assert f"{MIX} -> {target}" in refused(indirect)[0]
        assert "only its existing programs" in tool.findings(new, indirect)[0]
        assert "only its existing programs" in refused(Files({**new, new_state: program(target)}))[0]


@pytest.mark.parametrize("part,state", [("2/j", "ca"), ("9/d/6/iii", "ma"), ("7", "ny")])
def test_existing_program_file_pairs_across_years_and_lists(part, state):
    number = part.split("/")[0]
    folder = f"{tool.PART_273}/{number}"
    path, target = f"{tool.LISTS}/{folder}.yaml", tool.target_of(f"{tool.PART_273}/{part}")
    spec = f"programs/us-{state}/snap/fy-2027.yaml"
    new = "programs/us-or/snap/fy-2027.yaml"
    main = changed(Files({spec: program(MIX)}), (MIX, target), (target,))
    predecessor = listed(folder, {"row": "a", "file": "a"}, replaces=[target])
    for text in (None, predecessor, close(Files({path: predecessor}), folder)):
        head = Files(main)
        if text:
            head[path] = text
        assert not refused(head)
        head[new] = program(target)
        assert list(tool.refusals(head, tool.read_lists(head))) == [new]


@pytest.mark.parametrize("number,row,states", [("2", "j", "ca fl ga ny"), ("9", "d/6/iii", "fl ga ma ny")])
def test_existing_readers_keep_the_old_file_only_under_replaces(tree, number, row, states):
    folder = f"{tool.PART_273}/{number}"
    path, target = f"{tool.LISTS}/{folder}.yaml", tool.target_of(f"{folder}/{row}")
    for extra in ({}, {"why": "Signed."}, {"old": True}):
        with pytest.raises(tool.ListError, match=rf"{target} .*only under replaces, never on a line.*j/1.yaml"):
            listed(folder, {"row": row, "file": row, **extra})
    text = listed(folder, {"row": row, "file": f"{row}/1", "why": "Split."}, replaces=[target])
    specs = {f"programs/us-{s}/snap/fy-2027.yaml": program(target) for s in states.split()}
    before = changed(Files({PINS: tree[PINS], **specs}), (target,))
    main = Files({**before, path: text})
    assert tool.findings(before, main) == []
    new = f"{target}/1"
    landed = changed(main, (new,))
    assert tool.findings(main, landed) == []
    reader = next(iter(specs))
    switched = Files({**landed, reader: program(new)})
    assert f"{path} isn't closed" in refused(switched)[0]
    shut = Files({**landed, path: close(landed, folder)})
    assert tool.findings(landed, shut) == []
    assert tool.findings(shut, Files({**shut, reader: program(new)})) == []


def test_a_state_cannot_give_a_second_program_the_same_read(tree):
    tanf = "programs/us-ca/tanf/fy-2027.yaml"
    tree[tanf] = program(OLD).replace("us-ca/snap", "us-ca/tanf")
    assert list(tool.refusals(tree, tool.read_lists(tree))) == [tanf]


def test_existing_readers_can_read_both_predecessors():
    folder = f"{tool.PART_273}/9"
    path, whole_file = f"{tool.LISTS}/{folder}.yaml", tool.target_of(folder)
    row = "d/6/iii"
    part = f"{whole_file}/{row}"
    text = listed(folder, {"row": row, "file": f"{row}/A"}, replaces=[whole_file, part])
    spec = "programs/us-fl/snap/fy-2027.yaml"
    main = changed(Files({path: text, spec: program(whole_file, part)}), (whole_file,), (part,), (f"{part}/A",))
    assert not refused(main)
    main[path] = close(main, folder)
    assert not refused(main)


def test_import_from_a_predecessor_needs_its_own_permission(tree):
    assert f"{OLD} -> {B}" in refused(changed(tree, (OLD, B)))[0]


@pytest.mark.parametrize("fields", [
    {"format": "other"}, {"line": []}, {"closed": {"files": {}}},
    {"replaces": {}}, {"lines": {}},
])
def test_list_structure(tree, fields):
    data = {**yaml.safe_load(tree[LIST]), **fields}
    with pytest.raises(tool.ListError):
        tool.parse(LIST, yaml.safe_dump(data))


def test_keep_all_stored_paragraphs_when_a_file_is_split():
    coarse = made("d", "d/1", "d/2", text=listed(OTHER, {"row": "d", "file": "d"}, stored=()))
    data = yaml.safe_load(coarse)
    data["lines"].append({"row": "d/1", "file": "d/1"})
    fine = made("d", "d/1", "d/2", text=tool.written(OTHER, data))
    first, second = (tool.parse(OTHER_LIST, text) for text in (coarse, fine))
    assert not tool.list_problems(first, second)
    assert first.data["rows"] == second.data["rows"]
    assert [tool.nearest(p, second.lines) for p in ("d", "d/1", "d/2")] == ["d", "d/1", "d"]


def test_assembler_request_is_never_a_release_program(tree):
    tree["programs/x.slot-map.yaml"] = "schema: request\nprogram_file: x.yaml\n"
    with pytest.raises(tool.ListError, match="schema"):
        refused(tree)


def test_a_build_checks_a_file_under_a_list_even_with_a_mixed_citation(tree):
    target = f"{TWO}/forgotten"
    main = changed(tree, (PAGE, target), SPEC=program(PAGE))
    main.update(module_files(target, rule_file(PIECE)))
    assert f"{LIST} doesn't name it" in refused(main)[0]


def test_a_finer_list_keeps_rows_under_the_parent(tree):
    first = changed(tree, OTHER_LIST=made("d", "d/1", "d/2"))
    head = changed(first, OTHER_LIST=made("d", "d/1"))
    assert "rows lost d/2" in tool.findings(first, head)[0]
    assert tool.findings(first, changed(head, OTHER_LIST=head[OTHER_LIST].replace(RELEASE, "next-release"))) == []
    with pytest.raises(tool.ListError, match="paragraphs must be text"):
        tool.parse(OTHER_LIST, head[OTHER_LIST].replace("paragraphs: d d/1", "paragraphs: [d, d/1]"))
