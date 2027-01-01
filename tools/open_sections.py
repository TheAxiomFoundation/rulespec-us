"""Check the eight SNAP sections that can land one signed paragraph at a time.

Run without arguments to see which files and questions remain open.
See tools/README.md for make and close.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections import deque
from collections.abc import Callable, Container, Iterable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import yaml

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import extend_program_years as years

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "tools/open_sections.py"
LISTS = ".axiom/open-sections"
FORMAT = "axiom-open-section/v1"
KINDS = ("file", "nothing", "elsewhere", "open")
# Why a program may answer without a paragraph. tools/README.md says what each word asks of a reader.
REASONS = ("asked", "withheld", "after_the_calculation", "cannot_change_it")
PART_273 = "us/regulations/7-cfr/273"
PIN = ".axiom/toolchain.toml"
SECTIONS = {f"{PART_273}/{n}": f"us/regulation/7/273/{n}" for n in (1, 2, 7, 8, 9, 10, 11, 24)}
PART = re.compile(r"(?!us/)[A-Za-z0-9-]+(?:/[A-Za-z0-9-]+)*")  # A paragraph or a file below it: d/6/iii/A.
HEAD = f"# What this whole section is, and which file holds each part: {SCRIPT}\n"


class ListError(ValueError):
    """A list doesn't have the form that this script reads."""


def one_line(words: str) -> str:
    """A name in a file can hold a line break, or a character that nobody sees."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in " ".join(words.split()))


def target_of(path: str) -> str:
    return path.removesuffix(".yaml").replace("/", ":", 1)


def some(names: list[str]) -> str:
    return names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "")


def nearest(row: str, rows: Iterable[str]) -> str | None:
    """The one of ``rows`` that holds ``row``: itself, or the closest one above."""
    above = (row.rsplit("/", number)[0] for number in range(row.count("/") + 1))
    return next((name for name in above if name in rows), None)


def loaded(tree_text: str | None, path: str, loader: type) -> Any:
    """The YAML of a file. Whatever the parser says becomes one sentence with the path."""
    try:
        return yaml.load(tree_text or "", Loader=loader)
    except Exception as error:  # A tag on a wrong value can give any error.
        raise ListError(f"{path}: not readable as YAML ({one_line(str(error))})") from None


def part(mapping: Mapping, key: str, kind: type, default: Any) -> Any:
    """The value of a key, or the default if it is absent or empty. An empty value of another kind isn't absent."""
    value = mapping.get(key)
    if value is None:
        return default
    if not isinstance(value, kind):
        raise ListError(f"{key} needs a {'mapping' if kind is Mapping else 'list'}")
    return value


class Section(NamedTuple):
    folder: str  # us/regulations/7-cfr/273/9
    data: dict[str, Any]

    @property
    def path(self) -> str:
        return f"{LISTS}/{self.folder}.yaml"

    @property
    def lines(self) -> dict[str, dict[str, Any]]:
        return {line["row"]: line for line in self.data["lines"]}

    @property
    def open_rows(self) -> list[str]:
        return [line["row"] for line in self.data["lines"] if "open" in line]

    @property
    def files(self) -> dict[str, str]:
        """Module target -> path, for every file that the list names."""
        paths = [f"{self.folder}/{x['file']}.yaml" for x in self.data["lines"] if "file" in x]
        return {target_of(path): path for path in paths}

    @property
    def old(self) -> set[str]:
        return {f"{self.folder}/{line['file']}.yaml" for line in self.data["lines"] if line.get("old")}

    @property
    def closed(self) -> dict | None:
        return self.data.get("closed")

    def without(self, program: str) -> set[str]:
        """The rows with a sentence on why this program may answer without them."""
        return {entry["row"] for entry in self.data.get("without", ()) if entry["program"] == program}

    def silent(self, program: str, read: Container[str]) -> list[str]:
        """The rows that this program neither reads nor has a sentence for."""
        said, found = self.without(program), []
        for row, line in self.lines.items():
            name = target_of(f"{self.folder}/{line['file']}.yaml") if "file" in line else None
            if row not in said and ("open" in line or (name and name not in read)):
                found.append(row)
        return found


