#!/usr/bin/env python3
"""Add the later year's signed rule files to a program's list, and nothing else.

    python tools/extend_program_years.py programs/us/fiit/fy-2026.yaml \\
        --join us:policies/irs/rev-proc-2025-32/capital-gains \\
               us:policies/irs/rev-proc-2026-35/section-3/03

The input is a commit of main (``--main``, by default ``origin/main``). Every
file is read from that commit, never from the working tree, and the results are
written to ``--out`` (by default the repository). The same commit and arguments
give the same bytes. It writes up to three files:

* ``.axiom/dated-rule-series.json``: for each ``--join OLD NEW`` one more yearly
  series, derived from the two files;
* the program file: every module of the later periods of each series that the
  program reaches, through its imports too, at the end of the list for their
  jurisdiction, with one comment above them;
* the record beside it, ``fy-2026.years.json``: the commit, the added modules,
  the stops (dated_rule_stops.py), and the digests of this script, of every rule
  file that the program reaches and of the series entries that it uses.

It never writes a formula, never renames a result and never picks one of two
files that define the same name. Where it would have to, it stops and says why;
the refusals of dated_rule_join.py are among them.

``problems`` is the guard, which tests/test_program_years_guard.py runs. For
every program file, record or series entry that a change touches, it runs the
script again at the commit that the record names, and refuses the change if one
byte differs. So whatever the base has is still there, unless the script itself
writes something else.

A later change to a rule file doesn't undo that. ``outdated`` runs the script
again on the files of today for each record whose digests moved, and only what
comes out counts: the join must still fit and no copied old amount may be new.
The digests say which files moved. A stop that finds nothing any more is fine,
because that is how the repair of a rule file ends it.
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
import textwrap
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import yaml

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_program_artifacts as builder  # noqa: E402
import dated_rule_join as join_tool  # noqa: E402
import dated_rule_stops as stop_tool  # noqa: E402
import provision_rooted_check as base_tool  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SERIES = join_tool.SERIES_PATH.as_posix()
MANIFESTS = PurePosixPath(".axiom/encoding-manifests")
# What decides the bytes. A change may not touch one of these and a program.
SCRIPT = ("extend_program_years.py", "dated_rule_stops.py", "dated_rule_join.py")
GUARD = "tests/test_program_years_guard.py"
GIT = ("git", "--no-replace-objects")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_DAY = dt.timedelta(days=1)
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class YearsError(ValueError):
    """The change isn't one that this script can make."""


# --- the files of a commit, or of a folder ----------------------------------


def git(root: Path, *args: str) -> str:
    ran = subprocess.run([*GIT, "-C", str(root), *args], capture_output=True, text=True)
    if ran.returncode:
        raise YearsError(f"git {' '.join(args[:2])}: {ran.stderr.strip() or 'failed'}")
    return ran.stdout


class Commit:
    """The files of one commit."""

    def __init__(self, root: Path, sha: str) -> None:
        self.root, self.sha = root, sha
        self.read: dict[str, str | None] = {}

    def text(self, path: str) -> str | None:
        if path not in self.read:
            ran = subprocess.run(
                [*GIT, "-C", str(self.root), "cat-file", "blob", f"{self.sha}:{path}"],
                capture_output=True,
            )
            self.read[path] = None if ran.returncode else ran.stdout.decode()
        return self.read[path]

    def beside(self, path: str) -> list[str]:
        """The files in the folder of ``path``."""
        folder = PurePosixPath(path).parent.as_posix()
        listed = git(self.root, "ls-tree", "-z", "--name-only", self.sha, f"{folder}/")
        return [name for name in listed.split("\0") if name]


