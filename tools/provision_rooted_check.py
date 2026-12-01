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
that the base baseline lists are always measured, so deleting a baseline entry
together with the composition marker does not let a file escape. A move is
not traced by Git rename detection: a changed module without a provision home
that holds a rule named like one of a vanished base-listed composition
continues it (charged to its allowance), and an added module with executable
rules must carry ``module.source_verification.corpus_citation_path``.
YAML is read with the engine's scalar typing (serde_yaml, YAML 1.2 core), so
``formula: on`` is the text ``on``. ``resolve_base`` finds the base commit:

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


_Base = getattr(yaml, "CSafeLoader", yaml.SafeLoader)  # the C parser is ~7x faster

_INT_DIGITS = {16: re.compile(r"[0-9a-fA-F]+"), 8: re.compile(r"[0-7]+"), 2: re.compile(r"[01]+")}
_DECIMAL = re.compile(r"[0-9]+")
_RUST_FLOAT = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
_I64 = (-(2**63), 2**63 - 1)


def _digits_but_not_number(scalar: str) -> bool:
    scalar = scalar[1:] if scalar[:1] in ("-", "+") else scalar
    return len(scalar) > 1 and scalar.startswith("0") and scalar[1:].isdigit() and scalar.isascii()


def _serde_int(scalar: str) -> int | None:
    """serde_yaml 0.9.34 ``visit_int``: u64, then i64, radix prefixes, no ``_``."""
    negative = scalar.startswith("-")
    body = scalar[1:] if scalar[:1] in ("-", "+") else scalar
    if body[:1] in ("-", "+"):
        return None
    for prefix, radix in (("0x", 16), ("0o", 8), ("0b", 2)):
        if body.startswith(prefix):
            rest = body[2:]
            if not _INT_DIGITS[radix].fullmatch(rest):
                return None
            value = -int(rest, radix) if negative else int(rest, radix)
            break
    else:
        if _digits_but_not_number(scalar) or not _DECIMAL.fullmatch(body):
            return None
        value = -int(body) if negative else int(body)
    return value if (_I64[0] <= value <= 2**64 - 1) else None


def serde_plain_scalar(scalar: str) -> object:
    """What serde_yaml 0.9.34 ``visit_untagged_scalar`` makes of a plain scalar.

    YAML 1.2 core: only ``true``/``false`` (three spellings) are booleans, so
    ``on``/``yes``/``y`` stay strings; ``~``/``null``/empty are null.
    """
    if scalar in ("", "~", "null", "Null", "NULL"):
        return None
    if scalar in ("true", "True", "TRUE"):
        return True
    if scalar in ("false", "False", "FALSE"):
        return False
    integer = _serde_int(scalar)
    if integer is not None:
        return integer
    if not _digits_but_not_number(scalar):
        unpositive = scalar[1:] if scalar.startswith("+") else scalar
        if unpositive in (".inf", ".Inf", ".INF"):
            return math.inf
        if scalar in ("-.inf", "-.Inf", "-.INF"):
            return -math.inf
        if scalar in (".nan", ".NaN", ".NAN"):
            return math.nan
        if not unpositive.startswith(("+",)) and _RUST_FLOAT.fullmatch(unpositive):
            value = float(unpositive)
            if math.isfinite(value):
                return value
    return scalar


class _Loader(_Base):
    """Types scalars the way the engine's serde_yaml does, not as PyYAML 1.1.

    No implicit resolvers: every untagged scalar is a string, and a plain one
    is then typed by ``serde_plain_scalar``. PyYAML would read ``on`` as True
    and ``2026-01-01`` as a date; the engine reads them as text.
    """

    yaml_implicit_resolvers: dict = {}

    def construct_yaml_str(self, node):  # noqa: D401 - PyYAML hook
        value = self.construct_scalar(node)
        # a plain scalar has no style: None (Python parser) or "" (libyaml)
        return serde_plain_scalar(value) if not node.style else value


_Loader.add_constructor("tag:yaml.org,2002:str", _Loader.construct_yaml_str)


def _load(text: str, label: str) -> object:
    try:
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as error:
        raise UnreadableFile(f"{label}: not readable as YAML ({type(error).__name__})")


def is_composition(document: object) -> bool:
    module = document.get("module") if isinstance(document, dict) else None
    return isinstance(module, dict) and module.get("kind") == "composition"