def parse(path: str, text: str) -> Section:
    folder = path.removeprefix(f"{LISTS}/").removesuffix(".yaml")

    def need(right: Any, what: str) -> None:
        if not right:
            raise ListError(one_line(f"{path}: {what}"))

    data = loaded(text, path, years.builder._SpecLoader)
    need(isinstance(data, dict) and data.get("format") == FORMAT, f"the format isn't {FORMAT}")
    parts = {"format", "section", "rows", "replaces", "lines"}
    need(parts <= set(data) <= parts | {"closed", "without"}, f"it needs {sorted(parts)} and may have closed and without")
    need(folder in SECTIONS, "only the eight SNAP sections of 7 CFR 273 may be signed in parts")
    cited = SECTIONS[folder]
    need(data["section"] == cited, f"section isn't {cited}")
    right = isinstance(data["rows"], dict) and set(data["rows"]) == {"release", "count", "paragraphs"}
    need(right, "rows needs release, count, paragraphs")
    release, count = data["rows"]["release"], data["rows"]["count"]
    need(isinstance(release, str) and release.strip(), "release must be text")
    need(isinstance(count, int) and not isinstance(count, bool), "count must be a whole number")
    need(isinstance(data["rows"]["paragraphs"], str), "paragraphs must be text")
    stored = data["rows"]["paragraphs"].split()
    need(len(stored) == len(set(stored)), "a paragraph stands twice in rows.paragraphs")
    need(len({*stored} - {"."}) == count, "count isn't the number of the paragraphs in rows")
    need(isinstance(data["replaces"], list) and isinstance(data["lines"], list), "a part isn't a list")
    if "closed" in data:
        need(isinstance(data["closed"], dict) and set(data["closed"]) == {"report"}, "closed needs report")
        report = data["closed"]["report"]
        need(isinstance(report, str) and report.strip(), "closed.report must name the review of the whole section")
    seen = set()
    for number, line in enumerate(data["lines"], 1):
        valid = isinstance(line, dict) and all(
            v is True and "file" in line if k == "old" else isinstance(v, str) and v.strip() for k, v in line.items()
        )
        need(valid and "row" in line, f"each line needs a row, text fields and old only as true on a file (entry {number})")
        need(len(set(KINDS) & set(line)) == 1, f"line {line['row']} needs one of {', '.join(KINDS)}")
        need("elsewhere" not in line or "why" in line, f"line {line['row']} gives no reason (why)")
        need(set(line) <= {"row", "why", "old", *KINDS}, f"line {line['row']} has another key")
        right = line["row"] == "." or PART.fullmatch(line["row"])
        right = right and ("file" not in line or PART.fullmatch(line["file"]))
        need(right, f"line {line['row']} has a name that isn't like d/6/iii/A")
        need(line["row"].lower() not in seen, f"row {line['row']} has two lines")
        seen.add(line["row"].lower())
    said = set()
    need(isinstance(data.get("without", []), list), "without isn't a list")
    for number, entry in enumerate(data.get("without", ()), 1):
        valid = isinstance(entry, dict) and {"program", "row", "report"} <= set(entry)
        valid = valid and all(isinstance(v, str) and v.strip() for v in entry.values())
        need(valid, f"each entry under without needs a program, a row, a report and a reason, all as text (entry {number})")
        which = f"the entry under without for {entry['program']} and row {entry['row']}"
        need(len(set(REASONS) & set(entry)) == 1 and len(entry) == 4, f"{which} needs one of {', '.join(REASONS)}")
        need(PROGRAM.fullmatch(entry["program"]), f"{which} doesn't name a program")
        need(any(line["row"] == entry["row"] and {"open", "file"} & set(line) for line in data["lines"]),
             f"{which} names no line that is open or has a file")
        need((entry["program"], entry["row"]) not in said, f"{which} stands there twice")
        said.add((entry["program"], entry["row"]))
    rows = {line["row"] for line in data["lines"]}
    lost = [one for one in stored if nearest(one, rows) is None]
    need(not lost, f"no line holds the paragraph {', '.join(lost)}")
    found = Section(folder, data)
    files = found.files
    for name in files:
        need(
            name.removeprefix(f"{target_of(PART_273)}/") not in READERS,
            f"Programs read {name} by name. Put it only under replaces, never on a line. "
            "Give new files other names, such as j/1.yaml beside j.yaml.",
        )
    for number, name in enumerate(data["replaces"], 1):
        need(isinstance(name, str) and MODULE.fullmatch(name), f"entry {number} under replaces isn't a name")
        try:
            home = section_of(years.module_path(name))
        except (TypeError, ValueError):
            raise ListError(f"{path}: {name!r} in replaces doesn't name a module") from None
        valid = name == years.join_tool.module_id(name) and not name.endswith((".yaml", ".test"))
        need(valid, f"{name!r} in replaces doesn't name a module")
        need(home == folder, f"replaces can name only files of {folder}, not {name}")
    need(not files.keys() & set(data["replaces"]), "it replaces a file that it names itself")
    return found


def read_lists(tree: years.Tree) -> dict[str, Section]:
    paths = [path for path in tree.under(LISTS) if not path.endswith("/.DS_Store")]
    if strange := [path for path in paths if not path.endswith(".yaml")]:
        raise ListError(f"{strange[0]}: a list ends in .yaml")
    return {path: parse(path, tree.text(path) or "") for path in paths}


def shaped(payload: Any, path: str) -> Mapping:
    """The rule file, if the parts that this check reads have their usual form."""
    def need(right: bool, words: str) -> None:
        if not right:
            raise ListError(f"{path}: {words}")

    def names(value: Any) -> bool:
        return value is None or (isinstance(value, list) and all(isinstance(one, str) and one.strip() for one in value))

    need(isinstance(payload, Mapping), "expected a mapping")
    try:
        module = part(payload, "module", Mapping, {})
        source = part(module, "source_verification", Mapping, {})
        deferred = part(module, "deferred_outputs", list, [])
    except ListError as error:
        raise ListError(f"{path}: {error}") from None
    one = source.get("corpus_citation_path")
    need(one is None or isinstance(one, str), "corpus_citation_path needs one path")
    need(names(source.get("corpus_citation_paths")), "corpus_citation_paths needs a list of paths")
    need(all(map(CITATION.fullmatch, cites(module))), "a citation needs the form us/regulation/7/273/9")
    need(names(payload.get("imports")), "imports needs a list of names")
    need(payload.get("extends") is None or names([payload["extends"]]), "extends needs one name")
    good = all(isinstance(x, Mapping) and names([x.get("output")]) for x in deferred)
    need(good, "deferred_outputs needs a list, each entry with an output")
    return payload


