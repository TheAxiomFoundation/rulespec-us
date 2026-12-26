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
  folder, the paragraph that its ``corpus_citation_path`` names. It holds the
  whole paragraph with everything below it, except what its
  ``deferred_outputs`` name: those paragraphs need a statement of their own. A
  file without rules (``status: deferred`` and the like) holds nothing. The
  file of the whole section is named above the table and holds nothing in it.
* "nothing to compute" and "open" come only from the ``--said`` file, one
  paragraph a line, with a reason:

      (b)     open     Long. It goes into the next run.
      (h)     nothing  Tells the State agency which form to use.
      (c)[1]  us/regulations/7-cfr/273/9/c/1.yaml  The lead-in stands in its condition.
      [2]     nothing  Editorial note.

  ``(c)[1]`` is the first piece of (c)'s own text outside the paragraphs below
  it, ``[2]`` the second piece of the section's. The table prints these names.
  Such a piece can also be held by a file, which the line then names.

A paragraph that is settled as a whole takes one line, and its own text outside
the paragraphs below it another, because a lead-in or a closing sentence can
bind the whole list. Otherwise the table goes down to the paragraphs below it,
and each piece of its own text needs a statement too. ``--all`` prints every
stored row. If the encoder (``axiom_encode``) can be imported, its own checks
compare the input and rule names of the section's files with each other.

The exit code is 1 if a line has no statement, if a statement fits no line, or
if two files clash; the reasons stand below the table.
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
from pathlib import Path

ROOTS = {"regulations": "regulation", "statutes": "statute", "policies": "policy"}
STATES = {"open": "**open**", "nothing": "nothing to compute"}


def place_of(relative: str) -> str:
    """The citation path of the place where a rule file stands."""
    parts = relative.removesuffix(".yaml").split("/")
    if len(parts) < 3 or parts[1] not in ROOTS:
        return relative
    return "/".join([parts[0], ROOTS[parts[1]], parts[2].removesuffix("-cfr"), *parts[3:]])


def module_facts(text: str) -> tuple[str | None, list[str], str | None]:
    """A rule file's own citation, deferred outputs and module status."""

    def below(key: str, source: str, indent: str) -> str:
        found = re.search(rf"(?m)^{indent}{key}:[ ]*\n((?:(?:{indent}[ -].*)?\n)*)", source)
        return found[1] if found else ""

    module = below("module", text + "\n", "")
    cited = re.search(
        r"(?m)^    corpus_citation_path: *['\"]?([^\s'\"]+)",
        below("source_verification", module, "  "),
    )
    status = re.search(r"(?m)^  status: *['\"]?([^\s'\"]+)", module)
    deferred = re.findall(
        r"(?m)^ +(?:- +)?output: *(?:>-?\n +)?['\"]?([^\s'\"]+)",
        below("deferred_outputs", module, "  "),
    )
    return cited and cited[1], deferred, status and status[1]


def label(path: str, section: str) -> str:
    return "".join(f"({part})" for part in path[len(section) + 1 :].split("/") if part)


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


def section_files(root: Path, section: str) -> tuple[dict[str, list], list[str]]:
    """Paragraph -> its rule files, each with (file, deferred outputs, status); and problems."""
    files: dict[str, list] = {}
    problems = []
    for path in sorted((root / section.split("/")[0]).rglob("*.yaml")):
        relative = path.relative_to(root).as_posix()
        if relative.endswith(".test.yaml") or relative.split("/")[1] not in {*ROOTS, "legislation"}:
            continue
        place, text = place_of(relative), path.read_text("utf-8")
        inside = (place + "/").startswith(section + "/")
        if not inside and section not in text:
            continue
        cited, deferred, status = module_facts(text)
        if inside and cited and not (place + "/").startswith(cited + "/"):
            problems.append(f"`{relative}` stands at {place} but cites {cited}")
        if inside or (cited and (cited + "/").startswith(section + "/")):
            files.setdefault(place if inside else cited, []).append((relative, deferred, status))
    return files, problems


