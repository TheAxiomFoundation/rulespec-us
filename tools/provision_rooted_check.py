"""Ratchet for rules that have no provision as their home (rulespec-us #1153).

A served program must be a graph of provisions: each rule lives in the module
of the provision that states it, and a program file only selects modules and
outputs. The target is composition modules with imports and zero rules. This
check counts, by structure only (it never reads a formula):

* ``composition_rules``: every entry of ``rules`` in a composition module
  (``module.kind: composition``), whatever its ``kind``;
* ``uncited_module_rules``: every entry of ``rules`` in any other module that
  has no provision home. A provision home is a non-empty string at
  ``module.source_verification.corpus_citation_path``: the one provision the
  module encodes. A ``corpus_citation_paths`` list alone is not a home; that
  is the shape of composition modules and composed "pipeline" modules;
* ``program_transformations``: entries of ``transformations`` in ``programs/``.

The measured mapping must EQUAL the baseline
(``.axiom/provision-rooted-baseline.json``): a count may fall, and the
baseline falls with it; a count may not rise, and no new file may enter a
section. The baseline is validated on load (exactly the three sections,
string paths, integer counts >= 1, no NaN/Infinity, no repeated keys); an
invalid baseline is exit code 2.

A path that a baseline lists in ``composition_rules`` or
``uncited_module_rules`` stays in that section whatever its marker or
citation, so removing ``kind: composition`` or adding a citation does not
let its rules escape; a listed path leaves only when it holds no rules.

Base revision (``check_against_base``, run by the repository test): paths
that the base baseline lists are measured too; the candidate baseline may not
add a path, raise a count, or drop a base-listed path that still holds rules.
``resolve_base`` finds the immutable base commit:

* in GitHub Actions (``GITHUB_ACTIONS=true``), from the event payload:
  ``pull_request.base.sha``, ``merge_group.base_sha``, or ``before`` for a
  push (all-zero ``before``: the first parent ``HEAD^``). ``schedule`` and
  ``workflow_dispatch`` carry no candidate change and are skipped. Any other
  event, or a base commit that cannot be read, fails closed;
* elsewhere, ``PROVISION_ROOTED_BASE_REF`` if set (it must resolve), else
  ``origin/main`` if it resolves, else the comparison is skipped.

Bootstrap: a base without a baseline file is accepted only when the base tree
also lacks this check (``tools/provision_rooted_check.py``). A base that holds
the check but no baseline, or a Git read failure, fails.

Usage:
    python tools/provision_rooted_check.py            # compare with the baseline
    python tools/provision_rooted_check.py --write    # record the current counts
    python tools/provision_rooted_check.py --report   # print the counts, exit 0
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

import yaml

_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)  # the C parser is ~7x faster

BASELINE_NAME = ".axiom/provision-rooted-baseline.json"
CHECK_NAME = "tools/provision_rooted_check.py"
COMPOSITION, UNCITED, PROGRAM = "composition_rules", "uncited_module_rules", "program_transformations"
SECTIONS = (
    (COMPOSITION, "rule(s) in a composition module"),
    (UNCITED, "rule(s) in a module without a provision home"),
    (PROGRAM, "transformation(s) in a program file"),
)
SECTION_NAMES = frozenset(section for section, _ in SECTIONS)
LISTED_SECTIONS = (COMPOSITION, UNCITED)
ZERO_SHA = "0" * 40

GitRunner = Callable[[Sequence[str]], "tuple[int, str]"]
Counts = dict  # section -> {path: count}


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
        raise UnreadableFile(f"{label}: not readable as YAML ({type(error).__name__})") from None


def _module(document: object) -> dict:
    module = document.get("module") if isinstance(document, dict) else None
    return module if isinstance(module, dict) else {}


def is_composition(document: object) -> bool:
    return _module(document).get("kind") == "composition"


def provision_home(document: object) -> str | None:
    verification = _module(document).get("source_verification")
    path = verification.get("corpus_citation_path") if isinstance(verification, dict) else None
    return path if isinstance(path, str) and path.strip() else None


def rule_count(document: object) -> int:
    rules = document.get("rules") if isinstance(document, dict) else None
    return len(rules) if isinstance(rules, list) else 0


def transformation_count(document: object) -> int:
    entries = document.get("transformations") if isinstance(document, dict) else None
    if entries is None:
        return 0
    if not isinstance(entries, list):
        raise UnreadableFile("`transformations` is not a list")
    return len(entries)


def module_section(path: str, document: object, listed: Mapping[str, frozenset]) -> str | None:
    """The section that counts this module's rules; ``None`` for a provision module."""
    if path in listed.get(COMPOSITION, ()) or is_composition(document):
        return COMPOSITION
    if path in listed.get(UNCITED, ()) or provision_home(document) is None:
        return UNCITED
    return None


