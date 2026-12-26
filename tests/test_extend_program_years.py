"""The later year in a program's list, by script (tools/extend_program_years.py).

The small set of files below stands for this repository: a yearly document with
a file for 2026 and one for 2027, a statute that reads it, and a statute that
has one of its amounts in its own text. No engine is needed. California's SNAP
program is the real case. The guard is in tests/test_program_years_guard.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import dated_rule_join as join_tool  # noqa: E402
import dated_rule_stops as stop_tool  # noqa: E402
import extend_program_years as years  # noqa: E402

OLD, NEW = "us:policies/irs/doc-2026/credit", "us:policies/irs/doc-2027/credit"
READER, COPY = "us:statutes/1/reader", "us:statutes/1/copy"
SPEC, RECORD = "programs/us/tax/fy-2026.yaml", ".axiom/program-years/us/tax/fy-2026.json"
COMMIT = "c" * 40
# Nothing in the small program reads the credit itself; the statute has a copy.
UNREAD = {f"{NEW}#credit_amount": "rulespec-us#7"}
PROGRAM = """\
# Tax for 2026
program: us/tax
period: 2026-01
outputs: [credit]
scope:
  federal:
    - statutes/1/reader
    - statutes/1/copy  # the credit

  state:
    - statutes/1/reader
"""
ADDED = """\
    # IRS's amounts for 2027, from January 2027. The build joins them by date
    # with the 2026 ones (.axiom/dated-rule-series.json).
    - policies/irs/doc-2027/credit
