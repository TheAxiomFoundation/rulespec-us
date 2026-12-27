"""Two yearly files as the years of one document, by script (tools/extend_program_years.py).

The small set of files below stands for this repository: a yearly document with
a file for 2026 and one for 2027. No engine is needed. The guard is in
tests/test_program_years_guard.py.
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
import extend_program_years as years  # noqa: E402

OLD, NEW = "us:policies/irs/doc-2026/credit", "us:policies/irs/doc-2027/credit"
SPEC, PROGRAM = "programs/us/tax/fy-2026.yaml", "program: us/tax\nperiod: 2026-01\noutputs: [credit]\n"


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
    for target, payload in ((OLD, document_2026()), (NEW, document_2027())):
        files |= module_files(target, payload)
    return files


class Files(dict):
    """A tree in memory: path -> text."""

    text = dict.get

    def under(self, folder: str) -> list[str]:
        return sorted(name for name in self if name.startswith(f"{folder}/"))

    def put(self, target: str, payload: dict, **options) -> None:
        self.update(module_files(target, payload, **options))

    def script(self, *pairs) -> str:
        """The new text of the series file."""
        self[years.SERIES] = years.with_series(self[years.SERIES], pairs or ((OLD, NEW),), self)
        return self[years.SERIES]


@pytest.fixture
def tree():
    return Files(repository())


# --- the series -----------------------------------------------------------------


def test_a_series_is_derived_from_the_two_files(tree) -> None:
    entries = json.loads(tree.script())["series"]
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
    result = json.loads(tree.script())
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


# A rule with one version may write it without a list.
ONE_VERSION = {"name": "credit_amount", "kind": "parameter", "effective_from": "2027-01-01", "formula": "2400"}
# The engine reads `from` and `to` like `effective_from` and `effective_to`.
SHORT = {"from": "2027-01-01", "to": "2027-12-31", "formula": "2400"}
SHORT_DATES = {"name": "credit_amount", "kind": "parameter", **SHORT}
SHORT_DATES_IN_A_LIST = {"name": "credit_amount", "kind": "parameter", "versions": [SHORT]}
SHARE = rule("share", "credit_amount * 0.5", kind="derived")
SINGLE = rule("single", "status == 0", kind="derived", dtype="Judgment")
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
        (OLD, with_rule(document_2026(), SINGLE), "single has no later version and reads no rule that has one"),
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
        ("us:policies/irs/another/again", {"rules": [ONE_VERSION]}, "the script picks none"),
        ("us:policies/irs/another/again", {"rules": [SHORT_DATES]}, "the script picks none"),
        ("us:policies/irs/another/again", {"rules": [SHORT_DATES_IN_A_LIST]}, "the script picks none"),
    ],
)
def test_two_files_that_do_not_fit_are_refused_with_the_reason(tree, target, payload, reason) -> None:
    tree.put(target, payload)
    with pytest.raises(ValueError, match=reason):
        tree.script()


def test_a_file_for_another_year_has_the_same_names(tree) -> None:
    tree.put("us:policies/irs/doc-2025/credit", document("2025-01-01", None, "2100", {1: 490, 2: 700}))
    assert '"irs-credit"' in tree.script()


def test_a_name_that_is_written_with_an_escape_is_the_same_name(tree) -> None:
    text = yaml.safe_dump({"rules": [ONE_VERSION]}, sort_keys=False)
    escaped = text.replace("name: credit_amount", 'name: "credit\\x5famount"')
    assert "credit_amount" not in escaped and yaml.safe_load(escaped) == yaml.safe_load(text)
    tree["us/policies/irs/another/again.yaml"] = escaped
    with pytest.raises(years.YearsError, match="the script picks none"):
        tree.script()


def test_a_relation_of_the_same_name_is_no_second_amount(tree) -> None:
    people = rule("credit_amount", "age >= 18", "2027-01-01", kind="derived_relation")
    tree.put("us:policies/irs/another/again", {"rules": [people]})
    assert '"irs-credit"' in tree.script()


def test_only_the_later_file_must_be_signed(tree) -> None:
    tree.put(OLD, document_2026(), signed=False)
    del tree[f".axiom/encoding-manifests/{years.module_path(OLD)[:-5]}.json"]
    assert '"irs-credit"' in tree.script()


def test_the_two_files_are_from_one_agency(tree) -> None:
    other = "us:policies/ssa/doc-2027/credit"
    tree.put(other, document_2027())
    with pytest.raises(years.YearsError, match="from two agencies"):
        tree.script((OLD, other))


def test_a_file_can_stand_in_one_series_only(tree) -> None:
    tree.script()
    with pytest.raises(ValueError, match="declared twice"):
        tree.script()


def test_an_unsigned_later_file_is_refused(tree) -> None:
    tree.put(NEW, changed(document_2027(), "credit_amount", formula="2400"), signed=False)
    with pytest.raises(years.YearsError, match="isn't signed"):
        tree.script()


def test_the_same_input_gives_the_same_bytes() -> None:
    assert Files(repository()).script() == Files(repository()).script()


def test_the_command_takes_no_program_file(capsys) -> None:
    for argv, said in (([SPEC, "--join", OLD, NEW], "unrecognized arguments"), ([], "name the two files")):
        with pytest.raises(SystemExit):
            years.main(argv)
        assert said in capsys.readouterr().err