# Constant classification follows axiom-rules-engine 89571cc:
# * src/formula.rs:1190-1196 - a rule with an entity is a derived output; a
#   no-entity rule whose every version formula `is_literal_expr` (:1331: an
#   int, decimal, bool or string literal) is a scalar parameter; any other
#   no-entity rule is a derived output on a synthetic entity.
# * src/rulespec.rs:2476 - a parameter with any non-empty `values` table is a
#   table parameter (a constant stub; its formulas are not lowered).
# * src/rulespec.rs:2411 - versions, else the rule-level formula, are the body.
# * src/rulespec.rs:4101 - `formula`/`entity` read null as absent and a bool or
#   number as its text (number text by serde_yaml's itoa/ryu Display).
_ASCII_SPACE = " \t\n\x0c\r"  # Rust `u8::is_ascii_whitespace`
_KEYWORD_LITERALS = frozenset({"true", "True", "false", "False"})
_ESCAPES = frozenset("\\\"'nrt")


def formula_is_literal(text: str) -> bool:
    """Whether the engine parses ``text`` to a literal (formula.rs lexer :176-375).

    Parentheses around one literal token are allowed (parse_primary :1072),
    as are comments (:189) and triple-quoted blocks (:178). A sign is a unary
    operation (:971) and a ``YYYY-MM-DD`` token is a date (:207); neither is a
    literal.
    """
    tokens: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith('"""', i):
            end = text.find('"""', i + 3)
            i = n if end < 0 else end + 3
            continue
        c = text[i]
        if c == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        if c in _ASCII_SPACE:
            i += 1
            continue
        if c.isascii() and c.isdigit():
            date = text[i:i + 10]
            if len(date) == 10 and date[4] == "-" and date[7] == "-" and all(
                ch.isascii() and ch.isdigit() for k, ch in enumerate(date) if k not in (4, 7)
            ):
                return False
            j = i
            while j < n and (text[j] == "_" or (text[j].isascii() and text[j].isdigit())):
                j += 1
            is_float = j + 1 < n and text[j] == "." and text[j + 1].isascii() and text[j + 1].isdigit()
            if is_float:
                j += 1
                while j < n and (text[j] == "_" or (text[j].isascii() and text[j].isdigit())):
                    j += 1
            elif int(text[i:j].replace("_", "")) > _I64[1]:
                return False  # i64 overflow: a parse error, not a literal
            tokens.append("literal")
            i = j
            continue
        if c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                return False  # unterminated
            tokens.append("literal")
            i = j + 1
            continue
        if (c.isascii() and c.isalpha()) or c == "_":
            j = i
            while j < n and (text[j] == "_" or (text[j].isascii() and text[j].isalnum())):
                j += 1
            if (j < n and text[j] == "/") or text[i:j] not in _KEYWORD_LITERALS:
                return False  # a variable, path or keyword
            tokens.append("literal")
            i = j
            continue
        if c in "()":
            tokens.append(c)
            i += 1
            continue
        return False
    depth = 0
    while depth < len(tokens) and tokens[depth] == "(":
        depth += 1
    return tokens == ["("] * depth + ["literal"] + [")"] * depth


def _is_literal_value(value: object) -> bool:
    """A version formula as the engine reads it (rulespec.rs:4101)."""
    if value is None:
        return False  # no formula: the engine refuses the rule (MissingFormula)
    if isinstance(value, bool):
        return True  # "true"/"false"
    if isinstance(value, int):
        return 0 <= value <= _I64[1]  # itoa text; "-5" is a negation
    if isinstance(value, float):
        # ryu text: decimal notation for 1e-5 <= v < 1e16 and +0.0; otherwise
        # "1e16"/"1e-7"/".inf"/".nan" or a sign, none of them one literal.
        return (value == 0 and math.copysign(1, value) > 0) or 1e-5 <= value < 1e16
    return isinstance(value, str) and formula_is_literal(value)


def _is_literal_table(values: object) -> bool:
    """A table: integer index -> scalar (rulespec.rs:4147 rejects anything else)."""
    return isinstance(values, dict) and all(
        isinstance(key, int) and not isinstance(key, bool)
        and isinstance(value, (int, float, str, bool))
        for key, value in values.items()
    )


def is_constant_parameter(rule: dict) -> bool:
    """A ``kind: parameter`` rule that the engine keeps as a constant."""
    versions = rule.get("versions")
    if versions is None:
        versions = []
    if not isinstance(versions, list) or not all(isinstance(v, dict) for v in versions):
        return False
    tables = [v["values"] for v in versions if v.get("values")]
    if tables:
        return all(_is_literal_table(table) for table in tables)
    if rule.get("entity") is not None:
        return False
    if not versions and ("formula" in rule or "effective_from" in rule):
        versions = [{"formula": rule.get("formula")}]
    # A parameter with no body executes nothing (the engine refuses it).
    return all(_is_literal_value(version.get("formula")) for version in versions)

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


