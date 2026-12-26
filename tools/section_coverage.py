"""List a section's stored rows beside the rule files that cite them.

    python tools/section_coverage.py us/regulation/7/273/9 --corpus DIR

A list for a pull request that encodes a long section in parts. It holds:

* every stored row of the section, in the section's order, with its label, its
  first words, its length and its place in the section's text. A row without
  text (repealed, reserved) stands there with its heading. White space may
  differ between a row and the section;
* the text of the section that no row holds, as "text outside the stored rows";
* beside each row the rule files that cite exactly this row, then those that
  cite a parent or a child of it. A citation is ``corpus_citation_path`` or an
  entry of ``corpus_citation_paths`` in ``module.source_verification``, and it
  counts as a whole path;
* below the table, the ``deferred_outputs`` of each of these files as they
  stand in the file.

It draws no conclusion from any of this. The exit code says only whether the
list could be made.

``--corpus`` is a folder in the form of an axiom-corpus checkout that holds the
release pinned in ``.axiom/toolchain.toml``: the release object whose content
has the pinned digest, and every row file of the section's jurisdiction and
document class with the SHA-256 that the object and the file's lock name.
Otherwise the script stops and says what doesn't fit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
from pathlib import Path
from typing import Any, NamedTuple

import yaml

ROOTS = ("legislation", "policies", "regulations", "statutes")
OUTSIDE = "text outside the stored rows"
NOT_FOUND = "not found in the section's text"
LAST_LINE = "This list doesn't say whether the section is whole; a person or a judge does."
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def within(path: str, above: str) -> bool:
    return path == above or path.startswith(above + "/")


def label(path: str, section: str) -> str:
    if path == section:
        return "the whole section"
    if not within(path, section):
        return path
    return "".join(f"({part})" for part in path[len(section) + 1 :].split("/"))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise SystemExit(f"The list can't be made: {path} can't be read ({error}).") from None


def read_release(root: Path, corpus: Path, section: str) -> tuple[str, dict[str, dict]]:
    """The pinned release's name, and its rows at and below ``section`` in file order."""
    pin = tomllib.loads(read_file(root / ".axiom/toolchain.toml").decode())["toolchain"]
    name, digest = pin["axiom_corpus_release"], pin["axiom_corpus_release_content_sha256"]
    content = json.loads(read_file(corpus / "releases" / name / f"{digest}.json"))["content"]
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
    if sha256(canonical.encode()) != digest or content["release"] != name:
        raise SystemExit(f"The list can't be made: the release object isn't the pinned {name}.")
    folder = "/".join(["data/corpus/provisions", *section.split("/")[:2], ""])
    named = {a["path"]: a["sha256"] for a in content["artifacts"] if a["path"].startswith(folder)}
    files = {}
    for path, want in named.items():
        lock = path.replace("data/corpus/provisions", ".axiom/corpus-locks", 1)[: -len("jsonl")]
        locked = json.loads(read_file(corpus / f"{lock}json"))["files"]
        files[path] = read_file(corpus / path)
        if (
            sha256(files[path]) != want
            or {f["path"]: f["sha256"] for f in locked}.get(path) != want
        ):
            raise SystemExit(f"The list can't be made: {path} or its lock differs from {name}.")
    rows: dict[str, dict] = {}
    for data in files.values():
        for row in map(json.loads, filter(None, data.split(b"\n"))):
            path = row["citation_path"]
            if not within(path, section):
                continue
            if path in rows:
                raise SystemExit(f"The list can't be made: {name} has two rows {path}.")
            rows[path] = row
    if section not in rows:
        raise SystemExit(f"The list can't be made: {name} has no row {section}.")
    return name, rows


class Line(NamedTuple):
    #: The row's citation path, or ``None`` for text outside the stored rows.
    path: str | None
    words: str
    length: int
    #: Where the text stands in the section's text, as ``[start, end)``.
    place: tuple[int, int] | None


def lay_out(rows: dict[str, dict], section: str) -> list[Line]:
    """One line for each row below the section and for each text that no row holds."""
    body = rows[section].get("body") or ""
    # Rows are searched without white space; ``kept`` maps a found place back to the text.
    kept = [index for index, char in enumerate(body) if not char.isspace()]
    tight = "".join(body[index] for index in kept)
    below: dict[str, list[str]] = {}
    for path in sorted(rows, key=lambda p: rows[p].get("ordinal") or 0):
        parent = path
        while parent != section and ((parent := parent.rsplit("/", 1)[0]) not in rows):
            pass
        if path != section:
            below.setdefault(parent, []).append(path)

    def locate(path: str, at: int, end: int) -> tuple[int, int] | None:
        """The row's place in ``tight``, with its label and heading if they stand before it."""
        heading, text = rows[path].get("heading") or "", rows[path].get("body") or ""
        mark = f"({path.rsplit('/', 1)[1]})"
        for words in (heading and mark + heading + text, text and mark + text, text):
            words = "".join(words.split())
            if words and (start := tight.find(words, at, end)) >= 0:
                return start, start + len(words)
        return None

    found: list[tuple[str, tuple[int, int] | None]] = []

    def walk(path: str, at: int, end: int) -> None:
        """Place the rows below ``path``, each after the one before it and inside its parent."""
        placed = []
        for child in below.get(path, []):
            place = locate(child, at, end)
            placed.append((child, place, at))
            at = place[1] if place else at
        for number, (child, place, after) in enumerate(placed):
            found.append((child, place))
            upto = next((later[0] for _, later, _ in placed[number + 1 :] if later), end)
            walk(child, *(place or (after, upto)))

    walk(section, 0, len(tight))

    def line(path: str | None, place: tuple[int, int] | None) -> Line:
        here = (kept[place[0]], kept[place[1] - 1] + 1) if place else None
        if path is None:
            text = body[slice(*here)] if here else ""
            return Line(None, text, len(text), here)
        text, heading = rows[path].get("body") or "", rows[path].get("heading") or "none"
        return Line(path, text or f"no text; heading: {heading}", len(text), here)

    outside, at = [], 0
    places = sorted(place for _, place in found if place)
    for start, end in [*places, (len(tight), len(tight))]:
        if start > at:
            outside.append((at, start))
        at = max(at, end)
    lines = []
    for path, place in found:
        while place and outside and outside[0][1] <= place[0]:
            lines.append(line(None, outside.pop(0)))
        lines.append(line(path, place))
    return lines + [line(None, place) for place in outside]


