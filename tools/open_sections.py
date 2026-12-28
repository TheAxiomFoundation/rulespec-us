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
from collections.abc import Iterable, Mapping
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
PART_273 = "us/regulations/7-cfr/273"
SECTIONS = {f"{PART_273}/{n}": f"us/regulation/7/273/{n}" for n in (1, 2, 7, 8, 9, 10, 11, 24)}
PART = re.compile(r"(?!us/)[A-Za-z0-9-]+(?:/[A-Za-z0-9-]+)*")  # A paragraph or a file below it: d/6/iii/A.
HEAD = f"# What this whole section is, and which file holds each part: {SCRIPT}\n"


class ListError(ValueError):
    """A list doesn't have the form that this script reads."""


def target_of(path: str) -> str:
    return path.removesuffix(".yaml").replace("/", ":", 1)


def some(names: list[str]) -> str:
    return names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "")


def nearest(row: str, rows: Iterable[str]) -> str | None:
    """The one of ``rows`` that holds ``row``: itself, or the closest one above."""
    above = (row.rsplit("/", number)[0] for number in range(row.count("/") + 1))
    return next((name for name in above if name in rows), None)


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


def parse(path: str, text: str) -> Section:
    folder = path.removeprefix(f"{LISTS}/").removesuffix(".yaml")

    def need(right: Any, what: str) -> None:
        if not right:
            raise ListError(f"{path}: {what}")

    try:
        data = yaml.load(text, Loader=years.builder._SpecLoader)
    except (yaml.YAMLError, ValueError) as error:  # A day that no calendar has is a ValueError.
        raise ListError(f"{path}: not readable as YAML ({error})") from None
    need(isinstance(data, dict) and data.get("format") == FORMAT, f"the format isn't {FORMAT}")
    parts = {"format", "section", "rows", "replaces", "lines"}
    need(parts <= set(data) <= parts | {"closed"}, f"it needs {sorted(parts)} and may have closed")
    need(folder in SECTIONS, "only the eight SNAP sections of 7 CFR 273 may be signed in parts")
    cited = SECTIONS[folder]
    need(data["section"] == cited, f"section isn't {cited}")
    right = isinstance(data["rows"], dict) and set(data["rows"]) == {"release", "count", "paragraphs"}
    need(right, "rows needs release, count, paragraphs")
    need(isinstance(data["rows"]["paragraphs"], str), "paragraphs must be text")
    stored = data["rows"]["paragraphs"].split()
    need(len({*stored} - {"."}) == data["rows"]["count"], "count isn't the number of the paragraphs in rows")
    need(isinstance(data["replaces"], list) and isinstance(data["lines"], list), "a part isn't a list")
    if "closed" in data:
        need(isinstance(data["closed"], dict) and set(data["closed"]) == {"report"}, "closed needs report")
    seen = set()
    for line in data["lines"]:
        valid = isinstance(line, dict) and all(
            v is True and "file" in line if k == "old" else isinstance(v, str) and v.strip() for k, v in line.items()
        )
        need(valid and "row" in line, f"each line needs a row, text fields and old only as true on a file: {line}")
        need(len(set(KINDS) & set(line)) == 1, f"line {line['row']} needs one of {', '.join(KINDS)}")
        need("elsewhere" not in line or "why" in line, f"line {line['row']} gives no reason (why)")
        need(set(line) <= {"row", "why", "old", *KINDS}, f"line {line['row']} has another key")
        right = line["row"] == "." or PART.fullmatch(line["row"])
        right = right and ("file" not in line or PART.fullmatch(line["file"]))
        need(right, f"line {line['row']} has a name that isn't like d/6/iii/A")
        need(line["row"].lower() not in seen, f"row {line['row']} has two lines")
        seen.add(line["row"].lower())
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
    for name in data["replaces"]:
        need(section_of(years.module_path(name)) == folder, f"replaces can name only files of {folder}, not {name}")
    need(not files.keys() & set(data["replaces"]), "it replaces a file that it names itself")
    return found


def read_lists(tree: years.Tree) -> dict[str, Section]:
    paths = [path for path in tree.under(LISTS) if not path.endswith("/.DS_Store")]
    if strange := [path for path in paths if not path.endswith(".yaml")]:
        raise ListError(f"{strange[0]}: a list ends in .yaml")
    return {path: parse(path, tree.text(path) or "") for path in paths}


def reads(modules: Mapping, name: str) -> list[str] | None:
    """The files that a rule file imports or extends; None if no rule file has this name."""
    if name.endswith(".test"):  # x.test.yaml is the test of x, whatever it holds.
        return None
    try:
        module = modules[name]
    except ValueError:
        return None
    named = list(module.get("imports") or ())
    if module.get("extends"):
        named.append(module["extends"])
    return [years.join_tool.module_id(str(item)) for item in named]