"""


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def rule(name, content, start="2026-01-01", end=None, **fields):
    version = {"effective_from": start, **({"effective_to": end} if end else {})}
    version["values" if isinstance(content, dict) else "formula"] = content
    return {"name": name, "kind": "parameter", "dtype": "Money", "unit": "USD", **fields, "versions": [version]}


def document(start, end, amount, table, **module):
    rules = [
        rule("credit_amount", amount, start, end),
        rule("credit_limits", table, start, end, indexed_by="children"),
    ]
    page = {"corpus_citation_path": f"us/guidance/irs/doc-{start[:4]}/page-1"}
    return {"format": "rulespec/v1", "module": {"source_verification": page}, "rules": rules, **module}


def document_2026():
    result = document("2026-01-01", None, "2200", {1: 500, 2: 700})
    result["rules"] += [
        rule(
            "credit_limit",
            "match status:\n    1 => credit_limits[1]\n    0 => credit_limits[2]\n",
            kind="derived",
        ),
        rule("credit_limit_doubled", "credit_limit + credit_limit", kind="derived"),
    ]
    return result


def document_2027():
    return document("2027-01-01", "2027-12-31", "2300", {1: 510, 2: 700})


def modules():
    return {
        OLD: document_2026(),
        NEW: document_2027(),
        READER: {
            "imports": [f"{OLD}#credit_limit"],
            "rules": [rule("total", "credit_limit * children", kind="derived")],
        },
        COPY: {
            "rules": [
                rule("credit_in_the_statute", "2200", "2018-01-01"),
                rule("other_amount", "2500", "2018-01-01"),
                rule("rows", "credit_in_the_statute * 2 + table[22]", "2018-01-01", kind="derived"),
            ]
        },
    }


def manifest(path: str, text: str) -> str:
    return json.dumps({"applied_files": [{"path": path, "sha256": sha256(text)}]})


def module_files(target: str, payload: dict, signed: bool = True) -> dict[str, str]:
    """A rule file and the manifest that records it."""
    path, text = years.module_path(target), yaml.safe_dump(payload, sort_keys=False)
    if not signed:
        return {path: text}
    return {path: text, f".axiom/encoding-manifests/{path[:-5]}.json": manifest(path, text)}


def repository() -> dict[str, str]:
    files = {SPEC: PROGRAM, years.SERIES: (ROOT / years.SERIES).read_text()}
    for target, payload in modules().items():
        files |= module_files(target, payload)
    return files


class Files(dict):
    """A tree in memory: path -> text."""

    text = dict.get

    def under(self, folder: str) -> list[str]:
        return sorted(name for name in self if name.startswith(f"{folder}/"))

    def put(self, target: str, payload: dict, **options) -> None:
        self.update(module_files(target, payload, **options))

    def script(self, *specs: str, pairs=((OLD, NEW),), unread=UNREAD) -> dict[str, str]:
        written = years.written_files(self, COMMIT, specs, pairs, unread if specs else {})
        self.update(written)
        return written


@pytest.fixture
def tree():
    return Files(repository())


# --- the series -----------------------------------------------------------------


def test_a_series_is_derived_from_the_two_files(tree) -> None:
    entries = json.loads(tree.script()[years.SERIES])["series"]
    assert next(entry for entry in entries if entry["id"] == "irs-credit") == {
        "id": "irs-credit",
        "periods": [
            {
                "from": "2026-01-01",
                "to": "2026-12-31",
                "source": "us/guidance/irs/doc-2026/page-1: January 1, 2026 to December 31, 2026",
                "modules": [OLD],
                "carried_forward": {
                    "credit_limit": "Holds no amount of its own. It reads credit_limits by the day "
                    "that is asked for.",
                    "credit_limit_doubled": "Holds no amount of its own. It reads credit_limit by the "
                    "day that is asked for.",
                },
            },
            {
                "from": "2027-01-01",
                "to": "2027-12-31",
                "source": "us/guidance/irs/doc-2027/page-1: January 1, 2027 to December 31, 2027",
                "modules": [NEW],
            },
        ],
    }


def test_the_other_series_keep_their_bytes_and_the_ids_are_in_order(tree) -> None:
    before = tree[years.SERIES]
    result = json.loads(tree.script()[years.SERIES])
    ids = [entry["id"] for entry in result["series"]]
    assert ids == sorted(ids) and "irs-credit" in ids
    result["series"] = [entry for entry in result["series"] if entry["id"] != "irs-credit"]
    assert json.dumps(result, indent=2) + "\n" == before


def without(payload, name):
    return {**payload, "rules": [item for item in payload["rules"] if item["name"] != name]}


def changed(payload, name, **fields):
    (item,) = [item for item in payload["rules"] if item["name"] == name]
    for key, value in fields.items():
        (item["versions"][0] if key in join_tool.VERSION_FIELDS else item)[key] = value
    return payload


def with_rule(payload, *rules):
    return {**payload, "rules": [*payload["rules"], *rules]}


SHARE = rule("share", "credit_amount * 0.5", kind="derived")
SINGLE = rule("single", "status == 0 or status == 3", kind="derived", dtype="Judgment")
CONSTANTS = [
    rule("in_effect", content, kind="derived", dtype="Judgment") for content in ("true", "not false", "'holds'")
]
FIRST_YEAR = [
    rule("first", f"credit_amount if {condition} else 0", kind="derived")
    for condition in ("tax_year == 2026", "code == 26", 'year_end <= "2026-12-31"', "share < .5")
]


@pytest.mark.parametrize(
    ("target", "payload", "reason"),
    [
        (NEW, changed(document_2027(), "credit_amount", unit="EUR"), "different shapes: unit"),
        (NEW, changed(document_2027(), "credit_amount", dtype="Rate"), "different shapes: dtype"),
        (NEW, changed(document_2027(), "credit_amount", kind="derived"), "different shapes: kind"),
        (NEW, changed(document_2027(), "credit_limits", indexed_by="people"), "different shapes: indexed_by"),
        (NEW, changed(document_2027(), "credit_limits", values={1: 510}), "different forms"),
        (NEW, without(document_2027(), "credit_amount"), "credit_amount has no later version and holds an amount"),
        (OLD, with_rule(document_2026(), SHARE), "share has no later version and holds an amount"),
        *((OLD, with_rule(document_2026(), item), "in_effect has no later .* states something") for item in CONSTANTS),
        (
            OLD,
            with_rule(
                document_2026(),
                rule("one", "other_one", kind="derived"),
                rule("other_one", "one", kind="derived"),
            ),
            "one has no later version and reads no rule that has one",
        ),
        *(
            (OLD, with_rule(document_2026(), first), "first has no later version and holds an amount")
            for first in FIRST_YEAR
        ),
        (NEW, changed(document_2027(), "credit_amount", effective_to=None), "different periods"),
        (NEW, document("2027-01-01", None, "2300", {1: 510, 2: 700}), "doesn't state the last day"),
        (NEW, document("2028-01-01", "2028-12-31", "2300", {1: 510, 2: 700}), "aren't two years that follow"),
        (NEW, document("2027-01-01", "2027-06-30", "2300", {1: 510, 2: 700}), "aren't two years that follow"),
        (OLD, document("2026-01-01", "2026-11-30", "2200", {1: 500, 2: 700}), "ends on 2026-11-30"),
        (NEW, {"rules": [rule("another", "1", "2027-01-01", "2027-12-31")]}, "no rule name in common"),
        (NEW, {**document_2027(), "module": {}}, "which source page"),
        # Two files with one name: the script doesn't choose.
        ("us:policies/irs/doc-2027/again", document_2027(), "the script picks none"),
        ("us:policies/irs/doc-2026/again", document_2026(), "the script picks none"),
        ("us:policies/irs/doc-2027/annex/again", document_2027(), "the script picks none"),
        ("us:policies/irs/another/again", document_2027(), "the script picks none"),
    ],
)
def test_two_files_that_do_not_fit_are_refused_with_the_reason(tree, target, payload, reason) -> None:
    tree.put(target, payload)
    with pytest.raises(ValueError, match=reason):
        tree.script()


def test_a_rule_that_only_asks_what_is_stated_goes_on(tree) -> None:
    counted = rule("counted", "credit_amount if single else 0", kind="derived")
    tree.put(OLD, with_rule(document_2026(), SINGLE, counted))
    entries = json.loads(tree.script()[years.SERIES])["series"]
    (entry,) = [entry for entry in entries if entry["id"] == "irs-credit"]
    carried = entry["periods"][0]["carried_forward"]
    assert carried["single"] == (
        "Holds no amount of its own and reads no rule of this file. It only asks what is stated."
    )
    assert carried["counted"].startswith("Holds no amount of its own. It reads credit_amount and single")


NEW_TOO = "us:policies/irs/doc-2027/limits"


def in_two_files(tree, **days) -> tuple[str, str, str]:
    """The later amounts in two files, as a paper with one file for each section has them."""
    tree.put(NEW, without(document_2027(), "credit_limits"))
    limits = without(document_2027(), "credit_amount")
    limits["module"] = {"source_verification": {"corpus_citation_path": "us/guidance/irs/doc-2027/page-2"}}
    tree.put(NEW_TOO, changed(limits, "credit_limits", **days) if days else limits)
    return OLD, NEW, NEW_TOO


def test_the_later_year_may_stand_in_several_files(tree) -> None:
    pair = in_two_files(tree)
    with pytest.raises(years.YearsError, match="credit_limits has no later version and holds an amount"):
        tree.script(pairs=(pair[:2],))
    before = tree[years.SERIES]
    written = tree.script(SPEC, pairs=(pair,))
    (entry,) = [entry for entry in json.loads(written[years.SERIES])["series"] if entry["id"] == "irs-credit"]
    assert entry["periods"][1] == {
        "from": "2027-01-01",
        "to": "2027-12-31",
        "source": "us/guidance/irs/doc-2027/page-1 and us/guidance/irs/doc-2027/page-2: "
        "January 1, 2027 to December 31, 2027",
        "modules": [NEW, NEW_TOO],
    }
    assert json.loads(written[RECORD])["added"] == [NEW, NEW_TOO]
    # The guard derives the entry again from the same three files.
    assert years._pairs(before, written[years.SERIES]) == [pair]
    assert years.with_series(before, [pair], tree) == written[years.SERIES]


@pytest.mark.parametrize(
    ("days", "reason"),
    [
        ({"effective_from": "2028-01-01", "effective_to": "2028-12-31"}, "for different periods"),
        ({"effective_to": "2027-06-30"}, "for different periods"),
    ],
)
def test_several_later_files_are_for_one_year(tree, days, reason) -> None:
    pair = in_two_files(tree, **days)
    with pytest.raises(years.YearsError, match=reason):
        tree.script(pairs=(pair,))


def test_each_of_several_later_files_has_to_fit(tree) -> None:
    pair = in_two_files(tree)
    tree.put(NEW_TOO, document_2027())
    with pytest.raises(ValueError, match="the script picks none"):
        tree.script(pairs=(pair,))
    tree.put(NEW_TOO, {**document_2027(), "rules": [rule("another", "1", "2027-01-01", "2027-12-31")]})
    with pytest.raises(years.YearsError, match="no rule name in common"):
        tree.script(pairs=(pair,))
    in_two_files(tree)
    tree.put(NEW_TOO, without(document_2027(), "credit_amount"), signed=False)
    tree.pop(f".axiom/encoding-manifests/{years.module_path(NEW_TOO)[:-5]}.json")
    with pytest.raises(years.YearsError, match="limits"):
        tree.script(pairs=(pair,))


@pytest.mark.parametrize("modules", [([OLD, COPY], [NEW]), ([OLD], []), ([OLD],), ([OLD], [NEW], [NEW_TOO])])
def test_the_guard_takes_one_old_file_and_the_later_ones(modules) -> None:
    entry = {"id": "irs-credit", "periods": [{"modules": listed} for listed in modules]}
    with pytest.raises(years.YearsError, match="one old file and the later ones"):
        years._pairs('{"series": []}', json.dumps({"series": [entry]}))


def test_a_file_for_another_year_has_the_same_names(tree) -> None:
    tree.put("us:policies/irs/doc-2025/credit", document("2025-01-01", None, "2100", {1: 490, 2: 700}))
    assert years.SERIES in tree.script()


def test_the_two_files_are_from_one_agency(tree) -> None:
    other = "us:policies/ssa/doc-2027/credit"
    tree.put(other, document_2027())
    with pytest.raises(years.YearsError, match="from two agencies"):
        tree.script(pairs=((OLD, other),))


def test_a_file_can_stand_in_one_series_only(tree) -> None:
    tree.script()
    with pytest.raises(ValueError, match="declared twice"):
        tree.script()


@pytest.mark.parametrize("specs", [(), (SPEC,)])
def test_an_unsigned_later_file_is_refused(tree, specs) -> None:
    if specs:
        tree.script()
    tree.put(NEW, changed(document_2027(), "credit_amount", formula="2400"), signed=False)
    with pytest.raises(years.YearsError, match="isn't signed"):
        tree.script(*specs, pairs=() if specs else ((OLD, NEW),))


# --- the program's list ---------------------------------------------------------


def test_the_later_file_is_found_through_an_import_and_added_with_one_comment(tree) -> None:
    written = tree.script(SPEC)
    assert set(written) == {years.SERIES, SPEC, RECORD}
    assert written[SPEC] == PROGRAM.replace("  # the credit\n", f"  # the credit\n{ADDED}")


def test_the_same_input_gives_the_same_bytes() -> None:
    assert Files(repository()).script(SPEC) == Files(repository()).script(SPEC)


def test_a_second_run_adds_nothing(tree) -> None:
    tree.script(SPEC)
    assert tree.script(SPEC, pairs=()) == {}


def test_a_program_that_reaches_no_series_is_left_alone(tree) -> None:
    tree.script()
    tree.put(READER, {"rules": [rule("total", "1 + children", kind="derived")]})
    assert tree.script(SPEC, pairs=(), unread={}) == {}


def test_the_record_binds_what_decided_the_result(tree) -> None:
    record = json.loads(tree.script(SPEC)[RECORD])
    stops = record.pop("stops")
    entry = next(e for e in json.loads(tree[years.SERIES])["series"] if e["id"] == "irs-credit")
    assert record == {
        "format": "rulespec-program-years/v1",
        "program": SPEC,
        "commit": COMMIT,
        "added": [NEW],
        "unread": [{"rule": f"{NEW}#credit_amount", "issue": "rulespec-us#7"}],
        "state_amounts": [],
        "script": {
            f"tools/{name}.py": hashlib.sha256((ROOT / "tools" / f"{name}.py").read_bytes()).hexdigest()
            for name in (
                "extend_program_years", "dated_rule_stops", "dated_rule_join", "build_program_artifacts"
            )
        },
        "files": {
            path: sha256(tree[path]) for path in map(years.module_path, (OLD, NEW, COPY, READER))
        },
        "series": {"irs-credit": sha256(json.dumps(entry, sort_keys=True))},
    }
    assert stops == [
        {
            "rule": f"{COPY}#credit_in_the_statute",
            "last_day": "2026-12-31",
            "amounts": ["2200"],
            "reason": "Has 2200 in its own text. credit_amount is 2200 until December 31, 2026 and 2300 "
            "after it. Nothing gives this rule the new amount.",
        }
    ]


def test_every_file_of_a_later_period_is_added(tree) -> None:
    """USDA's document has three files for one year and five for the next."""
    (cola,) = [series for series in join_tool.load_series(ROOT) if series.id == "usda-snap-cola"]
    first, second = (period.modules for period in cola.periods[:2])
    for target in (*first, *second):
        tree.put(target, yaml.safe_load((ROOT / years.module_path(target)).read_text()))
    tree.put("us:statutes/7/2012/j", {"rules": []})
    tree.put(READER, {"imports": list(first), "rules": []})
    unread = {
        f"{target}#{item['name']}": "rulespec-us#1394"
        for target in second
        for item in yaml.safe_load(tree[years.module_path(target)])["rules"]
    }
    written = years.extended(SPEC, PROGRAM, None, tree[years.SERIES], tree, COMMIT, unread)
    listed = yaml.safe_load(written[SPEC])["scope"]["federal"]
    assert listed == ["statutes/1/reader", "statutes/1/copy", *(m.split(":")[1] for m in second)]


