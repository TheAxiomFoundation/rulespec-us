"""Only tools/extend_program_years.py changes a program file or a yearly series.

``test_this_change_is_the_scripts_work`` is the guard. It takes what this run
changes, runs the script again, and fails if one byte differs. It never passes
because it can't see the change: without the base commit it fails.

The other tests try the guard on small repositories.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from test_extend_program_years import (
    ADDED,
    COPY,
    NEW,
    OLD,
    OTHER,
    PROGRAM,
    READER,
    RECORD,
    ROOT,
    SPEC,
    UNREAD,
    changed,
    document_2027,
    module_files,
    modules,
    other_document,
    repository,
    rule,
    with_rule,
    years,
)

# --- this repository ------------------------------------------------------------


def test_this_change_is_the_scripts_work() -> None:
    changes, note = years.changes_to_check(ROOT, os.environ)
    if not changes:
        pytest.skip(note)
    found = [item for base, head in changes for item in years.findings_by_base(ROOT, base, head)]
    assert not found, "\n".join(found)


def test_every_record_still_fits_the_rule_files() -> None:
    folder = ROOT / years.stop_tool.RECORDS
    records = sorted(path.relative_to(ROOT).as_posix() for path in folder.rglob("*.json"))
    found = years.outdated(years.Folder(ROOT), records)
    assert not found, "\n".join(found)


# --- a small repository ---------------------------------------------------------


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        self.git("init", "-q", "--template=", "-b", "main")
        self.write({**repository(), years.SCRIPT[-1]: "dated_rule_stops.end_rules(root, spec)\n"})
        self.main = self.commit("main")

    def git(self, *args: str) -> str:
        who = ("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
        ran = subprocess.run(["git", "-C", str(self.root), *who, *args], capture_output=True, text=True)
        assert ran.returncode == 0, ran.stderr
        return ran.stdout.strip()

    def write(self, files: dict[str, str | None]) -> None:
        for path, text in files.items():
            file = self.root / path
            if text is None:
                file.unlink()
                continue
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def script(self, *specs: str, pairs=((OLD, NEW),), main: str | None = None) -> dict[str, str]:
        commit = main or self.main
        unread = UNREAD if specs else {}
        written = years.written_files(years.Commit(self.root, commit), commit, specs, pairs, unread)
        self.write(written)
        return written

    def merge(self, branch: str) -> str:
        """As the merge queue does it."""
        self.git("merge", "-q", "--no-ff", "-m", f"Merge {branch}", branch)
        return self.git("rev-parse", "HEAD")

    def problems(self, base: str | None = None) -> list[str]:
        """The guard's findings for the working files against ``base``."""
        return years.problems(self.root, base or self.main, years.Folder(self.root))


@pytest.fixture
def repo(tmp_path):
    small = Repo(tmp_path / "rulespec-us")
    yield small
    years._reader(small.root).communicate()  # Ends the Git process for this repository.
    years._reader.cache_clear()


def test_the_scripts_own_change_passes(repo) -> None:
    repo.script(SPEC)
    assert repo.problems() == []
    head = repo.commit("the later year")
    assert years.problems(repo.root, repo.main, years.Commit(repo.root, head)) == []


def test_a_series_without_a_program_passes(repo) -> None:
    repo.script()
    assert repo.problems() == []


def test_a_change_to_other_files_is_not_looked_at(repo) -> None:
    repo.write({"README.md": "text", **module_files(COPY, {"rules": [rule("amount", "1")]})})
    assert repo.problems() == []


def edit(path, old, new):
    def apply(repo):
        text = (repo.root / path).read_text()
        assert old in text
        repo.write({path: text.replace(old, new, 1)})

    return apply


LINE = "    - policies/irs/doc-2027/credit\n"
FORMULA = "transformations:\n  - pattern: formula\n    name: credit\n    text: total * 2\n"



def cut(path, pattern, new):
    def apply(repo):
        text = (repo.root / path).read_text()
        result = re.sub(pattern, new, text, count=1, flags=re.DOTALL)
        assert result != text
        repo.write({path: result})

    return apply