class Folder:
    """The files of a working tree."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def text(self, path: str) -> str | None:
        file = self.root / path
        return file.read_bytes().decode() if file.is_file() else None

    def beside(self, path: str) -> list[str]:
        folder = (self.root / path).parent
        return sorted(file.relative_to(self.root).as_posix() for file in folder.iterdir())


Tree = Commit | Folder


def module_path(target: str) -> str:
    return builder.module_file(Path(), target).as_posix()


class Modules(Mapping):
    """Module target -> payload, read when asked for. A missing file is refused."""

    def __init__(self, tree: Tree) -> None:
        self.tree = tree
        self.read: dict[str, Mapping[str, Any]] = {}

    def __getitem__(self, target: str) -> Mapping[str, Any]:
        if target not in self.read:
            text = self.tree.text(module_path(target))
            payload = None if text is None else yaml.load(text, Loader=_LOADER)
            if not isinstance(payload, Mapping):
                raise YearsError(f"{target} is needed, but there is no such rule file")
            self.read[target] = payload
        return self.read[target]

    def __iter__(self):
        return iter(self.read)

    def __len__(self) -> int:
        return len(self.read)


def require_signed(tree: Tree, target: str) -> None:
    """Refuse a file that no manifest records with this content.

    The signature of the manifest itself is checked by the shared validator.
    """
    path = module_path(target)
    digest = _sha256((tree.text(path) or "").encode())
    manifest = tree.text((MANIFESTS / path).with_suffix(".json").as_posix())
    applied = json.loads(manifest).get("applied_files", []) if manifest else []
    if {"path": path, "sha256": digest} not in applied:
        raise YearsError(f"{target} isn't signed: no manifest records {path} with this content")


# --- a yearly series from two files -----------------------------------------


def _one_period(
    names: Iterable[str], rules: Mapping[str, Mapping], module: str
) -> tuple[dt.date, dt.date | None]:
    """The days of the last version, which must be the same for every rule."""
    found: dict[tuple, str] = {}
    for name in names:
        version = join_tool._versions(rules[name], f"{module}#{name}")[-1]
        end = version.get("effective_to")
        found.setdefault(
            (
                join_tool._date(version.get("effective_from"), f"{module}#{name}"),
                None if end is None else join_tool._date(end, f"{module}#{name}"),
            ),
            name,
        )
    if len(found) != 1:
        shown = ", ".join(f"{name} {start} to {end}" for (start, end), name in found.items())
        raise YearsError(f"{module} has rules for different periods: {shown}")
    return next(iter(found))


def _year_later(day: dt.date) -> dt.date:
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        raise YearsError(f"no year starts on {day}") from None


def _carried(
    names: Sequence[str], joined: set[str], rules: Mapping[str, Mapping], module: str
) -> dict[str, str]:
    """Rules without a later version -> the tested reason to keep them.

    Such a rule goes on only if it holds no amount and reads a joined rule,
    directly or through another rule that is carried forward.
    """
    reads: dict[str, list[str]] = {}
    for name in names:
        words: set[str] = set()
        for version in join_tool._versions(rules[name], f"{module}#{name}"):
            if "values" in version or stop_tool.written_amounts(version["formula"]):
                raise YearsError(
                    f"{module}#{name} has no later version and holds an amount, so it can't be "
                    "carried forward"
                )
            text = stop_tool._NOT_AMOUNTS.sub(" ", str(version["formula"]))
            words |= set(re.findall(r"[A-Za-z_]\w*", text))
        reads[name] = sorted(words & (joined | set(names)) - {name})
    dated = set(joined)
    while more := {name for name in names if name not in dated and dated & set(reads[name])}:
        dated |= more
    if left := sorted(set(names) - dated):
        raise YearsError(
            f"{module}#{left[0]} has no later version and reads no rule that has one, so there is "
            "no tested reason to carry it forward"
        )
    return {
        name: f"Holds no amount of its own. It reads {_and(reads[name])} by the day that is asked for."
        for name in names
    }


def _and(words: Sequence[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _source(module: str, payload: Mapping, start: dt.date, end: dt.date) -> str:
    stated = (payload.get("module") or {}).get("source_verification") or {}
    paths = stated.get("corpus_citation_paths") or [stated.get("corpus_citation_path")]
    if not all(isinstance(path, str) and path for path in paths):
        raise YearsError(f"{module} doesn't say which source page it encodes")
    return f"{_and(paths)}: {stop_tool.long_date(start)} to {stop_tool.long_date(end)}"


def _agency(module: str) -> str:
    match = re.fullmatch(r"us:policies/([a-z]+)/.+", module)
    if not match:
        raise YearsError(f"{module} isn't in the folder of a federal agency")
    return match[1]


def _same_names_beside(tree: Tree, module: str, names: set[str]) -> None:
    """Refuse a file with a neighbour that defines one of the names too."""
    own = module_path(module)
    for path in tree.beside(own):
        if path == own or not path.endswith(".yaml") or path.endswith(".test.yaml"):
            continue
        payload = yaml.load(tree.text(path) or "", Loader=_LOADER)
        both = names & {rule.get("name") for rule in (payload or {}).get("rules") or ()}
        if both:
            raise YearsError(f"{sorted(both)[0]} is in {own} and in {path}; the script picks none")


def series_entry(old: str, new: str, tree: Tree, modules: Mapping[str, Mapping]) -> dict[str, Any]:
    """The series of two files whose rules have the same names and follow each other."""
    require_signed(tree, new)
    rules = [
        {rule["name"]: rule for rule in join_tool._rules(modules[module])} for module in (old, new)
    ]
    joined = {name for name in rules[0] if name in rules[1]}
    if not joined:
        raise YearsError(f"{old} and {new} have no rule name in common")
    for module in (old, new):
        _same_names_beside(tree, module, joined)
    before, stated = _one_period(sorted(joined), rules[0], old)
    start, end = _one_period(sorted(joined), rules[1], new)
    if end is None:
        raise YearsError(f"{new} doesn't state the last day of its year")
    if _year_later(before) != start or _year_later(start) != end + _DAY:
        raise YearsError(f"{before} and {start} to {end} aren't two years that follow each other")
    if stated not in (None, start - _DAY):
        raise YearsError(f"{old} ends on {stated}, and {new} starts on {start}")
    carried = _carried([name for name in rules[0] if name not in joined], joined, rules[0], old)
    entry = {
        "id": f"{_agency(old)}-{old.rsplit('/', 1)[1]}",
        "periods": [
            {
                "from": before.isoformat(),
                "to": (start - _DAY).isoformat(),
                "source": _source(old, modules[old], before, start - _DAY),
                "modules": [old],
                **({"carried_forward": carried} if carried else {}),
            },
            {
                "from": start.isoformat(),
                "to": end.isoformat(),
                "source": _source(new, modules[new], start, end),
                "modules": [new],
            },
        ],
    }
    # The join compares kinds, units, index, keys and dates, and has the last word.
    series = join_tool.parse_series({"format": join_tool.SERIES_FORMAT, "series": [entry]})
    join_tool.join_dated_rules(series, (old, new), {m: modules[m] for m in (old, new)})
    return entry


def with_series(text: str, pairs: Iterable[tuple[str, str]], tree: Tree) -> str:
    """The series file with one more entry for each pair, in the order of the ids."""
    modules = Modules(tree)
    document = json.loads(text)
    entries = document["series"]
    for old, new in pairs:
        entry = series_entry(old, new, tree, modules)
        place = bisect.bisect_left([other["id"] for other in entries], entry["id"])
        entries.insert(place, entry)
    join_tool.parse_series(document)  # Refuses an id or a module that is there twice.
    return json.dumps(document, indent=2) + "\n"


# --- the program's list -----------------------------------------------------


def program_roots(payload: Mapping) -> tuple[str, ...]:
    """The modules that a program file lists, as the build reads them."""
    scopes = {
        key: value
        for key, value in payload["scope"].items()
        if key not in ("jurisdictions", "include", "exclude")
    }
    return builder.spec_import_roots(
        SimpleNamespace(program=payload["program"], import_scopes=lambda: scopes)
    )


def _year(start: dt.date, end: dt.date) -> str:
    if (start.month, start.day, end.month, end.day) == (1, 1, 12, 31):
        return str(start.year)
    if (start.month, start.day, end.month, end.day) == (10, 1, 9, 30):
        return f"fiscal {end.year}"
    return f"{stop_tool.long_date(start)} to {stop_tool.long_date(end)}"


def _comment(agency: str, before: join_tool.SeriesPeriod, period: join_tool.SeriesPeriod) -> str:
    return (
        f"{agency.upper()}'s amounts for {_year(period.start, period.end)}, from "
        f"{period.start:%B %Y}. The build joins them by date with the "
        f"{_year(before.start, before.end)} ones ({SERIES})."
    )


def _later_modules(
    all_series: Iterable[join_tool.Series], scope: frozenset[str]
) -> list[tuple[str, str]]:
    """(comment, module) for each module of a later period that ``scope`` lacks."""
    missing = []
    for series in all_series:
        used = [i for i, period in enumerate(series.periods) if scope & set(period.modules)]
        if not used:
            continue
        for index in range(used[0] + 1, len(series.periods)):
            period = series.periods[index]
            for module in period.modules:
                if module not in scope:
                    comment = _comment(_agency(module), series.periods[index - 1], period)
                    missing.append((comment, module))
    return missing


def _with_modules(text: str, program: str, additions: Sequence[tuple[str, str]]) -> str:
    """The program file with the modules at the end of the list for their jurisdiction."""
    if "\r" in text:
        raise YearsError("the program file has Windows line ends")
    payload = yaml.safe_load(text)
    document = yaml.compose(text, Loader=yaml.SafeLoader)
    scope = next(value for key, value in document.value if key.value == "scope")
    lists = {key.value: value for key, value in scope.value}
    country = program.split("/", 1)[0].split("-", 1)[0]
    outside = [module for _, module in additions if module.split(":", 1)[0] != country]
    listed = lists.get("federal")
    if outside or not isinstance(listed, yaml.SequenceNode) or listed.flow_style or not listed.value:
        raise YearsError("the program file has no plain list for these modules")
    lines = text.split("\n")
    last = listed.value[-1].end_mark.line
    head = re.match(r"( *)- ", lines[last])
    if not head:
        raise YearsError(f"line {last + 1} of the program file isn't one plain list entry")
    indent = head[1]
    added: list[str] = []
    for comment in dict.fromkeys(comment for comment, _ in additions):
        added += textwrap.wrap(
            comment,
            width=79,
            initial_indent=f"{indent}# ",
            subsequent_indent=f"{indent}# ",
            break_long_words=False,
            break_on_hyphens=False,
        )
        added += [f"{indent}- {m.split(':', 1)[1]}" for other, m in additions if other == comment]
    result = "\n".join([*lines[: last + 1], *added, *lines[last + 1 :]])
    paths = [line[len(indent) + 2 :] for line in added if line.startswith(f"{indent}- ")]
    payload["scope"]["federal"] += paths
    if yaml.safe_load(result) != payload:
        raise YearsError("the list didn't come out as intended")
    return result


def _amounts_in_program(payload: Mapping) -> set[Decimal]:
    """Numbers in the program's own transformations, which no stop can end."""
    found, pending = set(), [payload.get("transformations")]
    while pending:
        item = pending.pop()
        if isinstance(item, Mapping):
            pending += item.values()
        elif isinstance(item, list):
            pending += item
        elif item is not None and not isinstance(item, bool):
            found |= set(stop_tool.written_amounts(item))
    return found