def module_of(tree: years.Tree, path: str) -> Mapping:
    file = yaml.load(tree.text(path) or "", years._LOADER)
    return (file.get("module") if isinstance(file, dict) else None) or {}


def cites(module: Mapping) -> set[str]:
    """The paragraphs that a rule file names as its source; 9(c)(4) is the same as 9/c/4."""
    source = module.get("source_verification") or {}
    named = {source.get("corpus_citation_path"), *(source.get("corpus_citation_paths") or ())} - {None}
    return {re.sub(r"\(([^()]+)\)", r"/\1", str(one)) for one in named}


def open_citations(lists: Iterable[Section]) -> set[str]:
    return set(SECTIONS.values()) - {s.data["section"] for s in lists if s.closed}


def only_about(module: Mapping, active: set[str]) -> str:
    """Name the open sections that together account for every citation."""
    homes = {nearest(one, active) for one in cites(module)}
    return " and ".join(sorted(homes)) if None not in homes else ""


def behind(roots: Iterable[str], modules: Mapping, lists: Iterable[Section]) -> dict[str, str | None]:
    """Trace shortest paths from roots, expanding closed sections as a whole."""
    whole = {name: section for section in lists if section.closed for name in section.files}
    found: dict[str, str | None] = dict.fromkeys(map(years.join_tool.module_id, roots))
    pending = deque(found)
    while pending:
        at = pending.popleft()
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


def program_roots(payload: Mapping) -> tuple[str, ...]:
    """The modules that a program file lists, as the build reads them."""
    scopes = {str(key).strip(): items for key, items in payload["scope"].items()}
    if extra := scopes.keys() - {"federal", "state"}:
        raise ListError(f"{payload['program']}: unexpected scope keys {sorted(extra)}")
    roots = {key: tuple(item.strip() for item in items) for key, items in scopes.items()}
    spec = SimpleNamespace(program=payload["program"].strip(), import_scopes=lambda: roots)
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
        if path.endswith(("/.DS_Store", ".test.yaml")):
            continue
        try:
            spec = yaml.load(tree.text(path) or "", Loader=years.builder._SpecLoader)
        except (ValueError, yaml.YAMLError) as error:
            raise ListError(f"{path}: {error}") from None
        if not isinstance(spec, dict):
            raise ListError(f"{path}: expected a program mapping")
        if bench:
            if spec.get("tests_only") is not True:
                raise ListError(f"{path}: every file in {BENCH} needs tests_only: true")
            if path.endswith(".slot-map.yaml"):
                continue
        allowed = PROGRAM_KEYS | ({"tests_only"} if bench else set())
        if extra := spec.keys() - allowed:
            raise ListError(f"{path}: unexpected program keys {sorted(map(str, extra))}. Only {BENCH} allows tests_only.")
        if "program" not in spec:
            raise ListError(f"{path}: missing program")
        found[path] = spec
    return found


def refusals(
    tree: years.Tree, lists: Mapping[str, Section], modules: Mapping | None = None, *, bench: bool = False
) -> dict[str, list[str]]:
    """Program file -> why it can't go out yet, one sentence for each list or missing file."""
    modules = years.Modules(tree) if modules is None else modules
    of = {name: section for section in lists.values() for name in section.files}
    replaced = {name for section in lists.values() for name in section.data["replaces"]}
    listed = {section.folder: section for section in lists.values()}
    active = open_citations(lists.values())
    unnamed: dict[str, str] = {}
    left = {path: missing(tree, section) for path, section in lists.items()}
    refused: dict[str, list[str]] = {}
    for spec, payload in programs(tree, bench).items():
        roots = program_roots(payload) if isinstance(payload.get("scope"), dict) else ()
        if not roots:  # The composer would look for the names of the outputs in every file.
            refused[spec] = [f"{spec} lists no file, so it doesn't say what it reads."]
            continue
        program = spec.removeprefix("programs/").rsplit("/", 1)[0]
        existing = {f"{target_of(PART_273)}/{part}" for part, readers in READERS.items() if program in readers}
        found = behind(roots, modules, () if bench else lists.values())
        why: dict[str, str] = {}
        for name in found:
            section = of.get(name)
            home = section_of(name.replace(":", "/", 1) + ".yaml")
            if section and years.module_path(name) in section.old:
                key, reason = name, "this file is still marked old"
            elif section and not bench and (not section.closed or left[section.path]):
                gone = left[section.path]
                state = f"still missing: {some(gone)}" if gone else "all its files are there"
                word = "whole any more" if section.closed else "closed"
                key, reason = section.path, f"{section.path} isn't {word} ({state})"
            elif reads(modules, name) is None:
                key, reason = name, "no rule file has this name"
            elif name in replaced or (home and home not in listed):
                if name in existing:
                    continue
                key, reason = name, "only its existing programs on main may read this file"
            elif home in listed and not section:
                key, reason = name, f"{listed[home].path} doesn't name it"
            elif section:
                continue
            else:
                if name not in unnamed:
                    unnamed[name] = only_about(modules[name].get("module") or {}, active)
                if not unnamed[name]:
                    continue
                key, reason = name, f"it cites only {unnamed[name]} outside the list"
            why.setdefault(key, f"{spec} can't read {name} yet: {reason}. The way there: {way(found, name)}.")
        if not bench and replaced.intersection(found) and of.keys() & found.keys():
            found = behind(roots, modules, ())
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


