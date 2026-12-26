#!/usr/bin/env python3
"""Compile one released program again, and compare it with the release.

    AXIOM_RULES_ENGINE_BIN=... python tools/rebuild_program.py us-ca-snap --release DIR

DIR holds the files of a program-artifacts release: ``manifest.json`` and, for
the program, ``*.compiled.json``, ``*.rulespec.yaml`` and, if the manifest entry
has ``joined_modules``, ``*.joined.tar``. The command takes the manifest as it
is; ``gh attestation verify`` tells whether it is this repository's.

The modules come from the commit that the manifest names, through git, so that
commit must be in the clone at ``--root``; the modules in its working tree are
neither read nor changed. A program that lists two fiscal years was compiled from
modules that the build joined by date (tools/dated_rule_join.py). No commit holds
those, so they come from ``*.joined.tar``. They go into a temporary copy of the
commit's modules, and there the engine compiles the released YAML.

The result gets the released program's ``metadata.provenance``, as the build
would write it, and must then be the released file byte for byte. The manifest
must say the same as that provenance, each field at its one place, and its
``engine`` must be the one that the program names.

The command prints the version that the engine reports. The pinned engine, 0.1.2,
doesn't report its revision. The one printed is ``AXIOM_RULES_ENGINE_SHA`` or the
HEAD of the checkout around the binary, which may have moved since the build.

Exit status: 0 if they are the same, 1 if they aren't or a file is refused, 2 if
no engine is given.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping
from pathlib import Path

import yaml

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_program_artifacts as builder  # noqa: E402
import dated_rule_join  # noqa: E402

# Files are written at paths made from these two, so no part may be ".." or absolute.
PROGRAM = re.compile(r"[a-z]{2}(-[a-z0-9]+)+")
MODULE = re.compile(
    r"[a-z]{2}(-[a-z0-9]+)*:(legislation|policies|regulations|statutes)(/[^./\\][^/\\]*)+"
)
COMMIT = re.compile(r"[0-9a-f]{40}")

# What this command reads of a manifest. "*" stands for every key; a list has one
# form for all its items.
ENGINE = {"version": str, "git_sha": str}
MANIFEST = {
    "corpus": {"sha": str, "dirty": bool},
    "composer_version": str,
    "engine_version": str,
    "engine": ENGINE,
    "programs": [{"artifact": str}],
}
ENTRY = {
    "artifact_sha256": str,
    "spec_path": str,
    "spec_sha256": str,
    "compat": {"built_by_engine": ENGINE},
}
# These are checked if the entry has them. Releases before rulespec-us#4486 have none.
OPTIONAL = {
    "rulespec_sha256": str,
    "dated_rule_joins": [{"periods": [{"modules": {"*": str}}]}],
    "joined_modules": {"archive": str, "archive_sha256": str, "modules": {"*": str}},
}
WORDS = {dict: "an object", list: "a list", str: "text", bool: "true or false"}


class RebuildError(ValueError):
    """The release can't be rebuilt, or the result isn't the released program."""


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def check_form(value: object, form: object, at: str) -> None:
    """Refuse a value that lacks a field of ``form`` or has another type there."""
    kind = form if isinstance(form, type) else type(form)
    if type(value) is not kind:  # Not isinstance: 0 isn't false.
        raise RebuildError(f"{at} isn't {WORDS[kind]}")
    if isinstance(form, list):
        for number, item in enumerate(value):
            check_form(item, form[0], f"{at}/{number}")
    elif isinstance(form, dict):
        for field in value if "*" in form else form:
            check_form(value.get(field), form.get("*") or form[field], f"{at}/{field}")


def as_text(value: object) -> str:
    """JSON text, to compare two values by. Python calls 0, 0.0 and false equal."""
    return json.dumps(value, sort_keys=True)


def module_path(target: str) -> str:
    """Where the repository, the archive and the temporary copy hold a module."""
    if not MODULE.fullmatch(target):
        raise RebuildError(f"{target!r} doesn't name a module")
    return builder.module_file(Path(), target).as_posix()


def committed_module(root: Path, commit: str, target: str) -> bytes:
    path = module_path(target)
    blob = subprocess.run(
        ["git", "-C", str(root), "cat-file", "blob", f"{commit}:{path}"],
        capture_output=True, check=False,
    )
    if blob.returncode:
        raise RebuildError(f"commit {commit} has no {path}")
    return blob.stdout


def program_entry(manifest: object, artifact: str) -> dict:
    """The manifest's entry for a program, once both have the form that is read here."""
    check_form(manifest, MANIFEST, "manifest.json")
    entries = [entry for entry in manifest["programs"] if entry["artifact"] == artifact]
    if len(entries) != 1:
        raise RebuildError(f"the manifest has {len(entries)} entries for {artifact}")
    (entry,) = entries
    optional = {field: form for field, form in OPTIONAL.items() if field in entry}
    check_form(entry, {**ENTRY, **optional}, f"the manifest's entry for {artifact}")
    if twice := sorted(set(entry) & set(manifest)):
        raise RebuildError(f"the manifest has {', '.join(twice)} twice: for all programs and for {artifact}")
    return entry