class _Source:
    """A module's text under the name that a message shows."""

    def __init__(self, tree: Tree, target: str) -> None:
        self.name, self.text = module_path(target), tree.text(module_path(target))

    def read_text(self) -> str:
        return self.text or ""


def _reach(
    payload: Mapping, all_series: Sequence[join_tool.Series], modules: Modules
) -> tuple[tuple[str, ...], tuple[stop_tool.Stop, ...]]:
    """The modules and the stops of a program, once the join accepts it."""
    scope = join_tool.import_closure(program_roots(payload), modules)
    join = join_tool.join_dated_rules(all_series, scope, modules)
    stops = stop_tool.find_stops(join, all_series, scope, modules)
    for target in sorted({*(join.payloads if join else ()), *(s.rule.split("#")[0] for s in stops)}):
        join_tool.refuse_scalars_a_rewrite_changes(_Source(modules.tree, target))
    if join:
        changing = stop_tool.changing_amounts(join, all_series)
        if both := sorted(_amounts_in_program(payload) & changing):
            raise YearsError(f"the program file itself has an amount that changes: {both[0]}")
    return scope, stops


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _inputs(tree: Tree, scope: Iterable[str], series_text: str) -> dict[str, Any]:
    """The digests of what decided the result: script, rule files, series entries."""
    reached = set(scope)
    return {
        "script": {
            f"tools/{name}": _sha256(Path(__file__).with_name(name).read_bytes()) for name in SCRIPT
        },
        "files": {
            module_path(target): _sha256(tree.text(module_path(target)).encode())
            for target in sorted(reached)
        },
        "series": {
            entry["id"]: _sha256(json.dumps(entry, sort_keys=True).encode())
            for entry in json.loads(series_text)["series"]
            if any(reached & set(period["modules"]) for period in entry["periods"])
        },
    }