def reads(modules: Mapping, name: str) -> list[str] | None:
    """The files that a rule file imports or extends; None if no rule file has this name."""
    if name.endswith(".test") or not MODULE.fullmatch(name):  # x.test.yaml is the test of x, whatever it holds.
        return None
    try:
        path = years.module_path(name)
    except ValueError:
        return None
    try:
        module = modules[name]
    except years.YearsError:
        return None
    except Exception:  # Say it in one sentence.
        module = loaded(modules.tree.text(path), path, years._LOADER)
    module = shaped(module, path)
    named = list(module.get("imports") or ())
    if module.get("extends"):
        named.append(module["extends"])
    return [years.join_tool.module_id(str(item)) for item in named]


def module_of(tree: years.Tree, path: str) -> Mapping:
    text = tree.text(path)
    return {} if text is None else shaped(loaded(text, path, years._LOADER), path).get("module") or {}


# Where the law holds, the kind of document, and at least one more part.
CITATION = re.compile(r"us(-[a-z]+)?/[a-z]+(/[A-Za-z0-9_.: -]+)+")
PROGRAM = re.compile(r"[\w.-]+(/[\w.-]+)*")
MODULE = re.compile(r"[ -~]+")  # Nothing else can be a path here.


def cites(module: Mapping) -> set[str]:
    """The paragraphs that a rule file names as its source; 9(c)(4) is the same as 9/c/4."""
    source = module.get("source_verification") or {}
    named = {source.get("corpus_citation_path"), *(source.get("corpus_citation_paths") or ())} - {None}
    split = (re.sub(r"\(([^()]+)\)", r"/\1", one).split("/") for one in named)
    return {"/".join(filter(None, map(str.strip, steps))) for steps in split}


def open_citations(lists: Iterable[Section]) -> set[str]:
    return set(SECTIONS.values()) - {s.data["section"] for s in lists if s.closed}


def only_about(module: Mapping, active: set[str]) -> str:
    """Name the open sections that together account for every citation."""
    homes = {nearest(one, active) for one in cites(module)}
    return " and ".join(sorted(homes)) if None not in homes else ""


def home_of(name: str) -> str | None:
    """The section of a module name."""
    return section_of(name.replace(":", "/", 1) + ".yaml")


def behind(
    roots: Iterable[str], modules: Mapping, lists: Iterable[Section], stop: Callable[[str], Any] = lambda name: False
) -> dict[str, str | None]:
    """Trace shortest paths from roots, expanding each supplied section as a whole. Name a file that ``stop`` accepts, and go no further."""
    whole = {name: section for section in lists for name in section.files}
    found: dict[str, str | None] = dict.fromkeys(map(years.join_tool.module_id, roots))
    pending = deque(found)
    while pending:
        at = pending.popleft()
        if stop(at):
            continue
        for name in (*(reads(modules, at) or ()), *(whole[at].files if at in whole else ())):
            if name not in found:
                found[name] = at
                pending.append(name)
    return found


def way(found: Mapping[str, str | None], name: str) -> str:
    steps = [name]
    while (above := found[steps[-1]]) is not None:
        steps.append(above)
    return " -> ".join(reversed(steps))


def unsigned(tree: years.Tree, name: str) -> str:
    """Why a file doesn't count as signed; empty if a manifest records it."""
    try:
        years.require_signed(tree, name)
    except years.YearsError as error:
        return str(error)
    return ""


def missing(tree: years.Tree, section: Section) -> list[str]:
    """A file marked old is still waiting for its replacement."""
    old = section.old
    return [path for path in section.files.values() if path in old or tree.text(path) is None]


# Program folders and their exact reads at f0fa7c291, across program years.
SNAP = {f"us-{state}/snap" for state in ("al", "az", "ca", "co", "fl", "ga", "ma", "nc", "ny", "sc", "tn")}
WITH_TANF = SNAP | {"us-ny/tanf"}
READERS = {
    "2/j": {f"us-{state}/snap" for state in ("ca", "fl", "ga", "ny")},
    "7": WITH_TANF,
    "8": SNAP,
    "9": SNAP,
    "9/d/6/iii": {f"us-{state}/snap" for state in ("fl", "ga", "ma", "ny")},
    "10": SNAP,
    "24": WITH_TANF,
}


def section_of(path: str) -> str | None:
    """The section that owns a rule path, including a single file for the whole section."""
    return next((folder for folder in SECTIONS if path.startswith(folder + "/") or path == folder + ".yaml"), None)


