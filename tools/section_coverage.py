"""Make the table for a pull request that encodes a long section in parts.

    python tools/section_coverage.py us/regulation/7/273/9 --corpus DIR --said FILE

For every stored paragraph of the section the table says one of three things:
the rule file that holds it, "nothing to compute", or "open". Text of the
section that no paragraph row holds (a lead-in, a closing sentence, a paragraph
without a row of its own, an editorial note) gets a line of its own.

Nothing is guessed:

* The paragraphs are the rows of the release that ``.axiom/toolchain.toml``
  pins. ``--corpus`` is a folder in the form of an axiom-corpus checkout. The
  release's selector, the row files and their locks are read from it, and each
  row file must have its lock's SHA-256.
* A rule file holds the paragraph where it stands
  (``us/regulations/7-cfr/273/11/c.yaml`` holds (c)), or, outside the section's
  folder, the paragraph that its ``corpus_citation_path`` names. A file without
  rules, or one that cites another section, holds nothing. The file of the
  whole section is named above the table and holds nothing in it.
* "nothing to compute" and "open" come only from the ``--said`` file, one
  paragraph a line, with a reason:

      (b)     open     Long. It goes into the next run.
      (h)     nothing  Tells the State agency which form to use.
      (c)[1]  us/regulations/7-cfr/273/9/c/1.yaml  The lead-in stands in its condition.
      [2]     nothing  Editorial note.

  ``(c)[1]`` is the first piece of (c)'s own text outside the paragraphs below
  it, ``[2]`` the second piece of the section's. The table prints these names.
  Such a piece can also be held by the file of a paragraph, which the line then
  names.

The table is made in one walk from the section down, and each row gets one
line. Its state is the first of these that exists:

1. its own rule file;
2. its own line in the ``--said`` file;
3. the state of the paragraph above it, "with (c)". A row that the file above
   it defers, or whose own file holds nothing, doesn't get this state. It needs
   a line in the ``--said`` file;
4. "in parts", if something is said about a row or a piece below it. Then each
   of those needs a state. Otherwise the row counts as not settled.

A row that only has the state of the paragraph above it is left out, unless
``--all`` asks for every stored row. The pieces of a printed row's own text are
always printed, because a lead-in or a closing sentence can bind the whole list.

If the encoder (``axiom_encode``) can be imported, its own checks compare the
input and rule names of the section's files with each other.

The exit code is 1 if a line has no state, a line of the ``--said`` file fits
nothing, a file belongs to or defers a paragraph without a stored row, or two
files clash. The reasons stand below the table.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

import yaml

ROOTS = {"regulations": "regulation", "statutes": "statute", "policies": "policy"}
STATES = {"open": "**open**", "nothing": "nothing to compute"}
UNSAID = "NOTHING SAID"
LIMITS = """**What this table doesn't prove**

It shows that a named rule file has rules and stands at the paragraph or cites
it, and it names what the file itself defers. It doesn't show that the file
says the whole law of the paragraph, or says it right. That takes a reader who
compares the two."""


def place_of(relative: str) -> str:
    """The citation path of the place where a rule file stands."""
    parts = relative.removesuffix(".yaml").split("/")
    if len(parts) < 3 or parts[1] not in ROOTS:
        return relative
    return "/".join([parts[0], ROOTS[parts[1]], parts[2].removesuffix("-cfr"), *parts[3:]])


def label(path: str, section: str) -> str:
    return "".join(f"({part})" for part in path[len(section) + 1 :].split("/") if part)


def within(path: str, above: str) -> bool:
    return path == above or path.startswith(above + "/")


class RuleFile(NamedTuple):
    """One rule file of the section."""

    name: str
    #: The paragraph where it stands or, from outside the section's folder, that it cites.
    place: str
    #: Its deferred outputs, each with the paragraph that the output names.
    deferred: tuple[tuple[str, str], ...]
    #: Why it holds nothing, or "".
    empty: str


def read_rule_file(name: str, text: str, section: str) -> RuleFile | None:
    """The file's facts, or ``None`` if it isn't a file of the section."""
    try:
        payload = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise SystemExit(f"{name} can't be read as YAML: {error}") from None
    payload = payload if isinstance(payload, dict) else {}
    module = payload.get("module") or {}
    cited = (module.get("source_verification") or {}).get("corpus_citation_path")
    place = place_of(name)
    elsewhere = False
    if within(place, section):
        elsewhere = bool(cited) and not within(place, cited)
    elif cited and within(cited, section):
        place = cited
    else:
        return None
    outputs = [
        item.get("output") if isinstance(item, dict) else item
        for item in module.get("deferred_outputs") or []
    ]
    if not all(isinstance(output, str) and output for output in outputs):
        raise SystemExit(f"{name} has a deferred output without a name")
    empty = ""
    if module.get("status"):
        empty = f"has the status {module['status']}"
    elif not payload.get("rules"):
        empty = "has no rules"
    elif elsewhere:
        empty = f"cites {cited}"
    deferred = ((o, place_of(o.split("#")[0].replace(":", "/", 1))) for o in outputs)
    return RuleFile(name, place, tuple(deferred), empty)


def section_files(texts: Iterable[tuple[str, str]], section: str) -> list[RuleFile]:
    """The section's rule files among ``(path, text)`` pairs of a checkout."""
    found = (read_rule_file(name, text, section) for name, text in texts)
    return [file for file in found if file]