@pytest.mark.parametrize(
    ("target", "payload", "reason"),
    [
        # A result name that the series has too: the script doesn't choose.
        (COPY, {"rules": [rule("credit_amount", "7")]}, "credit_amount is defined in series irs-credit and"),
        (READER, {"imports": [OLD, "us:statutes/1/absent"], "rules": []}, "there is no such rule file"),
    ],
)
def test_a_program_that_does_not_fit_is_refused(tree, target, payload, reason) -> None:
    tree.put(target, payload)
    with pytest.raises(ValueError, match=reason):
        tree.script(SPEC)


@pytest.mark.parametrize(
    ("program", "reason"),
    [
        (PROGRAM + "transformations:\n  - pattern: multiply\n    by: 2200\n", "itself has an amount"),
        (PROGRAM + 'transformations:\n  - pattern: formula\n    text: "total + 2200"\n', "itself has an amount"),
        (PROGRAM.split("  federal:")[0] + "  federal: [statutes/1/reader]\n", "no plain list"),
        (PROGRAM.replace("  federal:", "  us:"), "no plain list"),
        (PROGRAM.replace("\n", "\r\n"), "Windows line ends"),
    ],
)
def test_a_program_file_that_the_script_cannot_extend_is_refused(tree, program, reason) -> None:
    tree[SPEC] = program
    with pytest.raises(years.YearsError, match=reason):
        tree.script(SPEC)