def extended(
    spec: str, text: str, record: str | None, series_text: str, tree: Tree, commit: str
) -> dict[str, str]:
    """The program file and its record; empty when there is nothing to add.

    ``text`` and ``record`` are the program file and its record before.
    """
    all_series = join_tool.parse_series(json.loads(series_text))
    modules = Modules(tree)
    additions: dict[str, str] = {}  # module -> the comment above it
    payload = yaml.safe_load(text)
    roots = program_roots(payload)
    while missing := _later_modules(
        all_series, frozenset(join_tool.import_closure((*roots, *additions), modules))
    ):
        additions.update({module: comment for comment, module in missing})
    additions = dict(sorted(additions.items()))
    for module in additions:
        require_signed(tree, module)
    result = text
    if additions:
        result = _with_modules(text, payload["program"], [(c, m) for m, c in additions.items()])
    scope, stops = _reach(yaml.safe_load(result), all_series, modules)
    stated = [stop.as_json() for stop in stops]
    if not additions and stated == (json.loads(record)["stops"] if record else []):
        return {}
    content = {
        "format": stop_tool.RECORD_FORMAT,
        "program": spec,
        "main": commit,
        "added": list(additions),
        "stops": stated,
        **_inputs(tree, scope, series_text),
    }
    return {spec: result, record_name(spec): json.dumps(content, indent=2) + "\n"}