def program_roots(payload: Mapping, path: str = "program") -> tuple[str, ...]:
    """The modules that a program file lists, as the build reads them."""
    scopes = {}
    for key, items in payload["scope"].items():
        if not isinstance(key, str):
            raise ListError(f"{path}: a key under scope isn't text")
        if not isinstance(items, list) or not all(isinstance(item, str) and item.strip() for item in items):
            raise ListError(one_line(f"{path}: scope.{key} needs a list of names"))
        scopes[str(key).strip()] = tuple(item.strip() for item in items)
    if extra := scopes.keys() - {"federal", "state"}:
        raise ListError(f"{path}: unexpected scope keys {sorted(extra)}")
    spec = SimpleNamespace(program=payload["program"].strip(), import_scopes=lambda: scopes)
    return years.builder.spec_import_roots(spec)


BENCH = ".axiom/composer/tests-only"
PROGRAM_KEYS = {
    "program", "period", "outputs", "scope", "rounding", "transformations",
    "acknowledged_incomplete", "auto_gate_outputs",
}


def programs(tree: years.Tree, bench: bool = False) -> dict[str, dict]:
    """Read one directory. Only marked programs and assembler requests belong on the test bench."""
    found = {}
    for path in tree.under(BENCH if bench else "programs"):
        if path.endswith(("/.DS_Store", ".test.yaml")) or (not bench and not path.endswith(".yaml")):
            continue
        spec = loaded(tree.text(path), path, years.builder._SpecLoader)
        if not isinstance(spec, dict):
            raise ListError(f"{path}: expected a program mapping")
        if bench:
            if spec.get("tests_only") is not True:
                raise ListError(f"{path}: every file in {BENCH} needs tests_only: true")
            if path.endswith(".slot-map.yaml"):
                continue
        allowed = PROGRAM_KEYS | ({"tests_only"} if bench else set())
        if extra := spec.keys() - allowed:
            shown = sorted(key if isinstance(key, str) else "(not text)" for key in extra)
            raise ListError(f"{path}: unexpected program keys {shown}. Only {BENCH} allows tests_only.")
        if not isinstance(spec.get("program"), str) or not PROGRAM.fullmatch(spec["program"].strip()):
            raise ListError(f"{path}: program needs a name")
        outputs = spec.get("outputs", [])
        if not isinstance(outputs, list) or not all(isinstance(one, str) and one.strip() for one in outputs):
            raise ListError(f"{path}: outputs needs a list of names")
        found[path] = spec
    return found


def unfinished(tree: years.Tree, section: Section) -> str:
    """Why the files of a list aren't the whole section; empty if they are."""
    if gone := missing(tree, section):
        return f"still missing: {some(gone)}"
    return f"line {rows[0]} is still open" if (rows := section.open_rows) else ""


class Reading:
    """The one rule for programs and for closing a list: everything that somebody reads has to be finished."""

    def __init__(self, tree: years.Tree, lists: Mapping[str, Section], modules: Mapping, *, bench: bool = False) -> None:
        self.tree, self.modules, self.bench = tree, modules, bench
        self.listed = {section.folder: section for section in lists.values()}
        self.of = {name: section for section in lists.values() for name in section.files}
        self.replaced = {name: section.path for section in lists.values() for name in section.data["replaces"]}
        self.left = {section.path: unfinished(tree, section) for section in lists.values()}
        self.shut = [] if bench else [section for section in lists.values() if section.closed]
        self.active = open_citations(  # A closed section counts here while its files are there, signed and fitting.
            s for s in lists.values() if s.closed and not self.left[s.path] and fits(tree, s)
        )
        self.about: dict[str, str] = {}

    def look(
        self, roots: Iterable[str], keeps: Iterable[str] = (), program: str = ""
    ) -> tuple[dict[str, str | None], dict[str, tuple[str, str]]]:
        """The way to every file, and what isn't finished: file or list -> the file where it shows, and why.

        The walk goes through every file. ``keeps`` are the older files that this reader has on main.
        ``program`` may read an open list that says for each line why it can answer without it.
        """
        found = behind(roots, self.modules, self.shut)
        read = {section.path: set() for section in self.shut if not section.files.keys().isdisjoint(found)}
        own = {name for section in self.shut if section.path in read for name in section.files}
        lacks = {}
        for section in self.listed.values():
            if not (self.bench or section.closed) and (said := section.without(program)):
                if silent := section.silent(program, found):
                    lacks[section.path] = f"; {program} has no sentence for {some(silent)} under without"
                elif not section.files.keys().isdisjoint(found):
                    read[section.path] = said
                    own |= section.files.keys() & found.keys()
        signed = behind(own, self.modules, self.shut)
        keeps = {name for name in keeps if name in found}
        if keeps:  # Only on a way of its own, past the closed sections.
            keeps &= behind(roots, self.modules, (), own.__contains__).keys()
        why: dict[str, tuple[str, str]] = {}
        for name in found:
            if problem := next(self.problems(name, read, lacks, name in signed, name in keeps), None):
                why.setdefault(problem[0], (name, problem[1]))
        return found, why

    def there(self, name: str) -> bool:
        try:
            return not name.endswith(".test") and self.tree.text(years.module_path(name)) is not None
        except ValueError:
            return False

    def problems(
        self, name: str, read: Mapping[str, set[str]], lacks: Mapping[str, str], signed: bool, keeps: bool
    ) -> Iterable[tuple[str, str]]:
        section, home = self.of.get(name), home_of(name)
        if section and years.module_path(name) in section.old:
            yield name, "this file is still marked old"
        allowed = section and not section.closed and section.path in read
        if section and not (self.bench or allowed) and (not section.closed or self.left[section.path]):
            word = "whole any more" if section.closed else "closed"
            left = (self.left[section.path] or "all its files are there") + lacks.get(section.path, "")
            yield section.path, f"{section.path} isn't {word} ({left})"
        if reads(self.modules, name) is None:
            yield name, f"{years.module_path(name)} holds no rules" if self.there(name) else "no rule file has this name"
            return
        module = self.modules[name].get("module") or {}
        if name in self.replaced:
            if not keeps:
                yield name, f"only its existing programs on main may read this file, and {self.replaced[name]} replaces it"
        elif home and home not in self.listed:
            if not keeps:
                yield name, "only its existing programs on main may read this file, and no list names it"
        elif home and not section:
            yield name, f"{self.listed[home].path} doesn't name it"
        if section:
            said = read[section.path] if allowed else ()
            yield from ((name, reason) for reason in unfit(self.tree, section, [years.module_path(name)], said))
        elif signed and (reason := unsigned(self.tree, name)):
            yield name, reason
        for other in self.listed.values():
            if other is not section and other.path in read:
                yield from ((name, reason) for reason in left_open(module, name, other, said=read[other.path]))
        if name not in self.about:
            self.about[name] = only_about(module, self.active - {SECTIONS.get(home)})
        if self.about[name]:
            yield name, f"it cites only {self.about[name]} outside the list"