def test_a_file_that_the_build_would_change_by_rewriting_it_is_refused(tree) -> None:
    """The build writes a joined file anew. The engine reads 0600 as 600, and Python as 384."""
    path = years.module_path(NEW)
    text = tree[path].replace("2: 700", "2: 0600")
    assert text != tree[path]
    tree.script()
    tree |= {path: text, f".axiom/encoding-manifests/{path[:-5]}.json": manifest(path, text)}
    with pytest.raises(ValueError, match="0600 can change when the module is rewritten"):
        tree.script(SPEC, pairs=())


def test_a_program_that_has_the_later_year_gets_its_record(tree) -> None:
    """Also with nothing to add, to stop or to name."""
    tree.put(COPY, {"rules": []})
    read = PROGRAM.replace("outputs: [credit]", "outputs: [credit_amount]")
    tree[SPEC] = read
    later = tree.script(SPEC, unread={})[SPEC]
    del tree[RECORD]
    written = tree.script(SPEC, pairs=(), unread={})
    assert written[SPEC] == later != read
    record = json.loads(written[RECORD])
    assert [record[part] for part in ("added", "stops", "unread", "state_amounts")] == [[], [], [], []]
    assert tree.script(SPEC, pairs=(), unread={}) == {}


# --- the open amounts -------------------------------------------------------------


def unread_in(written: dict[str, str]) -> dict[str, str]:
    entries = json.loads(written[RECORD])["unread"]
    return {entry["rule"].split("#")[1]: entry.get("issue") or entry["reason"] for entry in entries}


def test_the_script_does_not_finish_until_an_issue_covers_an_unread_amount(tree) -> None:
    named = r"--issue ISSUE RULE: no rule reads these new amounts: us:.*#credit_amount \(2300\)"
    with pytest.raises(years.YearsError, match=named):
        tree.script(SPEC, unread={})
    assert unread_in(tree.script(SPEC)) == {"credit_amount": "rulespec-us#7"}
    assert tree.script(SPEC, pairs=(), unread={}) == {}  # The record keeps it.


