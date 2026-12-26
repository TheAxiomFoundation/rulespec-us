#!/usr/bin/env python3
"""Compile one released program again, and compare it with the release.

    AXIOM_RULES_ENGINE_BIN=... python tools/rebuild_program.py us-ca-snap --release DIR

DIR holds the files of a program-artifacts release: ``manifest.json`` and, for
the program, ``*.compiled.json``, ``*.rulespec.yaml`` and, if the manifest entry
has ``joined_modules``, ``*.joined.tar``.

The modules come from the commit that the manifest names, through git, so that
commit must be in the clone at ``--root``; the modules in its working tree are
neither read nor changed. A program that lists two fiscal years was compiled from
modules that the build joined by date (tools/dated_rule_join.py). No commit holds
those, so they come from ``*.joined.tar``. They go into a temporary copy of the
commit's modules, and there the engine compiles the released YAML.

The two programs are compared as JSON, without ``metadata.provenance``: the build
adds that after it compiles.

An engine other than the release's may give another program; the command warns of it.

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

# <jurisdiction>/<module folder>/<path>.yaml, without a part that starts with a dot.
MODULE_PATH = re.compile(
    r"[a-z]{2}(-[a-z0-9]+)*/(legislation|policies|regulations|statutes)(/[^./\\][^/\\]*)+\.yaml"
)
COMMIT = re.compile(r"[0-9a-f]{40}")


class RebuildError(ValueError):
    """The release can't be rebuilt, or the result isn't the released program."""


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def read_joined_modules(content: bytes, hashes: Mapping[str, str]) -> dict[str, bytes]:
    """The modules of an archive, which must be exactly those in ``hashes``.

    Nothing is unpacked here. A member is read only if it is a plain file at the
    path of a module that ``hashes`` names.
    """
    targets = {builder.module_file(Path(), target).as_posix(): target for target in hashes}
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:") as tar:
        for member in tar:
            if member.type != tarfile.REGTYPE:
                raise RebuildError(f"{member.name} in the archive isn't a plain file")
            if not MODULE_PATH.fullmatch(member.name):
                raise RebuildError(f"{member.name} in the archive is outside the module folders")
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


def joined_modules(release: Path, program: str, entry: Mapping) -> dict[str, bytes]:
    """The joined modules that a manifest entry records; none for a one-year program."""
    named = builder.named_joined_modules(entry.get("dated_rule_joins") or [])
    record = entry.get("joined_modules")
    if not named and not record:
        return {}
    if not record:
        raise RebuildError(f"{program} has dated_rule_joins, but the release has no joined modules")
    if sorted(record["modules"]) != named:
        raise RebuildError("joined_modules doesn't name the modules of dated_rule_joins")
    if record["archive"] != f"{program}.joined.tar":
        raise RebuildError(f"the manifest names another archive: {record['archive']}")
    content = (release / record["archive"]).read_bytes()
    if sha256(content) != record["archive_sha256"]:
        raise RebuildError(f"{record['archive']} hasn't the sha256 of the manifest")
    return read_joined_modules(content, record["modules"])


def stage_modules(
    root: Path, commit: str, composed: str, joined: Mapping[str, bytes], stage: Path
) -> None:
    """Write every module that the program imports: a joined one from ``joined``,
    any other from ``commit``. A module that is in neither is left out, and the
    engine reports it."""

    def imports(text: str | bytes) -> list[str]:
        payload = yaml.safe_load(text)
        return [str(item) for item in payload.get("imports") or []]

    pending = [*joined, *imports(composed)]
    seen: set[str] = set()
    while pending:
        target = dated_rule_join.module_id(pending.pop())
        if target in seen:
            continue
        seen.add(target)
        path = builder.module_file(Path(), target).as_posix()
        content = joined.get(target)
        if content is None:
            blob = subprocess.run(
                ["git", "-C", str(root), "cat-file", "blob", f"{commit}:{path}"],
                capture_output=True, check=False,
            )
            if blob.returncode:
                continue
            content = blob.stdout
        file = stage / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
        pending += imports(content)


def compared_part(artifact: Path) -> dict[str, str]:
    """Each top-level field as text, without ``metadata.provenance``.

    As text, because Python takes 1, 1.0 and true for equal.
    """
    data = json.loads(artifact.read_text())
    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("provenance", None)
    if not metadata:
        # The build adds the field for the provenance if the engine wrote none.
        data.pop("metadata", None)
    return {key: json.dumps(value, sort_keys=True) for key, value in data.items()}


def rebuild(root: Path, release: Path, program: str, engine_bin: str) -> str:
    """Compile the released YAML of ``program`` again; returns the commit used."""
    manifest = json.loads((release / "manifest.json").read_text())
    released = release / f"{program}.compiled.json"
    entry = next((e for e in manifest["programs"] if e["artifact"] == released.name), None)
    if entry is None:
        raise RebuildError(f"the manifest has no program {program}")
    if builder.sha256_file(released) != entry["artifact_sha256"]:
        raise RebuildError(f"{released.name} hasn't the sha256 of the manifest")
    joined = joined_modules(release, program, entry)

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

    built_by, engine = manifest["engine"]["git_sha"], builder.engine_build_sha(engine_bin)
    if built_by != engine:
        print(
            f"WARN: the release was built with engine {built_by or 'unknown'}, "
            f"this one is {engine or 'unknown'}",
            file=sys.stderr,
        )
    # Outside the repository, for the reason that the build gives in its main().
    with tempfile.TemporaryDirectory(prefix="rebuild-program-") as work:
        composed = Path(work) / f"{program}.rulespec.yaml"
        composed.write_bytes((release / composed.name).read_bytes())
        country = entry["jurisdiction"].split("-", 1)[0]
        stage = Path(work) / f"{program}.modules" / f"rulespec-{country}"
        stage.mkdir(parents=True)
        stage_modules(root, commit, composed.read_text(), joined, stage)
        again = Path(work) / released.name
        builder.engine_compile(stage, composed, again, engine_bin)
        theirs, ours = compared_part(released), compared_part(again)
    different = sorted(key for key in {*theirs, *ours} if theirs.get(key) != ours.get(key))
    if different:
        raise RebuildError(f"the rebuilt {program} isn't the released one; different: {different}")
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
