"""The later year in a program's list, by script (tools/extend_program_years.py).

The small set of files below stands for this repository: a yearly document with
a file for 2026 and one for 2027, a statute that reads it, and a statute that
has one of its amounts in its own text. No engine is needed. California's SNAP
program is the real case. The guard is in tests/test_program_years_guard.py.
"""

from __future__ import annotations

import hashlib
import json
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
SPEC, RECORD = "programs/us/tax/fy-2026.yaml", "programs/us/tax/fy-2026.years.json"
COMMIT = "c" * 40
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
                rule("rows", "credit_in_the_statute * 2 + table[2200]", "2018-01-01", kind="derived"),
            ]
        },
    }


def module_files(target: str, payload: dict, signed: bool = True) -> dict[str, str]:
    """A rule file and the manifest that records it."""
    path, text = years.module_path(target), yaml.safe_dump(payload, sort_keys=False)
    if not signed:
        return {path: text}
    record = {"applied_files": [{"path": path, "sha256": sha256(text)}]}
    return {path: text, f".axiom/encoding-manifests/{path[:-5]}.json": json.dumps(record)}


def repository() -> dict[str, str]:
    files = {SPEC: PROGRAM, years.SERIES: (ROOT / years.SERIES).read_text()}
    for target, payload in modules().items():
        files |= module_files(target, payload)
    return files


class Files(dict):
    """A tree in memory: path -> text."""

    text = dict.get

    def beside(self, path: str) -> list[str]:
        return sorted(name for name in self if Path(name).parent == Path(path).parent)

    def put(self, target: str, payload: dict, **options) -> None:
        self.update(module_files(target, payload, **options))

    def script(self, *specs: str, pairs=((OLD, NEW),)) -> dict[str, str]:
        written = years.written_files(self, COMMIT, specs, pairs)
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
SINGLE = rule("single", "status == 0", kind="derived", dtype="Judgment")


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
        (OLD, with_rule(document_2026(), SINGLE), "single has no later version and reads no rule that has one"),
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
    ],
)
def test_two_files_that_do_not_fit_are_refused_with_the_reason(tree, target, payload, reason) -> None:
    tree.put(target, payload)
    with pytest.raises(ValueError, match=reason):
        tree.script()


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
    assert tree.script(SPEC, pairs=()) == {}


def test_the_record_binds_what_decided_the_result(tree) -> None:
    record = json.loads(tree.script(SPEC)[RECORD])
    stops = record.pop("stops")
    entry = next(e for e in json.loads(tree[years.SERIES])["series"] if e["id"] == "irs-credit")
    assert record == {
        "format": "rulespec-program-years/v1",
        "program": SPEC,
        "main": COMMIT,
        "added": [NEW],
        "script": {
            f"tools/{name}": hashlib.sha256((ROOT / "tools" / name).read_bytes()).hexdigest()
            for name in ("extend_program_years.py", "dated_rule_stops.py", "dated_rule_join.py")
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
            "series": "irs-credit",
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
    listed = yaml.safe_load(tree.script(SPEC, pairs=())[SPEC])["scope"]["federal"]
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
        (rule("a", "2200", "2018-01-01", dtype="Count"), False),
        (rule("a", "table[2200]", "2018-01-01", kind="derived"), False),
        (rule("a", "code == 2200", "2018-01-01", kind="derived"), False),
        (rule("a", "children  # 2200", "2018-01-01", kind="derived"), False),
        (rule("a", "child_2200 + 12200 + 2200.5", "2018-01-01", kind="derived"), False),
    ],
)
def test_a_copied_amount_that_changes_is_found(tree, statute, stopped) -> None:
    tree.put(COPY, {"rules": [statute]})
    stops = json.loads(tree.script(SPEC)[RECORD])["stops"]
    assert [stop["rule"] for stop in stops] == ([f"{COPY}#a"] if stopped else [])


def built(tree, folder):
    """The program file with its record on disk, and what the build has after the join."""
    for path in (SPEC, RECORD):
        if path in tree:
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(tree[path])
    series = join_tool.parse_series(json.loads(tree[years.SERIES]))
    payloads = years.Modules(tree)
    scope = join_tool.import_closure(years.program_roots(yaml.safe_load(tree[SPEC])), payloads)
    return folder / SPEC, join_tool.join_dated_rules(series, scope, payloads), series, scope, payloads


def test_the_build_ends_the_rule_and_names_it_in_the_report(tree, tmp_path) -> None:
    tree.script(SPEC)
    spec, join, *rest = built(tree, tmp_path)
    after = stop_tool.end_rules(spec, join, *rest)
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
    assert stop_tool.end_rules(spec, join, *rest) is join
    assert stop_tool.end_rules(spec, None, *rest) is None


def test_the_build_refuses_a_copied_amount_that_the_record_lacks(tree, tmp_path) -> None:
    tree.script(SPEC)
    tree.put(COPY, {"rules": [rule("credit_under_another_name", "2200", "2018-01-01")]})
    with pytest.raises(stop_tool.DatedRuleStopError, match="credit_under_another_name"):
        stop_tool.end_rules(*built(tree, tmp_path))


def test_a_stop_does_nothing_once_the_rule_reads_the_yearly_amount(tree, tmp_path) -> None:
    tree.script(SPEC)
    tree.put(COPY, {"rules": [rule("credit_in_the_statute", "credit_amount", "2018-01-01", kind="derived")]})
    spec, join, *rest = built(tree, tmp_path)
    after = stop_tool.end_rules(spec, join, *rest)
    assert (after.payloads, after.report) == (join.payloads, join.report)


# --- a record after a later change ----------------------------------------------


@pytest.mark.parametrize(
    ("target", "payload", "reason"),
    [
        (READER, with_rule(modules()[READER], rule("more", "total * 2", kind="derived")), None),
        (OLD, changed(document_2026(), "credit_limits", values={1: 505, 2: 700}), None),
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


# --- California -----------------------------------------------------------------

CALIFORNIA = "programs/us-ca/snap/fy-2026.yaml"
# As rulespec-us#4444 adds them.
PAGES = """\
    # USDA's amounts for fiscal 2027, from October 2026. The build joins them
    # by date with the fiscal 2026 ones (.axiom/dated-rule-series.json).
    - policies/usda/fns/snap-fy2027-cola/page-3
    - policies/usda/fns/snap-fy2027-cola/page-4
    - policies/usda/fns/snap-fy2027-cola/page-5
    - policies/usda/fns/snap-fy2027-cola/page-6
    - policies/usda/fns/snap-fy2027-cola/page-7
"""


def test_california_gets_the_list_of_4444() -> None:
    """The script puts the five pages into the file before #4444, byte for byte."""
    before = (ROOT / CALIFORNIA).read_text().replace(PAGES, "")
    last = "    - regulations/7-cfr/273/24\n"
    assert "snap-fy2027-cola" not in before and before.count(last) == 1
    series_text = (ROOT / years.SERIES).read_text()
    written = years.extended(CALIFORNIA, before, None, series_text, years.Folder(ROOT), COMMIT)
    assert written[CALIFORNIA] == before.replace(last, last + PAGES)
    record = json.loads(written[years.record_name(CALIFORNIA)])
    assert [module.rsplit("/", 1)[1] for module in record["added"]] == [f"page-{n}" for n in range(3, 8)]
    assert record["stops"] == []