class Table:
    def __init__(self, rows: dict, files: dict, said: dict, section: str, everything: bool) -> None:
        self.rows, self.files, self.said, self.section = rows, files, said, section
        self.everything, self.body, self.spans = (
            everything,
            rows[section]["body"] or "",
            spans(rows, section),
        )
        self.lines: list[tuple[str, str, int, str]] = []
        self.problems: list[str] = []
        self.used: set[str] = set()

    def add(self, name: str, text: str, state: str) -> None:
        words = " ".join(text.split())
        if len(words) > 90:
            words = f"{words[:60].rstrip()} … {words[-25:].lstrip()}"
        self.lines.append((name, words.replace("|", "\\|"), len(text), state))

    def statement(self, name: str, *, piece: bool = False) -> str | None:
        state, reason = self.said.get(name, (None, ""))
        if state is None:
            return None
        self.used.add(name)
        if state in STATES:
            return f"{STATES[state]}: {reason}"
        known = {f for held in self.files.values() for f, _, status in held if status is None}
        if not piece or state not in known:
            self.problems.append(
                f"{name}: `{state}` is neither open, nothing nor a rule file of the section"
            )
        return f"`{state}`: {reason}"

    def below(self, path: str) -> list[str]:
        """The files that stand below ``path``."""
        return [
            f"`{f}`"
            for p in sorted(self.files)
            if p.startswith(path + "/")
            for f, _, _ in self.files[p]
        ]

    def walk(self, path: str, held: str | None = None) -> None:
        name = label(path, self.section)
        text = self.body[slice(*self.spans[path])]
        if held:
            self.add(name, text, held)
            return self.parts(path, held)
        real = [(f, deferred) for f, deferred, status in self.files.get(path, []) if status is None]
        stated = None if path == self.section else self.statement(name)
        more = f"; below it {', '.join(self.below(path))}" if self.below(path) else ""
        if real and path != self.section:
            if stated:
                self.problems.append(
                    f"{name} has a rule file and also stands in the list as: {stated}"
                )
            deferred = [d for _, names in real for d in names]
            here = [
                d.split("#")[-1]
                for d in deferred
                if place_of(d.split("#")[0].replace(":", "/", 1)) == path
            ]
            note = f"; it defers {', '.join(f'`{d}`' for d in here)}" if here else ""
            self.add(name, text, ", ".join(f"`{f}`" for f, _ in real) + note + more)
            self.parts(path, f"with {name}")
            for place in sorted(
                {place_of(d.split("#")[0].replace(":", "/", 1)) for d in deferred} - {path}
            ):
                if place.startswith(path + "/"):
                    self.deferred(place, name)
        elif stated:
            self.add(name, text, stated + more)
            self.parts(path, f"with {name}")
        elif (
            path == self.section
            or more
            or any(k.startswith((name + "(", name + "[")) for k in self.said)
        ):
            if path != self.section:
                self.add(name, text, "in parts:")
            self.parts(path)
        else:
            self.unsaid(name, text)

    def deferred(self, place: str, holder: str) -> None:
        """A paragraph that the file of a paragraph above it leaves out."""
        name = label(place, self.section)
        text = self.body[slice(*self.spans[place])] if place in self.spans else ""
        real = [f"`{f}`" for f, _, status in self.files.get(place, []) if status is None]
        stated = ", ".join(real) or self.statement(name)
        if stated:
            self.add(name, text, f"{stated} (left out by the file of {holder})")
        else:
            self.unsaid(name, text, f", and the file of {holder} leaves it out")

    def unsaid(self, name: str, text: str, why: str = "") -> None:
        self.add(name, text, "NOTHING SAID")
        self.problems.append(f"{name}: no rule file, and the list doesn't name it{why}")

    def parts(self, path: str, held: str | None = None) -> None:
        """The paragraphs below ``path`` and its own text between them, in the order of the text."""
        below = [p for p in self.spans if p.rsplit("/", 1)[0] == path and p != self.section]
        at, end = self.spans[path]
        count = 0
        for child in [*sorted(below, key=lambda p: self.spans[p]), None]:
            start, stop = self.spans[child] if child else (end, end)
            piece = self.body[at:start].strip(" \n\t|")
            if piece and (below or path == self.section):
                count += 1
                name = f"{label(path, self.section)}[{count}]"
                stated = self.statement(name, piece=True) or held
                if stated:
                    self.add(name, piece, stated)
                else:
                    self.unsaid(name, piece)
            if child and (self.everything or not held):
                self.walk(child, held)
            at = max(at, stop)


