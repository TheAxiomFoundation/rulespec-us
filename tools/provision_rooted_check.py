"""Ratchet for rules that have no provision as their home (rulespec-us #1153).

A served program must be a graph of provisions: each rule lives in the module
of the provision that states it, and a program file only selects modules and
outputs. The target is composition modules with imports and zero rules.

The check is stateless: it compares each changed file with the same file at
the immutable base revision B of the event, by structure only (it never reads
a formula). For every module that differs between B and the checked-out tree T:

* composition class (``module.kind: composition`` at B OR at T): the number of
  entries in ``rules`` at T may not exceed the number at B;
* homeless class (no provision home at B OR at T): likewise. A provision home
  is a string with non-whitespace text at
  ``module.source_verification.corpus_citation_path``: the one provision the
  module encodes. A ``corpus_citation_paths`` list alone is not a home;
* a file absent at B counts 0 at B, so a new composition or homeless module
  may hold no rules. A file deleted at T counts 0.

Because membership is "at B or at T", adding or removing the marker or the
citation cannot move a file out of a class: its count can fall or stay, never
rise. A composition that drops its marker and gains a citation therefore keeps
its rules at most at the base count; that never makes the tree worse. Moving
rules into a module that has a home (a new path, or an existing provision
module) is the re-homing #1153 asks for and passes.

For a program file (``programs/**/*.yaml``) the rules that the composer
emits without a provision home may not rise: one per ``transformations``
entry and up to one wrapper per ``auto_gate_outputs`` entry (axiom-compose
fabe0b3 core.py:109-113 and :703-795; no other program key emits a rule).

A deleted file, or a tree file with no such rules, passes without reading the
base. A changed file that uses a YAML merge key (``<<`` in any spelling) is
refused: the engine does not expand merges and the composer does, so the
mapping must be written out.

Modules are the files the engine can address: ``<jurisdiction>/<root>/**.yaml``
with ``<root>`` in legislation, policies, regulations, statutes, hidden
subdirectories included, companion ``*.test.yaml`` excluded (axiom-rules-engine
89571cc src/rulespec.rs:21-33 and :1246, src/main.rs:715).

Base revision: in GitHub Actions, ``pull_request.base.sha``,
``merge_group.base_sha``, or ``before`` for a push (all-zero: ``HEAD^``);
``schedule``/``workflow_dispatch`` carry no change and are skipped; any other
event, or an unreadable base, fails. Elsewhere ``--base``, else
``PROVISION_ROOTED_BASE_REF``, else ``origin/main``, else skip.

Usage:
    python tools/provision_rooted_check.py [--base REV]   # check the changes
    python tools/provision_rooted_check.py --report       # whole-tree totals
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

import yaml

MODULE_PATH = re.compile(r"[a-z]{2}(?:-[a-z0-9]+)*/(?:legislation|policies|regulations|statutes)/.+\.yaml")
PROGRAM_PATH = re.compile(r"programs/.+\.yaml")
CHECKED_ROOT = re.compile(r"us[^/]*/|programs/")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")  # refused in names: read_base is line-delimited
ZERO_SHA = "0" * 40
MERGE_TAG = "tag:yaml.org,2002:merge"
GitRunner = Callable[..., "tuple[int, bytes | str]"]  # (args, input=None)


class Unreadable(ValueError):
    """A file or the base revision cannot be read: fail closed."""


class MergeKey(Unreadable):
    """The file uses a YAML merge key."""


class _Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    """Safe YAML that refuses merge keys: plain ``<<`` and explicit merge tags."""

    def flatten_mapping(self, node):
        if any(key.tag == MERGE_TAG for key, _ in node.value):
            raise MergeKey("merge key")
        super().flatten_mapping(node)


class Counts(NamedTuple):
    composition: bool = False
    homeless: bool = False
    rules: int = 0
    transformations: int = 0


def is_checked(path: str) -> bool:
    if PROGRAM_PATH.fullmatch(path):
        return True
    return bool(MODULE_PATH.fullmatch(path)) and not path.endswith(".test.yaml")


def counts(path: str, text: str | None) -> Counts:
    """The structure of one file; ``None`` text is an absent file."""
    if text is None:
        return Counts()
    try:
        document = yaml.load(text, Loader=_Loader)
    except MergeKey:
        raise MergeKey(f"{path}: uses a YAML merge key") from None
    except yaml.YAMLError as error:
        raise Unreadable(f"{path}: not readable as YAML ({type(error).__name__})") from None
    document = document if isinstance(document, dict) else {}
    if PROGRAM_PATH.fullmatch(path):
        emitted = 0
        for key in ("transformations", "auto_gate_outputs"):
            entries = document.get(key)
            if entries is not None and not isinstance(entries, list):
                raise Unreadable(f"{path}: `{key}` is not a list")
            emitted += len(entries or [])
        return Counts(transformations=emitted)
    module = document.get("module") if isinstance(document.get("module"), dict) else {}
    verification = module.get("source_verification")
    home = verification.get("corpus_citation_path") if isinstance(verification, dict) else None
    rules = document.get("rules")
    return Counts(
        composition=module.get("kind") == "composition",
        homeless=not (isinstance(home, str) and home.strip()),
        rules=len(rules) if isinstance(rules, list) else 0,
    )


def problems_for(path: str, base: Counts, head: Counts, *, new: bool) -> list[str]:
    """The ratchet for one file: base and head as ``counts`` measures them."""
    if PROGRAM_PATH.fullmatch(path):
        if head.transformations > base.transformations:
            return [f"{path}: {head.transformations} transformation(s) and auto-gated output(s); the base has "
                    f"{base.transformations}. A count may fall; it may not rise."]
        return []
    for label, at_base, at_head in (
        ("composition module", base.composition, head.composition),
        ("module without a provision home", base.homeless, head.homeless),
    ):
        if (at_base or at_head) and head.rules > base.rules:
            where = "a new file" if new else f"the base has {base.rules}"
            return [f"{path}: {head.rules} rule(s) in a {label}; {where}. "
                    "Put each rule in the module of the provision that states it."]
    return []


def git_runner(root: Path) -> GitRunner:
    def run(args: Sequence[str], input: bytes | None = None) -> tuple[int, bytes]:
        done = subprocess.run(["git", "-C", str(root), "--literal-pathspecs", *args],
                              input=input, capture_output=True, check=False)
        return done.returncode, done.stdout

    return run


def _text(out: bytes | str) -> str:
    return out.decode("utf-8", "surrogateescape") if isinstance(out, bytes) else out


def _git(git: GitRunner, args: list[str]) -> str:
    code, out = git(args)
    if code:
        raise Unreadable(f"git {' '.join(args[:3])} failed")
    return _text(out)


def read_base(git: GitRunner, base: str, paths: list[str]) -> dict[str, str]:
    """The base blobs of ``paths`` through one ``git cat-file --batch`` (stdin)."""
    if not paths:
        return {}
    request = "".join(f"{base}:{path}\n" for path in paths).encode("utf-8", "surrogateescape")
    code, out = git(["cat-file", "--batch"], input=request)
    if code or not isinstance(out, bytes):
        raise Unreadable("git cat-file --batch failed")
    blobs, offset = {}, 0
    for path in paths:
        end = out.find(b"\n", offset)
        header = out[offset:end].split(b" ")
        if end < 0 or len(header) != 3 or header[1] != b"blob":
            raise Unreadable(f"{base}:{path} cannot be read")
        size = int(header[2])
        blobs[path] = out[end + 1:end + 1 + size].decode("utf-8", "replace")
        offset = end + 1 + size + 1
    return blobs


def check(root: Path, base: str, git: GitRunner) -> list[str]:
    """Problems of the working tree at ``root`` against the base commit."""
    changed = _git(git, ["diff", "--no-renames", "--name-only", "-z", base, "--"]).split("\0")
    changed += _git(git, ["ls-files", "--others", "--exclude-standard", "-z"]).split("\0")
    problems, positive = [], []
    for path in sorted({path for path in changed if path and CONTROL.search(path) and CHECKED_ROOT.match(path)}):
        problems.append(f"{path!r}: a control character in a file name under a checked root is not allowed.")
    for path in sorted({path for path in changed if path and not CONTROL.search(path) and is_checked(path)}):
        file = root / path
        if not file.is_file():
            continue  # deleted: it cannot add a rule
        try:
            head = counts(path, file.read_text(encoding="utf-8", errors="replace"))
        except MergeKey:
            problems.append(f"{path}: merge keys are not allowed in module or program files; "
                            "write the mapping out.")
            continue
        if head.rules or head.transformations:
            positive.append((path, head))
    if positive:
        present = set(_git(git, ["ls-tree", "-r", "-z", "--name-only", "--full-tree", base]).split("\0"))
        blobs = read_base(git, base, [path for path, _ in positive if path in present])
        for path, head in positive:
            try:
                before = counts(path, blobs.get(path))
            except Unreadable as error:  # a merge key or bad YAML at the base: fail closed
                raise Unreadable(f"base {base}: {error}") from None
            problems += problems_for(path, before, head, new=path not in blobs)
    return problems


def report(root: Path) -> dict:
    """Whole-tree totals (for the ops page); every addressable file."""
    totals = dict.fromkeys(("composition_rules", "homeless_module_rules", "program_emitted_rules"), 0)
    files = dict.fromkeys(totals, 0)
    for directory, _, names in os.walk(root):
        for name in names:
            path = (Path(directory) / name).relative_to(root).as_posix()
            if not is_checked(path):
                continue
            measured = counts(path, (root / path).read_text(encoding="utf-8", errors="replace"))
            for key, value in (
                ("composition_rules", measured.rules if measured.composition else 0),
                ("homeless_module_rules", measured.rules if measured.homeless and not measured.composition else 0),
                ("program_emitted_rules", measured.transformations),
            ):
                totals[key] += value
                files[key] += bool(value)
    return {"totals": totals, "files": files}


class BaseResolution(NamedTuple):
    sha: str | None  # None: there is nothing to compare with
    reason: str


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


def _commit(git: GitRunner, ref: str) -> str | None:
    code, out = git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    sha = _text(out).strip()
    return sha if code == 0 and re.fullmatch(r"[0-9a-f]{40}", sha) else None


def resolve_base(env: Mapping[str, str], git: GitRunner) -> BaseResolution:
    """The immutable base commit for this run; raises ``Unreadable`` in CI."""
    if env.get("GITHUB_ACTIONS") == "true":
        event = env.get("GITHUB_EVENT_NAME", "")
        if event in ("schedule", "workflow_dispatch"):
            return BaseResolution(None, f"{event}: the run checks a commit and carries no change")
        if event not in ("pull_request", "merge_group", "push"):
            raise Unreadable(f"event {event!r}: no rule for its base revision")
        try:
            payload = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        except (KeyError, OSError, ValueError) as error:
            raise Unreadable(f"{event}: the event payload cannot be read ({error})") from None
        named = event_base_sha(event, payload if isinstance(payload, dict) else {})
        if named is None and event != "push":
            raise Unreadable(f"{event}: the event payload names no base commit")
        if named is not None and not re.fullmatch(r"[0-9a-f]{40}", named):
            raise Unreadable(f"{event}: {named!r} is not a commit id")
        ref = named or "HEAD^"  # a push that names no `before`: the first parent
        sha = _commit(git, ref)
        if sha is None:
            raise Unreadable(f"{event}: the base commit {ref} cannot be read")
        return BaseResolution(sha, f"{event}: {ref}")
    explicit = env.get("PROVISION_ROOTED_BASE_REF")
    if explicit:
        sha = _commit(git, explicit)
        if sha is None:
            raise Unreadable(f"PROVISION_ROOTED_BASE_REF={explicit} cannot be read")
        return BaseResolution(sha, f"PROVISION_ROOTED_BASE_REF={explicit}")
    sha = _commit(git, "origin/main")
    return BaseResolution(sha, "origin/main") if sha else BaseResolution(None, "origin/main does not resolve")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--base", help="the base revision (default: from the event or origin/main)")
    parser.add_argument("--report", action="store_true", help="print whole-tree totals and exit 0")
    args = parser.parse_args(argv)
    git = git_runner(args.root)
    try:
        if args.report:
            print(json.dumps(report(args.root), indent=2, sort_keys=True))
            return 0
        if args.base:
            resolution = BaseResolution(_commit(git, args.base), f"--base {args.base}")
            if resolution.sha is None:
                raise Unreadable(f"--base {args.base} cannot be read")
        else:
            resolution = resolve_base(os.environ, git)
        if resolution.sha is None:
            print(f"provision-rooted ratchet: skipped ({resolution.reason})")
            return 0
        problems = check(args.root, resolution.sha, git)
    except Unreadable as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"provision-rooted ratchet: ok against {resolution.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