def refusals(
    tree: years.Tree, lists: Mapping[str, Section], modules: Mapping | None = None, *, bench: bool = False
) -> dict[str, list[str]]:
    """Program file -> why it can't go out yet. A list, program or rule file of a wrong form raises a ListError."""
    modules = years.Modules(tree) if modules is None else modules
    reading = Reading(tree, lists, modules, bench=bench)
    refused: dict[str, list[str]] = {}
    for spec, payload in programs(tree, bench).items():
        roots = program_roots(payload, spec) if isinstance(payload.get("scope"), dict) else ()
        if not roots:  # The composer would look for the names of the outputs in every file.
            refused[spec] = [f"{spec} lists no file, so it doesn't say what it reads."]
            continue
        program = payload["program"].strip()  # The composer goes by this name, not by the folder.
        existing = [f"{target_of(PART_273)}/{part}" for part, readers in READERS.items() if program in readers]
        found, problems = reading.look(roots, existing, program)
        why = {
            key: f"{spec} can't read {name} yet: {reason}. The way there: {way(found, name)}."
            for key, (name, reason) in problems.items()
        }
        for section in lists.values():
            new = next((n for n in section.files if n in found), None)
            old = next((name for name in section.data["replaces"] if name in found), None)
            if new and old:
                why[section.folder] = (
                    f"{spec} reads {new} and also {old}, which {section.path} replaces. "
                    f"The ways there: {way(found, new)}; {way(found, old)}."
                )
        if why:
            refused[spec] = list(why.values())
    return refused


def stopped(tree: years.Tree, versions: Iterable[Mapping[str, Section]], modules: Mapping) -> list[str]:
    """What speaks against the programs of a tree under each of these versions of the lists."""
    return [
        reason
        for lists in versions
        for bench in (False, True)
        for reasons in refusals(tree, lists, modules, bench=bench).values()
        for reason in reasons
    ]


def shut_too(section: Section) -> Section:
    return section._replace(data={**section.data, "closed": section.closed or {"report": "now"}})


class Proposed:
    """A tree in which one file has another text."""

    def __init__(self, tree: years.Tree, path: str, text: str) -> None:
        self.tree, self.path, self.new = tree, path, text

    def text(self, path: str) -> str | None:
        return self.new if path == self.path else self.tree.text(path)

    def under(self, folder: str) -> list[str]:
        return self.tree.under(folder)


def pinned_release(tree: years.Tree) -> str:
    try:
        return tomllib.loads(tree.text(PIN) or "")["toolchain"]["axiom_corpus_release"]
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise ListError(f"{PIN} names no axiom_corpus_release: {error}") from None


def not_whole(tree: years.Tree, section: Section, *, closing: bool = True) -> list[str]:
    """Why a list can't be closed with the files of ``tree``."""
    gone = missing(tree, section)
    found = [f"{path} isn't there yet" for path in gone]
    found += [f"line {row} is still open" for row in section.open_rows]
    own = unfit(tree, section, [path for path in section.files.values() if path not in gone])
    said = section.files if found or own else ()  # Its own files have their sentences already.
    if closing:
        pinned = pinned_release(tree)
        if section.data["rows"]["release"] != pinned:
            found.append(f"its rows are from {section.data['rows']['release']}. The pin is {pinned}, run make first")
        # Sections that read each other close one by one, so a whole one counts as closed.
        lists = {path: one if unfinished(tree, one) else shut_too(one) for path, one in read_lists(tree).items()}
        lists[section.path] = shut_too(section)
        ways, problems = Reading(tree, lists, years.Modules(tree)).look(section.files)
        found += [f"{way(ways, name)}: {reason}" for name, reason in problems.values() if name not in said]
    return [f"{section.path}: {reason}" for reason in found] + own