def released_provenance(content: bytes, manifest: Mapping, entry: Mapping) -> dict:
    """The provenance in the released program, which the manifest must repeat."""
    released = json.loads(content)
    check_form(released, {"metadata": {"provenance": dict}}, "the released program")
    provenance = released["metadata"]["provenance"]
    stated = {field: as_text(value) for field, value in provenance.items()}
    recorded = {
        **{field: as_text(manifest[field]) for field in ("corpus", "composer_version", "engine_version")},
        **{field: as_text(entry[field]) for field in ("spec_path", "spec_sha256", "compat")},
    }
    if "dated_rule_joins" in entry:
        recorded["dated_rule_joins"] = as_text(entry["dated_rule_joins"])
    if different := sorted(f for f in {*stated, *recorded} if stated.get(f) != recorded.get(f)):
        raise RebuildError(f"the manifest differs from the program's provenance in {different}")
    built_by = entry["compat"]["built_by_engine"]
    if as_text(manifest["engine"]) != as_text(built_by) or manifest["engine_version"] != built_by["version"]:
        raise RebuildError("the manifest names another engine than the released program")
    return provenance


def read_joined_modules(content: bytes, hashes: Mapping[str, str]) -> dict[str, bytes]:
    """The modules of an archive, which must be exactly those in ``hashes``.

    Nothing is unpacked here. A member is read only if it is a plain file at the
    path of a module that ``hashes`` names.
    """
    targets = {module_path(target): target for target in hashes}
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:") as tar:
        for member in tar:
            # A sparse file can be far larger than its archive.
            if member.type != tarfile.REGTYPE or member.issparse():
                raise RebuildError(f"{member.name} in the archive isn't a plain file")
            target = targets.get(member.name)
            if target is None:
                raise RebuildError(f"{member.name} in the archive isn't a module that the join named")
            if target in found:
                raise RebuildError(f"{member.name} is in the archive twice")
            found[target] = tar.extractfile(member).read()
            if sha256(found[target]) != hashes[target]:
                raise RebuildError(f"{member.name} in the archive hasn't the sha256 of the manifest")
    if missing := sorted(set(hashes) - set(found)):
        raise RebuildError(f"the archive lacks {', '.join(missing)}")
    return found


def joined_modules(
    release: Path, program: str, record: Mapping | None, named: list[str]
) -> dict[str, bytes]:
    """The joined modules that a manifest entry records; none for a one-year program."""
    if not named and record is None:
        return {}
    if record is None:
        raise RebuildError(f"{program} has dated_rule_joins, but the release has no joined modules")
    if sorted(record["modules"]) != named:
        raise RebuildError("joined_modules doesn't name the modules of dated_rule_joins")
    archive = release / f"{program}.joined.tar"
    if record["archive"] != archive.name:
        raise RebuildError(f"the manifest names another archive: {record['archive']}")
    with archive.open("rb") as file:
        content = file.read(builder.ARCHIVE_LIMIT + 1)
    if len(content) > builder.ARCHIVE_LIMIT:
        raise RebuildError(f"{archive.name} has more than {builder.ARCHIVE_LIMIT} bytes")
    if sha256(content) != record["archive_sha256"]:
        raise RebuildError(f"{archive.name} hasn't the sha256 of the manifest")
    return read_joined_modules(content, record["modules"])


