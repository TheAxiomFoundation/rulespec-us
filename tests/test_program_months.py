"""The months that a program file answers for.

A program that ``axiom-encode programs assemble`` writes gives each answer a first and a
last day. Every other program file goes on without an end. So a test that needs a program
for a month asks for the month here, not for the name of a file.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def days_of(spec: Mapping) -> tuple[str, str] | None:
    """The first and the last day on which every answer has an amount. None if one has no last day."""
    entries = {entry.get("name"): entry for entry in spec.get("transformations") or []}
    answers = [entries.get(name) or {} for name in spec["outputs"]]
    if not all(answer.get("effective_to") for answer in answers):
        return None
    return max(str(one["effective_from"]) for one in answers), min(str(one["effective_to"]) for one in answers)


def program_for(root: Path, program: str, month: str) -> Path | None:
    """The file of ``program``, such as ``us-ny/snap``, that answers for ``month``, such as ``2026-09``."""
    for path in sorted((root / "programs" / program).glob("*.yaml")):
        days = days_of(yaml.safe_load(path.read_text()))
        if days is None or days[0] <= f"{month}-01" <= days[1]:
            return path
    return None


def entry(name: str, first: str, last: str | None = None) -> dict:
    return {"name": name, "effective_from": first, **({"effective_to": last} if last else {})}


@pytest.mark.parametrize(
    ("entries", "days"),
    [
        ([], None),
        ([entry("a", "2026-10-01")], None),
        # An entry that is no answer doesn't count.
        ([entry("a", "2026-10-01"), entry("b", "2026-10-01", "2027-09-01")], None),
        ([entry("a", "2026-10-01", "2027-09-01")], ("2026-10-01", "2027-09-01")),
    ],
)
def test_the_days_of_an_answer(entries, days) -> None:
    assert days_of({"outputs": ["a"], "transformations": entries}) == days


def test_every_answer_counts() -> None:
    entries = [entry("a", "2026-10-01", "2027-09-01"), entry("b", "2026-11-01", "2027-08-01")]
    assert days_of({"outputs": ["a", "b"], "transformations": entries}) == ("2026-11-01", "2027-08-01")
    assert days_of({"outputs": ["a", "b"], "transformations": entries[:1]}) is None


def test_a_program_is_found_by_its_month(tmp_path) -> None:
    folder = tmp_path / "programs/us-xx/snap"
    folder.mkdir(parents=True)
    assert program_for(tmp_path, "us-xx/snap", "2026-09") is None
    ends = {"outputs": ["a"], "transformations": [entry("a", "2026-10-01", "2027-09-01")]}
    (folder / "fy-2027.yaml").write_text(yaml.safe_dump(ends))
    there = folder / "fy-2027.yaml"
    for month, file in {"2026-09": None, "2026-10": there, "2027-09": there, "2027-10": None}.items():
        assert program_for(tmp_path, "us-xx/snap", month) == file
    (folder / "fy-2026.yaml").write_text(yaml.safe_dump({"outputs": ["a"]}))
    assert program_for(tmp_path, "us-xx/snap", "2026-09") == folder / "fy-2026.yaml"