def candidate_texts(root: Path, section: str) -> Iterable[tuple[str, str]]:
    """The rule files of the checkout that can belong to the section."""
    for path in sorted((root / section.split("/")[0]).rglob("*.yaml")):
        name = path.relative_to(root).as_posix()
        if name.endswith(".test.yaml") or name.split("/")[1] not in {*ROOTS, "legislation"}:
            continue
        text = path.read_text("utf-8")
        if within(place_of(name), section) or section in text:
            yield name, text


def read_rows(corpus: Path, release: str, section: str) -> tuple[dict, list[str]]:
    """The release's rows at and below ``section``, and where they come from."""
    selector = json.loads((corpus / f"manifests/releases/{release}.json").read_text("utf-8"))
    kind = section.split("/")[:2]
    rows: dict[str, dict] = {}
    notes, absent = [], 0
    for scope in selector["scopes"]:
        if [scope["jurisdiction"], scope["document_class"]] != kind:
            continue
        relative = "/".join(["data/corpus/provisions", *kind, scope["version"] + ".jsonl"])
        if not (corpus / relative).is_file():
            absent += 1
            continue
        content = (corpus / relative).read_bytes()
        found = 0
        for line in content.decode("utf-8").splitlines():
            if section not in line:
                continue
            row = json.loads(line)
            path = row["citation_path"]
            if path == section or path.startswith(section + "/"):
                if path in rows:
                    raise SystemExit(f"{path} has two rows in {release}")
                rows[path] = row
                found += 1
        if found:
            lock = corpus / ".axiom/corpus-locks" / "/".join([*kind, scope["version"] + ".json"])
            want = {f["path"]: f["sha256"] for f in json.loads(lock.read_text("utf-8"))["files"]}
            if hashlib.sha256(content).hexdigest() != want.get(relative):
                raise SystemExit(f"{relative} differs from its lock")
            notes.append(f"{found} rows from `{scope['version']}`, SHA-256 `{want[relative]}`")
    if section not in rows:
        raise SystemExit(f"{release} has no row {section} in {corpus} ({absent} files absent)")
    if absent:
        notes.append(
            f"{absent} other `{'/'.join(kind)}` row files of the release weren't there to read"
        )
    return rows, notes


def spans(rows: dict, section: str) -> dict[str, tuple[int, int]]:
    """Where each row's text stands in the section's text."""
    body = rows[section]["body"] or ""
    out = {section: (0, len(body))}
    after: dict[str, int] = {}
    for path in sorted(rows, key=lambda p: (p.count("/"), rows[p].get("ordinal") or 0)):
        if path == section:
            continue
        parent = path.rsplit("/", 1)[0]
        text = rows[path].get("body") or ""
        start = (rows[path].get("metadata") or {}).get("char_start")
        if start is None and parent in out:
            start = body.find(text, after.get(parent, out[parent][0]), out[parent][1])
        if (
            parent not in out
            or not text
            or start is None
            or start < 0
            or body[start : start + len(text)] != text
        ):
            raise SystemExit(f"{path}: the row's text isn't at its place in the section's text")
        out[path] = (start, start + len(text))
        after[parent] = start + len(text)
    return out


class Given(NamedTuple):
    """What a paragraph gives to its own text and to the rows below it."""

    state: str
    #: The rows below it that its rule file defers, and whose file that is.
    left_out: frozenset[str] = frozenset()
    holder: str = ""