def compare_with_base(
    base: dict,
    baseline: dict,
    current: dict | None = None,
    continuations: Mapping[str, str] | None = None,
) -> list[str]:
    """Problems of the candidate baseline against the base revision's baseline.

    The candidate may not add a path or raise a count. A path that the base
    lists may leave the candidate baseline only when ``current`` (measured with
    the base-listed paths always measured) shows it gone or at zero.
    """
    problems = []
    for section, label in SECTIONS:
        allowed = base.get(section, {})
        candidate = baseline.get(section, {})
        charged: dict[str, int] = {}
        for path, count in sorted(candidate.items()):
            old = (continuations or {}).get(path) if section == "composition_derived_rules" else None
            if old is not None and old in allowed:
                charged[old] = charged.get(old, 0) + count
                continue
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
        for old, count in sorted(charged.items()):
            total = count + candidate.get(old, 0)
            if total > allowed[old]:
                problems.append(
                    f"{old}: its continuation(s) hold {total} {label}; "
                    f"the baseline of the base revision allows {allowed[old]}."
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


def provision_home(document: object) -> str | None:
    """``module.source_verification.corpus_citation_path``: the one provision a
    module encodes. Composition modules cite several sources
    (``corpus_citation_paths``) instead, so this is the positive test for a
    provision module."""
    module = document.get("module") if isinstance(document, dict) else None
    verification = module.get("source_verification") if isinstance(module, dict) else None
    path = verification.get("corpus_citation_path") if isinstance(verification, dict) else None
    return path if isinstance(path, str) and path.strip() else None


def is_module_path(path: str) -> bool:
    """A path that ``measure`` reads for composition modules."""
    return (
        path.startswith("us") and "/" in path and path.endswith(".yaml")
        and not path.endswith(".test.yaml") and "/.axiom/" not in f"/{path}"
    )


class Vanished(NamedTuple):
    names: frozenset[str]  # executable rule names at the base revision
    home: str | None


class BaseState(NamedTuple):
    baseline: dict
    added: frozenset[str]    # module paths not in the base tree
    changed: frozenset[str]  # module paths added or modified since the base
    vanished: Mapping[str, Vanished]  # base-listed compositions gone from the tree


def load_base_state(sha: str, git: GitRunner, root: Path, head: str = "HEAD") -> BaseState | None:
    """What the base revision protects; ``None`` only for a verified bootstrap.

    Rename detection is not used: a move is a deletion plus an addition.
    """
    base = read_base_baseline(sha, git)
    if base is None:
        return None
    code, out = git(["diff", "--no-ext-diff", "--no-color", "--no-renames", "-z",
                     "--name-status", sha, head])
    if code:
        raise BaseUnavailable(f"git diff {sha} {head} failed")
    fields = out.split("\0")
    added, changed = set(), set()
    for index in range(0, len(fields) - 1, 2):
        status, path = fields[index], fields[index + 1]
        if not is_module_path(path):
            continue
        if status == "A":
            added.add(path)
        if status in ("A", "M", "T"):
            changed.add(path)
    vanished = {}
    for path in sorted(listed_compositions(base)):
        if (root / path).exists():
            continue
        code, text = git(["show", f"{sha}:{path}"])
        if code:
            raise BaseUnavailable(f"{sha}:{path} is listed by the base baseline but cannot be read")
        try:
            document = _load(text, "module")
        except UnreadableFile as error:
            raise BaseUnavailable(f"{sha}:{path}: {error}") from None
        vanished[path] = Vanished(frozenset(executable_rule_names(document)), provision_home(document))
    return BaseState(base, frozenset(added), frozenset(changed), vanished)


def check_against_base(root: Path, baseline: dict, state: BaseState) -> list[str]:
    """Equality with the candidate baseline and the bound of the base baseline.

    * Paths that either baseline lists are always measured.
    * A changed module that holds an executable rule named like one of a
      vanished base-listed composition, and has no provision home of its own
      (or the vanished file's home), continues that composition: it is
      measured always and charged to the vanished file's allowance.
    * An added module that holds executable rules needs a provision home.
    """
    base = state.baseline
    listed = set(listed_compositions(baseline, base))
    continuations: dict[str, str] = {}
    homeless: list[str] = []
    for path in sorted(state.changed):
        file = root / path
        if not file.is_file():
            continue
        try:
            document = _load(file.read_text(encoding="utf-8", errors="replace"), "module")
        except UnreadableFile as error:
            raise UnreadableFile(f"{path}: {error}") from None
        names = set(executable_rule_names(document))
        if not names:
            continue
        home = provision_home(document)
        for old, vanished in sorted(state.vanished.items()):
            if names & vanished.names and (home is None or home == vanished.home):
                continuations[path] = old
                break
        if path in state.added and home is None:
            homeless.append(
                f"{path}: a new module with {len(names)} executable rule(s) and no "
                "module.source_verification.corpus_citation_path; put each rule in the "
                "module of the provision that states it."
            )
    current = measure(root, frozenset(listed | set(continuations)))
    return (
        mismatches(baseline, current)
        + compare_with_base(base, baseline, current, continuations)
        + homeless
    )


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
