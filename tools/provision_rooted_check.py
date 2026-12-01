"""Ratchet for rules that have no provision as their home (rulespec-us #1153).

A served program must be a graph of provisions: each executable rule lives in
the module of the provision that states it, and a program file only selects
modules and outputs. Two places hold rules that no provision owns:

* a composition module (``module.kind: composition``) that authors executable
  rules: ``kind: derived``, ``kind: derived_relation``, or a ``kind:
  parameter`` rule that is not a genuine constant (see ``is_constant_parameter``);
* a ``transformations`` entry in a ``programs/`` file.

This check counts both and compares the counts with the recorded baseline
(``.axiom/provision-rooted-baseline.json``). The measured mapping must EQUAL
the baseline: a count may fall, and the baseline falls with it, so a retired
allowance cannot be used again. A count may not rise and no new file may start
to hold such rules. The baseline is validated on load (two known sections,
string paths, integer counts >= 1, no NaN/Infinity); an invalid baseline is an
error (exit code 2).

A file that a baseline lists stays measured when its ``kind: composition``
marker is removed: its executable rules still count until none is left.

Base revision (``check_against_base``, run by the repository test): the
candidate baseline may not allow more than the baseline of the protected base
revision, and a path that the base baseline lists may leave the candidate
baseline only when the file is gone or holds zero executable rules. The paths
that the base baseline lists (and their rename destinations) are always
measured, so deleting a baseline entry together with the composition marker
does not let a file escape. ``resolve_base`` finds the immutable base commit:

* in GitHub Actions (``GITHUB_ACTIONS=true``), from the event payload:
  ``pull_request.base.sha``, ``merge_group.base_sha``, or ``before`` for a
  push (all-zero ``before``: the first parent ``HEAD^``). ``schedule`` and
  ``workflow_dispatch`` check out an existing commit and carry no candidate
  change, so there is nothing to compare and the comparison is skipped. Any
  other event, or a base commit that cannot be read, fails closed;
* elsewhere, ``PROVISION_ROOTED_BASE_REF`` if set (it must resolve), else
  ``origin/main`` if it resolves, else the comparison is skipped.

Bootstrap: a base revision without a baseline file is accepted only when the
base tree also lacks this check (``tools/provision_rooted_check.py``), i.e.
the change that adds the ratchet. A base that holds the check but no baseline,
or a Git read failure, fails.

It reads files only; it compiles nothing and needs no network.

Usage:
    python tools/provision_rooted_check.py            # compare with the baseline
    python tools/provision_rooted_check.py --write    # record the current counts
    python tools/provision_rooted_check.py --report   # print the counts, exit 0
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

import yaml

try:  # the C loader is about seven times faster on this tree
    _Loader = yaml.CSafeLoader
except AttributeError:  # pragma: no cover - PyYAML built without libyaml
    _Loader = yaml.SafeLoader

BASELINE_NAME = ".axiom/provision-rooted-baseline.json"
CHECK_NAME = "tools/provision_rooted_check.py"
SECTIONS = (
    ("composition_derived_rules", "executable rule(s) in a composition module"),
    ("program_transformations", "transformation(s) in a program file"),
)
SECTION_NAMES = frozenset(section for section, _ in SECTIONS)
EXECUTABLE_KINDS = frozenset({"derived", "derived_relation"})
ZERO_SHA = "0" * 40

GitRunner = Callable[[Sequence[str]], "tuple[int, str]"]


class UnreadableFile(ValueError):
    """A measured file is not YAML that this check can read."""


class InvalidBaseline(ValueError):
    """A baseline is not the exact structure that this check records."""


class BaseUnavailable(RuntimeError):
    """The base revision is required but cannot be read: fail closed."""


def _load(text: str, label: str) -> object:
    try:
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as error:
        raise UnreadableFile(f"{label}: not readable as YAML ({type(error).__name__})")


def is_composition(document: object) -> bool:
    module = document.get("module") if isinstance(document, dict) else None
    return isinstance(module, dict) and module.get("kind") == "composition"


# The engine (axiom-rules-engine src/formula.rs `is_literal_expr`) keeps a
# no-entity rule as a scalar parameter only when every version's formula is one
# literal token: an integer, a decimal, true/false, or a quoted string. A sign
# (`-5`) is a unary operation, and there is no date literal (`2026-01-01` is
# subtraction), so both are computed. This pattern accepts a subset of the
# engine's literals: anything else is counted as executable.
_LITERAL_FORMULA = re.compile(
    r"[0-9][0-9_]*(\.[0-9][0-9_]*)?|true|false|True|False|\"[^\"\\\n]*\"|'[^'\\\n]*'"
)
_VERSION_KEYS = frozenset({"effective_from", "effective_to", "from", "to", "formula", "values"})


def _is_literal_formula(value: object) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return value >= 0
    if isinstance(value, float):
        return math.isfinite(value) and value >= 0
    return isinstance(value, str) and _LITERAL_FORMULA.fullmatch(value.strip()) is not None


def _is_literal_table(values: object) -> bool:
    """A table version: integer index -> scalar literal, nothing nested."""
    return isinstance(values, dict) and bool(values) and all(
        isinstance(key, (int, str)) and not isinstance(key, bool)
        and isinstance(value, (int, float, str, bool))
        and not (isinstance(value, float) and not math.isfinite(value))
        for key, value in values.items()
    )


def _is_constant_version(version: object) -> bool:
    if not isinstance(version, dict) or not set(version) <= _VERSION_KEYS:
        return False
    if "formula" not in version and "values" not in version:
        return False
    if "formula" in version and not _is_literal_formula(version["formula"]):
        return False
    return "values" not in version or _is_literal_table(version["values"])


def is_constant_parameter(rule: dict) -> bool:
    """A ``kind: parameter`` rule that the engine keeps as a constant.

    Positive and conservative: no ``entity`` key, and every body (each version,
    and a rule-level ``formula``/``values``) is a scalar literal formula or a
    table of scalar literals, with no keys this check does not know. A
    parameter with no body at all executes nothing. Anything else lowers to a
    derived output and counts.
    """
    if "entity" in rule:
        return False
    if "formula" in rule or "values" in rule:
        if not _is_constant_version({k: rule[k] for k in ("formula", "values") if k in rule}):
            return False
    versions = rule.get("versions", [])
    if not isinstance(versions, list):
        return False
    return all(_is_constant_version(version) for version in versions)


def is_executable_rule(rule: object) -> bool:
    if not isinstance(rule, dict):
        return False
    kind = rule.get("kind")
    if kind in EXECUTABLE_KINDS:
        return True
    return kind == "parameter" and not is_constant_parameter(rule)


def executable_rule_names(document: object) -> list[str]:
    """Names of the executable rules that a module authors."""
    rules = document.get("rules") if isinstance(document, dict) else None
    if not isinstance(rules, list):
        return []
    return [str(rule.get("name")) for rule in rules if is_executable_rule(rule)]


def composition_rule_names(text: str, *, always: bool = False) -> list[str] | None:
    """Executable rules of a composition module; ``None`` when it is not one.

    ``always`` measures the file whatever its ``module.kind`` (a file that a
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
    """Count both kinds. ``listed`` composition paths are measured always.

    Every candidate file is parsed: a text prefilter cannot see YAML escapes
    such as ``"compos\\u0069tion"``.
    """
    compositions: dict[str, int] = {}
    for path in sorted(root.glob("us*/**/*.yaml")):
        relative = path.relative_to(root).as_posix()
        if "/.axiom/" in f"/{relative}" or relative.endswith(".test.yaml"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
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


def _reject_constant(name: str) -> None:
    raise InvalidBaseline(f"the baseline holds the non-finite number {name}")


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise InvalidBaseline("the baseline repeats a key")
    return dict(pairs)


def parse_baseline(text: str) -> dict[str, dict[str, int]]:
    """The validated baseline: exactly the two sections, path -> int >= 1."""
    try:
        data = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs)
    except json.JSONDecodeError as error:
        raise InvalidBaseline(f"the baseline is not JSON ({error.msg})") from None
    if not isinstance(data, dict) or set(data) != SECTION_NAMES:
        raise InvalidBaseline(f"the baseline must hold exactly the sections {sorted(SECTION_NAMES)}")
    for section in sorted(SECTION_NAMES):
        entries = data[section]
        if not isinstance(entries, dict):
            raise InvalidBaseline(f"{section}: not a mapping of path to count")
        for path, count in entries.items():
            if not isinstance(path, str) or not path:
                raise InvalidBaseline(f"{section}: a path is not a non-empty string")
            if type(count) is not int or count < 1:
                raise InvalidBaseline(f"{section}: {path}: the count {count!r} is not an integer >= 1")
    return data


def load_baseline(path: Path) -> dict[str, dict[str, int]] | None:
    return parse_baseline(path.read_text(encoding="utf-8")) if path.exists() else None


def listed_compositions(*baselines: Mapping | None) -> frozenset[str]:
    """Composition paths that any of the baselines lists (union)."""
    listed: set[str] = set()
    for baseline in baselines:
        listed.update((baseline or {}).get("composition_derived_rules", {}))
    return frozenset(listed)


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


def mismatches(baseline: dict, current: dict) -> list[str]:
    """Every difference between the measured mapping and the baseline.

    Equality is what passes; the listed problems explain the difference.
    """
    problems = compare(baseline, current) + stale(baseline, current)
    if not problems and {s: current.get(s, {}) for s in SECTION_NAMES} != {
        s: baseline.get(s, {}) for s in SECTION_NAMES
    }:  # pragma: no cover - a validated baseline cannot reach this
        problems.append("the measured counts differ from the baseline")
    return problems


def compare_with_base(base: dict, baseline: dict, current: dict | None = None) -> list[str]:
    """Problems of the candidate baseline against the base revision's baseline.

    The candidate may not add a path or raise a count. A path that the base
    lists may leave the candidate baseline only when ``current`` (measured with
    the base-listed paths always measured) shows it gone or at zero.
    """
    problems = []
    for section, label in SECTIONS:
        allowed = base.get(section, {})
        candidate = baseline.get(section, {})
        for path, count in sorted(candidate.items()):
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
        if current is None:
            continue
        measured = current.get(section, {})
        for path in sorted(set(allowed) - set(candidate)):
            if measured.get(path, 0):
                problems.append(
                    f"{path}: the base baseline lists this file and it still holds "
                    f"{measured[path]} {label}; it may leave the baseline only when it is "
                    "gone or holds none."
                )
    return problems


# --- the base revision ------------------------------------------------------


class BaseResolution(NamedTuple):
    sha: str | None  # None: there is nothing to compare with
    reason: str


def git_runner(root: Path) -> GitRunner:
    def run(args: Sequence[str]) -> tuple[int, str]:
        done = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
        )
        return done.returncode, done.stdout

    return run


