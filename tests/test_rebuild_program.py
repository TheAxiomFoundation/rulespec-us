"""A released program can be compiled again from the release and its commit.

rulespec-us#4467. For a program that lists two fiscal years, the build compiles
against modules that no commit holds (tools/dated_rule_join.py). The release
carries them in ``*.joined.tar``, and tools/rebuild_program.py uses them.

Most tests here run the build and the rebuild with a stand-in composer and
engine. The last two use axiom-compose and axiom-rules-engine. They skip without
those tools, unless ``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (the program-artifacts
workflow).
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_snap_fiscal_year_join import (  # noqa: F401  (engine is a fixture)
    REQUIRE_EXECUTABLE,
    SMALL_DECLARATION,
    SMALL_SPEC,
    builder,
    engine,
    join,
    small_corpus,
)

import rebuild_program as rebuilder  # tools/, which the import above puts on the path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/program-artifacts.yml"
Y1, Y2 = "us/policies/a/y1.yaml", "us/policies/a/y2.yaml"

# The program's part of the result holds everything that the compiler read: the YAML
# and each module that it imports, directly or through another module.
STAND_IN_ENGINE = """#!{python}
import json, os, pathlib, sys
import yaml
if sys.argv[1] != "compile":
    sys.exit(1)
_, _, _, program, _, output = sys.argv
root = pathlib.Path(os.environ["AXIOM_RULESPEC_REPO_ROOTS"])
text, modules = pathlib.Path(program).read_text(), {{}}
pending = yaml.safe_load(text)["imports"]
while pending:
    path = pending.pop().replace(":", "/") + ".yaml"
    if path not in modules:
        modules[path] = (root / path).read_text()
        pending += yaml.safe_load(modules[path]).get("imports", [])