def entry(node: Any, key: str) -> Any:
    return node.get(key) if isinstance(node, dict) else None


def cited_paths(name: str, text: str) -> set[str]:
    """The citation paths in a rule file's ``module.source_verification``."""
    try:
        source = entry(entry(yaml.load(text, LOADER), "module"), "source_verification")
    except yaml.YAMLError as error:
        raise SystemExit(f"The list can't be made: {name} isn't readable YAML ({error}).") from None
    plural = entry(source, "corpus_citation_paths")
    paths = [entry(source, "corpus_citation_path"), *(plural if isinstance(plural, list) else [])]
    return {path for path in paths if isinstance(path, str)}


def citing_files(root: Path, section: str) -> dict[str, tuple[set[str], str]]:
    """Each rule file that cites the section, a row below it or a path above it, with its text."""
    files = {}
    start = "/".join(section.split("/")[:3])
    for folder in ROOTS:
        for path in sorted(root.glob(f"*/{folder}/**/*.yaml")):
            if path.name.endswith(".test.yaml"):
                continue
            text = read_file(path).decode("utf-8")
            # Without a backslash a YAML string stands in the file as it is.
            if start not in text and "\\" not in text:
                continue
            name = path.relative_to(root).as_posix()
            cited = cited_paths(name, text)
            cited = {c for c in cited if within(c, section) or within(section, c)}
            if cited:
                files[name] = (cited, text)
    return dict(sorted(files.items()))


def beside(path: str, files: dict[str, tuple[set[str], str]], section: str) -> str:
    """The files that cite the row, then those that cite a parent or a child of it."""
    exact, near = [], []
    for name, (cited, _) in files.items():
        for other in sorted(cited):
            if other == path:
                exact.append(f"`{name}`")
            elif within(path, other):
                near.append(f"`{name}` (parent: {label(other, section)})")
            elif within(other, path):
                near.append(f"`{name}` (child: {label(other, section)})")
    return ", ".join(exact + near) or "none"


def deferred_block(text: str) -> str:
    """``module.deferred_outputs`` with its key, cut out of the file."""
    node = yaml.compose(text, yaml.SafeLoader)
    for key in ("module", "deferred_outputs"):
        pairs = node.value if isinstance(node, yaml.MappingNode) else []
        found = next(((k, v) for k, v in pairs if k.value == key), None)
        if not found:
            return ""
        name, node = found
    return text[name.start_mark.index - name.start_mark.column : node.end_mark.index].rstrip()


def cell(text: str, longest: int = 90) -> str:
    text = " ".join(text.split())
    return (text if len(text) <= longest else text[:longest].rstrip() + " …").replace("|", "\\|")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("section", help="citation path, such as us/regulation/7/273/9")
    parser.add_argument("--corpus", type=Path, required=True, help="folder with the pinned release")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)
    section, root = args.section.strip("/"), args.root
    try:
        release, rows = read_release(root, args.corpus, section)
        lines, files = lay_out(rows, section), citing_files(root, section)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise SystemExit(f"The list can't be made: a file has another form ({error!r}).") from None
    blocks = {name: deferred_block(text) for name, (_, text) in files.items()}
    length = len(rows[section].get("body") or "")
    print(f"### `{section}`: {len(rows) - 1} stored rows below it, {length:,} characters\n")
    print(f"Release `{release}`. Files that cite it: {beside(section, files, section)}.\n")
    print("| Row | First words | Characters | Place in the section | Files that cite it |")
    print("| --- | --- | ---: | --- | --- |")
    for path, words, size, place in lines:
        name = label(path, section) if path else OUTSIDE
        where = f"{place[0] + 1:,} to {place[1]:,}" if place else NOT_FOUND
        cites = beside(path, files, section) if path else ""
        print(f"| {name} | {cell(words)} | {size:,} | {where} | {cites} |")
    print("\n**`deferred_outputs` of these files, as they stand there**")
    for name, block in blocks.items():
        print(f"\n`{name}`:" + (f"\n\n```yaml\n{block}\n```" if block else " none"))
    print(f"\n{LAST_LINE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