def event_base_sha(event_name: str, payload: Mapping) -> str | None:
    """The base commit that the event names; ``None`` when it names none."""
    if event_name == "pull_request":
        value = ((payload.get("pull_request") or {}).get("base") or {}).get("sha")
    elif event_name == "merge_group":
        value = (payload.get("merge_group") or {}).get("base_sha")
    elif event_name == "push":
        value = payload.get("before")
    else:
        return None
    if not isinstance(value, str) or value == ZERO_SHA or not value:
        return None
    return value


def _verified_commit(git: GitRunner, ref: str) -> str | None:
    code, out = git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    sha = out.strip()
    return sha if code == 0 and re.fullmatch(r"[0-9a-f]{40}", sha) else None


def resolve_base(env: Mapping[str, str], git: GitRunner) -> BaseResolution:
    """The immutable base commit for this run; raises ``BaseUnavailable``."""
    if env.get("GITHUB_ACTIONS") == "true":
        event = env.get("GITHUB_EVENT_NAME", "")
        if event in ("schedule", "workflow_dispatch"):
            return BaseResolution(None, f"{event}: the run checks a commit and carries no change")
        if event not in ("pull_request", "merge_group", "push"):
            raise BaseUnavailable(f"event {event!r}: no rule for its base revision")
        try:
            payload = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        except (KeyError, OSError, ValueError) as error:
            raise BaseUnavailable(f"{event}: the event payload cannot be read ({error})") from None
        if not isinstance(payload, dict):
            raise BaseUnavailable(f"{event}: the event payload is not an object")
        named = event_base_sha(event, payload)
        if named is None and event != "push":
            raise BaseUnavailable(f"{event}: the event payload names no base commit")
        ref = named or "HEAD^"  # a push that names no `before`: the first parent
        if named is not None and not re.fullmatch(r"[0-9a-f]{40}", named):
            raise BaseUnavailable(f"{event}: {named!r} is not a commit id")
        sha = _verified_commit(git, ref)
        if sha is None:
            raise BaseUnavailable(f"{event}: the base commit {ref} cannot be read")
        return BaseResolution(sha, f"{event}: {ref}")
    explicit = env.get("PROVISION_ROOTED_BASE_REF")
    if explicit:
        sha = _verified_commit(git, explicit)
        if sha is None:
            raise BaseUnavailable(f"PROVISION_ROOTED_BASE_REF={explicit} cannot be read")
        return BaseResolution(sha, f"PROVISION_ROOTED_BASE_REF={explicit}")
    sha = _verified_commit(git, "origin/main")
    if sha is None:
        return BaseResolution(None, "outside CI and origin/main does not resolve")
    return BaseResolution(sha, "origin/main")


