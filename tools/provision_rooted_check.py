"""Ratchet for rules that have no provision as their home (rulespec-us #1153).

A served program must be a graph of provisions: each executable rule lives in
the module of the provision that states it, and a program file only selects
modules and outputs. Two places hold rules that no provision owns:

* a composition module (``module.kind: composition``) that authors executable
  rules (``kind: derived`` or ``kind: derived_relation``);
* a ``transformations`` entry in a ``programs/`` file.

This check counts both and compares the counts with the recorded baseline
(``.axiom/provision-rooted-baseline.json``). The baseline must equal the tree:
a count may fall, and the baseline falls with it, so a retired allowance cannot
be used again. A count may not rise and no new file may start to hold such
rules. ``compare_with_base`` also refuses a baseline that allows more than the
baseline of the protected base revision, so a pull request cannot raise its own
allowance.

A file that the baseline lists stays measured when its ``kind: composition``
marker is removed: its executable rules still count until none is left.

It reads files only; it compiles nothing and needs no network.

Usage:
    python tools/provision_rooted_check.py            # compare with the baseline
    python tools/provision_rooted_check.py --write    # record the current counts
    python tools/provision_rooted_check.py --report   # print the counts, exit 0
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

try:  # the C loader is about seven times faster on this tree
    _Loader = yaml.CSafeLoader
except AttributeError:  # pragma: no cover - PyYAML built without libyaml
    _Loader = yaml.SafeLoader

BASELINE_NAME = ".axiom/provision-rooted-baseline.json"
SECTIONS = (
    ("composition_derived_rules", "executable rule(s) in a composition module"),
    ("program_transformations", "transformation(s) in a program file"),
)
EXECUTABLE_KINDS = frozenset({"derived", "derived_relation"})


class UnreadableFile(ValueError):
    """A measured file is not YAML that this check can read."""


def _load(text: str, label: str) -> object:
    try:
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as error:
        raise UnreadableFile(f"{label}: not readable as YAML ({type(error).__name__})")


def is_composition(document: object) -> bool:
    module = document.get("module") if isinstance(document, dict) else None
    return isinstance(module, dict) and module.get("kind") == "composition"


def executable_rule_names(document: object) -> list[str]:
    """Names of the executable rules that a module authors."""
    rules = document.get("rules") if isinstance(document, dict) else None
    if not isinstance(rules, list):
        return []
    return [
        str(rule.get("name"))
        for rule in rules
        if isinstance(rule, dict) and rule.get("kind") in EXECUTABLE_KINDS
    ]


def composition_rule_names(text: str, *, always: bool = False) -> list[str] | None:
    """Executable rules of a composition module; ``None`` when it is not one.

    ``always`` measures the file whatever its ``module.kind`` (a file that the
    baseline lists).
    """
    document = _load(text, "module")
    if not always and not is_composition(document):
        return None
    return executable_rule_names(document)


def transformation_count(text: str) -> int:
    """Entries of the top-level ``transformations`` list of a program file."""
    document = _load(text, "program file")
    entries = document.get("transformations") if isinstance(document, dict) else None
    if entries is None:
        return 0
    if not isinstance(entries, list):
        raise UnreadableFile("program file: `transformations` is not a list")
    return len(entries)


def measure(root: Path, listed: frozenset[str] = frozenset()) -> dict[str, dict[str, int]]:
    """Count both kinds. ``listed`` are composition paths the baseline holds."""
    compositions: dict[str, int] = {}
    for path in sorted(root.glob("us*/**/*.yaml")):
        relative = path.relative_to(root).as_posix()
        if "/.axiom/" in f"/{relative}" or relative.endswith(".test.yaml"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        # Cheap filter: a composition file holds the word; a listed file is
        # always parsed. Everything else is a provision module.
        if relative not in listed and "composition" not in text:
            continue
        try:
            names = composition_rule_names(text, always=relative in listed)
        except UnreadableFile as error:
            raise UnreadableFile(f"{relative}: {error}") from None
        if names:
            compositions[relative] = len(names)
    programs: dict[str, int] = {}
    programs_root = root / "programs"
    for path in sorted(programs_root.glob("**/*.yaml")) if programs_root.is_dir() else []:
        relative = path.relative_to(root).as_posix()
        try:
            count = transformation_count(path.read_text(encoding="utf-8", errors="replace"))
        except UnreadableFile as error:
            raise UnreadableFile(f"{relative}: {error}") from None
        if count:
            programs[relative] = count
    return {"composition_derived_rules": compositions, "program_transformations": programs}


def listed_compositions(baseline: dict) -> frozenset[str]:
    return frozenset(baseline.get("composition_derived_rules", {}))


def compare(baseline: dict, current: dict) -> list[str]:
    """Problems: a count that rose, or a file that newly holds such rules."""
    problems = []
    for section, label in SECTIONS:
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
    """Baseline entries above today's count. The baseline must fall with the count."""
    notes = []
    for section, _ in SECTIONS:
        for path, count in sorted(baseline.get(section, {}).items()):
            now = current.get(section, {}).get(path, 0)
            if now < count:
                notes.append(
                    f"{path}: the baseline allows {count}, the tree has {now}. "
                    "Lower the baseline with --write, so the allowance cannot be used again."
                )
    return notes


def compare_with_base(base: dict, baseline: dict) -> list[str]:
    """Problems: this baseline allows more than the base revision's baseline."""
    problems = []
    for section, label in SECTIONS:
        allowed = base.get(section, {})
        for path, count in sorted(baseline.get(section, {}).items()):
            if path not in allowed:
                problems.append(
                    f"{path}: the baseline adds this file ({count} {label}); "
                    "the baseline of the base revision does not hold it."
                )
            elif count > allowed[path]:
                problems.append(
                    f"{path}: the baseline allows {count} {label}; "
                    f"the baseline of the base revision allows {allowed[path]}."
                )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="record the current counts as the baseline")
    mode.add_argument("--report", action="store_true", help="print the counts and exit 0")
    args = parser.parse_args(argv)

    baseline_path = args.root / BASELINE_NAME
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.exists() else None
    try:
        current = measure(args.root, listed_compositions(baseline or {}))
    except UnreadableFile as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    totals = {section: sum(values.values()) for section, values in current.items()}
    if args.write:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {BASELINE_NAME}: {totals}")
        return 0
    if args.report:
        print(json.dumps({"totals": totals, **current}, indent=2, sort_keys=True))
        return 0
    if baseline is None:
        print(f"{BASELINE_NAME} is missing; run with --write", file=sys.stderr)
        return 2
    problems = compare(baseline, current) + stale(baseline, current)
    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 1
    print(f"provision-rooted ratchet: ok {totals}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