def left_open(
    module: Mapping, name: str, section: Section, here: str | None = None, said: Container[str] = ()
) -> list[str]:
    """The outputs of a section that a file leaves to others, and that no other file of the list gives.

    ``here`` is its own name there. Who reads it has a sentence for the rows in ``said``.
    """
    found, home, lines = [], target_of(section.folder), section.lines
    for item in module.get("deferred_outputs") or ():
        target = years.join_tool.module_id(str(item["output"]))
        inside = target == home or target.startswith(home + "/")
        if not inside and ("/" in target or here is None):
            continue
        row = nearest(target.removeprefix(home + "/"), lines) if inside else None
        about = [row] if inside else [one for one, line in lines.items() if line.get("file") == here]
        if about and all(one in said for one in about):
            continue
        if lines.get(row, {}).get("file", here) == here:
            found.append(f"{years.module_path(name)} leaves a part of this section open: {item['output']}")
    return found


def unfit(tree: years.Tree, section: Section, paths: Iterable[str], said: Container[str] = ()) -> list[str]:
    """Which of these files a closed list can't have. ``said`` as in left_open."""
    found, whole, lines = [], section.data["section"], section.lines
    for path in paths:
        name = target_of(path)
        if problem := unsigned(tree, name):
            found.append(problem)
        module, here = module_of(tree, path), path[len(section.folder) + 1 : -5]
        cited = {one[len(whole) + 1 :] or "." for one in cites(module) if f"{one}/".startswith(f"{whole}/")}
        for row, line in lines.items():
            if line.get("file") == here and not (nearest(row, cited) or "why" in line):
                found.append(f"{path} doesn't cite its paragraph, {row}, and the line doesn't say why")
        found += left_open(module, name, section, here, said)
    return [f"{section.path}: {reason}" for reason in found]


def fits(tree: years.Tree, section: Section) -> bool:
    """Whether every file of the list can stay on it. Who needs a file of a wrong form gets the sentence about it elsewhere."""
    try:
        return not unfit(tree, section, section.files.values())
    except ValueError:  # Also a file that isn't text.
        return False


def list_problems(was: Section, now: Section | None) -> list[str]:
    """Why a list may not change from ``was`` to ``now``."""
    if now is None:
        return [f"{was.path}: a list stays, also when it is closed"]
    if was.closed and not now.closed:
        return [f"{was.path}: a closed list stays closed"]
    found = []
    prior, current_rows = was.data["rows"], now.data["rows"]
    if prior["release"] == current_rows["release"]:
        lost = set(prior["paragraphs"].split()) - set(current_rows["paragraphs"].split())
        if lost:
            found.append(f"rows lost {some(sorted(lost))} from the same release")
    for name in sorted(was.files.keys() - now.files.keys() - set(now.data["replaces"])):
        found.append(f"{name} is no longer on the list. Put it under replaces")
    found += [f"{name} is no longer replaced" for name in was.data["replaces"] if name not in now.data["replaces"]]
    return [f"{was.path}: {reason}" for reason in found]


def beginnings(before: years.Tree, was: Section | None, now: Section) -> list[str]:
    """What is wrong with the names that are new on a list."""
    known = {*was.files, *was.data["replaces"]} if was else set()
    said = {line["file"] for line in now.data["lines"] if "file" in line and ("old" in line or "why" in line)}
    found = [
        f"main has {path} already; its line needs old: true or why it stays"
        for name, path in now.files.items()
        if name not in known and before.text(path) is not None and path[len(now.folder) + 1 : -5] not in said
    ]
    if was is None:  # What landed before the list can't stay beside it without a word.
        there = [f"{now.folder}.yaml"] if before.text(f"{now.folder}.yaml") is not None else []
        there += [path for path in before.under(now.folder) if path.endswith(".yaml")]
        named = {*now.files.values(), *map(years.module_path, now.data["replaces"])}
        left = [path for path in there if path not in named and not path.endswith(".test.yaml")]
        found += [f"main has {path}, and the list doesn't name it" for path in left]
    for path in now.old - (was.old if was else set()):
        if before.text(path) is None:
            found.append(f"main has no {path} to mark old")
    names = (name for name in now.data["replaces"] if name not in known)
    found += [f"main has no {name} to replace" for name in names if before.text(years.module_path(name)) is None]
    return [f"{now.path}: {reason}" for reason in found]


def new_parts(before: years.Tree, head: years.Tree, old: Mapping, new: Mapping) -> list[str]:
    """Check the paths and citations of newly added rule files."""
    named = {file for section in old.values() for file in section.files.values()}
    active = open_citations(new.values())
    folders = {"us", *(path.split("/")[2] for path in head.under(years.MANIFESTS.as_posix()))}  # Each State's too.
    found = []
    for path in sorted({p for f in folders for p in head.under(f)} - {p for f in folders for p in before.under(f)}):
        if not path.endswith(".yaml") or path.endswith(".test.yaml") or path in named:
            continue
        if home := section_of(path):
            found.append(f"{path} is a part of {home}, and main has no list that names it ({LISTS}/{home}.yaml)")
        elif homes := only_about(module_of(head, path), active):
            found.append(f"{path} cites only {homes} outside the list")
    return found