def record_name(spec: str) -> str:
    return stop_tool.record_path(Path(spec)).as_posix()


# --- the guard --------------------------------------------------------------


def _same(path: str, written: str | None, found: str | None) -> list[str]:
    if written == found:
        return []
    if written is None or found is None:
        return [f"{path}: {'the script writes it, the change lacks it' if written else 'the script writes no such change'}"]
    ours, theirs = written.split("\n"), found.split("\n")
    line = next((i for i, pair in enumerate(zip(ours, theirs)) if pair[0] != pair[1]), min(len(ours), len(theirs)))
    shown = [(lines + ["(end of file)"])[line].strip()[:120] for lines in (ours, theirs)]
    return [f"{path}, line {line + 1}: the script writes {shown[0]!r}, the change has {shown[1]!r}"]


def _pairs(base: str, head: str) -> list[tuple[str, str]]:
    """The two files of each series entry that ``base`` lacks."""
    known = {entry["id"] for entry in json.loads(base)["series"]}
    pairs = []
    for entry in json.loads(head)["series"]:
        if entry["id"] not in known:
            modules = [period["modules"] for period in entry["periods"]]
            if [len(listed) for listed in modules] != [1, 1]:
                raise YearsError(f"{entry['id']} isn't a series of two files")
            pairs.append((modules[0][0], modules[1][0]))
    return pairs