def not_whole(tree: years.Tree, section: Section, *, closing: bool = True) -> list[str]:
    """Why a list can't be closed with the files of ``tree``."""
    found = [f"{path} isn't there yet" for path in missing(tree, section)]
    found += [f"line {row} is still open" for row, line in section.lines.items() if "open" in line]
    if closing:
        pinned = tomllib.loads(tree.text(".axiom/toolchain.toml") or "")["toolchain"]["axiom_corpus_release"]
        if section.data["rows"]["release"] != pinned:
            found.append(f"its rows are from {section.data['rows']['release']}. The pin is {pinned}, run make first")
        imports = behind(section.files, years.Modules(tree), ())
        for other in read_lists(tree).values():
            for name in other.data["replaces"]:
                if name in imports:
                    found.append(f"{way(imports, name)} reads a file that {other.path} replaces")
    return [f"{section.path}: {reason}" for reason in found] or unfit(tree, section, section.files.values())


def unfit(tree: years.Tree, section: Section, paths: Iterable[str]) -> list[str]:
    """Which of these files a closed list can't have."""
    found, whole, lines = [], section.data["section"], section.lines
    home = target_of(section.folder)
    for name, path in section.files.items():
        if path not in paths:
            continue
        try:
            years.require_signed(tree, name)
        except years.YearsError as error:
            found.append(str(error))
        module, here = module_of(tree, path), path[len(section.folder) + 1 : -5]
        cited = {one[len(whole) + 1 :] or "." for one in cites(module) if f"{one}/".startswith(f"{whole}/")}
        for row, line in lines.items():
            if line.get("file") == here and not (nearest(row, cited) or "why" in line):
                found.append(f"{path} doesn't cite its paragraph, {row}, and the line doesn't say why")
        for item in module.get("deferred_outputs") or ():
            target = years.join_tool.module_id(str(item["output"]))
            if "/" in target and target != home and not target.startswith(home + "/"):
                continue
            row = nearest(target.removeprefix(home + "/"), lines) if "/" in target else None
            if lines.get(row, {}).get("file", here) == here:
                found.append(f"{path} leaves a part of this section open: {item['output']}")
    return [f"{section.path}: {reason}" for reason in found]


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
    for lists in [new] if new == prior else [new, prior]:
        for bench in (False, True):
            found += [reason for reasons in refusals(head, lists, modules, bench=bench).values() for reason in reasons]
    return list(dict.fromkeys(found))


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
        return yaml.safe_dump([value], default_flow_style=True, sort_keys=False, width=10**6, allow_unicode=True)[1:-2]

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
    source = root / ".axiom/toolchain.toml"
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
                    rows[path] = row
        if section not in rows:
            raise ListError(f"{name} has no row for {section}")
        return name, dict(sorted(rows.items(), key=lambda pair: pair[1].get("ordinal") or 0))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ListError(f"Cannot read {source}: {error}") from None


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
            if section.closed or (found := not_whole(tree, section)):
                raise ListError("\n".join(["it is closed already"] if section.closed else found))
            if args.corpus or (args.root / "releases").is_dir():
                cited = section.data["section"]
                release, rows = read_release(args.root, args.corpus or args.root, cited)
                if section.data["rows"]["paragraphs"].split() != paragraph_order(cited, rows, outside_text(rows, cited)):
                    raise ListError(f"The paragraphs differ from {release}, run make first")
            text = written(folder, {**section.data, "closed": {"report": args.report}})
    except (OSError, ValueError, TypeError) as error:
        raise SystemExit(f"Nothing was written. {error}") from None
    (args.root / path).parent.mkdir(parents=True, exist_ok=True)
    (args.root / path).write_text(text, encoding="utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