def measure(root: Path, listed: Mapping[str, frozenset] | None = None) -> Counts:
    """The one measurement that ``--write``, the check and the base check share."""
    listed = listed or {}
    current: Counts = {section: {} for section, _ in SECTIONS}
    for path in sorted(root.glob("us*/**/*.yaml")):
        relative = path.relative_to(root).as_posix()
        if "/.axiom/" in f"/{relative}" or relative.endswith(".test.yaml"):
            continue
        document = _load(path.read_text(encoding="utf-8", errors="replace"), relative)
        count = rule_count(document)
        section = module_section(relative, document, listed) if count else None
        if section:
            current[section][relative] = count
    programs_root = root / "programs"
    for path in sorted(programs_root.glob("**/*.yaml")) if programs_root.is_dir() else []:
        relative = path.relative_to(root).as_posix()
        try:
            count = transformation_count(_load(path.read_text(encoding="utf-8", errors="replace"), relative))
        except UnreadableFile as error:
            raise UnreadableFile(f"{relative}: {error}") from None
        if count:
            current[PROGRAM][relative] = count
    return current


def listed_paths(*baselines: Mapping | None) -> dict[str, frozenset]:
    """Per listed section, the paths that any of the baselines holds (union)."""
    return {
        section: frozenset().union(*((b or {}).get(section, {}) for b in baselines))
        for section in LISTED_SECTIONS
    }


def _reject_constant(name: str) -> None:
    raise InvalidBaseline(f"the baseline holds the non-finite number {name}")


def _unique_pairs(pairs: list) -> dict:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise InvalidBaseline("the baseline repeats a key")
    return dict(pairs)


def parse_baseline(text: str) -> Counts:
    """The validated baseline: exactly the three sections, path -> int >= 1."""
    try:
        data = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs)
    except json.JSONDecodeError as error:
        raise InvalidBaseline(f"the baseline is not JSON ({error.msg})") from None
    if not isinstance(data, dict) or set(data) != SECTION_NAMES:
        raise InvalidBaseline(f"the baseline must hold exactly the sections {sorted(SECTION_NAMES)}")
    for section in sorted(SECTION_NAMES):
        if not isinstance(data[section], dict):
            raise InvalidBaseline(f"{section}: not a mapping of path to count")
        for path, count in data[section].items():
            if not path:
                raise InvalidBaseline(f"{section}: a path is empty")
            if type(count) is not int or count < 1:
                raise InvalidBaseline(f"{section}: {path}: the count {count!r} is not an integer >= 1")
    return data


def load_baseline(path: Path) -> Counts | None:
    return parse_baseline(path.read_text(encoding="utf-8")) if path.exists() else None


def mismatches(baseline: Counts, current: Counts) -> list[str]:
    """Every difference between the measured mapping and the baseline."""
    problems = []
    for section, label in SECTIONS:
        recorded, measured = baseline.get(section, {}), current.get(section, {})
        for path in sorted(set(recorded) | set(measured)):
            now, allowed = measured.get(path, 0), recorded.get(path)
            if allowed is None:
                problems.append(f"{path}: {now} {label}; the file is not in the baseline. "
                                "Put each rule in the module of the provision that states it.")
            elif now > allowed:
                problems.append(f"{path}: {now} {label}, the baseline allows {allowed}. "
                                "A count may fall; it may not rise.")
            elif now < allowed:
                problems.append(f"{path}: the baseline allows {allowed}, the tree has {now}. "
                                "Lower the baseline with --write, so the allowance cannot be used again.")
    return problems


def compare_with_base(base: Counts, baseline: Counts, current: Counts | None = None) -> list[str]:
    """The candidate baseline may not add a path or raise a count; a path the
    base lists may leave it only when ``current`` shows no rules there."""
    problems = []
    for section, label in SECTIONS:
        allowed, candidate = base.get(section, {}), baseline.get(section, {})
        for path, count in sorted(candidate.items()):
            if path not in allowed:
                problems.append(f"{path}: the baseline adds this file ({count} {label}); "
                                "the baseline of the base revision does not hold it.")
            elif count > allowed[path]:
                problems.append(f"{path}: the baseline allows {count} {label}; "
                                f"the baseline of the base revision allows {allowed[path]}.")
        measured = (current or {}).get(section, {})
        for path in sorted(set(allowed) - set(candidate)):
            if measured.get(path, 0):
                problems.append(f"{path}: the base baseline lists this file and it still holds "
                                f"{measured[path]} {label}; it may leave only when it holds none.")
    return problems


def check_against_base(root: Path, baseline: Counts, base: Counts) -> list[str]:
    """Equality with the candidate baseline, bounded by the base baseline."""
    current = measure(root, listed_paths(baseline, base))
    return mismatches(baseline, current) + compare_with_base(base, baseline, current)


# --- the base revision ------------------------------------------------------


class BaseResolution(NamedTuple):
    sha: str | None  # None: there is nothing to compare with
    reason: str


def git_runner(root: Path) -> GitRunner:
    def run(args: Sequence[str]) -> tuple[int, str]:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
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
    return value if isinstance(value, str) and value and value != ZERO_SHA else None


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
        if named is not None and not re.fullmatch(r"[0-9a-f]{40}", named):
            raise BaseUnavailable(f"{event}: {named!r} is not a commit id")
        ref = named or "HEAD^"  # a push that names no `before`: the first parent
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


def read_base_baseline(sha: str, git: GitRunner) -> Counts | None:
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
        current = measure(args.root, listed_paths(baseline))
    except (InvalidBaseline, UnreadableFile) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    totals = {section: sum(values.values()) for section, values in sorted(current.items())}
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
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"provision-rooted ratchet: ok {totals}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
