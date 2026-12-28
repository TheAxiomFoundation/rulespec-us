#!/usr/bin/env python3
"""Build compiled program artifacts from every spec in programs/.

For each programs/<jurisdiction>/<program>/<period>.yaml spec this composes the
program (axiom-compose), compiles it to an executable artifact
(axiom-rules-engine compile), stamps provenance into the artifact metadata, and
writes a manifest describing everything that was built.

No time or random value enters the artifacts or the manifest. The same toolchain
gives the same bytes again from a checkout that holds the same commit and nothing
else, if it names the same origin and engine revision (see corpus_provenance and
engine_build_sha).

Modes:
  --check      compile everything in a temporary folder and leave dist/ alone;
               exit 1 if any spec outside tools/known-broken-specs.txt fails
               (and if an allowlisted spec unexpectedly succeeds, say so, so the
               allowlist shrinks).
  (default)    the same, and then write dist/: composed modules, stamped
               artifacts, the joined modules of a program with two fiscal
               years, and manifest.json. dist/ must be new or empty: the build
               never removes or replaces anything in it.

Requirements: `axiom_compose` importable, AXIOM_RULES_ENGINE_BIN pointing at an
axiom-rules-engine binary, and this script running from (or given) the corpus
repo root.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path, PureWindowsPath

import yaml

# This file is also loaded by path (tests, other tools), so its directory is
# not always importable.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import dated_rule_join  # noqa: E402

MANIFEST_FORMAT_VERSION = 1
# The compiled-artifact format generation this builder is known to work with.
# It is an EXPECTATION, not the stamped value: what lands in the manifest is
# read back from the artifact the engine emitted (artifact_schema_of), and a
# mismatch fails the build. Bumping the engine across a format boundary without
# bumping this is therefore a hard error, not a silently mislabeled release.
EXPECTED_ARTIFACT_SCHEMA_VERSION = 2
# The fixed, tested lower bound an artifact requires of the engine. A floor, not
# the building engine's version — any engine >= this that supports the artifact
# schema can load it. Raise only when an emitted feature demands a newer engine.
MIN_ENGINE_VERSION = "0.1.0"
# California's archive has 0.13 MB. tools/rebuild_program.py reads no larger one,
# so the build makes none.
ARCHIVE_LIMIT = 16 * 1024 * 1024
# Files are written at paths made from this name, so no part may be empty or "..".
MODULE = re.compile(r"[a-z]{2}(-[a-z0-9]+)*:[^./\\][^/\\]*(/[^./\\][^/\\]*)*")
# A replacement object (git replace) would show another commit's files as this one's.
GIT = ("git", "--no-replace-objects")


@dataclass
class SpecBuild:
    spec_path: Path  # relative to repo root
    jurisdiction: str
    program_id: str
    period: str
    outputs: list[str]
    artifact_name: str


class _SpecLoader(yaml.SafeLoader):
    """Refuses a key that stands twice. YAML would drop the first one without a message.

    A merge key (``<<``) is refused too, because it can bring such keys along unseen.
    """

    def construct_mapping(self, node, deep=False):
        keys = [key.value for key, _ in node.value]
        for place, (key, _) in enumerate(node.value):
            if key.tag == "tag:yaml.org,2002:merge":
                raise ValueError(f"a program file can't have a merge key (<<){key.start_mark}")
            if key.value in keys[:place]:
                raise ValueError(f"the key {key.value} stands twice{key.start_mark}")
        return super().construct_mapping(node, deep)


def read_spec(path: Path):
    """The content of a program file."""
    with path.open("rb") as file:
        return yaml.load(file, Loader=_SpecLoader)


def discover_specs(root: Path) -> list[SpecBuild]:
    builds: list[SpecBuild] = []
    for path in sorted((root / "programs").rglob("*.yaml")):
        if path.name.endswith(".test.yaml"):
            continue
        spec = read_spec(path)
        if not isinstance(spec, dict) or "program" not in spec:
            continue
        program_field = str(spec["program"])
        segments = [s for s in program_field.split("/") if s]
        jurisdiction = segments[0]
        program_id = segments[-1]
        period = str(spec.get("period", ""))
        outputs = [str(o) for o in spec.get("outputs", [])]
        builds.append(
            SpecBuild(
                spec_path=path.relative_to(root),
                jurisdiction=jurisdiction,
                program_id=program_id,
                period=period,
                outputs=outputs,
                artifact_name=f"{jurisdiction}-{program_id}",
            )
        )
    names = [b.artifact_name for b in builds]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise SystemExit(f"artifact name collision: {sorted(dupes)}")
    return builds


def git_output(root: Path, *args: str) -> str:
    return subprocess.run(
        [*GIT, "-C", str(root), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def git_blob(root: Path, commit: str, path: str) -> bytes | None:
    """The bytes of a file in a commit, or None if the commit lacks it."""
    blob = subprocess.run(
        [*GIT, "-C", str(root), "cat-file", "blob", f"{commit}:{path}"],
        capture_output=True, check=False,
    )
    return None if blob.returncode else blob.stdout


def corpus_provenance(root: Path) -> dict:
    sha = git_output(root, "rev-parse", "HEAD")
    # Only a change to a tracked file counts, because the workflow's checkout has
    # untracked ones (.engine-src/). An untracked spec or module compiles too, and
    # isn't seen here.
    dirty = bool(git_output(root, "status", "--porcelain", "--untracked-files=no"))
    origin = ""
    try:
        origin = git_output(root, "remote", "get-url", "origin")
    except subprocess.CalledProcessError:
        pass
    repo = re.sub(r"\.git$", "", origin.rsplit("/", 1)[-1]) if origin else root.name
    return {"repo": repo, "sha": sha, "dirty": dirty}


def composer_version() -> str:
    try:
        from importlib.metadata import version

        return version("axiom-compose")
    except Exception:
        return "unknown"


def validation_toolchain(root: Path) -> dict:
    """Read immutable validation and generation checkout identities.

    These pins describe what validated the repository, not necessarily what
    compiled an artifact. The artifact workflow independently resolves the
    execution pins from the same protected file before it builds.
    """
    path = root / ".axiom" / "workflow-toolchain.toml"
    if not path.exists():
        return {}
    try:
        import tomllib

        data = tomllib.loads(path.read_text()).get("workflow_toolchain", {})
    except Exception:
        return {}
    return {
        "axiom_compose_ref": str(data.get("axiom_compose_ref", "")),
        "axiom_artifact_rules_engine_ref": str(
            data.get("axiom_artifact_rules_engine_ref", "")
        ),
        "axiom_rules_engine_ref": str(data.get("axiom_rules_engine_ref", "")),
        "axiom_corpus_ref": str(data.get("axiom_corpus_ref", "")),
        "axiom_encode_ref": str(data.get("axiom_encode_ref", "")),
        "axiom_encode_version": str(data.get("axiom_encode_version", "")),
        "rulespec_us_ref": str(data.get("rulespec_us_ref", "")),
    }


def engine_build_sha(engine_bin: str) -> str:
    """The git SHA to record for the engine: AXIOM_RULES_ENGINE_SHA, or else the
    HEAD of the checkout around the binary.

    It is the revision that the binary was built from only if that checkout
    hasn't moved since; the pinned engine doesn't report its own.
    Returns "" if neither is available (e.g. a relocated binary) — callers must
    treat "" as "unknown", never substitute a pin.
    """
    explicit = os.environ.get("AXIOM_RULES_ENGINE_SHA", "").strip()
    if explicit:
        return explicit
    try:
        # .../<engine-checkout>/target/{release,debug}/axiom-rules-engine
        # A bare name is found through PATH, as subprocess finds it.
        bin_path = Path(shutil.which(engine_bin) or engine_bin).resolve(strict=True)
        for parent in bin_path.parents:
            if (parent / ".git").exists():
                return git_output(parent, "rev-parse", "HEAD")
    except Exception:
        pass
    return ""


def build_compat(engine_version: str, engine_sha: str, artifact_schema: int) -> dict:
    """The four-field compatibility contract carried by every artifact.

    - artifact_schema: the compiled-artifact format generation, READ BACK from
      the artifact the engine actually emitted — never a hardcoded claim.
    - built_by_engine: pure provenance (version + engine_build_sha) — never gates.
    - requires_engine: the negotiation floor. It carries BOTH dimensions,
      because they move independently and only one of them gates:

      * min_version is a FIXED tested semver lower bound (not the building
        engine's version). It does not gate loading.
      * artifact_format_version is what the loader matches EXACTLY. An engine
        reporting a different number rejects this artifact however new its
        semver is.

      Emitting only min_version is what let engine v0.1.0 (format 1) and these
      artifacts (format 2) both advertise "0.1.0" and read as compatible while
      every load failed. Released v0.2.0 widens the same false pass: a consumer
      compares 0.2.0 >= 0.1.0, concludes compatible, and is refused at load.
      Compare `axiom-rules-engine capabilities`.artifact_format_version against
      requires_engine.artifact_format_version; treat semver as advisory.
    """
    return {
        "artifact_schema": artifact_schema,
        "built_by_engine": {"version": engine_version, "git_sha": engine_sha},
        "requires_engine": {
            "min_version": MIN_ENGINE_VERSION,
            "artifact_format_version": artifact_schema,
            "capabilities": [],
        },
    }


def artifact_schema_of(artifact: Path) -> int:
    """The format generation the engine actually stamped into this artifact.

    Ground truth, not a declaration: the loader compares this exact number, so
    the manifest must report what was emitted rather than what the builder
    believes. Any engine produces it; no new engine feature is required.
    """
    found = json.loads(artifact.read_text()).get("artifact_format_version")
    if not isinstance(found, int):
        raise RuntimeError(
            f"{artifact.name}: artifact_format_version is {found!r}, expected an int"
        )
    return found


def engine_capabilities(engine_bin: str) -> dict | None:
    """What the binary says it can load, or None on engines predating the
    `capabilities` subcommand.

    Only a nonzero exit (unknown subcommand) or a missing binary reads as
    "legacy engine". An engine that CLAIMS the subcommand — exits zero — and
    then emits something unparseable is broken, not old, and must fail the
    build rather than masquerade as legacy and bypass the cross-check. Same
    for a hang: a 60s timeout on printing two fields is not a legacy engine.
    """
    try:
        out = subprocess.run(
            [engine_bin, "capabilities"], capture_output=True, text=True, timeout=60
        )
    except (OSError, FileNotFoundError):
        return None  # missing/unrunnable binary; the first compile will say so
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{engine_bin}: `capabilities` hung; broken engine, not a legacy one")
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(
            f"{engine_bin}: `capabilities` exited 0 but emitted non-JSON; "
            f"refusing to treat a broken engine as a legacy one"
        )


def assemble_manifest(
    programs: list,
    corpus: dict,
    composer: str,
    engine_version: str,
    engine_sha: str,
    toolchain: dict,
    artifact_schema: int,
) -> dict:
    """Assemble the top-level manifest. Pure function so it is directly testable
    with real inputs (the fields below must come from here, not a test's copy)."""
    return {
        "format_version": MANIFEST_FORMAT_VERSION,
        # What actually composed these artifacts (rulespec-us repo provenance).
        "corpus": corpus,
        "composer_version": composer,
        # Kept for backward compatibility (was the only engine identity);
        # `engine.git_sha` tells two builds of one version apart (engine_build_sha).
        "engine_version": engine_version,
        "engine": {"version": engine_version, "git_sha": engine_sha},
        # The pins the repo is VALIDATED against — provenance of validation, not
        # of the build. Explicitly labeled to avoid the "corpus that compiled
        # this" misreading; the published corpus *release* identity is a
        # separate deliberate binding (see corpus_release).
        "validation_toolchain": toolchain,
        # The immutable published corpus release these artifacts cite. Left null
        # until bound authoritatively: the toolchain pins a corpus *commit*, and
        # a release name may be stamped only when an axiom-corpus release
        # manifest's provenance commit exactly equals that pin.
        "corpus_release": None,
        # Observed from the emitted artifacts, not declared. See build_compat.
        "artifact_schema": artifact_schema,
        "programs": programs,
    }


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def committed_sha256(root: Path, file: Path) -> str:
    """The sha256 of a file of ``root``, with the line ends that the commit has.

    Git can give the checkout other line ends (``core.autocrlf``) and still call
    it clean. A file with any other change, or that the commit lacks, is hashed
    as it is, because that is what the build reads.
    """
    content = file.read_bytes()
    name = file.relative_to(root).as_posix()
    committed = git_blob(root, "HEAD", f"./{name}")
    if committed == content.replace(b"\r\n", b"\n"):
        content = committed
    return hashlib.sha256(content).hexdigest()


def compose_spec(root: Path, build: SpecBuild, out_path: Path, corpus_state) -> None:
    from axiom_compose import compose, load_spec

    spec = load_spec(root / build.spec_path)
    program = compose(spec, corpus_state)
    out_path.write_bytes(program.source)


def spec_import_roots(spec) -> tuple[str, ...]:
    """The module targets a ProgramSpec scopes, as axiom-compose reads them."""
    state = spec.program.split("/", 1)[0]
    prefixes = {"federal": state.split("-", 1)[0], "state": state}
    return tuple(
        path if ":" in path else f"{prefixes.get(scope, scope)}:{path.strip().strip('/')}"
        for scope, paths in spec.import_scopes().items()
        for path in paths
    )


def module_file(root: Path, target: str) -> Path:
    """Where ``root`` holds a module. The build and the rebuild both ask here, so
    that no name leads out of a folder that they write."""
    # On Windows "us:C:/x" would be a file on drive C.
    if not MODULE.fullmatch(target) or PureWindowsPath(target.split(":", 1)[1]).drive:
        raise ValueError(f"{target!r} doesn't name a module")
    jurisdiction, path = target.split(":", 1)
    return root / jurisdiction / f"{path}.yaml"


def corpus_modules(root: Path, corpus_state) -> dict[str, tuple[str, dict]]:
    """Module target -> (its key in ``corpus_state``, its payload).

    Composers before the country-monorepo loader (axiom-compose#16), the pinned
    one among them, key ``us/policies/x.yaml`` as ``us:us/policies/x``. The
    engine and every import call it ``us:policies/x``. The file tells which
    module a key is.
    """
    found: dict[str, tuple[str, dict]] = {}
    for key, module in corpus_state.modules.items():
        prefix, path = key.split(":", 1)
        for file in (root / prefix / f"{path}.yaml", root / f"{path}.yaml"):
            if file.is_file():
                jurisdiction, *rest = file.relative_to(root).with_suffix("").parts
                found[f"{jurisdiction}:{'/'.join(rest)}"] = (key, module.payload)
                break
    return found


def stage_joined_corpus(root: Path, stage: Path, scope, payloads) -> None:
    """Write the program's modules under ``stage``: the joined ones from their
    payloads, every other one byte for byte from ``root``. An import without a
    file is left out, so the engine reports it as it does for ``root``."""
    for target in scope:
        source, destination = module_file(root, target), module_file(stage, target)
        if not source.is_file():
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        if target in payloads:
            dated_rule_join.refuse_scalars_a_rewrite_changes(source)
            # Bytes, because text would get the line ends of the building machine.
            destination.write_bytes(
                yaml.safe_dump(
                    dict(payloads[target]), sort_keys=False, width=4096, encoding="utf-8"
                )
            )
        else:
            shutil.copyfile(source, destination)


def joined_stage(build: SpecBuild, module_path: Path) -> Path:
    """Where ``build_program`` stages the corpus copy of a joined program."""
    country = build.jurisdiction.split("-", 1)[0]
    return module_path.parent / f"{build.artifact_name}.joined" / f"rulespec-{country}"


def named_joined_modules(dated_joins: list[dict]) -> list[str]:
    """The modules that the joins rewrote: every module of every joined period."""
    return sorted(
        {module for join in dated_joins for period in join["periods"] for module in period["modules"]}
    )


def pack_joined_modules(stage: Path, dated_joins: list[dict], archive: Path) -> dict:
    """Write the joined modules of ``stage`` to ``archive``; returns its manifest entry.

    The composed YAML of a joined program gives that program only with these
    modules, and no commit holds them. ``tools/rebuild_program.py`` reads them.

    The bytes depend on the names and contents alone: sorted names, no time,
    owner or mode of the building machine. The tar isn't compressed, because
    compressed bytes can differ between builds of zlib.
    """
    modules = {}
    with tarfile.open(archive, "w", format=tarfile.USTAR_FORMAT) as tar:
        for target in named_joined_modules(dated_joins):
            content = module_file(stage, target).read_bytes()
            member = tarfile.TarInfo(module_file(Path(), target).as_posix())
            member.size, member.mode = len(content), 0o644
            tar.addfile(member, io.BytesIO(content))
            modules[target] = hashlib.sha256(content).hexdigest()
    if archive.stat().st_size > ARCHIVE_LIMIT:
        raise RuntimeError(f"{archive.name} has more than {ARCHIVE_LIMIT} bytes")
    return {"archive": archive.name, "archive_sha256": sha256_file(archive), "modules": modules}


def build_program(
    root: Path,
    build: SpecBuild,
    module_path: Path,
    artifact_path: Path,
    corpus_state,
    engine_bin: str,
    series: tuple = (),
    modules: dict[str, tuple[str, dict]] | None = None,
) -> tuple[str, list[dict]]:
    """Compose and compile one spec; returns the engine version and the joins.

    When the program's imports reach two periods of a series in
    .axiom/dated-rule-series.json, the composer and the engine read a staged
    copy of the corpus in which the same-named rules of those periods are one
    dated rule (tools/dated_rule_join.py). Otherwise both read ``root``.
    ``modules`` is ``corpus_modules(root, corpus_state)``, for a caller that
    builds many programs.
    """
    join = None
    if series:
        from axiom_compose import load_spec, with_corpus_index

        if modules is None:
            modules = corpus_modules(root, corpus_state)
        payloads = {target: payload for target, (_, payload) in modules.items()}
        scope = dated_rule_join.import_closure(
            spec_import_roots(load_spec(root / build.spec_path)), payloads
        )
        for target in scope:
            module_file(root, target)  # Refuse a bad name before anything is staged.
        join = dated_rule_join.join_dated_rules(series, scope, payloads)
    if join is None:
        compose_spec(root, build, module_path, corpus_state)
        engine_version = engine_compile(root, module_path, artifact_path, engine_bin)
        check_last_days(root / build.spec_path, artifact_path)
        return engine_version, []

    replaced = {
        modules[target][0]: dataclasses.replace(
            corpus_state.modules[modules[target][0]], payload=payload
        )
        for target, payload in join.payloads.items()
    }
    joined_state = with_corpus_index(
        dataclasses.replace(corpus_state, modules={**corpus_state.modules, **replaced})
    )
    compose_spec(root, build, module_path, joined_state)
    composed = yaml.safe_load(module_path.read_text())
    year_names = {
        rule["name"] for target in join.payloads for rule in payloads[target].get("rules") or []
    }
    both = sorted(year_names & {rule.get("name") for rule in composed.get("rules") or []})
    if both:
        # The engine lets a parameter win over a derived rule with its name.
        raise RuntimeError(f"the program itself defines names of a joined series: {both}")
    imports = composed.get("imports") or []
    outside = sorted({dated_rule_join.module_id(item) for item in imports} - set(scope))
    if outside:
        # The join was decided on `scope`; a module outside it was not checked.
        raise RuntimeError(f"composed imports are outside the joined scope: {outside}")
    stage = joined_stage(build, module_path)
    stage_joined_corpus(root, stage, scope, join.payloads)
    engine_version = engine_compile(stage, module_path, artifact_path, engine_bin)
    check_last_days(root / build.spec_path, artifact_path)
    for entry in join.report:
        for period in entry["periods"]:
            period["modules"] = {
                target: committed_sha256(root, module_file(root, target))
                for target in period["modules"]
            }
    return engine_version, list(join.report)


def engine_compile(root: Path, module: Path, artifact: Path, engine_bin: str) -> str:
    """Run the engine compiler; returns its reported engine_version."""
    env = dict(os.environ, AXIOM_RULESPEC_REPO_ROOTS=str(root))
    result = subprocess.run(
        [engine_bin, "compile", "--program", str(module), "--output", str(artifact)],
        capture_output=True,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    match = re.search(r"^engine_version:\s*(\S+)", result.stdout, re.M)
    return match.group(1) if match else "unknown"


# The only form of an entry with a last day that the build can compare so far.
DATED_FIELDS = frozenset(
    "pattern name formula source entity dtype period unit effective_from effective_to".split()
)


def check_last_days(spec_path: Path, artifact: Path) -> None:
    """Refuse an artifact that doesn't keep the last day of an entry of its program file.

    An entry under ``transformations`` can give its first and last day
    (``effective_from``, ``effective_to``). A composer may drop a field that it doesn't
    know, and the program would then answer for every later day.

    One form can be compared: a ``derived_formula`` with a name that nothing else in
    the compiled program has. It has to be there as one rule with one version and these
    two days. The program's own rule has no address (``id``). With one, a rule file has
    a rule of that name too, and could set its amount. Any other entry with a last day
    is refused, and so is a last day anywhere else in the file.
    """
    spec = read_spec(spec_path)
    listed = [entry for entry in spec.get("transformations") or () if isinstance(entry, dict)]
    dated = [entry for entry in listed if "effective_to" in entry]
    if _count_key(spec, "effective_to") != len(dated):
        raise RuntimeError(f"{spec_path.name} has an effective_to that isn't a field of one of its transformations")
    program = json.loads(artifact.read_text())["program"] if dated else {}
    for entry in dated:
        name = entry.get("name")
        # A relation of a rule file is called us:statutes/1#relation.NAME.
        found = [
            (kind, rule)
            for kind in ("parameters", "relations", "derived")
            for rule in program.get(kind, ())
            if rule["name"].rsplit("#", 1)[-1].removeprefix("relation.") == name
        ]
        if (
            entry.get("pattern") != "derived_formula"
            or not entry.keys() <= DATED_FIELDS
            or [other.get("name") for other in listed].count(name) != 1
            or [kind for kind, _ in found] != ["derived"]
            or found[0][1].get("id")
        ):
            raise RuntimeError(
                f"{name}: its last day can't be compared yet, only that of a derived_formula "
                "with a name that nothing else has"
            )
        stated = [(str(entry.get("effective_from")), str(entry["effective_to"]))]
        versions = found[0][1].get("versions") or ()
        compiled = [(version.get("effective_from"), version.get("effective_to")) for version in versions]
        if compiled != stated:
            raise RuntimeError(
                f"{name}: the program file says {stated[0][0]} to {stated[0][1]}, the compiled program {compiled}"
            )


def _count_key(value: object, key: str) -> int:
    """How often a key stands in a document, at any depth."""
    if isinstance(value, dict):
        return (key in value) + sum(_count_key(item, key) for item in value.values())
    return sum(_count_key(item, key) for item in value) if isinstance(value, list) else 0


def exact_float(text: str) -> float:
    """A JSON number with a point or an exponent, unless Python would round it."""
    if Decimal(repr(float(text))) != Decimal(text):
        raise RuntimeError(f"the program has a number that would be rounded: {text}")
    return float(text)


def stamp_provenance(artifact: Path, provenance: dict) -> None:
    data = json.loads(artifact.read_bytes(), parse_float=exact_float)
    if not isinstance(data.setdefault("metadata", {}), dict):
        raise RuntimeError(f"{artifact.name}: metadata isn't an object")
    data["metadata"]["provenance"] = provenance
    artifact.write_bytes((json.dumps(data, indent=2, sort_keys=False) + "\n").encode())


def load_allowlist(root: Path) -> set[str]:
    path = root / "tools" / "known-broken-specs.txt"
    if not path.exists():
        return set()
    return {
        line.strip()
        for line in path.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--dist", type=Path, default=None)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    # Compose and compile in a neutral temp directory OUTSIDE the repo: the
    # engine discovers additional rulespec repos by walking up from the module
    # path, so building inside the checkout lets stray sibling checkouts leak
    # modules into the artifact (observed: a legacy per-state repo resolving an
    # import the pinned corpus cannot). Neutral cwd keeps local builds
    # byte-identical to CI.
    dist = args.dist or args.root / "dist"
    # tempfile tries a folder by writing a file there, so look at the named ones first.
    # samefile, because one folder can have two names (letter case, a second mount).
    named = [os.environ[name] for name in ("TMPDIR", "TEMP", "TMP") if os.environ.get(name)]
    for folder in (*named, None):
        temporary = Path(folder or tempfile.gettempdir()).resolve()
        if not (dist.exists() and temporary.is_dir()):
            continue
        if any(place.samefile(dist) for place in (temporary, *temporary.parents)):
            raise SystemExit(
                f"The temporary folder {temporary} is the output folder or inside it; "
                "nothing was written. Give another folder with --dist, or set TMPDIR."
            )
    with tempfile.TemporaryDirectory(prefix="program-artifacts-") as workdir:
        return build_all(args, Path(workdir))


def build_all(args: argparse.Namespace, workdir: Path) -> int:
    root = args.root.resolve()
    engine_bin = os.environ.get("AXIOM_RULES_ENGINE_BIN")
    if not engine_bin:
        print("AXIOM_RULES_ENGINE_BIN is not set", file=sys.stderr)
        return 2

    dist = args.dist or root / "dist"
    if not args.check and (
        dist.is_symlink() or dist.exists() and (not dist.is_dir() or any(dist.iterdir()))
    ):
        raise SystemExit(
            f"{dist} is a link, a file or a folder that isn't empty; nothing was "
            "written. Give a new or empty folder with --dist."
        )

    # Reject the whole release before compilation, including specs on the compile allowlist.
    import open_sections

    tree = open_sections.years.Folder(root)
    try:
        refused = open_sections.refusals(tree, open_sections.read_lists(tree))
    except (ValueError, yaml.YAMLError) as error:
        print(error, file=sys.stderr)
        return 1
    if refused:
        for reasons in refused.values():
            print(*reasons, sep="\n", file=sys.stderr)
        return 1

    builds = discover_specs(root)
    allowlist = load_allowlist(root)
    series = dated_rule_join.load_series(root)
    corpus = corpus_provenance(root)
    composer = composer_version()
    toolchain = validation_toolchain(root)
    engine_sha = engine_build_sha(engine_bin)
    if not engine_sha:
        print(
            "WARN: could not derive engine build sha (relocated binary?); "
            "manifest engine.git_sha will be empty",
            file=sys.stderr,
        )
    elif toolchain.get("axiom_rules_engine_ref") and engine_sha != toolchain["axiom_rules_engine_ref"]:
        print(
            f"WARN: built engine {engine_sha[:12]} != validation pin "
            f"{toolchain['axiom_rules_engine_ref'][:12]} — stamping the former",
            file=sys.stderr,
        )

    # Cross-check before building anything: an engine that can report its own
    # loader contract must agree with what this builder expects to stamp.
    # Engines predating `capabilities` return None and the emitted artifacts
    # remain the sole authority (artifact_schema_of, below).
    caps = engine_capabilities(engine_bin)
    if caps is not None:
        reported = caps.get("artifact_format_version")
        if reported != EXPECTED_ARTIFACT_SCHEMA_VERSION:
            print(
                f"engine reports artifact_format_version {reported}, builder expects "
                f"{EXPECTED_ARTIFACT_SCHEMA_VERSION} — refusing to publish artifacts whose "
                f"compat contract would be wrong",
                file=sys.stderr,
            )
            return 2

    manifest_programs = []
    files: list[Path] = []
    unexpected_failures: list[str] = []
    unexpected_successes: list[str] = []
    artifact_schemas: set[int] = set()
    engine_version = "unknown"

    # The pinned composer treats CorpusState as immutable and compose() as pure.
    # Parse/index this fixed checkout once, rather than once per program.
    from axiom_compose import load_corpus_from_roots

    print("Loading shared RuleSpec corpus", flush=True)
    corpus_state = load_corpus_from_roots([root]) if builds else None
    modules = corpus_modules(root, corpus_state) if builds and series else {}

    for build in builds:
        spec_rel = str(build.spec_path)
        module_path = workdir / f"{build.artifact_name}.rulespec.yaml"
        artifact_path = workdir / f"{build.artifact_name}.compiled.json"
        archive = workdir / f"{build.artifact_name}.joined.tar"
        joined = {}
        try:
            print(f"BUILD {spec_rel}", flush=True)
            engine_version, dated_joins = build_program(
                root, build, module_path, artifact_path, corpus_state, engine_bin, series, modules
            )
            if dated_joins:
                joined["dated_rule_joins"] = dated_joins
                joined["joined_modules"] = pack_joined_modules(
                    joined_stage(build, module_path), dated_joins, archive
                )
        except Exception as error:
            message = str(error).splitlines()[0][:200]
            if spec_rel in allowlist:
                print(f"KNOWN-BROKEN {spec_rel}: {message}")
            else:
                print(f"FAIL {spec_rel}: {message}", file=sys.stderr)
                unexpected_failures.append(spec_rel)
            continue

        if spec_rel in allowlist:
            unexpected_successes.append(spec_rel)

        # The four-field compatibility contract, self-describing inside each
        # artifact so a consumer can negotiate with the engine before loading.
        schema = artifact_schema_of(artifact_path)
        if schema != EXPECTED_ARTIFACT_SCHEMA_VERSION:
            print(
                f"FAIL {spec_rel}: engine emitted artifact_format_version {schema}, "
                f"builder expects {EXPECTED_ARTIFACT_SCHEMA_VERSION}. The engine pin moved "
                f"across a format boundary; bump EXPECTED_ARTIFACT_SCHEMA_VERSION "
                f"deliberately and re-cut the engine release.",
                file=sys.stderr,
            )
            unexpected_failures.append(spec_rel)
            continue
        artifact_schemas.add(schema)
        compat = build_compat(engine_version, engine_sha, schema)
        provenance = {
            "corpus": corpus,
            "spec_path": spec_rel,
            "spec_sha256": committed_sha256(root, root / build.spec_path),
            "composer_version": composer,
            "engine_version": engine_version,
            "compat": compat,
        }
        if dated_joins:
            provenance["dated_rule_joins"] = dated_joins
        stamp_provenance(artifact_path, provenance)

        files += [module_path, artifact_path, *([archive] if joined else [])]
        program = json.loads(artifact_path.read_text())["program"]
        manifest_programs.append(
            {
                "jurisdiction": build.jurisdiction,
                "program_id": build.program_id,
                "period": build.period,
                "spec_path": spec_rel,
                "spec_sha256": provenance["spec_sha256"],
                "outputs": build.outputs,
                "artifact": artifact_path.name,
                "artifact_sha256": sha256_file(artifact_path),
                "rulespec_sha256": sha256_file(module_path),
                "compat": compat,
                "counts": {
                    "derived": len(program.get("derived", [])),
                    "parameters": len(program.get("parameters", [])),
                    "relations": len(program.get("relations", [])),
                },
                **joined,
            }
        )
        print(
            f"OK   {spec_rel} -> {artifact_path.name} "
            f"({manifest_programs[-1]['counts']['derived']}d)"
        )

    if len(artifact_schemas) > 1:
        print(
            f"artifacts disagree on artifact_format_version {sorted(artifact_schemas)} — "
            f"a single manifest cannot describe them",
            file=sys.stderr,
        )
        return 1
    manifest = assemble_manifest(
        manifest_programs,
        corpus,
        composer,
        engine_version,
        engine_sha,
        toolchain,
        artifact_schemas.pop() if artifact_schemas else EXPECTED_ARTIFACT_SCHEMA_VERSION,
    )
    if not args.check:
        # "xb" never replaces a file, also one that came since the look at dist/ above.
        # The manifest is last, so a folder without one isn't a whole build.
        files.append(workdir / "manifest.json")
        files[-1].write_bytes((json.dumps(manifest, indent=2) + "\n").encode())
        dist.mkdir(parents=True, exist_ok=True)
        for file in files:
            with (dist / file.name).open("xb") as new:
                new.write(file.read_bytes())

    if unexpected_successes:
        print(
            "NOTE: allowlisted specs now compile — remove from known-broken-specs.txt: "
            + ", ".join(unexpected_successes)
        )
    if unexpected_failures:
        print(f"{len(unexpected_failures)} spec(s) failed to build", file=sys.stderr)
        return 1
    print(
        f"built {len(manifest_programs)}/{len(builds)} programs"
        + ("" if args.check else f" -> {dist}")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