class Table:
    """The lines ``(name, text, length, state)`` of a section, and what isn't settled."""

    def __init__(
        self,
        rows: dict,
        files: list[RuleFile],
        said: dict[str, tuple[str, str]],
        section: str,
        everything: bool = False,
    ) -> None:
        self.said, self.section, self.everything = said, section, everything
        self.body, self.spans = rows[section]["body"] or "", spans(rows, section)
        self.files: dict[str, list[RuleFile]] = {}
        for file in files:
            self.files.setdefault(file.place, []).append(file)
        self.below: dict[str, list[str]] = {}
        for path in sorted(rows, key=lambda p: self.spans[p]):
            if path != section:
                self.below.setdefault(path.rsplit("/", 1)[0], []).append(path)
        # The rows of which a file or the list says something, itself or of its own text.
        self.pieces = {self.path(name) for name in said if name.endswith("]")}
        self.named = {*self.files, *self.pieces, *map(self.path, said)}
        self.lines: list[tuple[str, str, int, str]] = []
        self.problems: list[str] = []
        self.used: set[str] = set()
        self.parts(section, None)
        self.problems += [
            f"{name} stands in the list, but the table has no such line"
            for name in said
            if name not in self.used
        ]
        for file in files:
            if file.place not in rows:
                self.problems.append(
                    f"`{file.name}` belongs to {label(file.place, section)}, "
                    "which has no stored row"
                )
            self.problems += [
                f"`{file.name}` defers `{output}`, but {label(place, section)} has no stored row"
                for output, place in file.deferred
                if within(place, section) and place not in rows
            ]

    def path(self, name: str) -> str:
        """The row of ``(c)(1)`` or ``(c)(1)[2]``."""
        return "/".join([self.section, *re.findall(r"\(([^()]+)\)", name)])

    def add(self, name: str, text: str, state: str) -> None:
        words = " ".join(text.split())
        if len(words) > 90:
            words = f"{words[:60].rstrip()} … {words[-25:].lstrip()}"
        self.lines.append((name, words, len(text), state))

    def statement(self, name: str, *, piece: bool = False) -> tuple[str, str] | None:
        """The list's state for ``name``, without and with its reason."""
        if name not in self.said:
            return None
        self.used.add(name)
        state, reason = self.said[name]
        # The file of the whole section holds nothing, so it can't hold a piece either.
        holding = {
            f.name
            for p, held in self.files.items()
            for f in held
            if p != self.section and not f.empty
        }
        if state in STATES:
            return STATES[state], f"{STATES[state]}: {reason}"
        if piece and state in holding:
            return f"`{state}`", f"`{state}`: {reason}"
        allowed = "open, nothing nor the rule file of a paragraph" if piece else "open nor nothing"
        self.problems.append(f"{name}: `{state}` is neither {allowed}")
        return None

    def parts(self, path: str, given: Given | None) -> None:
        """The own text of ``path`` and the rows below it, in the order of the text."""
        rows = self.below.get(path, [])
        at, end = self.spans[path]
        count = 0
        for child in [*rows, None]:
            start, stop = self.spans[child] if child else (end, end)
            text = self.body[at:start].strip(" \n\t|")
            if text and (rows or path == self.section):
                count += 1
                self.piece(f"{label(path, self.section)}[{count}]", text, given)
            if child and self.printed(child, given):
                self.parts(child, self.row(child, given))
            at = max(at, stop)

    def printed(self, path: str, given: Given | None) -> bool:
        """Whether a row says more than the state of the paragraph above it."""
        if self.everything or not given:
            return True
        return any(within(p, path) for p in self.named | given.left_out)

    def piece(self, name: str, text: str, given: Given | None) -> None:
        stated = self.statement(name, piece=True)
        if not stated and not given:
            self.problems.append(f"{name}: the list doesn't name it")
        self.add(name, text, stated[1] if stated else given.state if given else UNSAID)

    def row(self, path: str, given: Given | None) -> Given | None:
        """Add the row's line. Return what the row gives to its own text and the rows below it."""
        name, files = label(path, self.section), self.files.get(path, [])
        holding, stated = [f for f in files if not f.empty], self.statement(name)
        notes = [f"`{f.name}` stands here but {f.empty}" for f in files if f.empty]
        if given and path in given.left_out:
            notes.append(f"the file of {given.holder} leaves it out")
        if notes:
            given = None
        if holding:
            if stated:
                self.problems.append(f"{name} has a rule file and also stands in the list")
            deferred = [item for f in holding for item in f.deferred]
            left_out = frozenset(place for _, place in deferred if place.startswith(path + "/"))
            here = [f"`{output}`" for output, place in deferred if place not in left_out]
            if here:
                notes.append(f"it defers {', '.join(here)}")
            state = ", ".join(f"`{f.name}`" for f in holding)
            gives = Given(f"with {name}", left_out, name)
        elif stated:
            state, gives = stated[1], Given(f"{stated[0]}, with {name}")
        elif given:
            state, gives = given.state, given
        elif path in self.pieces or any(p.startswith(path + "/") for p in self.named):
            state, gives = "in parts", None
        else:
            state, gives = UNSAID, Given(f"{UNSAID}, with {name}")
            why = ["no rule file, and the list doesn't name it", *notes]
            self.problems.append(f"{name}: {'; '.join(why)}")
        self.add(name, self.body[slice(*self.spans[path])], "; ".join([state, *notes]))
        return gives