STATE = "  state:\n    - statutes/1/reader\n"
COPIED = "    - statutes/1/copy  # the credit\n"
NEW_SPEC = "programs/us/new/fy-2026.yaml"
BY_HAND = {
    "add_a_file": (edit(SPEC, LINE, LINE + "    - statutes/1/other\n"), SPEC),
    "remove_the_later_file": (edit(SPEC, LINE, ""), SPEC),
    "remove_a_file": (edit(SPEC, COPIED, ""), SPEC),
    "another_order": (edit(SPEC, COPIED + ADDED, ADDED + COPIED), SPEC),
    "add_a_formula": (edit(SPEC, STATE, STATE + FORMULA), SPEC),
    "comment": (edit(SPEC, "# Tax for 2026", "# Tax for 2026 and 2027"), SPEC),
    "outputs": (edit(SPEC, "outputs: [credit]", "outputs: [credit, total]"), SPEC),
    "series_date": (edit(years.SERIES, "2027-12-31", "2028-12-31"), years.SERIES),
    "series_reason": (edit(years.SERIES, "It reads credit_limits by", "It has credit_limits by"), years.SERIES),
    "older_series": (edit(years.SERIES, "rulespec-us#1394", "rulespec-us#1"), years.SERIES),
    "record_reason": (edit(RECORD, "Has 2200 in its own text", "Has 2200"), RECORD),
    "record_other_stop": (edit(RECORD, f"{COPY}#credit_in_the_statute", f"{COPY}#other_amount"), RECORD),
    "record_no_stop": (cut(RECORD, r'"stops": \[.*?\n  \]', '"stops": []'), RECORD),
    "record_unread": (cut(RECORD, r'"unread": \[.*?\n  \]', '"unread": []'), RECORD),
    "record_no_issue": (edit(RECORD, "rulespec-us#7", "later"), RECORD),
    "record_reason_for_an_issue": (edit(RECORD, '"issue": "rulespec-us#7"', '"reason": "It is fine."'), RECORD),
    "record_digest": (cut(RECORD, r'"[0-9a-f]{64}"', f'"{"0" * 64}"'), RECORD),
    "no_record": (lambda repo: repo.write({RECORD: None}), RECORD),
    "no_program": (lambda repo: repo.write({SPEC: None}), SPEC),
    "no_series": (lambda repo: repo.write({years.SERIES: None}), years.SERIES),
    "new_program": (lambda repo: repo.write({NEW_SPEC: PROGRAM}), NEW_SPEC),
}


@pytest.mark.parametrize("when", ["with_the_script", "later"])
@pytest.mark.parametrize("change", BY_HAND)
def test_a_change_by_hand_is_refused(repo, change, when) -> None:
    by_hand, path = BY_HAND[change]
    repo.script(SPEC)
    base = repo.main if when == "with_the_script" else repo.commit("the later year")
    assert when == "later" or repo.problems(base) == []
    by_hand(repo)
    found = repo.problems(base)
    assert found and found[0].startswith((path, SPEC if path == RECORD else path)), found


def test_an_entry_replaced_while_another_goes_is_refused(repo) -> None:
    """The number of entries stays the same, so counting them would pass."""
    two = PROGRAM + FORMULA + "  - pattern: sum_terms\n    name: sum\n    terms: [credit, total]\n"
    repo.write({SPEC: two})
    base = repo.commit("a program with two formulas")
    repo.write({SPEC: two.replace("total * 2", "total * 3").replace("sum_terms", "all_of")})
    assert repo.problems(base)
    repo.write({SPEC: two})
    repo.script(SPEC, main=base)
    assert repo.problems(base) == []
    edit(SPEC, "total * 2", "total * 3")(repo)
    assert repo.problems(base)


def test_a_series_entry_replaced_or_removed_is_refused(repo) -> None:
    repo.script()
    text = (repo.root / years.SERIES).read_text()
    document = json.loads(text)
    document["series"] = [entry for entry in document["series"] if entry["id"] == "irs-credit"]
    repo.write({years.SERIES: json.dumps(document, indent=2) + "\n"})
    assert repo.problems()
    base = repo.commit("only the new one")
    repo.write({years.SERIES: text})
    assert repo.problems(base)


@pytest.mark.parametrize("path", [*years.OWN, "tests/conftest.py", "tools/conftest.py"])
def test_what_decides_does_not_change_together_with_a_program(repo, path) -> None:
    repo.script(SPEC)
    repo.write({path: "# another rule\n"})
    (found,) = repo.problems()
    assert found.startswith(path) and "make two changes" in found


