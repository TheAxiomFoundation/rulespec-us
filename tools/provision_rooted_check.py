"""Ratchet for rules that have no provision as their home (rulespec-us #1153).

A served program must be a graph of provisions: each derived rule lives in the
module of the provision that states it, and a program file only selects modules
and outputs. Two places hold rules that no provision owns:

* a composition module (``module.kind: composition``) that authors derived rules;
* a ``transformations`` entry in a ``programs/`` file.

This check counts both and compares the counts with the recorded baseline. A
count may fall. It may not rise, and no new file may start to hold such rules.
It reads files only; it compiles nothing and needs no network.

Usage:
    python tools/provision_rooted_check.py            # compare with the baseline
    python tools/provision_rooted_check.py --write    # record the current counts
    python tools/provision_rooted_check.py --report   # print the counts, exit 0
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

BASELINE_NAME = "tools/provision-rooted-baseline.json"

_COMPOSITION_KIND = re.compile(r"^\s{2,}kind:\s*composition\s*$", re.MULTILINE)
_RULES_KEY = re.compile(r"^rules:[ \t]*$", re.MULTILINE)
_RULE_START = re.compile(r"^(?P<indent>[ ]*)- name:\s*(?P<name>\S+)\s*$", re.MULTILINE)
_TRANSFORMATIONS = re.compile(r"^transformations:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)*)", re.MULTILINE)
_ENTRY = re.compile(r"^  - ", re.MULTILINE)


def _module_header(text: str) -> str:
    """The ``module:`` mapping of a RuleSpec file: from its key to the next top-level key."""
    start = re.search(r"^module:[ \t]*$", text, re.MULTILINE)
    if start is None:
        return ""
    rest = text[start.end() :]
    end = re.search(r"^\S", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def composition_rule_names(text: str) -> list[str] | None:
    """Names of the derived rules that a composition module authors.

    ``None`` when the file is not a composition module.
    """
    if not _COMPOSITION_KIND.search(_module_header(text)):
        return None
    rules = _RULES_KEY.search(text)
    if rules is None:
        return []
    body = text[rules.end() :]
    next_key = re.search(r"^[A-Za-z_]", body, re.MULTILINE)
    if next_key:
        body = body[: next_key.start()]
    # The list items of `rules:` may sit at column 0 or be indented; take the
    # shallowest `- name:` as the item indent, so a nested list is not a rule.
    starts = list(_RULE_START.finditer(body))
    if not starts:
        return []
    indent = min(len(match.group("indent")) for match in starts)
    starts = [match for match in starts if len(match.group("indent")) == indent]
    kind_line = re.compile(rf"^{' ' * (indent + 2)}kind:\s*(\S+)\s*$", re.MULTILINE)
    names = []
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(body)
        kind = kind_line.search(body, match.end(), end)
        if kind and kind.group(1) == "derived":
            names.append(match.group("name"))
    return names


def transformation_count(text: str) -> int:
    """Entries of the top-level ``transformations`` list of a program file."""
    block = _TRANSFORMATIONS.search(text)
    return len(_ENTRY.findall(block.group(1))) if block else 0


def measure(root: Path) -> dict[str, dict[str, int]]:
    compositions: dict[str, int] = {}
    for path in sorted(root.glob("us*/**/*.yaml")):
        relative = path.relative_to(root).as_posix()
        if "/.axiom/" in f"/{relative}" or relative.endswith(".test.yaml"):
            continue
        names = composition_rule_names(path.read_text(encoding="utf-8", errors="replace"))
        if names:
            compositions[relative] = len(names)
    programs: dict[str, int] = {}
    for path in sorted((root / "programs").glob("**/*.yaml")):
        count = transformation_count(path.read_text(encoding="utf-8", errors="replace"))
        if count:
            programs[path.relative_to(root).as_posix()] = count
    return {"composition_derived_rules": compositions, "program_transformations": programs}


def compare(baseline: dict, current: dict) -> list[str]:
    """Problems: a count that rose, or a file that newly holds such rules."""
    problems = []
    for section, label in (
        ("composition_derived_rules", "derived rule(s) in a composition module"),
        ("program_transformations", "transformation(s) in a program file"),
    ):
        recorded = baseline.get(section, {})
        for path, count in sorted(current.get(section, {}).items()):
            if path not in recorded:
                problems.append(
                    f"{path}: {count} {label}; the file is not in the baseline. "
                    "Put each rule in the module of the provision that states it."
                )
            elif count > recorded[path]:
                problems.append(
                    f"{path}: {count} {label}, the baseline allows {recorded[path]}. "
                    "A count may fall; it may not rise."
                )
    return problems


def stale(baseline: dict, current: dict) -> list[str]:
    """Baseline entries that are higher than today's count (lower them with --write)."""
    notes = []
    for section in ("composition_derived_rules", "program_transformations"):
        for path, count in sorted(baseline.get(section, {}).items()):
            now = current.get(section, {}).get(path, 0)
            if now < count:
                notes.append(f"{path}: baseline {count}, now {now}")
    return notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="record the current counts as the baseline")
    mode.add_argument("--report", action="store_true", help="print the counts and exit 0")
    args = parser.parse_args(argv)

    current = measure(args.root)
    totals = {section: sum(values.values()) for section, values in current.items()}
    baseline_path = args.root / BASELINE_NAME
    if args.write:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {BASELINE_NAME}: {totals}")
        return 0
    if args.report:
        print(json.dumps({"totals": totals, **current}, indent=2, sort_keys=True))
        return 0
    if not baseline_path.exists():
        print(f"{BASELINE_NAME} is missing; run with --write", file=sys.stderr)
        return 2
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    problems = compare(baseline, current)
    for note in stale(baseline, current):
        print(f"note: {note} (lower the baseline with --write)")
    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 1
    print(f"provision-rooted ratchet: ok {totals}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