def touched(before: years.Commit, head: years.Tree) -> list[str]:
    """Every path that a change touches."""
    to = [head.sha] if isinstance(head, years.Commit) else []
    listed = years.git(before.root, "diff", "--name-only", "-z", "--no-renames", before.sha, *to)
    if not to:
        listed += years.git(before.root, "ls-files", "-z", "--others", "--exclude-standard")
    return sorted(filter(None, listed.split("\0")))


def findings(before: years.Tree, head: years.Tree) -> list[str]:
    """Everything that speaks against the change from ``before`` to ``head``."""
    old, new = read_lists(before), read_lists(head)
    modules = years.Modules(head)
    found = [reason for path, was in old.items() for reason in list_problems(was, new.get(path))]
    for path, now in new.items():
        was = old.get(path)
        found += beginnings(before, was, now)
        if was:
            for file in (was.old - now.old) & set(now.files.values()):
                if head.text(file) is None or before.text(file) == head.text(file):
                    found.append(f"{path}: remove old with the replacement of {file}")
        if was and was.closed:
            if was != now or any(
                before.text(p) != head.text(p)
                for file in now.files.values()
                for p in (file, f"{years.MANIFESTS}/{file[:-5]}.json")
            ):
                found += not_whole(head, now, closing=False)
        elif now.closed:
            if others := [x for x in touched(before, head) if x != path]:
                found.append(f"{path}: a list closes in a change of its own, and this one touches {some(others)}")
            if was is None or {**was.data, "closed": now.closed} != now.data:
                found.append(f"{path}: a list closes in a change of its own, and nothing else in it changes")
            found += not_whole(head, now)
    # An open list must name a file before it lands. A closed list changes with its files.
    prior = {p: new.get(p, s) if s.closed else s for p, s in old.items()}
    found += new_parts(before, head, prior, new)
    found += stopped(head, [new] if new == prior else [new, prior], modules)
    return list(dict.fromkeys(map(one_line, found)))


def findings_by_base(root: Path, base: str, head: years.Tree) -> list[str]:
    """``findings``, asked of the script that ``base`` has; of this one if it has none."""
    if years.Commit(root, base).text(SCRIPT) is None:
        return findings(years.Commit(root, base), head)
    with tempfile.TemporaryDirectory() as folder:
        git = [*years.GIT, "-C", str(root), "archive", base, "tools"]
        packed = subprocess.run(git, capture_output=True, check=True)
        with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as archive:
            archive.extractall(folder, filter="data")
        command = [sys.executable, str(Path(folder) / SCRIPT), "--root", str(root), "check", base]
        command += [head.sha] if isinstance(head, years.Commit) else []
        ran = subprocess.run(command, capture_output=True, text=True, check=False)
    if ran.returncode:
        raise ListError(f"the script at {base} failed: {ran.stderr.strip()}")
    return json.loads(ran.stdout)


def written(folder: str, data: Mapping[str, Any]) -> str:
    """The list as text, always in the same form: one line of the file for each line of the list."""

    def flow(value: Any) -> str:
        for plain in (True, False):  # Some characters that nobody sees survive only as an escape.
            text = yaml.safe_dump([value], default_flow_style=True, sort_keys=False, width=10**6, allow_unicode=plain)
            if yaml.safe_load(text) == [value]:
                break
        return text[1:-2]

    text = HEAD
    for key, value in data.items():
        if isinstance(value, list) and value:
            text += f"{key}:\n" + "".join(f"  - {flow(item)}\n" for item in value)
        else:
            text += f"{key}: {flow(value)}\n"
    if parse(f"{LISTS}/{folder}.yaml", text).data != data:
        raise ListError(f"{folder}: the list can't be written")
    return text


def read_release(root: Path, corpus: Path, section: str) -> tuple[str, dict[str, dict]]:
    """Verify the pinned object and every US regulation file before parsing any row."""
    source = root / PIN
    try:
        pin = tomllib.loads(source.read_text(encoding="utf-8"))["toolchain"]
        name, sha = pin["axiom_corpus_release"], pin["axiom_corpus_release_content_sha256"]
        source = corpus / "releases" / name / f"{sha}.json"
        content = json.loads(source.read_bytes())["content"]
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
        if hashlib.sha256(canonical).hexdigest() != sha or content["release"] != name:
            raise ListError(f"{source} isn't the pinned release {name}")
        files = []
        for item in content["artifacts"]:
            if item["path"].startswith("data/corpus/provisions/us/regulation/"):
                source = corpus / item["path"]
                data = source.read_bytes()
                if hashlib.sha256(data).hexdigest() != item["sha256"]:
                    raise ListError(f"{source} differs from the file pinned by {name}")
                files.append((source, data))
        rows = {}
        for source, data in files:
            for number, line in enumerate(data.splitlines(), 1):
                row = json.loads(line)
                path = row["citation_path"]
                if path == section or path.startswith(section + "/"):
                    if path in rows:
                        raise ListError(f"{source}:{number} repeats {path}")
                    if not isinstance(row.get("body"), str | None):
                        raise ListError(f"{source}:{number}: the body of {path} needs text")
                    rows[path] = row
        if section not in rows:
            raise ListError(f"{name} has no row for {section}")
        return name, dict(sorted(rows.items(), key=lambda pair: pair[1].get("ordinal") or 0))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        words = str(error)
        raise ListError(one_line(words if str(source) in words else f"Cannot read {source}: {words}")) from None