@pytest.mark.parametrize(
    ("issue", "at", "reason"),
    [
        ("yes", f"{NEW}#credit_amount", "'yes' for .* isn't an issue"),
        ("rulespec-us#0", f"{NEW}#credit_amount", "isn't an issue"),
        ("rulespec-us#1", f"{NEW}#credit_limits", "credit_limits needs no issue"),  # It is read.
    ],
)
def test_an_issue_is_named_for_an_unread_amount_only(tree, issue, at, reason) -> None:
    with pytest.raises(years.YearsError, match=reason):
        tree.script(SPEC, unread={**UNREAD, at: issue})


@pytest.mark.parametrize(
    ("target", "payload"),
    [
        (READER, with_rule(modules()[READER], rule("more", "credit_amount * 2", kind="derived"))),
        (OLD, changed(document_2026(), "credit_limit", formula="credit_limits[1] + credit_amount")),
        (OLD, changed(document_2026(), "credit_amount", formula="2300")),  # Nothing new.
    ],
)
def test_an_amount_that_is_read_or_not_new_needs_no_issue(tree, target, payload) -> None:
    tree.put(target, payload)
    assert unread_in(tree.script(SPEC, unread={})) == {}


def test_the_program_file_reads_what_it_names(tree) -> None:
    tree[SPEC] = PROGRAM.replace("outputs: [credit]", "outputs: [credit_amount]")
    assert unread_in(tree.script(SPEC, unread={})) == {}


def test_a_reason_that_can_be_tested_needs_no_issue(tree) -> None:
    bounds = rule("bounds", {1: 510, 2: 700}, "2027-01-01", "2027-12-31", indexed_by="row")
    places = [
        rule(name, "77", "2027-01-01", "2027-12-31")
        for name in ("limit_alaska", "limit_48_states_guam", "limit_except_hawaii")
    ]
    tree.put(NEW, with_rule(document_2027(), bounds, *places))
    wider = {f"{NEW}#limit_48_states_guam": "rulespec-us#1", f"{NEW}#limit_except_hawaii": "rulespec-us#2"}
    issues = {**UNREAD, **wider}
    with pytest.raises(years.YearsError, match="limit_alaska"):  # A federal program answers for Alaska too.
        tree.script(SPEC, unread=issues)
    tree[SPEC] = PROGRAM.replace("program: us/tax", "program: us-ca/tax").split("\n  state:")[0]
    assert unread_in(tree.script(SPEC, unread=issues)) == {
        "credit_amount": "rulespec-us#7",
        "bounds": "credit_limits has the same amounts and is read.",
        "limit_alaska": "It is for us-ak, and the program is for us-ca.",
        "limit_48_states_guam": "rulespec-us#1",
        "limit_except_hawaii": "rulespec-us#2",
    }


@pytest.mark.parametrize(
    ("dtype", "formula", "named"),
    [
        ("Integer", "32000", True),
        ("Count", "32000", True),
        ("Money", "32", True),
        ("Money", "children * 32000", True),
        ("Integer", "32", False),  # A count.
        ("Money", "children * 32", False),  # Arithmetic.
        ("Text", "32000", False),
    ],
)
def test_which_numbers_of_a_later_file_are_amounts(tree, dtype, formula, named) -> None:
    tree.put(NEW, with_rule(document_2027(), rule("new", formula, "2027-01-01", "2027-12-31", dtype=dtype)))
    if named:
        with pytest.raises(years.YearsError, match="#new"):
            tree.script(SPEC)
    else:
        assert "new" not in unread_in(tree.script(SPEC))


STATE_FILE = "us-ca:policies/office/allowance"


def with_state_rule(tree, content, start, end=None, **fields) -> None:
    tree.put(STATE_FILE, {"rules": [rule("allowance", content, start, end, **fields)]})
    tree.put(READER, {**modules()[READER], "imports": [OLD, STATE_FILE]})


@pytest.mark.parametrize(
    ("content", "start", "end", "listed"),
    [
        ("663", "2026-01-01", None, ["663"]),
        ("663", "2026-02-01", None, ["663"]),
        ({1: 663, 2: 700, 3: 700}, "2026-01-01", None, ["663", "700"]),
        ("663", "2026-01-01", "2027-06-30", ["663"]),
        ("663", "2026-01-01", "2026-12-31", None),  # It ends by itself.
        ("663", "2025-12-31", None, None),
        ("663", "2027-01-01", None, None),
        ("size * 2", "2026-01-01", None, None),
        ("2200", "2026-01-01", None, None),  # A copy: the stop names it.
    ],
)
def test_a_state_amount_of_the_old_year_is_named_with_an_issue(tree, content, start, end, listed) -> None:
    with_state_rule(tree, content, start, end)
    at = f"{STATE_FILE}#allowance"
    if listed:
        with pytest.raises(years.YearsError, match="State amounts start in the old year and have no end: us-ca:"):
            tree.script(SPEC)
        written = tree.script(SPEC, unread={**UNREAD, at: "rulespec-us#9"})
    else:
        written = tree.script(SPEC)
    expected = [{"rule": at, "amounts": listed, "issue": "rulespec-us#9"}] if listed else []
    assert json.loads(written[RECORD])["state_amounts"] == expected
    assert tree.script(SPEC, pairs=(), unread={}) == {}