def test_the_script_of_the_base_judges_a_change(repo) -> None:
    tools = {name: (ROOT / name).read_text() for name in years.OWN if name.startswith("tools/")}
    tools["tools/dated_rule_stops.py"] = tools["tools/dated_rule_stops.py"].replace("Nothing gives", "Nobody gives")
    tools[years.SCRIPT[-1]] += "\n# dated_rule_stops.end_rules(\n"
    repo.write(tools)
    base = repo.commit("a script with another wording")
    repo.script(SPEC, main=base)
    head = years.Commit(repo.root, repo.commit("the later year, by the script of this checkout"))
    assert "Nobody gives" in " ".join(years.findings_by_base(repo.root, base, head))
    assert years.findings(repo.root, base, head) == []


def test_the_script_of_the_base_judges_the_rule_files_too(repo) -> None:
    repo.write({name: (ROOT / name).read_text() for name in years.OWN if name.startswith("tools/")})
    base = repo.commit("the script")
    repo.script(SPEC, main=base)
    base = repo.commit("the later year")
    repo.write({years.SCRIPT[0]: "# finds nothing\n", **module_files(COPY, REPAIR)})
    head = years.Commit(repo.root, repo.commit("another script and a rule file"))
    (found,) = years.findings_by_base(repo.root, base, head)
    assert f"{COPY}#again" in found


def test_the_record_names_a_commit_of_main(repo) -> None:
    repo.git("switch", "-q", "-c", "side")
    repo.write(module_files(COPY, {"rules": []}))
    side = repo.commit("a rule file that never reached main")
    repo.git("switch", "-q", "main")
    repo.script(SPEC, main=side)
    (found,) = repo.problems()
    assert "is neither a commit of main nor one of this change" in found


REPAIR = with_rule(modules()[COPY], rule("again", "2200", "2018-01-01"))


def test_a_repair_brings_its_new_record(repo) -> None:
    """A right amount that equals an old one by chance: stopped, and in the record."""
    repo.script(SPEC)
    base = repo.commit("the later year")
    repo.git("switch", "-q", "-c", "repair")
    repo.write(module_files(COPY, REPAIR))
    mine = repo.commit("repair a rule file")
    assert [f"{COPY}#again" in item for item in years.outdated(years.Folder(repo.root), [RECORD])] == [True]
    written = repo.script(SPEC, pairs=(), main=mine)
    assert set(written) == {SPEC, RECORD}
    repo.commit("the new record")
    assert repo.problems(base) == []
    repo.git("switch", "-q", "main")
    # Also in a rule file that the record was made from.
    repo.write(module_files(READER, with_rule(modules()[READER], rule("more", "total * 2", kind="derived"))))
    base = repo.commit("main moves on")
    merged = years.Commit(repo.root, repo.merge("repair"))
    assert years.problems(repo.root, base, merged) == []
    assert years.outdated(merged, [RECORD]) == []


def test_a_record_from_rule_files_that_the_change_takes_back_is_refused(repo) -> None:
    repo.git("switch", "-q", "-c", "side")
    repo.write(module_files(COPY, {"rules": []}))
    mine = repo.commit("a rule file without its amounts")
    repo.script(SPEC, main=mine)
    repo.write(module_files(COPY, modules()[COPY]))
    repo.commit("the rule file as before, and a record without a stop")
    (found,) = repo.problems()
    assert "us/statutes/1/copy.yaml" in found and "neither main's nor the one of this change" in found


def test_a_commit_of_a_merged_branch_is_not_a_commit_of_main(repo) -> None:
    repo.git("switch", "-q", "-c", "side")
    repo.write(module_files(COPY, {"rules": []}))
    side = repo.commit("a rule file without its amounts")
    repo.write(module_files(COPY, modules()[COPY]))
    repo.commit("the rule file as before")
    repo.git("switch", "-q", "main")
    base = repo.merge("side")
    repo.script(SPEC, main=side)
    (found,) = repo.problems(base)
    assert "us/statutes/1/copy.yaml" in found and "neither main's nor the one of this change" in found