def _tree_has(git: GitRunner, sha: str, path: str) -> bool:
    code, out = git(["ls-tree", "--full-tree", "--name-only", sha, "--", path])
    if code:
        raise BaseUnavailable(f"git ls-tree {sha} {path} failed")
    return out.strip() == path


def read_base_baseline(sha: str, git: GitRunner) -> dict[str, dict[str, int]] | None:
    """The base revision's baseline; ``None`` only for a verified bootstrap."""
    if _tree_has(git, sha, BASELINE_NAME):
        code, text = git(["show", f"{sha}:{BASELINE_NAME}"])
        if code:
            raise BaseUnavailable(f"{sha}:{BASELINE_NAME} cannot be read")
        try:
            return parse_baseline(text)
        except InvalidBaseline as error:
            raise BaseUnavailable(f"{sha}:{BASELINE_NAME}: {error}") from None
    if _tree_has(git, sha, CHECK_NAME):
        raise BaseUnavailable(f"{sha} holds {CHECK_NAME} but no {BASELINE_NAME}")
    return None


def renamed_paths(sha: str, git: GitRunner, head: str = "HEAD") -> dict[str, str]:
    """Old path -> new path for the files renamed between the base and ``head``."""
    code, out = git(["diff", "--no-ext-diff", "--no-color", "-M", "-z", "--name-status",
                     "--diff-filter=R", sha, head])
    if code:
        raise BaseUnavailable(f"git diff {sha} {head} failed")
    fields = out.split("\0")
    renames = {}
    for index in range(0, len(fields) - 2, 3):
        if fields[index].startswith("R"):
            renames[fields[index + 1]] = fields[index + 2]
    return renames


def check_against_base(
    root: Path, baseline: dict, base: dict, renames: Mapping[str, str] = {}
) -> list[str]:
    """Equality with the candidate baseline and the bound of the base baseline.

    Paths that either baseline lists, and the rename destinations of the paths
    that the base lists, are always measured.
    """
    base_listed = listed_compositions(base)
    listed = listed_compositions(baseline, base) | {
        renames[path] for path in base_listed if path in renames
    }
    current = measure(root, frozenset(listed))
    return mismatches(baseline, current) + compare_with_base(base, baseline, current)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="record the current counts as the baseline")
    mode.add_argument("--report", action="store_true", help="print the counts and exit 0")
    args = parser.parse_args(argv)

    baseline_path = args.root / BASELINE_NAME
    try:
        baseline = load_baseline(baseline_path)
        current = measure(args.root, listed_compositions(baseline))
    except (InvalidBaseline, UnreadableFile) as error:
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
    problems = mismatches(baseline, current)
    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 1
    print(f"provision-rooted ratchet: ok {totals}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
