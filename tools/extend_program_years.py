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
  series, derived from the two files. Where the later paper has the old file's
  amounts in several files, ``NEW`` is all of them;
* the program file: every module of the later periods of each series that the
  program reaches, through its imports too, at the end of the list for their
  jurisdiction, with one comment above them;
* the record, ``.axiom/program-years/us/fiit/fy-2026.json``: the commit, the added
  modules, the stops (dated_rule_stops.py), the open amounts with their issues, and
  the digests of this script, of every rule file that the program reaches and of
  the series entries that it uses.

It never writes a formula, never renames a result and never picks one of two
files that define the same name. Where it would have to, it stops and says why;
the refusals of dated_rule_join.py are among them.

It also writes nothing while an amount is open. Somebody has to look at it, and
name the issue that covers it. There are two kinds:

* a new amount that is printed in a later file and that no rule reads. The program
  would come out without it, and maybe with an old one;
* a State's amount that starts in the old year and has no end. It may be last
  year's, and the script can't tell.

    --issue rulespec-us#1394 \\
        us:policies/usda/fns/snap-fy2027-cola/page-5#snap_minimum_allotment_48_states_dc

``findings`` is the guard, which tests/test_program_years_guard.py runs, with the
copy of this script that the base has. It has two parts. ``problems``: for
every program file or record that a change touches, it runs the script again at
the commit that the record names, and refuses the change if one byte differs. A
new series entry is derived again from the change's own files. So whatever
the base has is still there, unless the script itself writes something else. The
one other change that passes gives the later year up: back to the last program
file on main that had none, without a record.

``outdated`` asks for every record whether the script would write more with the
rule files and the series of today: a later file, a stop, or an open amount. A
change to a rule file that brings one of these needs a new record in the same
change. Commit the rule file, run the script with ``--main HEAD``, and commit what
it writes. A change to this script alone needs none: the next run writes it. A
stop that finds nothing any more is fine, because that is how the repair of a
rule file ends it.
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import functools
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import textwrap
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any, NamedTuple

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
# What decides the bytes.
SCRIPT = (
    "tools/extend_program_years.py",
    "tools/dated_rule_stops.py",
    "tools/dated_rule_join.py",
    "tools/build_program_artifacts.py",
)
# A change may not touch one of these, or a conftest.py, and a program.
OWN = (
    *SCRIPT,
    "tools/provision_rooted_check.py",
    "tests/test_program_years_guard.py",
    "tests/test_extend_program_years.py",
    ".github/workflows/repository-checks.yml",
    ".axiom/workflow-toolchain.toml",
)
# An amount for another place isn't one that a State's program should read.
PLACES = {"alaska": "us-ak", "guam": "us-gu", "hawaii": "us-hi", "virgin_islands": "us-vi"}
GIT = ("git", "--no-replace-objects")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_ISSUE = re.compile(r"[a-z0-9][a-z0-9.-]*#[1-9][0-9]*")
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


@functools.lru_cache(maxsize=None)
def _reader(root: Path) -> subprocess.Popen:
    """One Git process that answers every question for a file of a commit."""
    command = [*GIT, "-C", str(root), "cat-file", "--batch"]
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def _blob(root: Path, name: str) -> str | None:
    """The content of ``commit:path``; None if there is no such file."""
    if "\n" in name:  # It would be two questions.
        raise YearsError(f"{name!r} has a line break")
    reader = _reader(root)
    reader.stdin.write(f"{name}\n".encode())
    reader.stdin.flush()
    answer = reader.stdout.readline().decode()
    if answer == f"{name} missing\n":
        return None
    if len(answer.split()) != 3:
        raise YearsError(f"git cat-file gave no file for {name}: {answer.strip() or 'no answer'}")
    kind, size = answer.split()[1:]
    content = reader.stdout.read(int(size))
    reader.stdout.read(1)
    if kind != "blob":
        raise YearsError(f"{name} isn't a file")
    return content.decode()


class Commit:
    """The files of one commit."""

    def __init__(self, root: Path, sha: str) -> None:
        self.root, self.sha = root, sha
        self.read: dict[str, str | None] = {}

    def text(self, path: str) -> str | None:
        if path not in self.read:
            self.read[path] = _blob(self.root, f"{self.sha}:{path}")
        return self.read[path]

    def under(self, folder: str) -> list[str]:
        """Every file in ``folder`` and below."""
        listed = git(self.root, "ls-tree", "-r", "-z", "--name-only", self.sha, f"{folder}/")
        return [name for name in listed.split("\0") if name]