def stage_modules(
    root: Path, commit: str, composed: bytes, joined: Mapping[str, bytes], stage: Path
) -> None:
    """Write every module that the program imports: a joined one from ``joined``,
    any other from ``commit``."""

    def imports(content: bytes, name: str) -> list[str]:
        document = yaml.safe_load(content)
        check_form(document, dict, name)
        check_form(document.get("imports") or [], list, f"{name}/imports")
        return [str(item) for item in document.get("imports") or []]

    pending = [*joined, *imports(composed, "the released YAML")]
    seen: set[str] = set()
    while pending:
        target = dated_rule_join.module_id(pending.pop())
        if target in seen:
            continue
        seen.add(target)
        content = joined[target] if target in joined else committed_module(root, commit, target)
        file = stage / module_path(target)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
        pending += imports(content, target)


def compile_again(stage: Path, composed: Path, artifact: Path, engine_bin: str, built_by: Mapping) -> None:
    """Compile, and say what is known of this engine and of the release's."""
    version = "unknown"
    try:
        version = builder.engine_compile(stage, composed, artifact, engine_bin)
    finally:
        ours = version, builder.engine_build_sha(engine_bin) or "unknown"
        theirs = built_by["version"], built_by["git_sha"] or "unknown"
        word = "NOTE" if ours == theirs and "unknown" not in ours else "WARN"
        print(
            "{}: engine version {}, checkout {}; the release's: version {}, checkout {}".format(
                word, *ours, *theirs
            ),
            file=sys.stderr,
        )


def rebuild(root: Path, release: Path, program: str, engine_bin: str) -> str:
    """Compile the released YAML of ``program`` again; returns the commit used."""
    if not PROGRAM.fullmatch(program):
        raise RebuildError("that isn't the name of a program, such as us-ca-snap")
    manifest = json.loads((release / "manifest.json").read_bytes())
    released = release / f"{program}.compiled.json"
    entry = program_entry(manifest, released.name)
    content = released.read_bytes()
    if sha256(content) != entry["artifact_sha256"]:
        raise RebuildError(f"{released.name} hasn't the sha256 of the manifest")
    provenance = released_provenance(content, manifest, entry)
    yaml_file = release / f"{program}.rulespec.yaml"
    yaml_content = yaml_file.read_bytes()
    if "rulespec_sha256" in entry and sha256(yaml_content) != entry["rulespec_sha256"]:
        raise RebuildError(f"{yaml_file.name} hasn't the sha256 of the manifest")

    commit = manifest["corpus"]["sha"]
    if not COMMIT.fullmatch(commit):
        raise RebuildError(f"the manifest names no commit: {commit!r}")
    if manifest["corpus"]["dirty"]:
        raise RebuildError(f"the release was built from a checkout that differs from {commit}")
    known = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{commit}^{{commit}}"],
        capture_output=True, check=False,
    )
    if known.returncode:
        raise RebuildError(f"commit {commit} isn't in {root}; fetch it first")

    joins = entry.get("dated_rule_joins", [])
    joined = joined_modules(
        release, program, entry.get("joined_modules"), builder.named_joined_modules(joins)
    )
    for period in (period for join in joins for period in join["periods"]):
        for target, before in period["modules"].items():
            if sha256(committed_module(root, commit, target)) != before:
                raise RebuildError(f"the build joined another {target} than the one in {commit}")

    # Outside the repository, for the reason that the build gives in its main().
    with tempfile.TemporaryDirectory(prefix="rebuild-program-") as work:
        composed = Path(work) / yaml_file.name
        composed.write_bytes(yaml_content)
        stage = Path(work) / f"{program}.modules" / f"rulespec-{program[:2]}"
        stage_modules(root, commit, yaml_content, joined, stage)
        again = Path(work) / released.name
        compile_again(stage, composed, again, engine_bin, provenance["compat"]["built_by_engine"])
        builder.stamp_provenance(again, provenance)
        if again.read_bytes() != content:
            raise RebuildError(f"the rebuilt {program} isn't the released one")
    return commit


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("program", help="the name before .compiled.json, for example us-ca-snap")
    parser.add_argument("--release", type=Path, required=True, help="folder with the release's files")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="a clone of rulespec-us")
    args = parser.parse_args()
    engine_bin = os.environ.get("AXIOM_RULES_ENGINE_BIN")
    if not engine_bin:
        print("AXIOM_RULES_ENGINE_BIN is not set", file=sys.stderr)
        return 2
    try:
        commit = rebuild(args.root.resolve(), args.release.resolve(), args.program, engine_bin)
    except (ValueError, RuntimeError, OSError, tarfile.TarError, yaml.YAMLError) as error:
        print(f"FAIL {args.program}: {error}", file=sys.stderr)
        return 1
    print(f"OK   {args.program}: compiled from {commit}, the same program as released")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