# --- the stop -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statute", "stopped"),
    [
        (rule("a", "2200", "2018-01-01"), True),
        (rule("a", "2200.00", "2018-01-01"), True),
        (rule("a", {1: 9, 2: 500}, "2018-01-01", indexed_by="n"), True),
        (rule("a", "children * 2200", "2018-01-01", kind="derived"), True),
        (rule("a", "income > 2200", "2018-01-01", kind="derived", dtype="Judgment"), True),
        (rule("a", "2200", "2018-01-01", "2030-12-31"), True),
        (rule("a", "2200", "2018-01-01", "2026-12-31"), False),  # It ends by itself.
        (rule("a", "2200", "2027-01-01"), False),  # It starts with the later year.
        (rule("a", "700", "2018-01-01"), False),  # The amount stays the same.
        (rule("a", "2200", "2018-01-01", dtype="Integer"), True),
        (rule("a", "-2200", "2018-01-01"), True),
        (rule("a", "code == 2200", "2018-01-01", kind="derived"), True),
        (rule("a", "2200", "2018-01-01", dtype="Text"), False),
        (rule("a", "children  # 2200", "2018-01-01", kind="derived"), False),
        (rule("a", "child_2200 + 12200 + 2200.5", "2018-01-01", kind="derived"), False),
    ],
)
def test_a_copied_amount_that_changes_is_found(tree, statute, stopped) -> None:
    tree.put(COPY, {"rules": [statute]})
    stops = json.loads(tree.script(SPEC)[RECORD])["stops"]
    assert [stop["rule"] for stop in stops] == ([f"{COPY}#a"] if stopped else [])


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("match children:\n    1 => 2200\n    2 => 3000", "match children:\n    1 => 2300\n    2 => 3000"),
        ("2200", "max(2300, floor)"),
    ],
)
def test_an_amount_in_a_formula_of_the_series_changes_too(tree, old, new) -> None:
    for target, payload, formula in ((OLD, document_2026(), old), (NEW, document_2027(), new)):
        tree.put(target, changed(payload, "credit_amount", kind="derived", formula=formula))
    (stop,) = json.loads(tree.script(SPEC)[RECORD])["stops"]
    assert stop["rule"] == f"{COPY}#credit_in_the_statute"
    assert "2200 until December 31, 2026, and something else after it" in stop["reason"]


@pytest.mark.parametrize(
    ("module", "start", "stopped"),
    [
        ("us:policies/irs/doc-2026/annex", "2026-01-01", "January 1, 2026"),
        ("us:policies/irs/doc-2026/annex", "2026-12-31", "December 31, 2026"),
        ("us:policies/irs/doc-2026/annex", "2025-12-31", False),
        ("us:statutes/1/annex", "2026-01-01", False),
    ],
)
def test_a_yearly_paper_without_a_series_ends_with_its_year(tree, module, start, stopped) -> None:
    tree.put(module, {"rules": [rule("limit", "41", start), rule("twice", "limit + limit", start)]})
    tree.put(READER, with_rule({**modules()[READER], "imports": [OLD, module]}))
    stops = json.loads(tree.script(SPEC)[RECORD])["stops"]
    assert [s["reason"] for s in stops if s["rule"] == f"{module}#limit"] == [
        f"A yearly paper gives this amount from {stopped}, without an end, and no series declares the "
        "paper. Nothing gives this rule an amount after December 31, 2026."
    ] * bool(stopped)
    assert len(stops) == 1 + bool(stopped)


def test_the_earliest_end_counts(tree) -> None:
    """A rule with an amount of a fiscal year and one of a calendar year."""
    tree.put(OTHER[0], other_document("2025-10-01", None, "41"))
    tree.put(OTHER[1], other_document("2026-10-01", "2027-09-30", "42"))
    tree.put(COPY, {"rules": [rule("both", "x + 2200 + 41", "2018-01-01", kind="derived")]})
    reader = with_rule(modules()[READER], rule("more", "other_limit * children", kind="derived"))
    tree.put(READER, {**reader, "imports": [OLD, OTHER[0]]})
    (stop,) = json.loads(tree.script(SPEC, pairs=((OLD, NEW), OTHER))[RECORD])["stops"]
    assert (stop["last_day"], stop["amounts"]) == ("2026-09-30", ["41"])


def built(tree, folder):
    """The program file with its record on disk, and what the build has after the join."""
    for path in (SPEC, RECORD):
        if path in tree:
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(tree[path])
    series = join_tool.parse_series(json.loads(tree[years.SERIES]))
    payloads = years.Modules(tree)
    scope = join_tool.import_closure(years.program_roots(yaml.safe_load(tree[SPEC])), payloads)
    return (folder, SPEC), join_tool.join_dated_rules(series, scope, payloads), series, scope, payloads


def test_the_build_ends_the_rule_and_names_it_in_the_report(tree, tmp_path) -> None:
    tree.script(SPEC)
    spec, join, *rest = built(tree, tmp_path)
    after = stop_tool.end_rules(*spec, join, *rest)
    credit, *others = after.payloads[COPY]["rules"]
    closed = {"effective_from": "2018-01-01", "formula": "2200", "effective_to": "2026-12-31"}
    assert credit["versions"] == [closed]
    assert others == modules()[COPY]["rules"][1:]
    assert after.payloads == {**join.payloads, COPY: after.payloads[COPY]}
    assert rest[-1][COPY] == modules()[COPY]  # What was read isn't changed.
    *before, entry = after.report
    assert tuple(before) == join.report
    assert entry["stopped_rule"] == f"{COPY}#credit_in_the_statute"
    # Where every other joined module stands, so that a reader finds this one too.
    assert [period["modules"] for period in entry["periods"]] == [[COPY]]
    assert "2300 after it" in entry["periods"][0]["source"]


