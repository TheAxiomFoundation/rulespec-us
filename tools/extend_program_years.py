#!/usr/bin/env python3
"""Declare two yearly rule files as the years of one document, and nothing else.

    python tools/extend_program_years.py \\
        --join us:policies/irs/rev-proc-2025-32/capital-gains \\
               us:policies/irs/rev-proc-2026-35/section-3/03

The input is a commit of main (``--main``, by default ``origin/main``). Every
file is read from that commit, never from the working tree. For each ``--join OLD
NEW`` it writes one more yearly series, derived from the two files, into
``.axiom/dated-rule-series.json`` under ``--out`` (by default the repository). The
same commit and arguments give the same bytes.

It joins the rules that both files have. It stops and says why if another file of the
agency has one of them too, with a version that starts in one of the two years, or if
dated_rule_join.py refuses. It doesn't look for a second file with a rule that only NEW
has. An encoding manifest has to record NEW with this content; the script doesn't check
the manifest's signature, nor OLD's manifest. It writes no formula and no program file.

``findings_by_base`` is the guard, which tests/test_program_years_guard.py runs, with
the copy of this script that the base has. ``axiom-encode``'s check of program files
asks the same with ``--check BASE HEAD``. A new series entry is derived again from the
change's own two files, and refused if one byte differs. A changed program file is
refused. Only the guard leaves an assembled one to the check ``verify-program.yml``,
which writes it again, if a rule of the organization requires that check; ``--check``
alone refuses it too. Main's last change of a file may be
undone, but a file may be taken away only if an assembled program of the same name takes
its place, or together with its own request.
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import functools
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_program_artifacts as builder  # noqa: E402
import dated_rule_join as join_tool  # noqa: E402
import provision_rooted_check as base_tool  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SERIES = join_tool.SERIES_PATH.as_posix()
MANIFESTS = PurePosixPath(".axiom/encoding-manifests")
# Records of later years. No program has one, and nothing writes them.
RECORDS = ".axiom/program-years/"
SCRIPT = "tools/extend_program_years.py"
# A change may not touch one of these, or a conftest.py, and what they judge.
OWN = (
    SCRIPT,
    "tools/dated_rule_join.py",
    "tools/build_program_artifacts.py",
    "tools/provision_rooted_check.py",
    "tests/test_program_years_guard.py",
    "tests/test_extend_program_years.py",
    ".github/workflows/repository-checks.yml",
    ".axiom/workflow-toolchain.toml",
)
GIT = ("git", "--no-replace-objects")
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


def _decoded(data: bytes, path: str) -> str:
    try:
        return data.decode()
    except UnicodeDecodeError as error:
        raise UnicodeError(f"{path}: not readable as text ({error})") from None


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
    return _decoded(content, name.split(":", 1)[1])


class Commit:
    """The files of one commit."""

    def __init__(self, root: Path, sha: str) -> None:
        self.root, self.sha = root, sha
        self.read: dict[str, str | None] = {}

    def text(self, path: str) -> str | None:
        if path not in self.read:
            self.read[path] = _blob(self.root, f"{self.sha}:{path}")
        return self.read[path]

    def mode(self, path: str) -> str:
        """The file's mode, such as 100644; empty if there is no such file."""
        return git(self.root, "ls-tree", self.sha, "--", path)[:6]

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
        return _decoded(file.read_bytes(), path) if file.is_file() else None

    def mode(self, path: str) -> str:
        file = self.root / path
        if file.is_symlink():
            return "120000"
        return ("100755" if os.access(file, os.X_OK) else "100644") if file.is_file() else ""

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
    digest = hashlib.sha256((tree.text(path) or "").encode()).hexdigest()
    manifest = tree.text((MANIFESTS / path).with_suffix(".json").as_posix())
    try:
        record = json.loads(manifest or "{}")
    except (ValueError, RecursionError):  # The second for very deep brackets.
        record = None
    applied = record.get("applied_files") if isinstance(record, dict) else None
    if not isinstance(applied, list) or {"path": path, "sha256": digest} not in applied:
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


def _has_number(formula: Any) -> bool:
    """Whether a formula has a number, also in a text such as a date."""
    return bool(re.search(r"(?<!\w)\.?\d", _ONE_DIGIT.sub(" ", str(formula))))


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
            if "values" in version or _has_number(version["formula"]):
                raise YearsError(
                    f"{module}#{name} has no later version and holds an amount, so it can't be "
                    "carried forward"
                )
            words |= _names_in(version["formula"])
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