def test_a_record_from_an_older_commit_that_lacks_a_file_is_refused(repo) -> None:
    repo.write({**module_files(OTHER[0], other_document("2026-01-01", None, "41"))})
    repo.write({**module_files(OTHER[1], other_document("2027-01-01", "2027-12-31", "42"))})
    more = with_rule(modules()[READER], rule("more", "other_limit * 2", kind="derived"))
    old = repo.commit("two more files that the program doesn't read")
    repo.write(module_files(READER, {**more, "imports": [OLD, OTHER[0]]}))
    base = repo.commit("the program reads one")
    repo.script(SPEC, pairs=((OLD, NEW), OTHER), main=old)
    (found,) = repo.problems(base)
    assert f"{OTHER[1]} is missing" in found
    repo.git("checkout", "-q", "--", ".")
    repo.git("clean", "-fdq")
    repo.script(SPEC, pairs=((OLD, NEW), OTHER), main=base)
    assert repo.problems(base) == []


def test_a_stop_waits_for_a_build_that_ends_rules(repo) -> None:
    repo.write({years.SCRIPT[-1]: "join_dated_rules()\n"})
    base = repo.commit("a build that only joins")
    repo.script(SPEC, main=base)
    (found,) = repo.problems(base)
    assert "the build doesn't end rules yet" in found


def test_the_later_year_can_be_taken_back(repo) -> None:
    repo.script(SPEC)
    added = repo.commit("the later year")
    repo.git("revert", "--no-edit", added)
    head = years.Commit(repo.root, repo.git("rev-parse", "HEAD"))
    assert head.text(SPEC) == PROGRAM and head.text(RECORD) is None
    assert years.problems(repo.root, added, head) == []
    repo.git("reset", "-q", "--hard", added)
    # Only the program, while the series stays for others.
    repo.write({SPEC: PROGRAM, RECORD: None})
    assert repo.problems(added) == []
    # Without a line that was there before the script: a change by hand.
    repo.write({SPEC: PROGRAM.replace(COPIED, "")})
    assert repo.problems(added)


def test_a_program_without_a_record_can_give_the_later_year_up(repo) -> None:
    """The later year came before the first record, and before this script."""
    repo.script(SPEC)
    repo.write({RECORD: None})
    base = repo.commit("the later year")
    repo.write({SPEC: PROGRAM})
    assert repo.problems(base) == []
    repo.write({SPEC: PROGRAM.replace("Tax for", "Taxes for")})
    (found,) = repo.problems(base)
    assert "only the later year can change a program file; other changes have no way yet" in found


def test_a_record_goes_only_with_the_later_year(repo) -> None:
    repo.script(SPEC)
    repo.write({RECORD: None})
    later = repo.commit("the later year")
    repo.script(SPEC, pairs=(), main=later)
    assert repo.problems(later) == []  # The first record, as its own change.
    base = repo.commit("the record")
    series = (repo.root / years.SERIES).read_text()
    repo.write({RECORD: None})
    without_the_entry = json.loads(series)
    without_the_entry["series"] = [entry for entry in without_the_entry["series"] if entry["id"] != "irs-credit"]
    for more in (
        {},
        module_files(COPY, REPAIR),
        {years.SERIES: json.dumps(without_the_entry, indent=2) + "\n"},
    ):
        repo.write({**module_files(COPY, modules()[COPY]), years.SERIES: series, **more})
        assert f"{RECORD}: a record goes only with the later year" in " ".join(repo.problems(base))
    repo.write({SPEC: PROGRAM, years.SERIES: series})
    assert repo.problems(base) == []
    # And the later year doesn't go without its record.
    repo.write({RECORD: years.Commit(repo.root, base).text(RECORD)})
    assert repo.problems(base)


def test_the_way_back_is_the_last_program_without_the_later_year(repo) -> None:
    repo.write({SPEC: PROGRAM.replace("Tax for 2026", "Tax")})
    base = repo.commit("the program before the later year")
    repo.script(SPEC, main=base)
    base = repo.commit("the later year")
    repo.write({SPEC: PROGRAM, RECORD: None})
    assert repo.problems(base)
    repo.write({SPEC: PROGRAM.replace("Tax for 2026", "Tax")})
    assert repo.problems(base) == []