def changes_to_check(root: Path, env: Mapping[str, str]) -> tuple[list[tuple[str, Tree]], str]:
    """The changes of this run, each from a base commit to a tree, and a note.

    GitHub names the base in the event (provision_rooted_check.resolve_base).
    A pull request is one change: from main to GitHub's merge of the two. A merge
    group and a push are one change for each commit on the first-parent line, so
    several pull requests in one run are looked at one by one. Elsewhere it is
    the working tree against the merge base with ``origin/main``.

    A base that can't be read raises an error. The list is empty only for an
    event that carries no change, and the note then says so.
    """
    in_ci = env.get("GITHUB_ACTIONS") == "true"
    named = base_tool.resolve_base(env, base_tool.git_runner(root))
    if named.sha is None:
        if in_ci:
            return [], named.reason
        raise base_tool.Unreadable(named.reason)
    head, *parents = git(root, "rev-list", "--parents", "-n", "1", "HEAD").split()
    if not in_ci or env.get("GITHUB_EVENT_NAME") == "pull_request":
        tree = Commit(root, head) if in_ci else Folder(root)
        base = git(root, "merge-base", named.sha, head).strip()
        if in_ci and len(parents) == 2:
            event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
            if parents[1] == event["pull_request"]["head"]["sha"]:
                base = parents[0]
        return [(base, tree)], named.reason
    line = git(root, "rev-list", "--first-parent", "--reverse", f"{named.sha}..{head}").split()
    steps = list(zip([named.sha, *line], line))
    for base, commit in steps:
        if git(root, "rev-parse", "--verify", f"{commit}^1").strip() != base:
            raise YearsError(f"the history from {head} doesn't lead back to {named.sha}")
    return [(base, Commit(root, commit)) for base, commit in steps], named.reason


def changed_paths(root: Path, base: str, head: Tree) -> list[str]:
    watched = ("programs", SERIES, *(f"tools/{name}" for name in SCRIPT), GUARD)
    to = [head.sha] if isinstance(head, Commit) else []
    listed = git(root, "diff", "--name-only", "-z", "--no-renames", base, *to, "--", *watched)
    if isinstance(head, Folder):
        listed += git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", *watched)
    return sorted(filter(None, listed.split("\0")))


def problems(root: Path, base: str, head: Tree) -> list[str]:
    """Why the change from the commit ``base`` to ``head`` isn't this script's work.

    Only program files, their records and the series file are looked at; the rest
    of the change isn't judged here.
    """
    changed = set(changed_paths(root, base, head))
    specs = {
        path.removesuffix(stop_tool.RECORD_SUFFIX) + ".yaml"
        if path.endswith(stop_tool.RECORD_SUFFIX)
        else path
        for path in changed
        if path.startswith("programs/") and path.endswith((".yaml", ".yml", stop_tool.RECORD_SUFFIX))
    }
    if not specs and SERIES not in changed:
        return []
    own = sorted(changed & {*(f"tools/{name}" for name in SCRIPT), GUARD})
    if own:
        return [f"{own[0]} changes together with a program file or the series; make two changes of it"]
    found: list[str] = []
    try:
        series_text = head.text(SERIES) or ""
        if SERIES in changed:
            old = Commit(root, base).text(SERIES) or ""
            found += _same(SERIES, with_series(old, _pairs(old, series_text), head), series_text)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return [f"{SERIES}: {error}"]
    for spec in sorted(specs):
        try:
            found += _program_problems(root, base, head, spec, series_text)
        except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
            found.append(f"{spec}: {error}")
    return found