def test_without_a_record_the_build_is_as_before(tree, tmp_path) -> None:
    tree.script(SPEC)
    del tree[RECORD]
    spec, join, *rest = built(tree, tmp_path)
    assert stop_tool.end_rules(*spec, join, *rest) is join
    assert stop_tool.end_rules(*spec, None, *rest) is None


def test_the_build_ends_a_copied_amount_that_the_record_lacks_too(tree, tmp_path) -> None:
    tree.script(SPEC)
    tree.put(COPY, {"rules": [rule("credit_under_another_name", "2200", "2018-01-01")]})
    spec, *rest = built(tree, tmp_path)
    (ended,) = stop_tool.end_rules(*spec, *rest).payloads[COPY]["rules"]
    assert ended["versions"][0]["effective_to"] == "2026-12-31"


def test_a_stop_stays_until_its_own_rule_is_repaired(tree, tmp_path) -> None:
    """The yearly amount is corrected, and the statute still has the old one."""
    tree.script(SPEC)
    tree.put(OLD, changed(document_2026(), "credit_amount", formula="2250"))
    spec, *rest = built(tree, tmp_path)
    assert stop_tool.end_rules(*spec, *rest).payloads[COPY]["rules"][0]["versions"][0]["effective_to"]
    assert years.outdated(tree, [RECORD]) == []
    before = json.loads(tree[RECORD])["stops"]
    tree.put(COPY, with_rule(modules()[COPY], rule("another", "2250", "2018-01-01")))
    after = json.loads(tree.script(SPEC, pairs=())[RECORD])["stops"]
    assert [stop["rule"].split("#")[1] for stop in after] == ["another", "credit_in_the_statute"]
    assert after[1:] == before


def test_a_stop_does_nothing_once_the_rule_reads_the_yearly_amount(tree, tmp_path) -> None:
    tree.script(SPEC)
    tree.put(COPY, {"rules": [rule("credit_in_the_statute", "credit_amount", "2018-01-01", kind="derived")]})
    spec, join, *rest = built(tree, tmp_path)
    after = stop_tool.end_rules(*spec, join, *rest)
    assert (after.payloads, after.report) == (join.payloads, join.report)


# --- a record after a later change ----------------------------------------------


@pytest.mark.parametrize(
    ("target", "payload", "reason"),
    [
        (READER, with_rule(modules()[READER], rule("more", "total * 2", kind="derived")), None),
        (OLD, changed(document_2026(), "credit_limits", values={1: 505, 2: 700}), None),
        (OLD, changed(document_2026(), "credit_limit", formula="700"), "credit_limits is a new amount that no"),
        # The repair that a stop waits for: the rule reads the yearly amount.
        (COPY, {"rules": [rule("credit_in_the_statute", "credit_amount", kind="derived")]}, None),
        (COPY, {"rules": [rule("renamed", "2200", "2018-01-01")]}, "renamed: Has 2200"),
        (NEW, changed(document_2027(), "credit_amount", unit="EUR"), "different shapes"),
        (READER, {"imports": [OLD, "us:statutes/1/absent"], "rules": []}, "no such rule file"),
    ],
)
def test_a_later_change_to_a_rule_file_counts_only_if_the_result_is_wrong(tree, target, payload, reason) -> None:
    tree.script(SPEC)
    assert years.outdated(tree, [RECORD]) == []
    tree.put(target, payload)
    found = years.outdated(tree, [RECORD])
    if reason is None:
        assert found == []
    else:
        assert len(found) == 1 and reason in found[0]


OTHER = ("us:policies/irs/doc-2026/other", "us:policies/irs/doc-2027/other")


def other_document(start: str, end: str | None, amount: str) -> dict:
    page = {"source_verification": {"corpus_citation_path": f"us/guidance/irs/doc-{start[:4]}/page-2"}}
    return {"module": page, "rules": [rule("other_limit", amount, start, end)]}


@pytest.mark.parametrize("first", ["the_import", "the_series"])
def test_a_program_that_needs_one_more_later_file_is_named(tree, first) -> None:
    tree.script(SPEC)
    tree.put(OTHER[0], other_document("2026-01-01", None, "41"))
    tree.put(OTHER[1], other_document("2027-01-01", "2027-12-31", "42"))
    more = with_rule(modules()[READER], rule("more", "other_limit * 2", kind="derived"))
    steps = {
        "the_import": lambda: tree.put(READER, {**more, "imports": [OLD, OTHER[0]]}),
        "the_series": lambda: tree.script(pairs=(OTHER,)),
    }
    steps.pop(first)()
    # A paper that no series declares would only be stopped.
    found = years.outdated(tree, [RECORD])
    assert ["no series declares the paper" in item for item in found] == [True] * (first == "the_import")
    for step in steps.values():
        step()
    (found,) = years.outdated(tree, [RECORD])
    assert f"{OTHER[1]} is missing" in found and "--main HEAD" in found
    record = json.loads(tree.script(SPEC, pairs=())[RECORD])
    assert record["added"] == [NEW, OTHER[1]]
    assert years.outdated(tree, [RECORD]) == []