def name_clashes(root: Path, section: str, files: list[str]) -> tuple[str, list[str]]:
    """What the encoder's own checks say about the names in the section's files."""
    try:
        import axiom_encode
        from axiom_encode.harness import validator_pipeline as pipeline
    except ImportError:
        return "Names of inputs and rules: not compared, `axiom_encode` isn't installed here.", []
    clashes = []
    home = root / section.split("/")[0]
    with tempfile.TemporaryDirectory() as folder:
        # The rule-name check reads every file of a checkout; the section's own files are enough.
        name = root.name if root.name.startswith("rulespec-") else "rulespec-us"
        copy = Path(folder).resolve() / name
        for name in files:
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, copy / name)
        for name in files:
            text = (root / name).read_text("utf-8")
            # The input check runs in the checkout, because it looks up imports there. It reads
            # every file below ``name``; what it says about a file of another section is left out.
            others = [
                f"`{path.relative_to(home).as_posix()}`"
                for path in (root / name).with_suffix("").rglob("*.yaml")
                if path.relative_to(root).as_posix() not in files
            ]
            found = [
                issue
                for issue in pipeline.find_child_fragment_reencoding_issues(
                    text, rules_file=root / name, policy_repo_path=home
                )
                if not any(other in str(issue) for other in others)
            ]
            found += [
                issue
                for issue in pipeline.find_upstream_placement_issues(text, rules_file=copy / name)
                if str(issue).startswith("Upstream placement violation")
            ]
            found += pipeline.find_sibling_rule_name_collision_issues(text, copy / name)
            clashes += [f"`{name}`: {issue}" for issue in found]
    version = getattr(axiom_encode, "__version__", "unknown")
    return (
        f"Names of inputs and rules: compared by axiom-encode {version} in {len(files)} files.",
        clashes,
    )


def read_said(text: str) -> dict[str, tuple[str, str]]:
    said: dict[str, tuple[str, str]] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split(None, 2)
        if len(fields) < 3 or not re.fullmatch(r"(?:\([^()\s]+\))*(?:\[\d+\])?", fields[0]):
            raise SystemExit(f"The list, line {number}: expected a paragraph, a state and a reason")
        if fields[0] in said:
            raise SystemExit(f"The list, line {number}: {fields[0]} stands there twice")
        said[fields[0]] = (fields[1], fields[2].strip())
    return said


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("section", help="citation path, such as us/regulation/7/273/9")
    parser.add_argument("--corpus", type=Path, required=True, help="folder with the release's rows")
    parser.add_argument(
        "--said", type=Path, help="the short list of paragraphs without a rule file"
    )
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--all", action="store_true", help="print every stored row")
    args = parser.parse_args(argv)
    section, root = args.section.strip("/"), args.root.resolve()
    pin = tomllib.loads((root / ".axiom/toolchain.toml").read_text("utf-8"))["toolchain"]
    rows, notes = read_rows(args.corpus, pin["axiom_corpus_release"], section)
    files = section_files(candidate_texts(root, section), section)
    said = read_said(args.said.read_text("utf-8")) if args.said else {}
    table = Table(rows, files, said, section, args.all)
    names, clashes = name_clashes(root, section, sorted(file.name for file in files))
    print(f"### `{section}`: {len(rows) - 1} stored paragraphs, {len(table.body):,} characters\n")
    print(f"Release `{pin['axiom_corpus_release']}`: {'; '.join(notes)}.")
    whole = [f"`{file.name}`" for file in files if file.place == section]
    print(f"Files of the whole section, which hold nothing here: {', '.join(whole) or 'none'}.\n")
    print("`(x)[1]` is the first piece of (x)'s own text, outside the paragraphs below it.")
    if not args.all:
        print("Rows that only have the state of the paragraph above them are left out.")
    print("\n| Paragraph | Text | Characters | Held by |\n| --- | --- | ---: | --- |")
    for name, words, length, state in table.lines:
        cells = (name, words, f"{length:,}", state)
        print(f"| {' | '.join(cell.replace('|', chr(92) + '|') for cell in cells)} |")
    print(f"\n{names}")
    for heading, items in (("Name clashes", clashes), ("Not settled", table.problems)):
        if items:
            print(f"\n**{heading}**\n\n" + "\n".join(f"- {item}" for item in items))
    print(f"\n{LIMITS}")
    return 1 if clashes or table.problems else 0


if __name__ == "__main__":
    sys.exit(main())