class Folder:
    """The files of a working tree."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def text(self, path: str) -> str | None:
        file = self.root / path
        return file.read_bytes().decode() if file.is_file() else None

    def under(self, folder: str) -> list[str]:
        files = (file for file in (self.root / folder).rglob("*") if file.is_file())
        return sorted(file.relative_to(self.root).as_posix() for file in files)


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


# In a rule that is carried forward only zero and a code of one digit are no
# amount: the key of a match, the row of a table, what something must equal.
_ONE_DIGIT = re.compile(
    r"""\#[^\n]*|^\s*-?\d\s*=>|\[\s*\d\s*\]|[=!]=\s*-?\d(?![\d_.])|(?<![\w.])0(?![\w.])""", re.MULTILINE
)


# Words of the formula language. A formula of nothing else states something itself.
_WORDS = frozenset({"and", "or", "not", "if", "elif", "else", "in", "is", "true", "false", "none", "null", "match"})


def _asks(formula: Any) -> bool:
    """Whether a formula reads anything: a rule, or a fact that somebody states."""
    return any(word.lower() not in _WORDS for word in stop_tool.names_in(formula))


def _has_number(formula: Any) -> bool:
    """Whether a formula has a number, also in a text such as a date."""
    return bool(re.search(r"(?<!\w)\.?\d", _ONE_DIGIT.sub(" ", str(formula))))


def _carried(
    names: Sequence[str], joined: set[str], rules: Mapping[str, Mapping], module: str
) -> dict[str, str]:
    """Rules without a later version -> the tested reason to keep them.

    Such a rule goes on only if it holds no amount and either reads a joined rule,
    directly or through another rule that is carried forward, or reads no rule of
    its file at all: then it only asks what is stated, for example the filing status,
    and the year changes nothing in it.
    """
    reads: dict[str, list[str]] = {}
    for name in names:
        words: set[str] = set()
        for version in join_tool._versions(rules[name], f"{module}#{name}"):
            if "values" in version or _has_number(version["formula"]):
                raise YearsError(
                    f"{module}#{name} has no later version and holds an amount, so it can't be "
                    "carried forward"
                )
            if not _asks(version["formula"]):
                raise YearsError(
                    f"{module}#{name} has no later version and states something itself, so it "
                    "can't be carried forward"
                )
            words |= stop_tool.names_in(version["formula"])
        reads[name] = sorted(words & (joined | set(names)) - {name})
    dated = joined | {name for name in names if not reads[name]}
    while more := {name for name in names if name not in dated and dated & set(reads[name])}:
        dated |= more
    if left := sorted(set(names) - dated):
        raise YearsError(
            f"{module}#{left[0]} has no later version and reads no rule that has one, so there is "
            "no tested reason to carry it forward"
        )
    return {
        name: f"Holds no amount of its own. It reads {_and(reads[name])} by the day that is asked for."
        if reads[name]
        else "Holds no amount of its own and reads no rule of this file. It only asks what is stated."
        for name in names
    }