def outside_text(rows: Mapping[str, dict], section: str) -> bool:
    """Compare in order, counting each occurrence once. Parent bodies include their children."""
    paragraphs = [row for path, row in rows.items() if path.rpartition("/")[0] == section]
    parts = "".join(row.get("body") or "" for row in paragraphs)
    return "".join(parts.split()) != "".join((rows[section].get("body") or "").split())


def paragraph_order(section: str, rows: Mapping[str, dict], outside: bool) -> list[str]:
    return [*(["."] if outside else []), *(path[len(section) + 1 :] for path in rows if path != section)]


def make(
    folder: str, section: str, release: str, rows: Mapping[str, dict], outside: bool, text: str | None = None
) -> str:
    """Write in release order, with a separate row for text outside the paragraphs."""
    was = parse(f"{LISTS}/{folder}.yaml", text).data if text is not None else {"replaces": [], "lines": []}
    order = paragraph_order(section, rows, outside)
    lines = {line["row"]: line for line in was["lines"]}
    original = set(lines)
    known = set(was.get("rows", {}).get("paragraphs", "").split())
    extra = []
    for row in sorted(lines.keys() - set(order)):
        if "file" not in lines[row]:
            del lines[row]
            continue
        extra.append(row)
        print(f"{folder}: keeping file {lines[row]['file']} for row {row}, absent from {release}", file=sys.stderr)
    for row in order:
        parent = nearest(row, lines)
        new = bool(known) and row not in known and parent in original and parent != row
        if new or parent is None:  # A new paragraph doesn't fall under an older line without a word.
            lines[row] = {"row": row, "open": "Nobody has decided yet."}
    count = {"release": release, "count": len(rows) - 1, "paragraphs": " ".join(order)}
    head = {"format": FORMAT, "section": section, "rows": count, "replaces": was["replaces"]}
    head["lines"] = [lines[row] for row in [*order, *extra] if row in lines]
    kept = [x for x in was.get("without", ()) if {"open", "file"} & set(lines.get(x["row"], ()))]
    if kept:
        head["without"] = kept
    if "closed" in was:
        head["closed"] = was["closed"]
    return written(folder, head)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    commands = parser.add_subparsers(dest="command")
    for name, words in (("make", "write a list, or bring it in order"), ("close", "close a list")):
        command = commands.add_parser(name, help=words)
        command.add_argument("folder", help="such as us/regulations/7-cfr/273/9")
        command.add_argument(*(["--section"] if name == "make" else ["--report"]), required=True)
        command.add_argument("--corpus", type=Path, required=name == "make", help="folder with the pinned release")
    check = commands.add_parser("check", help="print what speaks against a change, as JSON")
    check.add_argument("base")
    check.add_argument("head", nargs="?", help="a commit; without it, the files of the folder")
    args = parser.parse_args(argv)
    tree = years.Folder(args.root)
    try:
        if args.command == "check":
            head = years.Commit(args.root, args.head) if args.head else tree
            print(json.dumps(findings(years.Commit(args.root, args.base), head)))
            return 0
        if args.command is None:
            for section in read_lists(tree).values():
                left, state = missing(tree, section), "closed" if section.closed else "open"
                print(f"{section.path}: {state}, {len(left)} of {len(section.files)} files missing")
                says = [f"{k} {row}: {x[k]}" for k in KINDS[2:] for row, x in section.lines.items() if k in x]
                for entry in section.data.get("without", ()):
                    word = next(word for word in REASONS if word in entry)
                    says.append(f"{entry['program']} without {entry['row']}, {word}: {entry[word]}")
                print(*(f"  {words}" for words in (*(f"missing: {path}" for path in left), *says)), sep="\n")
            return 0
        folder = args.folder.strip("/")
        path = f"{LISTS}/{folder}.yaml"
        text = tree.text(path)
        if args.command == "make":
            if folder not in SECTIONS or SECTIONS[folder] != args.section:
                raise ListError("Only the eight SNAP sections of 7 CFR 273 may be signed in parts. Check the citation.")
            release, rows = read_release(args.root, args.corpus, args.section)
            text = make(folder, args.section, release, rows, outside_text(rows, args.section), text)
        else:
            section = parse(path, text or "")
            if section.closed:
                raise ListError("it is closed already")
            text = written(folder, {**section.data, "closed": {"report": args.report}})
            after = Proposed(tree, path, text)  # Ask what check will ask.
            found = not_whole(after, parse(path, text))
            found += stopped(after, [read_lists(after), read_lists(tree)], years.Modules(after))
            if found:
                raise ListError("\n".join(map(one_line, dict.fromkeys(found))))
            if args.corpus or (args.root / "releases").is_dir():
                cited = section.data["section"]
                release, rows = read_release(args.root, args.corpus or args.root, cited)
                if section.data["rows"]["paragraphs"].split() != paragraph_order(cited, rows, outside_text(rows, cited)):
                    raise ListError(f"The paragraphs differ from {release}, run make first")
    except (OSError, ValueError, TypeError) as error:
        raise SystemExit(f"Nothing was written. {error}") from None
    (args.root / path).parent.mkdir(parents=True, exist_ok=True)
    (args.root / path).write_text(text, encoding="utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