def _program_problems(root: Path, base: str, head: Tree, spec: str, series_text: str) -> list[str]:
    before = Commit(root, base)
    old, new, name = before.text(spec), head.text(spec), record_name(spec)
    if old is None or new is None:
        return [f"{spec}: the script neither {'makes' if old is None else 'removes'} a program file"]
    record = head.text(name)
    if record is None:
        return [f"{spec}: no record {name}; tools/extend_program_years.py writes it"]
    commit = json.loads(record)["main"]
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        return [f"{name}: main isn't a commit id"]
    try:
        git(root, "merge-base", "--is-ancestor", commit, base)
    except YearsError:
        return [f"{name}: {commit} isn't a commit of main before this change"]
    source = Commit(root, commit)
    if (source.text(spec), source.text(name)) != (old, before.text(name)):
        return [f"{spec}: main has another version than {commit} has; run the script again"]
    written = extended(spec, old, source.text(name), series_text, source, commit)
    return _same(spec, written.get(spec, old), new) + _same(
        name, written.get(name, source.text(name)), record
    )


def outdated(tree: Tree, records: Iterable[str]) -> list[str]:
    """Records whose program would come out wrong with the rule files of ``tree``."""
    series_text = tree.text(SERIES) or ""
    all_series = join_tool.parse_series(json.loads(series_text))
    modules = Modules(tree)
    found = []
    for path in records:
        record = json.loads(tree.text(path) or "")
        try:
            payload = yaml.safe_load(tree.text(record["program"]) or "")
            scope = join_tool.import_closure(program_roots(payload), modules)
            now = _inputs(tree, scope, series_text)
            if all(record[part] == now[part] for part in now):
                continue
            _, stops = _reach(payload, all_series, modules)
            named = {stop["rule"] for stop in record["stops"]}
            wrong = [f"{stop.rule}: {stop.reason}" for stop in stops if stop.rule not in named]
        except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
            wrong = [str(error)]
            now = {"files": {}}
        moved = sorted(p for p, digest in now["files"].items() if record["files"].get(p) != digest)
        found += [f"{path}: {reason} (moved since: {', '.join(moved) or 'unknown'})" for reason in wrong]
    return found


# --- the command ------------------------------------------------------------


def written_files(
    tree: Tree, commit: str, specs: Sequence[str], pairs: Sequence[tuple[str, str]]
) -> dict[str, str]:
    """Every file that the script writes for these arguments: path -> text."""
    written = {}
    series_text = tree.text(SERIES) or ""
    if pairs:
        written[SERIES] = series_text = with_series(series_text, pairs, tree)
    for spec in specs:
        text = tree.text(spec)
        if text is None:
            raise YearsError(f"{commit} has no {spec}")
        written |= extended(spec, text, tree.text(record_name(spec)), series_text, tree, commit)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("specs", nargs="*", help="program files, for example programs/us/fiit/fy-2026.yaml")
    parser.add_argument("--join", nargs=2, action="append", default=[], metavar=("OLD", "NEW"))
    parser.add_argument("--main", default="origin/main", help="the commit of main to read")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, help="where to write (default: --root)")
    args = parser.parse_args(argv)
    try:
        commit = git(args.root, "rev-parse", "--verify", f"{args.main}^{{commit}}").strip()
        pairs = [tuple(pair) for pair in args.join]
        written = written_files(Commit(args.root, commit), commit, args.specs, pairs)
    except (ValueError, yaml.YAMLError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for path, text in written.items():
        file = (args.out or args.root) / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode())
        print(f"wrote {path}")
        if path.endswith(stop_tool.RECORD_SUFFIX):
            record = json.loads(text)
            for module in record["added"]:
                print(f"  added {module}")
            for stop in record["stops"]:
                print(f"  stops {stop['rule']} on {stop['last_day']}: {stop['reason']}")
    if not written:
        print("nothing to add")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