def _and(words: Sequence[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _source(files: Sequence[str], modules: Mapping[str, Mapping], start: dt.date, end: dt.date) -> str:
    pages: list[str] = []
    for module in files:
        stated = (modules[module].get("module") or {}).get("source_verification") or {}
        paths = stated.get("corpus_citation_paths") or [stated.get("corpus_citation_path")]
        if not all(isinstance(path, str) and path for path in paths):
            raise YearsError(f"{module} doesn't say which source page it encodes")
        pages += paths
    return f"{_and(pages)}: {stop_tool.long_date(start)} to {stop_tool.long_date(end)}"


def _agency(module: str) -> str:
    match = re.fullmatch(r"us:policies/([a-z]+)/.+", module)
    if not match:
        raise YearsError(f"{module} isn't in the folder of a federal agency")
    return match[1]


def _refuse_a_second_file(
    tree: Tree, module: str, names: set[str], first: dt.date, last: dt.date
) -> None:
    """Refuse if another file of the agency has one of the names from the same days on."""
    own = module_path(module)
    for path in tree.under(f"us/policies/{_agency(module)}"):
        text = "" if path.endswith(".test.yaml") or not path.endswith(".yaml") else tree.text(path)
        if path == own or not any(name in text for name in names):
            continue
        for at, rule in stop_tool.rules_of(path, yaml.load(text, Loader=_LOADER) or {}):
            for version in rule.get("versions") or () if rule["name"] in names else ():
                if first <= join_tool._date(version.get("effective_from"), at) <= last:
                    raise YearsError(f"{rule['name']} is in {own} and in {path}; the script picks none")


def series_entry(old: str, new: Sequence[str], tree: Tree, modules: Mapping[str, Mapping]) -> dict[str, Any]:
    """The series of an old file and the later files that have its rule names anew."""
    named = {rule["name"]: rule for rule in join_tool._rules(modules[old])}
    joined: set[str] = set()
    periods: dict[tuple[dt.date, dt.date | None], str] = {}
    for module in new:
        require_signed(tree, module)
        if _agency(old) != _agency(module):
            raise YearsError(f"{old} and {module} are from two agencies")
        later = {rule["name"]: rule for rule in join_tool._rules(modules[module])}
        common = named.keys() & later.keys()
        if not common:
            raise YearsError(f"{old} and {module} have no rule name in common")
        periods.setdefault(_one_period(sorted(common), later, module), module)
        joined |= common
    if len(periods) != 1:
        shown = ", ".join(f"{module} {start} to {end}" for (start, end), module in periods.items())
        raise YearsError(f"the later files are for different periods: {shown}")
    ((start, end), first) = next(iter(periods.items()))
    before, stated = _one_period(sorted(joined), named, old)
    if end is None:
        raise YearsError(f"{first} doesn't state the last day of its year")
    if _year_later(before) != start or _year_later(start) != end + _DAY:
        raise YearsError(f"{before} and {start} to {end} aren't two years that follow each other")
    if stated not in (None, start - _DAY):
        raise YearsError(f"{old} ends on {stated}, and {first} starts on {start}")
    _refuse_a_second_file(tree, old, joined, before, start - _DAY)
    for module in new:
        own = {rule["name"] for rule in join_tool._rules(modules[module])}
        _refuse_a_second_file(tree, module, joined & own, start, end)
    carried = _carried([name for name in named if name not in joined], joined, named, old)
    entry = {
        "id": f"{_agency(old)}-{old.rsplit('/', 1)[1]}",
        "periods": [
            {
                "from": before.isoformat(),
                "to": (start - _DAY).isoformat(),
                "source": _source([old], modules, before, start - _DAY),
                "modules": [old],
                **({"carried_forward": carried} if carried else {}),
            },
            {
                "from": start.isoformat(),
                "to": end.isoformat(),
                "source": _source(new, modules, start, end),
                "modules": list(new),
            },
        ],
    }
    # The join compares kinds, units, index, keys and dates, and has the last word.
    series = join_tool.parse_series({"format": join_tool.SERIES_FORMAT, "series": [entry]})
    join_tool.join_dated_rules(series, (old, *new), {m: modules[m] for m in (old, *new)})
    return entry


def with_series(text: str, pairs: Iterable[Sequence[str]], tree: Tree) -> str:
    """The series file with one more entry for each pair, in the order of the ids."""
    modules = Modules(tree)
    document = json.loads(text)
    entries = document["series"]
    for old, *new in pairs:
        entry = series_entry(old, new, tree, modules)
        place = bisect.bisect_left([other["id"] for other in entries], entry["id"])
        entries.insert(place, entry)
    join_tool.parse_series(document)  # Refuses an id or a module that is there twice.
    return _json(document)


def _json(content: Any) -> str:
    return json.dumps(content, indent=2) + "\n"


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


def _names_read(rule: Mapping) -> set[str]:
    return set().union(*(stop_tool.names_in(v.get("formula")) for v in rule.get("versions") or ()))


def _printed(rule: Mapping) -> dict[Any, Decimal]:
    return stop_tool.printed_amounts(rule, rule["versions"][-1])


def _unread(
    payload: Mapping,
    all_series: Iterable[join_tool.Series],
    scope: frozenset[str],
    modules: Mapping[str, Mapping],
) -> dict[str, str | None]:
    """Each later rule with a new amount that nothing reads -> why that is right.

    None where there is no tested reason. Read is what the program file names, or
    a rule outside the yearly files, or a yearly rule that is read itself. An amount
    is new unless the rule before it, with the same name, has the same.
    """
    yearly: dict[str, list[Mapping]] = {}  # name -> the rule in each period
    later: list[tuple[str, Mapping, Mapping | None]] = []  # with the rule before it
    members: set[str] = set()
    for series in all_series:
        used = [period for period in series.periods if period.modules[0] in scope]
        for period in used:
            members |= set(period.modules)
            for module in period.modules:
                for at, rule in stop_tool.rules_of(module, modules[module]):
                    known = yearly.setdefault(rule["name"], [])
                    if period is not used[0]:
                        later.append((at, rule, known[-1] if known else None))
                    known.append(rule)
    program = {key: value for key, value in payload.items() if key != "scope"}
    pending = set(re.findall(r"[A-Za-z_]\w*", json.dumps(program, default=str)))
    for module in scope - members:
        for rule in modules[module].get("rules") or ():
            pending |= _names_read(rule)
    read: set[str] = set()
    while pending := (pending & yearly.keys()) - read:
        read |= pending
        pending = set().union(*(_names_read(rule) for name in pending for rule in yearly[name]))
    found: dict[str, str | None] = {}
    for at, rule, before in later:
        amounts = _printed(rule)
        if rule["name"] in read or not amounts or (before and _printed(before) == amounts):
            continue
        page = at.split("#")[0]
        same = [
            other["name"]
            for where, other, _ in later
            if where.split("#")[0] == page
            and other["name"] in read
            and set(amounts.values()) <= set(_printed(other).values())
        ]
        if same and len(set(amounts.values())) > 1:
            found[at] = f"{min(same)} has the same amounts and is read."
        else:
            found[at] = _for_another_place(rule["name"], payload["program"].split("/")[0])
    return dict(sorted(found.items()))


_WIDER = re.compile(r"48_states|except|exclud|other_than|outside")  # Not only for the place it names.


def _for_another_place(name: str, jurisdiction: str) -> str | None:
    named = {code for place, code in PLACES.items() if f"_{place}_" in f"_{name}_"}
    if "-" not in jurisdiction or not named or jurisdiction in named or _WIDER.search(name):
        return None
    return f"It is for {', '.join(sorted(named))}, and the program is for {jurisdiction}."


class _Result(NamedTuple):
    scope: tuple[str, ...]
    joined: bool
    stops: list[dict[str, Any]]
    unread: dict[str, str | None]
    state: dict[str, tuple[str, ...]]


def _result(
    payload: Mapping,
    all_series: Sequence[join_tool.Series],
    modules: Modules,
    recorded: Iterable[Mapping[str, Any]],
) -> _Result:
    """What the program reaches, stops and leaves open, once the join accepts it."""
    scope = join_tool.import_closure(program_roots(payload), modules)
    join = join_tool.join_dated_rules(all_series, scope, modules)
    if not join:
        return _Result(scope, False, [], {}, {})
    stops = stop_tool.find_stops(join, all_series, scope, modules, recorded)
    for target in sorted({*join.payloads, *(stop.rule.split("#")[0] for stop in stops)}):
        join_tool.refuse_scalars_a_rewrite_changes(_Source(modules.tree, target))
    if both := sorted(_amounts_in_program(payload) & stop_tool.changing_amounts(join, all_series)):
        raise YearsError(f"the program file itself has an amount that changes: {both[0]}")
    unread = _unread(payload, all_series, frozenset(scope), modules)
    stopped = {stop.rule for stop in stops}
    state = stop_tool.state_amounts(join, all_series, scope, modules)
    state = {at: amounts for at, amounts in state.items() if at not in stopped}
    return _Result(scope, True, [stop.as_json() for stop in stops], unread, state)


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _inputs(tree: Tree, scope: Iterable[str], series_text: str) -> dict[str, Any]:
    """The digests of what decided the result: script, rule files, series entries."""
    reached = set(scope)
    return {
        "script": {name: _sha256((ROOT / name).read_bytes()) for name in SCRIPT},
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


# The parts of a record. ``files`` and ``series`` decide whether it still fits. A
# script with one part more has to read the older records too.
_PARTS = ("program", "commit", "added", "stops", "unread", "state_amounts", "script", "files", "series")


def _parsed(text: str | None, name: str) -> dict[str, Any]:
    """A record; an error in words for anything else."""
    try:
        record = json.loads(text or "")
    except ValueError:
        record = None
    known = isinstance(record, dict) and record.get("format") == stop_tool.RECORD_FORMAT
    if not known or not all(part in record for part in _PARTS):
        raise YearsError(f"{name} isn't a record that tools/extend_program_years.py wrote")
    return record


def _issues(record: Mapping[str, Any] | None) -> dict[str, str]:
    """Rule -> the issue that a record names for its open amount."""
    entries = [*record["unread"], *record["state_amounts"]] if record else ()
    return {entry["rule"]: entry["issue"] for entry in entries if "issue" in entry}


def _open_amounts(
    result: _Result, issues: Mapping[str, str], modules: Mapping[str, Mapping]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The unread and the State amounts, each with a tested reason or an issue.

    One without is refused.
    """
    missing: dict[str, list[str]] = {}

    def issue(at: str, amounts: Iterable, question: str) -> str | None:
        if at not in issues:
            missing.setdefault(question, []).append(f"{at} ({', '.join(map(str, amounts))})")
        elif not isinstance(issues[at], str) or not _ISSUE.fullmatch(issues[at]):
            raise YearsError(f"{issues[at]!r} for {at} isn't an issue, such as rulespec-us#1394")
        return issues.get(at)

    unread: list[dict[str, Any]] = []
    for at, reason in result.unread.items():
        if reason:
            unread.append({"rule": at, "reason": reason})
            continue
        module, name = at.split("#")
        (rule,) = [r for _, r in stop_tool.rules_of(module, modules[module]) if r["name"] == name]
        named = issue(at, _printed(rule).values(), "no rule reads these new amounts")
        unread.append({"rule": at, "issue": named})
    question = "these State amounts start in the old year and have no end"
    state = [
        {"rule": at, "amounts": list(amounts), "issue": issue(at, amounts, question)}
        for at, amounts in result.state.items()
    ]
    if missing:
        listed = ". And ".join(f"{question}: {'; '.join(rules)}" for question, rules in missing.items())
        raise YearsError(f"Name the issue that covers each, with --issue ISSUE RULE: {listed}")
    return unread, state


def extended(
    spec: str,
    text: str,
    record: str | None,
    series_text: str,
    tree: Tree,
    commit: str,
    issues: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The program file and its record; empty when there is nothing to add.

    ``text`` and ``record`` are the program file and its record before. ``issues``
    names the issue for an open amount; the record keeps them.
    """
    all_series = join_tool.parse_series(json.loads(series_text))
    modules = Modules(tree)
    earlier = None if record is None else _parsed(record, stop_tool.record_name(spec))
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
    if additions:
        text = _with_modules(text, payload["program"], [(c, m) for m, c in additions.items()])
    result = _result(yaml.safe_load(text), all_series, modules, earlier["stops"] if earlier else ())
    unread, state = _open_amounts(result, {**_issues(earlier), **(issues or {})}, modules)
    found = {"stops": result.stops, "unread": unread, "state_amounts": state}
    if not additions and (all(earlier[part] == found[part] for part in found) if earlier else not result.joined):
        return {}
    content = {
        "format": stop_tool.RECORD_FORMAT,
        "program": spec,
        "commit": commit,
        "added": [*(earlier["added"] if earlier else ()), *additions],
        **found,
        **_inputs(tree, result.scope, series_text),
    }
    return {spec: text, stop_tool.record_name(spec): _json(content)}


# --- the guard --------------------------------------------------------------


def _same(path: str, written: str | None, found: str | None) -> list[str]:
    if written == found:
        return []
    if found is None:
        return [f"{path}: the script writes it, and the change lacks it"]
    if written is None:
        return [f"{path}: the script writes no such change"]
    ours, theirs = written.split("\n"), found.split("\n")
    both = enumerate(zip(ours, theirs))
    line = next((i for i, (a, b) in both if a != b), min(len(ours), len(theirs)))
    shown = [(lines + ["(end of file)"])[line].strip()[:120] for lines in (ours, theirs)]
    return [f"{path}, line {line + 1}: the script writes {shown[0]!r}, the change has {shown[1]!r}"]


def _pairs(base: str, head: str) -> list[tuple[str, ...]]:
    """The old file and the later ones of each series entry that ``base`` lacks."""
    known = {entry["id"] for entry in json.loads(base)["series"]}
    pairs = []
    for entry in json.loads(head)["series"]:
        if entry["id"] not in known:
            modules = [period["modules"] for period in entry["periods"]]
            if len(modules) != 2 or len(modules[0]) != 1 or not modules[1]:
                raise YearsError(f"{entry['id']} isn't a series of one old file and the later ones")
            pairs.append((modules[0][0], *modules[1]))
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
    watched = ("programs", stop_tool.RECORDS, SERIES, *OWN, ":(glob)**/conftest.py")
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
    records = PurePosixPath(stop_tool.RECORDS)
    specs = {path for path in changed if path.startswith("programs/") and path.endswith((".yaml", ".yml"))}
    for path in map(PurePosixPath, changed):
        if path.is_relative_to(records):
            specs.add(("programs" / path.relative_to(records)).with_suffix(".yaml").as_posix())
    if not specs and SERIES not in changed:
        return []
    if own := sorted(path for path in changed if path in OWN or path.endswith("conftest.py")):
        return [f"{own[0]} changes together with a program file or the series; make two changes of it"]
    before = Commit(root, base)
    found: list[str] = []
    series_text = head.text(SERIES) or ""
    try:
        given_up = {spec for spec in sorted(specs) if _gives_up_the_later_year(before, head, spec)}
        if SERIES in changed:
            found += _series_problems(before, head, given_up)
    except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
        return [f"{SERIES}: {error}"]
    for spec in sorted(specs - given_up):
        try:
            found += _program_problems(before, head, spec, series_text)
        except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
            found.append(f"{spec}: {error}")
    return found


def findings(root: Path, base: str, head: Tree) -> list[str]:
    """What the guard has against a change: ``problems``, and each record that doesn't fit."""
    records = [path for path in head.under(stop_tool.RECORDS) if path.endswith(".json")]
    return list(dict.fromkeys([*problems(root, base, head), *outdated(head, records)]))


def findings_by_base(root: Path, base: str, head: Tree) -> list[str]:
    """``findings``, asked of the script that ``base`` has; of this one if it has none."""
    if Commit(root, base).text(SCRIPT[0]) is None:
        return findings(root, base, head)
    with tempfile.TemporaryDirectory() as folder:
        packed = subprocess.run([*GIT, "-C", str(root), "archive", base, "tools"], capture_output=True)
        if packed.returncode:
            raise YearsError(f"git archive: {packed.stderr.decode().strip()}")
        with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as archive:
            archive.extractall(folder, filter="data")
        command = [sys.executable, str(Path(folder) / SCRIPT[0]), "--root", str(root), "--check", base]
        command += [head.sha] if isinstance(head, Commit) else []
        ran = subprocess.run(command, capture_output=True, text=True)
    if ran.returncode:
        raise YearsError(f"the script at {base} failed: {ran.stderr.strip()}")
    return json.loads(ran.stdout)


def _gives_up_the_later_year(before: Commit, head: Tree, spec: str) -> bool:
    """Whether the program is again the last one on main without a later year, and has no record.

    The series are those of ``before``, so that a series which goes too hides nothing.
    """
    new = head.text(spec)
    if new is None or head.text(stop_tool.record_name(spec)) is not None:
        return False
    all_series = join_tool.parse_series(json.loads(before.text(SERIES) or ""))
    modules = Modules(head)
    line = git(before.root, "rev-list", "--first-parent", before.sha, "--", spec).split()
    for text in (Commit(before.root, commit).text(spec) for commit in line):
        if text is not None:
            scope = set(join_tool.import_closure(program_roots(yaml.safe_load(text)), modules))
            if not any(scope & set(p.modules) for series in all_series for p in series.periods[1:]):
                return new == text
    return False


def _series_problems(before: Commit, head: Tree, given_up: Iterable[str]) -> list[str]:
    """New entries must be the script's. One may go with the programs that it was made for."""
    old, new = before.text(SERIES) or "", head.text(SERIES) or ""
    gone = set()
    for name in map(stop_tool.record_name, given_up):
        if before.text(name) is not None:
            record = _parsed(before.text(name), name)
            source = Commit(before.root, record["commit"]).text(SERIES) or ""
            gone |= record["series"].keys() - {entry["id"] for entry in json.loads(source)["series"]}
    gone -= {entry["id"] for entry in json.loads(new)["series"]}
    document = json.loads(old)
    if gone:
        document["series"] = [entry for entry in document["series"] if entry["id"] not in gone]
        old = _json(document)
    return _same(SERIES, with_series(old, _pairs(old, new), head), new)


def _program_problems(before: Commit, head: Tree, spec: str, series_text: str) -> list[str]:
    root, name = before.root, stop_tool.record_name(spec)
    old, new, record = before.text(spec), head.text(spec), head.text(name)
    if old is None or new is None:
        change = "making a new one" if old is None else "removing one"
        return [f"{spec}: only the later year can change a program file; {change} has no way yet"]
    if record is None and before.text(name) is not None:
        return [f"{name}: a record goes only with the later year, back to the last program file without one"]
    if record is None:
        return [
            f"{spec}: only the later year can change a program file; other changes have no way yet. "
            f"tools/extend_program_years.py adds the later year, with the record {name}"
        ]
    stated = _parsed(record, name)
    commit = stated["commit"]
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        return [f"{name}: it names no commit id"]
    of_main = commit in git(root, "rev-list", "--first-parent", before.sha).split()
    if not of_main:
        try:
            git(root, "merge-base", "--is-ancestor", commit, getattr(head, "sha", "HEAD"))
        except YearsError:
            return [f"{name}: {commit} is neither a commit of main nor one of this change"]
    source = Commit(root, commit)
    if (source.text(spec), source.text(name)) != (old, before.text(name)):
        return [f"{spec}: main has another version than {commit} has; run the script again"]
    written = extended(spec, old, source.text(name), series_text, source, commit, _issues(stated))
    found = _same(spec, written.get(spec, old), new) + _same(
        name, written.get(name, source.text(name)), record
    )
    if found:
        return found
    if not of_main:
        # A branch may have had other rule files in between. Each one that the
        # script read must be main's, or the one that the change ends with.
        left = git(root, "merge-base", commit, before.sha).strip()
        main = before if left == commit else Commit(root, left)
        for path in stated["files"]:
            if source.text(path) not in (head.text(path), main.text(path)):
                return [f"{name}: {path} at {commit} is neither main's nor the one of this change"]
    if stated["stops"] and "dated_rule_stops.end_rules(" not in (head.text(SCRIPT[-1]) or ""):
        return [f"{name}: the build doesn't end rules yet ({SCRIPT[-1]}), so a stop would do nothing"]
    return outdated(head, [name])


def outdated(tree: Tree, records: Iterable[str]) -> list[str]:
    """What the script would write more for these programs with the rule files of ``tree``.

    Not with another script: a better search has to land before a record can name
    what it finds. The build applies it at once, and the next run writes it down.
    """
    series_text = tree.text(SERIES) or ""
    all_series = join_tool.parse_series(json.loads(series_text))
    modules = Modules(tree)
    found = []
    for path in records:
        moved: list[str] = []
        try:
            record = _parsed(tree.text(path), path)
            payload = yaml.safe_load(tree.text(record["program"]) or "")
            scope = join_tool.import_closure(program_roots(payload), modules)
            now = _inputs(tree, scope, series_text)
            if all(record[part] == now[part] for part in ("files", "series")):
                continue
            moved = sorted(p for p, digest in now["files"].items() if record["files"].get(p) != digest)
            wrong = _missing(record, now, payload, all_series, modules)
        except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
            wrong = [str(error)]
        found += [
            f"{path}: {reason} (changed since the record: {', '.join(moved) or 'no rule file'}). Commit "
            "the change, run tools/extend_program_years.py for the program with --main HEAD, and commit "
            "what it writes."
            for reason in wrong
        ]
    return found


def _missing(
    record: Mapping, now: Mapping, payload: Mapping, all_series: Sequence[join_tool.Series], modules: Modules
) -> list[str]:
    """What a program and its record lack with the rule files and the series of today."""
    gone = sorted(record["series"].keys() - now["series"].keys())
    if gone:
        return [f"the series {id} is gone" for id in gone]
    scope = frozenset(join_tool.import_closure(program_roots(payload), modules))
    if later := _later_modules(all_series, scope):
        return [f"{module} is missing" for _, module in later]
    result = _result(payload, all_series, modules, record["stops"])
    stopped, covered = {stop["rule"] for stop in record["stops"]}, _issues(record)
    unread = [at for at, why in result.unread.items() if not why and at not in covered]
    state = [at for at in result.state if at not in covered]
    return [
        *(f"{stop['rule']}: {stop['reason']}" for stop in result.stops if stop["rule"] not in stopped),
        *(f"{at} is a new amount that no rule reads, and no issue is named for it" for at in unread),
        *(f"{at} is a State amount of the old year without an end, and no issue is named for it" for at in state),
    ]


# --- the command ------------------------------------------------------------


def written_files(
    tree: Tree,
    commit: str,
    specs: Sequence[str],
    pairs: Sequence[Sequence[str]],
    issues: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Every file that the script writes for these arguments: path -> text."""
    written = {}
    series_text = tree.text(SERIES) or ""
    if pairs:
        written[SERIES] = series_text = with_series(series_text, pairs, tree)
    needless = dict(issues or {})
    for spec in specs:
        text, record = tree.text(spec), tree.text(stop_tool.record_name(spec))
        if text is None:
            raise YearsError(f"{commit} has no {spec}")
        result = extended(spec, text, record, series_text, tree, commit, issues)
        name = stop_tool.record_name(spec)
        if stated := result.get(name, record):
            for rule in _issues(_parsed(stated, name)):
                needless.pop(rule, None)
        written |= result
    if needless:
        raise YearsError(f"{next(iter(needless))} needs no issue: it isn't an open amount of these programs")
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("specs", nargs="*", help="program files, for example programs/us/fiit/fy-2026.yaml")
    parser.add_argument(
        "--join",
        nargs="+",
        action="append",
        default=[],
        metavar=("OLD", "NEW"),
        help="a yearly file and the file, or the files, that have its amounts for the next year",
    )
    parser.add_argument(
        "--issue",
        nargs="+",
        action="append",
        default=[],
        metavar=("ISSUE", "RULE"),
        help="the issue that covers these open amounts, for example rulespec-us#1394",
    )
    parser.add_argument("--main", default="origin/main", help="the commit of main to read")
    parser.add_argument(
        "--check",
        nargs="+",
        metavar=("BASE", "HEAD"),
        help="write nothing; print what the guard has against the change from BASE to HEAD (default: "
        "the working files) as a JSON list",
    )
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, help="where to write (default: --root)")
    args = parser.parse_args(argv)
    if args.check:
        base, *head = args.check
        print(json.dumps(findings(args.root, base, Commit(args.root, *head) if head else Folder(args.root))))
        return 0
    try:
        commit = git(args.root, "rev-parse", "--verify", f"{args.main}^{{commit}}").strip()
        pairs = [tuple(pair) for pair in args.join]
        if alone := [old for old, *new in pairs if not new]:
            raise YearsError(f"--join {alone[0]} names no later file")
        issues = {rule: issue for issue, *rules in args.issue for rule in rules}
        written = written_files(Commit(args.root, commit), commit, args.specs, pairs, issues)
    except (ValueError, yaml.YAMLError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for path, text in written.items():
        file = (args.out or args.root) / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode())
        print(f"wrote {path}")
        if path.startswith(stop_tool.RECORDS):
            record = json.loads(text)
            for module in record["added"]:
                print(f"  added {module}")
            for stop in record["stops"]:
                print(f"  stops {stop['rule']} on {stop['last_day']}: {stop['reason']}")
            for entry in record["state_amounts"]:
                print(f"  goes on with {entry['rule']} ({', '.join(entry['amounts'])}): {entry['issue']}")
            for entry in record["unread"]:
                if "issue" in entry:
                    print(f"  no rule reads {entry['rule']}: {entry['issue']}")
            print(f"  {sum('reason' in entry for entry in record['unread'])} more unread, each with a tested reason")
    if not written:
        print("nothing to add")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