def name_clashes(root: Path, section: str, files: list[str]) -> tuple[str, list[str]]:
    """What the encoder's own checks say about the names in the section's files."""
    try:
        import axiom_encode
        from axiom_encode.harness import validator_pipeline as pipeline
    except ImportError:
        return "Names of inputs and rules: not compared, `axiom_encode` isn't installed here.", []
    clashes = []
    home = section.split("/")[0]
    with tempfile.TemporaryDirectory() as folder:
        # The rule-name check reads every file of a checkout; the section's own files are enough.
        copy = (
            Path(folder).resolve() / root.name
            if root.name.startswith("rulespec-")
            else Path(folder).resolve() / "rulespec-us"
        )
        for name in files:
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, copy / name)
        for name in files:
            text = (root / name).read_text("utf-8")
            found = pipeline.find_child_fragment_reencoding_issues(
                text, rules_file=root / name, policy_repo_path=root / home
            )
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


def read_said(path: Path | None) -> dict[str, tuple[str, str]]:
    said: dict[str, tuple[str, str]] = {}
    for number, line in enumerate(path.read_text("utf-8").splitlines() if path else [], 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split(None, 2)
        if len(fields) < 3 or not re.fullmatch(r"(?:\([^()\s]+\))*(?:\[\d+\])?", fields[0]):
            raise SystemExit(f"{path}, line {number}: expected a paragraph, a state and a reason")
        if fields[0] in said:
            raise SystemExit(f"{path}, line {number}: {fields[0]} stands there twice")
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
    files, problems = section_files(root, section)
    said = read_said(args.said)
    table = Table(rows, files, said, section, args.all)
    table.walk(section)
    problems += table.problems
    problems += [
        f"{name} stands in the list, but the table has no such line"
        for name in said
        if name not in table.used
    ]
    problems += [
        f"`{f}` stands at {label(p, section)}, which has no stored row"
        for p in files
        if p not in rows
        for f, _, _ in files[p]
    ]
    problems += [
        f"`{f}` has the status {status}: it holds nothing"
        for held in files.values()
        for f, _, status in held
        if status
    ]
    names, clashes = name_clashes(
        root, section, sorted({f for held in files.values() for f, _, _ in held})
    )
    print(f"### `{section}`: {len(rows) - 1} stored paragraphs, {len(table.body):,} characters\n")
    print(f"Release `{pin['axiom_corpus_release']}`: {'; '.join(notes)}.")
    whole = [f"`{f}`" for f, _, _ in files.get(section, [])]
    print(f"Files of the whole section, not counted below: {', '.join(whole) or 'none'}.\n")
    print("`(x)[1]` is the first piece of (x)'s own text, outside the paragraphs below it.\n")
    print("| Paragraph | Text | Characters | Held by |\n| --- | --- | ---: | --- |")
    for name, words, length, state in table.lines:
        print(f"| {name} | {words} | {length:,} | {state} |")
    print(f"\n{names}")
    for heading, items in (("Name clashes", clashes), ("Not settled", problems)):
        if items:
            print(f"\n**{heading}**\n\n" + "\n".join(f"- {item}" for item in items))
    return 1 if clashes or problems else 0


if __name__ == "__main__":
    sys.exit(main())