def test_a_state_amount_that_comes_later_is_named(tree) -> None:
    tree.script(SPEC)
    with_state_rule(tree, "663", "2026-01-01")
    (found,) = years.outdated(tree, [RECORD])
    assert f"{STATE_FILE}#allowance is a State amount of the old year" in found


def test_a_better_search_lands_before_the_records_name_what_it_finds(tree, monkeypatch) -> None:
    tree.script(SPEC)
    search = stop_tool.find_stops
    more = stop_tool.Stop(f"{READER}#total", join_tool.dt.date(2018, 1, 1), join_tool.dt.date(2026, 12, 31), ("7",), "")
    monkeypatch.setattr(stop_tool, "find_stops", lambda *args: (*search(*args), more))
    monkeypatch.setattr(years, "SCRIPT", years.SCRIPT[:1])  # Another script, so other digests.
    assert years.outdated(tree, [RECORD]) == []
    stops = json.loads(tree.script(SPEC, pairs=())[RECORD])["stops"]  # The next run writes it down.
    assert [stop["rule"] for stop in stops] == [f"{COPY}#credit_in_the_statute", more.rule]


@pytest.mark.parametrize("text", ["", "[]", "{", '{"format": "rulespec-program-years/v1"}'])
def test_a_record_that_cannot_be_read_is_named(tree, text) -> None:
    tree.script(SPEC)
    record, tree[RECORD] = tree[RECORD], text
    (found,) = years.outdated(tree, [RECORD])
    assert "isn't a record that tools/extend_program_years.py wrote" in found
    tree["part.json"] = json.dumps({key: value for key, value in json.loads(record).items() if key != "commit"})
    tree["other.json"] = record.replace("program-years/v1", "program-years/v0")
    assert len(years.outdated(tree, [RECORD, "part.json", "other.json"])) == 3


def test_a_series_that_a_record_used_does_not_go(tree) -> None:
    before = tree[years.SERIES]
    tree.script(SPEC)
    tree[years.SERIES] = before
    (found,) = years.outdated(tree, [RECORD])
    assert "the series irs-credit is gone" in found


# --- California -----------------------------------------------------------------

CALIFORNIA = "programs/us-ca/snap/fy-2026.yaml"
# The merge of rulespec-us#4444, and main before it.
MERGED, BEFORE = "4b11e0bf8cad9ba3df3cbe99a56f4f6889d6ead4", "550d7a0f180a46fd65197c9334f2daab90186beb"
COLA = "us:policies/usda/fns/snap-fy2027-cola"
# USDA's minimum benefit of $25, and five amounts that California's program doesn't use.
COVERED = [
    f"{COLA}/page-3#snap_elderly_disabled_separate_household_gross_income_limit_poverty_level_ratio",
    f"{COLA}/page-3#snap_gross_income_limit_165_percent_fpl_48_states_dc_additional_member",
    f"{COLA}/page-3#snap_gross_income_limit_165_percent_fpl_48_states_dc_table",
    f"{COLA}/page-3#snap_gross_income_limit_poverty_level_ratio",
    f"{COLA}/page-5#snap_minimum_allotment_48_states_dc",
    f"{COLA}/page-7#snap_change_reporting_income_threshold_48_states_dc",
]


# Two State amounts that start with fiscal 2026 and have no end.
STATE_AMOUNTS = {
    "us-ca:policies/cdss/snap/modified-categorical-eligibility#calfresh_mce_gross_income_limit_rate": ["2.00"],
    "us-ca:policies/cdss/snap/standard-utility-allowance#snap_standard_utility_allowance_amount": ["663"],
}


def test_california_comes_out_as_4444_merged_it() -> None:
    """The script puts the five pages into the file of that day, byte for byte."""
    before = years.Commit(ROOT, BEFORE)
    try:
        years.git(ROOT, "cat-file", "-e", MERGED)
    except years.YearsError:
        assert os.environ.get("GITHUB_ACTIONS") != "true", "the checkout lacks the history of main"
        pytest.skip(f"no commit {MERGED}")
    with pytest.raises(years.YearsError) as refused:
        years.written_files(before, BEFORE, [CALIFORNIA], [])
    named = [*COVERED, *STATE_AMOUNTS]
    assert all(at in str(refused.value) for at in named) and str(refused.value).count("#") == len(named)
    issues = dict.fromkeys(named, "rulespec-us#1394")
    written = years.written_files(before, BEFORE, [CALIFORNIA], [], issues)
    assert written[CALIFORNIA] == years.Commit(ROOT, MERGED).text(CALIFORNIA)
    record = json.loads(written[stop_tool.record_name(CALIFORNIA)])
    assert record["added"] == [f"{COLA}/page-{number}" for number in range(3, 8)]
    assert record["stops"] == []
    assert [entry["rule"] for entry in record["unread"] if "issue" in entry] == COVERED
    assert {entry["rule"]: entry["amounts"] for entry in record["state_amounts"]} == STATE_AMOUNTS


def test_a_record_may_stand_where_it_is_written() -> None:
    """The shared layout check refuses a file that no rule of this file allows."""
    layout = yaml.safe_load((ROOT / ".axiom/repository-structure.yaml").read_text())
    allowed = {pattern: rule["allow_extensions"] for rule in layout["path_rules"] for pattern in rule["patterns"]}
    folder, name = stop_tool.record_name(CALIFORNIA).split("/", 1)
    assert Path(name).suffix in allowed[f"{folder}/**"]