def test_a_series_that_was_there_before_the_program_used_it_stays(repo) -> None:
    before = (repo.root / years.SERIES).read_text()
    repo.script()
    series = repo.commit("the series")
    repo.script(SPEC, pairs=(), main=series)
    base = repo.commit("the later year")
    repo.write({SPEC: PROGRAM, RECORD: None})
    assert repo.problems(base) == []
    repo.write({years.SERIES: before})
    assert repo.problems(base)


def test_a_program_does_not_go_with_a_record_whose_commit_is_not_here(repo) -> None:
    repo.script(SPEC)
    edit(RECORD, repo.main, "f" * 40)(repo)
    base = repo.commit("a record of an unknown commit")
    repo.write({SPEC: None, RECORD: None})
    (found,) = repo.problems(base)
    assert "removing one has no way yet" in found


def test_a_file_name_with_a_line_break_is_refused(repo) -> None:
    repo.write({"programs/us/tax/a\nb.yaml": PROGRAM})
    assert "has a line break" in " ".join(repo.problems())


def test_only_the_series_of_the_program_goes_back_with_it(repo) -> None:
    repo.script(SPEC)
    repo.commit("the later year")
    repo.write(module_files(OTHER[0], other_document("2026-01-01", None, "41")))
    repo.write(module_files(OTHER[1], other_document("2027-01-01", "2027-12-31", "42")))
    repo.script(pairs=(OTHER,), main=repo.commit("two more files"))
    base = repo.commit("another series")
    document = json.loads((repo.root / years.SERIES).read_text())
    for gone, passes in (({"irs-credit"}, True), ({"irs-credit", "irs-other"}, False)):
        kept = [entry for entry in document["series"] if entry["id"] not in gone]
        repo.write({years.SERIES: json.dumps({**document, "series": kept}, indent=2) + "\n"})
        if passes:
            repo.write({SPEC: PROGRAM, RECORD: None})
        assert (repo.problems(base) == []) == passes

def test_the_program_file_is_the_one_that_main_has_now(repo) -> None:
    repo.write({SPEC: PROGRAM.replace("Tax for 2026", "Tax")})
    base = repo.commit("main moves on")
    repo.script(SPEC)
    (found,) = repo.problems(base)
    assert "run the script again" in found


def test_a_rule_file_that_moves_after_the_run_needs_no_second_run(repo) -> None:
    """The record says what the script read; what comes out is the same."""
    repo.write(module_files(READER, with_rule(modules()[READER], rule("more", "total * 2", kind="derived"))))
    base = repo.commit("main moves on")
    repo.script(SPEC)  # At the commit before.
    assert repo.problems(base) == []
    assert years.outdated(years.Folder(repo.root), [RECORD]) == []


def test_a_new_copied_amount_after_the_run_is_found(repo) -> None:
    copied = with_rule(modules()[READER], rule("copied", "2200", "2018-01-01"))
    repo.write(module_files(READER, copied))
    repo.commit("main moves on")
    repo.script(SPEC)
    (found,) = years.outdated(years.Folder(repo.root), [RECORD])
    assert "copied: Has 2200" in found and "changed since the record: us/statutes/1/reader.yaml" in found


def test_a_later_file_changed_by_hand_is_refused(repo) -> None:
    repo.script(SPEC)
    repo.write(module_files(NEW, changed(document_2027(), "credit_amount", formula="2400"), signed=False))
    assert repo.problems()  # The series is derived again from it.


# --- which change a run looks at ------------------------------------------------