# A comment or a quoted word.
_TEXTS = r"""'[^'\n]*'|"[^"\n]*"|\#[^\n]*"""


def _names_in(formula: Any) -> set[str]:
    """Every name that a formula reads."""
    return set(re.findall(r"[A-Za-z_]\w*", re.sub(_TEXTS, " ", str(formula))))


def _long_date(day: dt.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _and(words: Sequence[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _source(module: str, payload: Mapping, start: dt.date, end: dt.date) -> str:
    stated = (payload.get("module") or {}).get("source_verification") or {}
    paths = stated.get("corpus_citation_paths") or [stated.get("corpus_citation_path")]
    if not all(isinstance(path, str) and path for path in paths):
        raise YearsError(f"{module} doesn't say which source page it encodes")
    return f"{_and(paths)}: {_long_date(start)} to {_long_date(end)}"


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
        if path == own or path.endswith(".test.yaml") or not path.endswith(".yaml"):
            continue
        for rule in join_tool._rules(yaml.load(tree.text(path), Loader=_LOADER) or {}):
            if rule.get("name") not in names or rule.get("kind") not in join_tool.JOINABLE_KINDS:
                continue
            # The engine also reads one version without the list, and the short `from`.
            for version in rule.get("versions") or [rule]:
                start = version.get("effective_from", version.get("from"))
                if first <= join_tool._date(start, f"{path}#{rule['name']}") <= last:
                    raise YearsError(f"{rule['name']} is in {own} and in {path}; the script picks none")


def series_entry(old: str, new: str, tree: Tree, modules: Mapping[str, Mapping]) -> dict[str, Any]:
    """The series of two files whose rules have the same names and follow each other."""
    require_signed(tree, new)
    if _agency(old) != _agency(new):
        raise YearsError(f"{old} and {new} are from two agencies")
    rules = [
        {rule["name"]: rule for rule in join_tool._rules(modules[module])} for module in (old, new)
    ]
    joined = {name for name in rules[0] if name in rules[1]}
    if not joined:
        raise YearsError(f"{old} and {new} have no rule name in common")
    before, stated = _one_period(sorted(joined), rules[0], old)
    start, end = _one_period(sorted(joined), rules[1], new)
    if end is None:
        raise YearsError(f"{new} doesn't state the last day of its year")
    if _year_later(before) != start or _year_later(start) != end + _DAY:
        raise YearsError(f"{before} and {start} to {end} aren't two years that follow each other")
    if stated not in (None, start - _DAY):
        raise YearsError(f"{old} ends on {stated}, and {new} starts on {start}")
    _refuse_a_second_file(tree, old, joined, before, start - _DAY)
    _refuse_a_second_file(tree, new, joined, start, end)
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
    return _json(document)


def _json(content: Any) -> str:
    return json.dumps(content, indent=2) + "\n"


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
    watched = ("programs", RECORDS, SERIES, *OWN, ":(glob)**/conftest.py")
    to = [head.sha] if isinstance(head, Commit) else []
    listed = git(root, "diff", "--name-only", "-z", "--no-renames", base, *to, "--", *watched)
    if isinstance(head, Folder):
        listed += git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", *watched)
    return sorted(filter(None, listed.split("\0")))


def problems(root: Path, base: str, head: Tree, *, guard: bool = True) -> list[str]:
    """What the guard has against the change from the commit ``base`` to ``head``.

    Only program files, records and the series file are looked at; the rest of the
    change isn't judged here. Without ``guard`` no assembled program passes either.
    """
    changed = changed_paths(root, base, head)
    before = Commit(root, base)
    judged = [
        path
        for path in changed
        if path == SERIES
        or path.startswith(RECORDS)
        or path.startswith("programs/") and path.endswith((".yaml", ".yml"))
    ]
    if judged and (own := [path for path in changed if path in OWN or path.endswith("conftest.py")]):
        return [f"{own[0]} changes together with a program file or the series; make two changes of it"]
    found: list[str] = []
    for path in judged:
        try:
            if _undoes_the_last_change(before, head, path):
                continue
            if path == SERIES:
                found += _series_problems(before, head)
            elif not _is_for_the_check(before, head, path, judged):
                found.append(f"{path}: {NO_WAY}")
            elif not guard:
                found.append(f"{path}: {NOT_HERE}")
            elif head.text(path) is not None and (why := base_tool.no_required_check()):
                found.append(f"{path}: {why}. Until then {NO_WAY}")
        except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
            found.append(f"{path}: {error}")
    return found


NO_WAY = (
    "nobody writes, changes or removes a program file by hand. `axiom-encode programs assemble` "
    "writes it from a request. Main's last change of the file may be undone"
)
NOT_HERE = (
    "this script doesn't judge an assembled program or the one whose place it takes. "
    f"{base_tool.CHECK} of axiom-encode does"
)
#: The guard's test sets this for the script that it asks. ``--check`` reads it.
GUARD = "PROGRAM_YEARS_GUARD"


def _assembled(tree: Tree, path: str) -> bool:
    return base_tool.is_assembled(path, tree.text(path), tree.text(base_tool.request_of(path)))


def _name(text: str | None) -> Any:
    """The ``program`` that a program file gives."""
    try:
        return yaml.load(text or "", Loader=base_tool._Loader)["program"]
    except (base_tool.MergeKey, yaml.YAMLError, LookupError, TypeError):
        return None


def _is_for_the_check(before: Commit, head: Tree, path: str, judged: Iterable[str]) -> bool:
    """Whether ``verify-program.yml`` decides about this file instead of the guard.

    It writes an assembled program again. Such a program may go again with its request.
    A program by hand may go if a new assembled one comes that has the same name.
    """
    if head.text(path) is not None:
        return _assembled(head, path)
    if _assembled(before, path):
        return head.text(base_tool.request_of(path)) is None
    name = _name(before.text(path))
    new = [other for other in judged if before.text(other) is None and _assembled(head, other)]
    return name is not None and any(_name(head.text(other)) == name for other in new)


def _undoes_the_last_change(before: Commit, head: Tree, path: str) -> bool:
    """Whether the file is again what it was before main's last change of it.

    A file that is gone doesn't count, also if that change had added it.
    """
    changes = git(before.root, "rev-list", "--first-parent", before.sha, "--", path).split()
    if not changes or head.text(path) is None:
        return False
    old = Commit(before.root, f"{changes[0]}^1")
    return old.text(path) == head.text(path) and old.mode(path) == head.mode(path)


def _series_problems(before: Commit, head: Tree) -> list[str]:
    """New entries must be the script's, and every other one stays as it is."""
    old, new = before.text(SERIES) or "", head.text(SERIES) or ""
    if new and before.mode(SERIES) != head.mode(SERIES):
        return [f"{SERIES}: its file mode changes"]
    return _same(SERIES, with_series(old, _pairs(old, new), head), new)


def findings_by_base(root: Path, base: str, head: Tree) -> list[str]:
    """``problems``, asked of the script that ``base`` has; of this one if it has none."""
    if Commit(root, base).text(SCRIPT) is None:
        return problems(root, base, head)
    with tempfile.TemporaryDirectory() as folder:
        packed = subprocess.run([*GIT, "-C", str(root), "archive", base, "tools"], capture_output=True)
        if packed.returncode:
            raise YearsError(f"git archive: {packed.stderr.decode().strip()}")
        with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as archive:
            archive.extractall(folder, filter="data")
        command = [sys.executable, str(Path(folder) / SCRIPT), "--root", str(root), "--check", base]
        command += [head.sha] if isinstance(head, Commit) else []
        ran = subprocess.run(command, capture_output=True, text=True, env={**os.environ, GUARD: "1"})
    if ran.returncode:
        raise YearsError(f"the script at {base} failed: {ran.stderr.strip()}")
    return json.loads(ran.stdout)


# --- the command ------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--join", nargs=2, action="append", default=[], metavar=("OLD", "NEW"))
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
        tree = Commit(args.root, *head) if head else Folder(args.root)
        print(json.dumps(problems(args.root, base, tree, guard=os.environ.get(GUARD) == "1")))
        return 0
    if not args.join:
        parser.error("name the two files with --join OLD NEW")
    try:
        commit = git(args.root, "rev-parse", "--verify", f"{args.main}^{{commit}}").strip()
        tree = Commit(args.root, commit)
        written = with_series(tree.text(SERIES) or "", [tuple(pair) for pair in args.join], tree)
    except (ValueError, yaml.YAMLError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    file = (args.out or args.root) / SERIES
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(written.encode())
    print(f"wrote {SERIES}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