pathlib.Path(output).write_text(json.dumps(
    {{"artifact_format_version": 2, "program": {{"yaml": text, "modules": modules}}}}
))
"""


@dataclasses.dataclass(frozen=True)
class Module:
    payload: dict


@dataclasses.dataclass(frozen=True)
class Corpus:
    modules: dict[str, Module]


def stand_in_composer() -> SimpleNamespace:
    """What the build calls of axiom-compose; a program is the list of its imports."""

    def load(roots):
        (root,) = roots
        files = sorted((root / "us").rglob("*.yaml"))
        names = [file.relative_to(root / "us").with_suffix("").as_posix() for file in files]
        return Corpus(
            {f"us:{name}": Module(yaml.safe_load(file.read_text())) for name, file in zip(names, files)}
        )

    def load_spec(path):
        raw = yaml.safe_load(path.read_text())
        return SimpleNamespace(program=raw["program"], import_scopes=lambda: raw["scope"])

    def compose(spec, corpus):
        imports = [f"us:{path}" for path in spec.import_scopes()["federal"]]
        return SimpleNamespace(source=yaml.safe_dump({"imports": imports, "rules": []}).encode())

    return SimpleNamespace(
        load_corpus_from_roots=load, load_spec=load_spec, compose=compose, with_corpus_index=lambda c: c
    )


def commit(root: Path) -> None:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], [*identity, "commit", "-qm", "corpus"]):
        subprocess.run(["git", "-C", str(root), *args], check=True)


def two_programs(tmp_path: Path) -> Path:
    """A committed corpus with ``us-small``, which lists two years, and ``us-single``."""
    root = small_corpus(tmp_path)
    single = {
        **SMALL_SPEC, "program": "us/single", "scope": {"federal": SMALL_SPEC["scope"]["federal"][:2]}
    }
    for spec in (SMALL_SPEC, single):
        path = root / "programs" / spec["program"] / "fy-2026.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(yaml.safe_dump(spec, sort_keys=False))
    declared = root / join.SERIES_PATH
    declared.parent.mkdir()
    declared.write_text(json.dumps(SMALL_DECLARATION))
    commit(root)
    return root


def build(root: Path, dist: Path, engine_bin: str, only: tuple[str, ...] = ()) -> Path:
    """Run the build command in this process, for the programs in ``only`` or all."""
    specs = [spec for spec in builder.discover_specs(root) if not only or spec.artifact_name in only]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["build", "--root", str(root), "--dist", str(dist)])
        patch.setenv("AXIOM_RULES_ENGINE_BIN", engine_bin)
        patch.setattr(builder, "discover_specs", lambda _: specs)
        assert builder.main() == 0
    return dist


def rebuild(root: Path, release: Path, program: str, engine_bin: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, rebuilder.__file__, program, "--release", str(release), "--root", str(root)],
        env={**os.environ, "AXIOM_RULES_ENGINE_BIN": engine_bin},
        capture_output=True, text=True, timeout=600, check=False,
    )


def entry_of(release: Path, program: str) -> dict:
    programs = json.loads((release / "manifest.json").read_text())["programs"]
    return next(entry for entry in programs if entry["artifact"] == f"{program}.compiled.json")


@pytest.fixture(scope="module")
def stand_in(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    """A corpus, its release, and the engine that built it."""
    tmp = tmp_path_factory.mktemp("stand-in")
    binary = tmp / "axiom-rules-engine"
    binary.write_text(STAND_IN_ENGINE.format(python=sys.executable))
    binary.chmod(0o755)
    root = two_programs(tmp)
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "axiom_compose", stand_in_composer())
        release = build(root, tmp / "dist", str(binary))
        again = build(root, tmp / "again", str(binary))
    return SimpleNamespace(root=root, release=release, again=again, engine=str(binary))


@pytest.fixture
def copy(stand_in, tmp_path: Path) -> Path:
    """A copy of the release that a test may change."""
    return Path(shutil.copytree(stand_in.release, tmp_path / "release"))


def edit_manifest(release: Path, edit: Callable[[dict, dict], object], program: str = "us-small") -> None:
    path = release / "manifest.json"
    manifest = json.loads(path.read_text())
    edit(manifest, next(e for e in manifest["programs"] if e["artifact"] == f"{program}.compiled.json"))
    path.write_text(json.dumps(manifest))


# --- what the build writes ----------------------------------------------------


def test_the_release_holds_the_joined_modules_and_no_other(stand_in) -> None:
    entry = entry_of(stand_in.release, "us-small")
    archive = stand_in.release / "us-small.joined.tar"
    with tarfile.open(archive, "r:") as tar:
        found = {member.name: tar.extractfile(member).read() for member in tar}
    # us/statutes/1.yaml is in the program too, but the join didn't rewrite it.
    assert list(found) == [Y1, Y2]
    assert entry["joined_modules"] == {
        "archive": archive.name,
        "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "modules": {
            "us:policies/a/y1": hashlib.sha256(found[Y1]).hexdigest(),
            "us:policies/a/y2": hashlib.sha256(found[Y2]).hexdigest(),
        },
    }
    # They are the modules that the engine read, not the ones in the commit.
    compiled = json.loads((stand_in.release / entry["artifact"]).read_text())["program"]["modules"]
    for path, content in found.items():
        assert content.decode() == compiled[path] != (stand_in.root / path).read_text()


def test_a_one_year_program_has_no_archive_and_the_entry_it_had(stand_in) -> None:
    assert sorted(path.name for path in stand_in.release.iterdir()) == [
        "manifest.json", "us-single.compiled.json", "us-single.rulespec.yaml",
        "us-small.compiled.json", "us-small.joined.tar", "us-small.rulespec.yaml",
    ]
    single = set(entry_of(stand_in.release, "us-single"))
    assert single == {
        "jurisdiction", "program_id", "period", "spec_path", "spec_sha256", "outputs", "artifact",
        "artifact_sha256", "compat", "counts",
    }
    assert set(entry_of(stand_in.release, "us-small")) - single == {"dated_rule_joins", "joined_modules"}


def test_a_second_build_writes_the_same_bytes(stand_in) -> None:
    names = sorted(path.name for path in stand_in.release.iterdir())
    assert names == sorted(path.name for path in stand_in.again.iterdir())
    for name in names:
        assert (stand_in.release / name).read_bytes() == (stand_in.again / name).read_bytes(), name


def test_the_archive_depends_on_names_and_contents_alone(tmp_path: Path) -> None:
    targets = ["us:policies/b", "us-az:policies/c", "us:policies/a"]
    for number, order in enumerate((targets, targets[::-1])):
        for target in order:
            file = builder.module_file(tmp_path / str(number), target)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(f"format: {target}\n")
            file.chmod(0o600 + 0o44 * number)
            os.utime(file, (number, number))
        joins = [{"periods": [{"modules": {target: ""}} for target in order]}]
        builder.pack_joined_modules(tmp_path / str(number), joins, tmp_path / f"{number}.tar")
    content = (tmp_path / "0.tar").read_bytes()
    assert content == (tmp_path / "1.tar").read_bytes()
    # The same on every machine.
    assert hashlib.sha256(content).hexdigest() == (
        "16c268034d4f86b266bbec98864a221397b81a5b5d064e007d2c87694250fccf"
    )
    with tarfile.open(tmp_path / "0.tar") as tar:
        members = tar.getmembers()
    assert [member.name for member in members] == [
        "us-az/policies/c.yaml", "us/policies/a.yaml", "us/policies/b.yaml"
    ]
    for member in members:
        assert (member.mtime, member.uid, member.gid, member.mode) == (0, 0, 0, 0o644)
        assert (member.uname, member.gname, member.pax_headers) == ("", "", {})


# --- the step that publishes --------------------------------------------------


@pytest.mark.parametrize("joined", [True, False], ids=["with two years", "one year only"])
def test_the_publish_step_uploads_every_file_of_the_build(stand_in, tmp_path: Path, joined: bool) -> None:
    dist = Path(shutil.copytree(stand_in.release, tmp_path / "dist"))
    if not joined:
        for file in dist.glob("us-small.*"):
            file.unlink()
    (step,) = [
        step for step in yaml.safe_load(WORKFLOW.read_text())["jobs"]["publish"]["steps"]
        if "gh release create" in step.get("run", "")
    ]
    fake = tmp_path / "bin/gh"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$UPLOADED"\n')
    fake.chmod(0o755)
    env = {
        "PATH": f"{fake.parent}:{os.environ['PATH']}", "UPLOADED": str(tmp_path / "uploaded"),
        "GITHUB_SHA": "a" * 40, "GITHUB_REPOSITORY": "test/test",
    }
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, check=True)
    arguments = (tmp_path / "uploaded").read_text().splitlines()
    uploaded = [argument for argument in arguments if argument.startswith("dist/")]
    assert sorted(uploaded) == sorted(f"dist/{file.name}" for file in dist.iterdir())


# --- the rebuild --------------------------------------------------------------


@pytest.mark.parametrize("program", ["us-small", "us-single"])
def test_a_release_is_rebuilt_from_the_commit_that_it_names(stand_in, tmp_path: Path, program: str) -> None:
    # A later commit, and a change that isn't committed: neither is read.
    clone = Path(shutil.copytree(stand_in.root, tmp_path / "clone"))
    (clone / "us/statutes/1.yaml").write_text("format: later\n")
    commit(clone)
    (clone / Y1).write_text("format: not committed\n")
    before = {path: path.read_bytes() for path in clone.rglob("*.yaml")}
    ran = rebuild(clone, stand_in.release, program, stand_in.engine)
    assert ran.returncode == 0, ran.stderr
    named = json.loads((stand_in.release / "manifest.json").read_text())["corpus"]["sha"]
    assert ran.stdout == f"OK   {program}: compiled from {named}, the same program as released\n"
    assert {path: path.read_bytes() for path in clone.rglob("*.yaml")} == before


def test_a_rebuild_with_another_engine_says_so(stand_in, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AXIOM_RULES_ENGINE_SHA", "e" * 40)
    ran = rebuild(stand_in.root, stand_in.release, "us-small", stand_in.engine)
    assert ran.returncode == 0
    assert ran.stderr.startswith("WARN: the release was built with engine ")
    assert f"this one is {'e' * 40}" in ran.stderr


def test_a_rebuild_needs_an_engine(stand_in) -> None:
    ran = rebuild(stand_in.root, stand_in.release, "us-small", "")
    assert (ran.returncode, ran.stdout, ran.stderr) == (2, "", "AXIOM_RULES_ENGINE_BIN is not set\n")


def _change(name: str, old: str, new: str) -> Callable[[Path], None]:
    def change(release: Path) -> None:
        text = (release / name).read_text()
        assert old in text
        (release / name).write_text(text.replace(old, new, 1))

    return change


def _manifest(edit: Callable[[dict, dict], object]) -> Callable[[Path], None]:
    return lambda release: edit_manifest(release, edit)


REFUSED_RELEASES = {
    "another compiled program": (
        _change("us-small.compiled.json", "298", "299"), "us-small.compiled.json hasn't the sha256"),
    "another YAML": (
        _change("us-small.rulespec.yaml", "rules: []", "rules: [1]"),
        "the rebuilt us-small isn't the released one; different: ['program']"),
    "a module that the commit lacks": (
        _change("us-small.rulespec.yaml", "imports:\n", "imports:\n- us:policies/nowhere\n"),
        "No such file or directory"),
    "another archive": (
        _change("us-small.joined.tar", "298", "299"), "us-small.joined.tar hasn't the sha256"),
    "no archive in the entry": (
        _manifest(lambda _, entry: entry.pop("joined_modules")), "the release has no joined modules"),
    "an archive without a join": (
        _manifest(lambda _, entry: entry.pop("dated_rule_joins")),
        "doesn't name the modules of dated_rule_joins"),
    "a module that the join didn't name": (
        _manifest(lambda _, entry: entry["joined_modules"]["modules"].update({"us:statutes/1": "0" * 64})),
        "doesn't name the modules of dated_rule_joins"),
    "an archive elsewhere": (
        _manifest(lambda _, entry: entry["joined_modules"].update(archive="../us-small.joined.tar")),
        "names another archive: ../us-small.joined.tar"),
    "a build with changes": (
        _manifest(lambda manifest, _: manifest["corpus"].update(dirty=True)), "a checkout that differs from"),
    "a commit that the clone lacks": (
        _manifest(lambda manifest, _: manifest["corpus"].update(sha="0" * 40)), "fetch it first"),
    "a commit that is an option": (
        _manifest(lambda manifest, _: manifest["corpus"].update(sha="--help")), "names no commit"),
    "no such program": (
        _manifest(lambda manifest, _: manifest["programs"].clear()), "the manifest has no program us-small"),
}


@pytest.mark.parametrize("change, message", REFUSED_RELEASES.values(), ids=REFUSED_RELEASES.keys())
def test_a_release_that_does_not_fit_is_refused(stand_in, copy: Path, change, message: str) -> None:
    change(copy)
    ran = rebuild(stand_in.root, copy, "us-small", stand_in.engine)
    assert (ran.returncode, ran.stdout) == (1, "")
    assert ran.stderr.startswith("FAIL us-small: ") and message in ran.stderr


def _member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type, member.linkname = kind, link
    return member


def _add(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> Callable[[dict], list]:
    return lambda own: [*own.items(), (_member(name, kind, link), b"")]


REFUSED_ARCHIVES = {
    "path above the folder": (_add("us/policies/../../x.yaml"), "outside the module folders"),
    "absolute path": (_add("/us/policies/x.yaml"), "outside the module folders"),
    "path outside the module folders": (_add("tools/x.yaml"), "outside the module folders"),
    "hidden file": (_add("us/policies/.x.yaml"), "outside the module folders"),
    "not a YAML file": (_add("us/policies/x.py"), "outside the module folders"),
    "symbolic link": (_add(Y1, tarfile.SYMTYPE, "/etc/hosts"), "isn't a plain file"),
    "hard link": (_add(Y1, tarfile.LNKTYPE, Y2), "isn't a plain file"),
    "folder": (_add("us/policies/a", tarfile.DIRTYPE), "isn't a plain file"),
    "module that the join didn't name": (_add("us/statutes/1.yaml"), "isn't a module that the join named"),
    "module twice": (lambda own: [*own.items(), *own.items()], "is in the archive twice"),
    "module missing": (lambda own: list(own.items())[:1], "the archive lacks us:policies/a/y2"),
    "module with other contents": (
        lambda own: [(member, content + b"\n") for member, content in own.items()],
        "in the archive hasn't the sha256 of the manifest"),
}


@pytest.mark.parametrize("change, message", REFUSED_ARCHIVES.values(), ids=REFUSED_ARCHIVES.keys())
def test_an_archive_with_anything_else_is_refused(stand_in, copy: Path, change, message: str) -> None:
    """Each archive here has the sha256 of its manifest, so its contents decide."""
    archive = copy / "us-small.joined.tar"
    with tarfile.open(archive, "r:") as tar:
        own = {_member(member.name): tar.extractfile(member).read() for member in tar}
    with tarfile.open(archive, "w", format=tarfile.USTAR_FORMAT) as tar:
        for member, content in change(own):
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
    changed = hashlib.sha256(archive.read_bytes()).hexdigest()
    edit_manifest(copy, lambda _, entry: entry["joined_modules"].update(archive_sha256=changed))
    ran = rebuild(stand_in.root, copy, "us-small", stand_in.engine)
    assert (ran.returncode, ran.stdout) == (1, "")
    assert ran.stderr.startswith("FAIL us-small: ") and message in ran.stderr


def test_only_the_provenance_is_left_out_of_the_comparison(tmp_path: Path) -> None:
    def part(data: dict) -> dict[str, str]:
        (tmp_path / "program.json").write_text(json.dumps(data))
        return rebuilder.compared_part(tmp_path / "program.json")

    stamped = {"program": {"a": 1}, "metadata": {"provenance": {"corpus": "x"}}}
    assert part(stamped) == part({"program": {"a": 1}})
    kept = {"program": {"a": 1}, "metadata": {"provenance": 1, "x": 1}}
    assert part(kept) == part({"metadata": {"x": 1}, "program": {"a": 1}}) != part(stamped)
    values = [part({"program": {"a": value}})["program"] for value in (1, 1.0, True, "1")]
    assert len(set(values)) == 4


# --- with the composer and the engine -----------------------------------------


def as_one_year(release: Path, program: str) -> None:
    """Take the join out of the manifest, so that the rebuild has the commit alone."""
    edit_manifest(
        release, lambda _, entry: (entry.pop("dated_rule_joins"), entry.pop("joined_modules")), program
    )


def test_small_programs_are_rebuilt(tmp_path: Path, engine: str) -> None:  # noqa: F811
    root = two_programs(tmp_path)
    release = build(root, tmp_path / "dist", engine)
    for program in ("us-small", "us-single"):
        ran = rebuild(root, release, program, engine)
        assert ran.returncode == 0, ran.stderr


def test_california_and_new_york_snap_are_rebuilt(tmp_path: Path, engine: str) -> None:  # noqa: F811
    if builder.corpus_provenance(ROOT)["dirty"] and not REQUIRE_EXECUTABLE:
        pytest.skip("this checkout has changes, and the rebuild reads the commit")
    programs = ("us-ca-snap", "us-ny-snap")
    release = build(ROOT, tmp_path / "dist", engine, only=programs)
    joined = {program for program in programs if "joined_modules" in entry_of(release, program)}
    assert "us-ca-snap" in joined
    for program in programs:
        ran = rebuild(ROOT, release, program, engine)
        assert ran.returncode == 0, ran.stderr
        if program not in joined:
            continue
        # Without the joined modules the released YAML doesn't compile.
        as_one_year(release, program)
        ran = rebuild(ROOT, release, program, engine)
        assert ran.returncode == 1
        assert "duplicate derived rule" in ran.stderr