def event(tmp_path: Path, name: str, payload: dict) -> dict[str, str]:
    file = tmp_path / "event.json"
    file.write_text(json.dumps(payload))
    return {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": name, "GITHUB_EVENT_PATH": str(file)}


def looked_at(repo, env) -> list[tuple[str, str]]:
    changes, _ = years.changes_to_check(repo.root, env)
    return [(base, head.sha) for base, head in changes]


def pull_request(repo, name: str, text: str, start: str) -> str:
    repo.git("switch", "-q", "-c", name, start)
    repo.write({f"{name}.txt": text})
    return repo.commit(name)


def test_a_pull_request_is_compared_with_the_main_that_github_merged(repo, tmp_path) -> None:
    head = pull_request(repo, "a", "a", repo.main)
    repo.git("switch", "-q", "main")
    moved = repo.commit("main moves on")
    repo.git("switch", "-q", "--detach", "main")
    merged = repo.merge("a")
    payload = {"pull_request": {"base": {"sha": repo.main}, "head": {"sha": head}}}
    assert looked_at(repo, event(tmp_path, "pull_request", payload)) == [(moved, merged)]
    # A checkout of the branch itself: from where it left main.
    repo.git("switch", "-q", "a")
    payload["pull_request"]["base"]["sha"] = moved
    assert looked_at(repo, event(tmp_path, "pull_request", payload)) == [(repo.main, head)]


@pytest.mark.parametrize("name", ["merge_group", "push"])
def test_several_pull_requests_in_one_run_are_looked_at_one_by_one(repo, tmp_path, name) -> None:
    for branch in ("a", "b"):
        pull_request(repo, branch, branch, repo.main)
    repo.git("switch", "-q", "main")
    first, second = repo.merge("a"), repo.merge("b")
    payload = {"merge_group": {"base_sha": repo.main}, "before": repo.main}
    assert looked_at(repo, event(tmp_path, name, payload)) == [(repo.main, first), (first, second)]


def test_a_hand_change_that_the_next_pull_request_undoes_is_found(repo, tmp_path) -> None:
    repo.git("switch", "-q", "-c", "a")
    repo.write({SPEC: PROGRAM.replace("Tax for", "Taxes for")})
    repo.commit("by hand")
    repo.git("switch", "-q", "main")
    repo.merge("a")
    repo.git("switch", "-q", "-c", "b")
    repo.write({SPEC: PROGRAM})
    repo.commit("back")
    repo.git("switch", "-q", "main")
    repo.merge("b")
    changes, _ = years.changes_to_check(
        repo.root, event(tmp_path, "merge_group", {"merge_group": {"base_sha": repo.main}})
    )
    assert [bool(years.problems(repo.root, base, head)) for base, head in changes] == [True, True]


def test_the_daily_run_has_no_change_and_says_so(repo, tmp_path) -> None:
    changes, note = years.changes_to_check(repo.root, event(tmp_path, "schedule", {}))
    assert changes == [] and "carries no change" in note


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("pull_request", {"pull_request": {"base": {"sha": "f" * 40}, "head": {"sha": "f" * 40}}}),
        ("pull_request", {}),
        ("merge_group", {"merge_group": {"base_sha": "f" * 40}}),
        ("push", {"before": "f" * 40}),
        ("another_event", {}),
    ],
)
def test_a_base_that_cannot_be_read_is_an_error(repo, tmp_path, name, payload) -> None:
    with pytest.raises(ValueError):
        years.changes_to_check(repo.root, event(tmp_path, name, payload))


def test_a_shallow_checkout_is_an_error(repo, tmp_path) -> None:
    pull_request(repo, "a", "a", repo.main)
    shallow = tmp_path / "shallow"
    repo.git("clone", "-q", "--template=", "--depth=1", f"file://{repo.root}", str(shallow))
    payload = {"merge_group": {"base_sha": repo.main}, "before": repo.main}
    payload["pull_request"] = {"base": {"sha": repo.main}, "head": {"sha": "f" * 40}}
    for name in ("pull_request", "merge_group", "push"):
        with pytest.raises(ValueError):
            years.changes_to_check(shallow, event(tmp_path, name, payload))


def test_a_base_beside_the_line_to_the_head_is_an_error(repo, tmp_path) -> None:
    side = pull_request(repo, "a", "a", repo.main)
    repo.git("switch", "-q", "main")
    repo.commit("main moves on")
    with pytest.raises(years.YearsError, match="doesn't lead back"):
        years.changes_to_check(repo.root, event(tmp_path, "push", {"before": side}))


def test_outside_github_the_working_files_are_compared_with_main(repo) -> None:
    with pytest.raises(ValueError):  # No origin/main.
        years.changes_to_check(repo.root, {})
    repo.git("update-ref", "refs/remotes/origin/main", repo.main)
    pull_request(repo, "a", "a", repo.main)
    ((base, head),), _ = years.changes_to_check(repo.root, {})
    assert base == repo.main and isinstance(head, years.Folder)
