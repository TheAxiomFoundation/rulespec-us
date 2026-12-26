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
from collections.abc import Callable, Mapping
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
README = ROOT / "tools/README.md"
ENGINE_SHA = "e" * 40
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
program = json.dumps({{"yaml": text, "modules": modules}})
pathlib.Path(output).write_text(
    '{{"artifact_format_version": 2, "program": ' + program + ', "value": 1.0}}'
)
print("engine_version: 1.0")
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


def run_build(
    root: Path, dist: Path, engine_bin: str, *options: str, only: tuple[str, ...] = ()
) -> int:
    """Run the build command in this process, for the programs in ``only`` or all."""
    specs = [spec for spec in builder.discover_specs(root) if not only or spec.artifact_name in only]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["build", "--root", str(root), "--dist", str(dist), *options])
        patch.setenv("AXIOM_RULES_ENGINE_BIN", engine_bin)
        patch.setattr(builder, "discover_specs", lambda _: specs)
        return builder.main()


def build(root: Path, dist: Path, engine_bin: str, only: tuple[str, ...] = ()) -> Path:
    assert run_build(root, dist, engine_bin, only=only) == 0
    return dist


def rebuild(
    root: Path, release: Path, program: str, engine_bin: str, env: Mapping[str, str] = {}
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, rebuilder.__file__, program, "--release", str(release), "--root", str(root)],
        env={**os.environ, "AXIOM_RULES_ENGINE_BIN": engine_bin, **env},
        capture_output=True, text=True, timeout=600, check=False,
    )


def assert_refused(ran: subprocess.CompletedProcess, message: str, program: str = "us-small") -> None:
    assert (ran.returncode, ran.stdout) == (1, "")
    assert "Traceback" not in ran.stderr
    last = ran.stderr.splitlines()[-1]
    assert last.startswith(f"FAIL {program}: ") and message in last, ran.stderr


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
        patch.setenv("AXIOM_RULES_ENGINE_SHA", ENGINE_SHA)
        release = build(root, tmp / "dist", str(binary))
        again = build(root, tmp / "again", str(binary))
    return SimpleNamespace(root=root, release=release, again=again, engine=str(binary))


@pytest.fixture
def composer(monkeypatch: pytest.MonkeyPatch) -> None:
    """For a test that builds in this process, what ``stand_in`` was built with."""
    monkeypatch.setitem(sys.modules, "axiom_compose", stand_in_composer())
    monkeypatch.setenv("AXIOM_RULES_ENGINE_SHA", ENGINE_SHA)


@pytest.fixture
def copy(stand_in, tmp_path: Path) -> Path:
    """A copy of the release that a test may change."""
    return Path(shutil.copytree(stand_in.release, tmp_path / "release"))


def edit_manifest(release: Path, edit: Callable[[dict, dict], object], program: str = "us-small") -> None:
    path = release / "manifest.json"
    manifest = json.loads(path.read_text())
    edit(manifest, next(e for e in manifest["programs"] if e["artifact"] == f"{program}.compiled.json"))
    path.write_text(json.dumps(manifest))


def edit_program(release: Path, edit: Callable[[str], str], program: str = "us-small") -> None:
    """Change the text of a compiled program, and its sha256 in the manifest."""
    artifact = release / f"{program}.compiled.json"
    text = artifact.read_text()
    assert edit(text) != text
    artifact.write_text(edit(text))
    changed = builder.sha256_file(artifact)
    edit_manifest(release, lambda _, entry: entry.update(artifact_sha256=changed), program)


def edit_yaml(release: Path, old: str, new: str) -> None:
    """Change the released YAML, and its sha256 in the manifest."""
    composed = release / "us-small.rulespec.yaml"
    text = composed.read_text()
    assert old in text
    composed.write_text(text.replace(old, new, 1))
    changed = builder.sha256_file(composed)
    edit_manifest(release, lambda _, entry: entry.update(rulespec_sha256=changed))


def edit_both(release: Path, edit: Callable[[dict, dict], object], program: str = "us-small") -> None:
    """Change the manifest, and the program's provenance to the same."""
    edit_manifest(release, edit, program)
    manifest, entry = json.loads((release / "manifest.json").read_text()), entry_of(release, program)

    def repeat(text: str) -> str:
        data = json.loads(text)
        data["metadata"]["provenance"] = {
            field: place[field]
            for place in (manifest, entry)
            for field in data["metadata"]["provenance"] if field in place
        }
        return json.dumps(data, indent=2) + "\n"

    edit_program(release, repeat, program)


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


def test_a_one_year_program_has_no_archive(stand_in) -> None:
    assert sorted(path.name for path in stand_in.release.iterdir()) == [
        "manifest.json", "us-single.compiled.json", "us-single.rulespec.yaml",
        "us-small.compiled.json", "us-small.joined.tar", "us-small.rulespec.yaml",
    ]
    single = set(entry_of(stand_in.release, "us-single"))
    assert single == {
        "jurisdiction", "program_id", "period", "spec_path", "spec_sha256", "outputs", "artifact",
        "artifact_sha256", "rulespec", "rulespec_sha256", "compat", "counts",
    }
    assert set(entry_of(stand_in.release, "us-small")) - single == {"dated_rule_joins", "joined_modules"}


def test_a_second_build_writes_the_same_bytes(stand_in) -> None:
    names = sorted(path.name for path in stand_in.release.iterdir())
    assert names == sorted(path.name for path in stand_in.again.iterdir())
    for name in names:
        assert (stand_in.release / name).read_bytes() == (stand_in.again / name).read_bytes(), name


def test_the_manifest_has_the_sha256_of_each_file(stand_in) -> None:
    hashed = {"manifest.json"}
    for program in ("us-small", "us-single"):
        entry = entry_of(stand_in.release, program)
        joined = entry.get("joined_modules", {"archive": "manifest.json"})
        hashed |= {entry["artifact"], entry["rulespec"], joined["archive"]}
        assert entry["artifact_sha256"] == builder.sha256_file(stand_in.release / entry["artifact"])
        assert entry["rulespec_sha256"] == builder.sha256_file(stand_in.release / entry["rulespec"])
    assert hashed == {path.name for path in stand_in.release.iterdir()}


def test_a_machine_with_other_line_ends_writes_the_same_bytes(
    stand_in, composer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def as_on_windows(path: Path, text: str, encoding=None, errors=None, newline=None) -> int:
        return path.write_bytes((text if newline else text.replace("\n", "\r\n")).encode())

    monkeypatch.setattr(Path, "write_text", as_on_windows)
    dist = build(stand_in.root, tmp_path / "dist", stand_in.engine)
    for file in stand_in.release.iterdir():
        assert (dist / file.name).read_bytes() == file.read_bytes(), file.name


def test_a_checkout_with_other_line_ends_gives_the_same_release(
    stand_in, composer, tmp_path: Path
) -> None:
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "-q", "-c", "core.autocrlf=true", str(stand_in.root), str(clone)], check=True
    )
    # Git changed the files and calls the checkout clean.
    assert b"\r\n" in (clone / Y1).read_bytes()
    dist = build(clone, tmp_path / "dist", stand_in.engine)
    manifests = [json.loads((folder / "manifest.json").read_text()) for folder in (dist, stand_in.release)]
    assert manifests[0]["corpus"]["dirty"] is False
    assert _first_modules(entry_of(dist, "us-small")) == {
        "us:policies/a/y1": hashlib.sha256((stand_in.root / Y1).read_bytes()).hexdigest()
    }
    assert manifests[0]["programs"] == [
        # The clone's origin has another name, and the program repeats it.
        {**entry, "artifact_sha256": own["artifact_sha256"]}
        for entry, own in zip(manifests[1]["programs"], manifests[0]["programs"])
    ]
    ran = rebuild(clone, dist, "us-small", stand_in.engine)
    assert ran.returncode == 0, ran.stderr


def test_a_changed_file_has_the_sha256_of_what_was_compiled(
    stand_in, composer, tmp_path: Path
) -> None:
    root = Path(shutil.copytree(stand_in.root, tmp_path / "root"))
    spec = "programs/us/single/fy-2026.yaml"
    for name in (Y1, spec):
        (root / name).write_text((root / name).read_text() + "# not committed\n")
    dist = build(root, tmp_path / "dist", stand_in.engine)
    assert json.loads((dist / "manifest.json").read_text())["corpus"]["dirty"] is True
    assert entry_of(dist, "us-single")["spec_sha256"] == builder.sha256_file(root / spec)
    assert _first_modules(entry_of(dist, "us-small")) == {"us:policies/a/y1": builder.sha256_file(root / Y1)}


def contents(folder: Path) -> dict:
    """All that is in a folder, with its times, so that a rewrite is seen too."""
    return {
        path.relative_to(folder): (
            path.lstat().st_mtime_ns, path.is_symlink(), path.read_bytes() if path.is_file() else None
        )
        for path in [folder, *folder.rglob("*")]
    }


def test_a_check_leaves_the_output_folder_alone(
    stand_in, composer, copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    (copy / "draft.rulespec.yaml").write_text("mine\n")
    before = contents(copy)
    assert run_build(stand_in.root, copy, stand_in.engine, "--check") == 0
    assert contents(copy) == before
    assert capsys.readouterr().out.endswith("built 2/2 programs\n")
    # It doesn't make the folder either, and it still says that a program fails.
    broken = changed_engine(stand_in, tmp_path, "text, modules =", 'sys.exit("no"); text, modules =')
    assert run_build(stand_in.root, tmp_path / "none", broken, "--check") == 1
    assert not (tmp_path / "none").exists()


def _link(release: Path) -> None:
    """The build's own file, moved away with a link to it left behind."""
    (release / "us-small.compiled.json").rename(release / "moved")
    (release / "us-small.compiled.json").symlink_to("moved")


LEFTOVERS = {
    **{
        f"a hand-written {name}": (name, lambda release, name=name: (release / name).write_text("mine\n"))
        for name in ("draft.rulespec.yaml", "draft.compiled.json", "draft.joined.tar")
    },
    "an own file that was changed": (
        "us-small.rulespec.yaml",
        lambda release: (release / "us-small.rulespec.yaml").write_text("mine\n")),
    "a link to an own file": ("us-small.compiled.json", _link),
    "a link to nothing": (
        "x.joined.tar", lambda release: (release / "x.joined.tar").symlink_to("nowhere")),
    "a folder": ("x.rulespec.yaml", lambda release: (release / "x.rulespec.yaml").mkdir()),
    "a manifest of something else": (
        "manifest.json", lambda release: (release / "manifest.json").write_text('{"name": "mine"}')),
    "a manifest without the YAML's sha256": (
        "manifest.json",
        lambda release: edit_manifest(release, lambda _, entry: entry.pop("rulespec_sha256"))),
    "a manifest with programs of something else": (
        "manifest.json", lambda release: (release / "manifest.json").write_text('{"programs": []}')),
    "a manifest with another field": (
        "manifest.json", lambda release: edit_manifest(release, lambda manifest, _: manifest.update(x=1))),
    # On a Mac this is the file that the build would write.
    "a name in capitals": (
        "US-NEW.Rulespec.YAML", lambda release: (release / "US-NEW.Rulespec.YAML").write_text("mine\n")),
    "no manifest": ("us-small.joined.tar", lambda release: (release / "manifest.json").unlink()),
}


@pytest.mark.parametrize("name, leave", LEFTOVERS.values(), ids=LEFTOVERS.keys())
def test_a_file_that_is_not_an_earlier_builds_stops_the_build(
    stand_in, copy: Path, monkeypatch: pytest.MonkeyPatch, name: str, leave
) -> None:
    leave(copy)
    before = contents(copy)
    # It stops before the composer is loaded.
    monkeypatch.setitem(sys.modules, "axiom_compose", None)
    with pytest.raises(SystemExit, match=f"files that aren't an earlier build's.*[ ]{name}[,.]"):
        run_build(stand_in.root, copy, stand_in.engine)
    assert contents(copy) == before


def test_a_file_that_comes_during_the_build_stays(stand_in, composer, copy: Path) -> None:
    before = {}

    def leave_a_draft(*arguments):
        (copy / "draft.rulespec.yaml").write_text("mine\n")
        before.update(contents(copy))
        return SimpleNamespace(modules={})

    sys.modules["axiom_compose"].load_corpus_from_roots = leave_a_draft
    with pytest.raises(SystemExit, match="draft.rulespec.yaml"):
        run_build(stand_in.root, copy, stand_in.engine)
    assert contents(copy) == before != {}


def test_a_removal_that_stops_halfway_leaves_the_manifest(
    stand_in, composer, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remove, removed = Path.unlink, []

    def fail_at_the_third(path: Path, *args, **kwargs) -> None:
        if path.parent == copy:
            if len(removed) == 2:
                raise OSError("stopped")
            removed.append(path.name)
        remove(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_at_the_third)
        with pytest.raises(OSError, match="stopped"):
            run_build(stand_in.root, copy, stand_in.engine)
    assert len(removed) == 2 and (copy / "manifest.json").exists()
    build(stand_in.root, copy, stand_in.engine)
    assert {file.name: file.read_bytes() for file in copy.iterdir()} == {
        file.name: file.read_bytes() for file in stand_in.release.iterdir()
    }


def test_an_output_folder_that_is_a_link_stops_the_build(stand_in, copy: Path, tmp_path: Path) -> None:
    before = contents(copy)
    (tmp_path / "dist").symlink_to(copy)
    with pytest.raises(SystemExit, match="isn't a plain folder"):
        run_build(stand_in.root, tmp_path / "dist", stand_in.engine)
    assert contents(copy) == before


def test_a_build_leaves_no_file_of_an_earlier_one(stand_in, composer, tmp_path: Path) -> None:
    root = Path(shutil.copytree(stand_in.root, tmp_path / "root"))
    dist = Path(shutil.copytree(stand_in.release, tmp_path / "dist"))
    (dist / "notes.txt").write_text("not the build's\n")
    # The two-year program lists one year now, and the other program is gone.
    shutil.rmtree(root / "programs/us/single")
    one_year = {**SMALL_SPEC, "scope": {"federal": SMALL_SPEC["scope"]["federal"][:2]}}
    (root / "programs/us/small/fy-2026.yaml").write_text(yaml.safe_dump(one_year))
    commit(root)
    build(root, dist, stand_in.engine)
    assert sorted(path.name for path in dist.iterdir()) == [
        "manifest.json", "notes.txt", "us-small.compiled.json", "us-small.rulespec.yaml"
    ]


def test_the_stamp_changes_no_number(tmp_path: Path) -> None:
    artifact = tmp_path / "program.json"
    for number in ("1.0000000000000001", "0.12345678901234567890", "1e400"):
        artifact.write_text(f'{{"program": [{number}]}}')
        with pytest.raises(RuntimeError, match="a number that would be rounded: " + number):
            builder.stamp_provenance(artifact, {})
    for number in ("1.0", "1", "-0.0", "0.1", "1e-07", "12345678901234567890123"):
        artifact.write_text(f'{{"program": [{number}]}}')
        builder.stamp_provenance(artifact, {"corpus": "x"})
        assert artifact.read_text().split() == (
            f'{{ "program": [ {number} ], "metadata": {{ "provenance": {{ "corpus": "x" }} }} }}'.split()
        )


def test_the_archive_depends_on_names_and_contents_alone(tmp_path: Path) -> None:
    targets = ["us:policies/b", "us-az:policies/c", "us:policies/a"]
    for number, order in enumerate((targets, targets[::-1])):
        for target in order:
            file = builder.module_file(tmp_path / str(number), target)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(f"format: {target}\n".encode())
            file.chmod(0o600 + 0o44 * number)
            os.utime(file, (number, number))
        joins = [{"periods": [{"modules": {target: ""}} for target in order]}]
        builder.pack_joined_modules(tmp_path / str(number), joins, tmp_path / f"{number}.tar")
    content = (tmp_path / "0.tar").read_bytes()
    assert content == (tmp_path / "1.tar").read_bytes()
    # The same with every Python that runs this test.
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


def test_the_build_makes_no_archive_that_the_rebuild_refuses(
    stand_in, composer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    size = (stand_in.release / "us-small.joined.tar").stat().st_size
    monkeypatch.setattr(builder, "ARCHIVE_LIMIT", size)
    build(stand_in.root, tmp_path / "dist", stand_in.engine)
    monkeypatch.setattr(builder, "ARCHIVE_LIMIT", size - 1)
    assert run_build(stand_in.root, tmp_path / "small", stand_in.engine) == 1
    assert f"us-small.joined.tar has more than {size - 1} bytes" in capsys.readouterr().err
    assert sorted(path.name for path in (tmp_path / "small").iterdir()) == [
        "manifest.json", "us-single.compiled.json", "us-single.rulespec.yaml"
    ]


def test_an_engine_on_the_path_has_the_revision_of_its_own_checkout(
    stand_in, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "engine"
    checkout.mkdir()
    shutil.copy(stand_in.engine, checkout)
    commit(checkout)
    monkeypatch.delenv("AXIOM_RULES_ENGINE_SHA", raising=False)
    monkeypatch.chdir(stand_in.root)
    # No such program: the corpus around the current folder isn't the engine's checkout.
    usual = os.environ["PATH"]
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert builder.engine_build_sha("axiom-rules-engine") == ""
    monkeypatch.setenv("PATH", f"{checkout}{os.pathsep}{usual}")
    found = builder.engine_build_sha("axiom-rules-engine")
    assert found == builder.git_output(checkout, "rev-parse", "HEAD")
    assert found != builder.git_output(stand_in.root, "rev-parse", "HEAD")
    # The rebuild asks the same function.
    ran = rebuild(stand_in.root, stand_in.release, "us-small", "axiom-rules-engine")
    assert ran.returncode == 0
    assert ran.stderr.startswith(f"WARN: engine version 1.0, checkout {found}; ")


# --- the step that publishes --------------------------------------------------


@pytest.mark.parametrize("archives", [0, 1, 2])
def test_the_publish_step_uploads_every_file_of_the_build(stand_in, tmp_path: Path, archives: int) -> None:
    dist = Path(shutil.copytree(stand_in.release, tmp_path / "dist"))
    if archives == 0:
        (dist / "us-small.joined.tar").unlink()
    if archives == 2:
        shutil.copyfile(dist / "us-small.joined.tar", dist / "us-single.joined.tar")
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
    subprocess.run(["bash", "-eu", "-o", "pipefail", "-c", step["run"]], cwd=tmp_path, env=env, check=True)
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


def changed_engine(stand_in, tmp_path: Path, old: str, new: str) -> str:
    binary = tmp_path / "axiom-rules-engine"
    text = Path(stand_in.engine).read_text()
    assert old in text
    binary.write_text(text.replace(old, new))
    binary.chmod(0o755)
    return str(binary)


@pytest.mark.parametrize("version, revision, word", [
    ("1.0", ENGINE_SHA, "NOTE"),
    ("1.0", "f" * 40, "WARN"),
    # The checkout can have moved to the release's revision without a new build.
    ("0.9", ENGINE_SHA, "WARN"),
    ("1.0", "", "WARN"),
])
def test_a_rebuild_says_what_is_known_of_the_engines(
    stand_in, tmp_path: Path, version: str, revision: str, word: str
) -> None:
    engine_bin = changed_engine(stand_in, tmp_path, "engine_version: 1.0", f"engine_version: {version}")
    ran = rebuild(
        stand_in.root, stand_in.release, "us-small", engine_bin, {"AXIOM_RULES_ENGINE_SHA": revision}
    )
    assert ran.returncode == 0
    assert ran.stderr == (
        f"{word}: engine version {version}, checkout {revision or 'unknown'}; "
        f"the release's: version 1.0, checkout {ENGINE_SHA}\n"
    )


def test_two_unknown_revisions_are_not_the_same(stand_in, copy: Path) -> None:

    def forget(manifest: dict, entry: dict) -> None:
        manifest["engine"]["git_sha"] = entry["compat"]["built_by_engine"]["git_sha"] = ""

    edit_both(copy, forget)
    ran = rebuild(stand_in.root, copy, "us-small", stand_in.engine, {"AXIOM_RULES_ENGINE_SHA": ""})
    assert ran.returncode == 0
    assert ran.stderr.startswith("WARN: engine version 1.0, checkout unknown; ")


def test_the_engines_are_named_when_the_program_does_not_compile(stand_in, tmp_path: Path) -> None:
    engine_bin = changed_engine(stand_in, tmp_path, "text, modules =", 'sys.exit("no such rule"); text, modules =')
    ran = rebuild(stand_in.root, stand_in.release, "us-small", engine_bin)
    assert_refused(ran, "no such rule")
    assert ran.stderr.startswith("WARN: engine version unknown, checkout ")


@pytest.mark.parametrize("old, new, message", [
    ('"value": 1.0', '"value": 1.0000000000000001', "a number that would be rounded: 1.0000000000000001"),
    ('"value": 1.0', '"value": 1', "the rebuilt us-small isn't the released one"),
    ('"value": 1.0', '"value": 1.0, "metadata": {"x": 1}', "the rebuilt us-small isn't the released one"),
    *(('"value": 1.0', f'"value": 1.0, "metadata": {value}', "metadata isn't an object")
      for value in ("false", "[]", "null")),
])
def test_an_engine_that_gives_another_program_is_seen(
    stand_in, tmp_path: Path, old: str, new: str, message: str
) -> None:
    engine_bin = changed_engine(stand_in, tmp_path, old, new)
    assert_refused(rebuild(stand_in.root, stand_in.release, "us-small", engine_bin), message)


def test_a_rebuild_needs_an_engine(stand_in) -> None:
    ran = rebuild(stand_in.root, stand_in.release, "us-small", "")
    assert (ran.returncode, ran.stdout, ran.stderr) == (2, "", "AXIOM_RULES_ENGINE_BIN is not set\n")


def test_a_release_from_before_the_yaml_had_a_sha256_is_rebuilt(stand_in, copy: Path) -> None:
    edit_manifest(copy, lambda _, entry: (entry.pop("rulespec"), entry.pop("rulespec_sha256")))
    ran = rebuild(stand_in.root, copy, "us-small", stand_in.engine)
    assert ran.returncode == 0, ran.stderr


@pytest.mark.parametrize("verified, chosen, runs", [
    (0, "a" * 40, True), (1, "a" * 40, False), (0, "b" * 40, False)
])
def test_the_readme_rebuilds_only_the_release_that_was_chosen(
    tmp_path: Path, verified: int, chosen: str, runs: bool
) -> None:
    if shutil.which("jq") is None and not REQUIRE_EXECUTABLE:
        pytest.skip("jq isn't here")
    (block,) = [
        text.split("```")[0] for text in README.read_text().split("```bash\n")[1:]
        if "rebuild_program.py" in text.split("```")[0]
    ]
    assert block.count("<full-commit-sha>") == 1
    (tmp_path / "bin").mkdir()
    (tmp_path / "release").mkdir()
    (tmp_path / "release/manifest.json").write_text(json.dumps({"corpus": {"sha": "a" * 40}}))
    for name, script in {
        "gh": f'echo "$@" >> asked; [ "$1" = release ] || exit {verified}', "python": 'echo "$@" > ran'
    }.items():
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{script}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    ran = subprocess.run(
        ["bash", "-c", block.replace("<full-commit-sha>", chosen)], cwd=tmp_path, check=False,
        env={"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "HOME": str(tmp_path)},
    )
    assert (tmp_path / "asked").read_text().startswith(f"release download program-artifacts-{chosen[:12]} ")
    assert (tmp_path / "ran").exists() == (ran.returncode == 0) == runs


def _change(name: str, old: str, new: str) -> Callable[[Path], None]:
    def change(release: Path) -> None:
        text = (release / name).read_text()
        assert old in text
        (release / name).write_text(text.replace(old, new, 1))

    return change


def _manifest(edit: Callable[[dict, dict], object]) -> Callable[[Path], None]:
    return lambda release: edit_manifest(release, edit)


def _both(edit: Callable[[dict, dict], object]) -> Callable[[Path], None]:
    return lambda release: edit_both(release, edit)


def _program(old: str, new: str) -> Callable[[Path], None]:
    return lambda release: edit_program(release, lambda text: text.replace(old, new, 1))


def _yaml(old: str, new: str) -> Callable[[Path], None]:
    return lambda release: edit_yaml(release, old, new)


def _metadata(value: object) -> Callable[[Path], None]:
    return lambda release: edit_program(
        release, lambda text: json.dumps({**json.loads(text), "metadata": value}, indent=2) + "\n"
    )


def _first_modules(entry: dict) -> dict:
    return entry["dated_rule_joins"][0]["periods"][0]["modules"]


REFUSED_RELEASES = {
    "another compiled program": (
        _change("us-small.compiled.json", "298", "299"), "us-small.compiled.json hasn't the sha256"),
    "another YAML": (
        _change("us-small.rulespec.yaml", "rules: []", "rules: [1]"),
        "us-small.rulespec.yaml hasn't the sha256 of the manifest"),
    "another YAML, with its sha256": (
        _yaml("rules: []", "rules: [1]"), "the rebuilt us-small isn't the released one"),
    "a YAML that is no object": (
        lambda release: edit_yaml(release, (release / "us-small.rulespec.yaml").read_text(), "[]"),
        "the released YAML isn't an object"),
    "a YAML with an import that is no list": (
        _yaml("rules: []", "rules: []\nimports: 1"), "the released YAML/imports isn't a list"),
    # Python reads each of these as equal to 1.0.
    **{
        f"a program with {value}": (
            _program('"value": 1.0', f'"value": {value}'), "the rebuilt us-small isn't the released one")
        for value in ("1.0000000000000001", "1", "true", "1.00")
    },
    **{
        f"metadata {value}": (_metadata(value), f"the released program/{field} isn't an object")
        for value, field in (
            (False, "metadata"), (None, "metadata"), ([], "metadata"),
            ({}, "metadata/provenance"), ({"provenance": []}, "metadata/provenance"),
        )
    },
    "a module that the commit lacks": (
        _yaml("imports:\n", "imports:\n- us:policies/nowhere\n"),
        "has no us/policies/nowhere.yaml"),
    "another archive": (
        _change("us-small.joined.tar", "298", "299"), "us-small.joined.tar hasn't the sha256"),
    "no archive in the entry": (
        _manifest(lambda _, entry: entry.pop("joined_modules")), "the release has no joined modules"),
    "a join that the program doesn't record": (
        _manifest(lambda _, entry: _first_modules(entry).update({"us:statutes/1": "0" * 64})),
        "differs from the program's provenance in ['dated_rule_joins']"),
    "no join in the manifest": (
        _manifest(lambda _, entry: (entry.pop("dated_rule_joins"), entry.pop("joined_modules"))),
        "differs from the program's provenance in ['dated_rule_joins']"),
    "another corpus than the program's": (
        _manifest(lambda manifest, _: manifest["corpus"].update(sha="0" * 40)),
        "differs from the program's provenance in ['corpus']"),
    "a field that the program doesn't record": (
        _program('"composer_version"', '"x"'),
        "differs from the program's provenance in ['composer_version', 'x']"),
    # Python calls 2 and 2.0 equal.
    "a number of another form": (
        _manifest(lambda _, entry: entry["compat"].update(artifact_schema=2.0)),
        "differs from the program's provenance in ['compat']"),
    # The entry repeats the program, and the manifest names another commit.
    "a second corpus": (
        _manifest(lambda manifest, entry: (
            entry.update(corpus=dict(manifest["corpus"])), manifest["corpus"].update(sha="0" * 40))),
        "the manifest has corpus twice"),
    **{
        f"a second {field}": (
            _manifest(lambda manifest, entry, field=field: entry.update({field: manifest[field]})),
            f"the manifest has {field} twice")
        for field in ("engine", "engine_version", "composer_version", "artifact_schema", "corpus_release")
    },
    "an engine of another revision": (
        _manifest(lambda manifest, _: manifest["engine"].update(git_sha="f" * 40)),
        "the manifest names another engine than the released program"),
    "an engine of another version": (
        _manifest(lambda manifest, _: manifest["engine"].update(version="2.0")),
        "the manifest names another engine than the released program"),
    "an engine_version of another engine": (
        _both(lambda manifest, _: manifest.update(engine_version="2.0")),
        "the manifest names another engine than the released program"),
    "a join of another text than the commit's": (
        _both(lambda _, entry: _first_modules(entry).update({"us:policies/a/y1": "0" * 64})),
        "the build joined another us:policies/a/y1 than the one in "),
    "an archive without a join": (
        _both(lambda _, entry: entry.pop("dated_rule_joins")),
        "doesn't name the modules of dated_rule_joins"),
    "a module that the join didn't name": (
        _manifest(lambda _, entry: entry["joined_modules"]["modules"].update({"us:statutes/1": "0" * 64})),
        "doesn't name the modules of dated_rule_joins"),
    "an archive elsewhere": (
        _manifest(lambda _, entry: entry["joined_modules"].update(archive="../us-small.joined.tar")),
        "names another archive: ../us-small.joined.tar"),
    "an archive that is too large": (
        lambda release: os.truncate(release / "us-small.joined.tar", builder.ARCHIVE_LIMIT + 1),
        "us-small.joined.tar has more than 16777216 bytes"),
    "a build with changes": (
        _both(lambda manifest, _: manifest["corpus"].update(dirty=True)), "a checkout that differs from"),
    "a commit that the clone lacks": (
        _both(lambda manifest, _: manifest["corpus"].update(sha="0" * 40)), "fetch it first"),
    "a commit that is an option": (
        _both(lambda manifest, _: manifest["corpus"].update(sha="--help")), "names no commit"),
    "no such program": (
        _manifest(lambda manifest, _: manifest["programs"].clear()), "has 0 entries for us-small.compiled.json"),
    "the program twice": (
        _manifest(lambda manifest, entry: manifest["programs"].append(entry)),
        "has 2 entries for us-small.compiled.json"),
}


# Where the change goes, the value there, and what is said.
WRONG_FORMS = [
    ("corpus", "x", "manifest.json/corpus isn't an object"),
    ("corpus/dirty", 0, "manifest.json/corpus/dirty isn't true or false"),
    ("corpus/sha", None, "manifest.json/corpus/sha isn't text"),
    ("engine", [], "manifest.json/engine isn't an object"),
    ("engine_version", 1, "manifest.json/engine_version isn't text"),
    ("programs", {}, "manifest.json/programs isn't a list"),
    ("programs/0", "x", "manifest.json/programs/0 isn't an object"),
    ("programs/0/artifact", 1, "manifest.json/programs/0/artifact isn't text"),
    ("entry/artifact_sha256", 1, "/artifact_sha256 isn't text"),
    ("entry/rulespec_sha256", None, "/rulespec_sha256 isn't text"),
    ("entry/compat", None, "/compat isn't an object"),
    ("entry/compat/built_by_engine/git_sha", False, "/compat/built_by_engine/git_sha isn't text"),
    ("entry/dated_rule_joins", None, "/dated_rule_joins isn't a list"),
    ("entry/dated_rule_joins/0/periods", {}, "/dated_rule_joins/0/periods isn't a list"),
    ("entry/dated_rule_joins/0/periods/1/modules", [], "/dated_rule_joins/0/periods/1/modules isn't an object"),
    ("entry/joined_modules", False, "/joined_modules isn't an object"),
    ("entry/joined_modules/archive", 1, "/joined_modules/archive isn't text"),
    ("entry/joined_modules/modules", ["us:policies/a/y1", "us:policies/a/y2"],
     "/joined_modules/modules isn't an object"),
    ("entry/joined_modules/modules/us:policies-a-y1", 0, "/joined_modules/modules/us:policies-a-y1 isn't text"),
]


@pytest.mark.parametrize("place, value, message", WRONG_FORMS, ids=[place for place, _, _ in WRONG_FORMS])
def test_a_manifest_of_another_form_is_refused(
    stand_in, copy: Path, place: str, value: object, message: str
) -> None:
    def change(manifest: dict, entry: dict) -> None:
        *path, last = [int(part) if part.isdigit() else part for part in place.split("/")]
        at = {**manifest, "entry": entry} if path else manifest
        for part in path:
            at = at[part]
        at[last] = value

    edit_manifest(copy, change)
    assert_refused(rebuild(stand_in.root, copy, "us-small", stand_in.engine), message)


def test_false_in_both_places_is_not_0(stand_in, copy: Path) -> None:
    edit_both(copy, lambda manifest, _: manifest["corpus"].update(dirty=0))
    ran = rebuild(stand_in.root, copy, "us-small", stand_in.engine)
    assert_refused(ran, "manifest.json/corpus/dirty isn't true or false")


@pytest.mark.parametrize("text", ["[]", "null", "", "{", '"x"'])
def test_a_manifest_that_is_no_object_is_refused(stand_in, copy: Path, text: str) -> None:
    (copy / "manifest.json").write_text(text)
    assert_refused(rebuild(stand_in.root, copy, "us-small", stand_in.engine), "")


@pytest.mark.parametrize("change, message", REFUSED_RELEASES.values(), ids=REFUSED_RELEASES.keys())
def test_a_release_that_does_not_fit_is_refused(stand_in, copy: Path, change, message: str) -> None:
    change(copy)
    assert_refused(rebuild(stand_in.root, copy, "us-small", stand_in.engine), message)


@pytest.mark.parametrize("name", ["{release}/us-small", "../{folder}/us-small", "us-small/../us-small", ""])
def test_a_program_name_is_not_a_path(stand_in, copy: Path, name: str) -> None:
    """The release holds what would be found there, and stays as it was."""
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in copy.rglob("*")}
    name = name.format(release=copy, folder=copy.name)
    ran = rebuild(stand_in.root, copy, name, stand_in.engine)
    assert_refused(ran, "that isn't the name of a program", name)
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in copy.rglob("*")} == before


@pytest.mark.parametrize("target", [
    "us:policies/../../x", "us:../x", "..:us/policies/x", "us:/policies/x", "/us:policies/x",
    "us/policies:policies/x", "us:policies/.x", "us:policies/a\\x", "us:policies", "us:tools/x", "us", "",
])
def test_a_module_outside_the_module_folders_is_refused(target: str) -> None:
    with pytest.raises(rebuilder.RebuildError, match="doesn't name a module"):
        rebuilder.module_path(target)


def test_an_import_cannot_leave_the_temporary_folder(stand_in, copy: Path) -> None:
    # Git would find this one: it takes a path that starts with ../ from --root.
    edit_yaml(copy, "imports:\n", "imports:\n- ..:us/statutes/1\n")
    ran = rebuild(stand_in.root / "programs", copy, "us-small", stand_in.engine)
    assert_refused(ran, "'..:us/statutes/1' doesn't name a module")


def _member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type, member.linkname = kind, link
    return member


def _add(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> Callable[[dict], list]:
    return lambda own: [*own.items(), (_member(name, kind, link), b"")]


def _sparse(own: dict) -> list:
    """A member of 512 bytes that says it unpacks to a gigabyte."""
    member = _member(Y1)
    member.pax_headers = {
        "GNU.sparse.major": "1", "GNU.sparse.minor": "0", "GNU.sparse.name": Y1,
        "GNU.sparse.realsize": str(10**9),
    }
    return [(member, b"1\n0\n0\n".ljust(512, b"\0")), *own.items()]


REFUSED_ARCHIVES = {
    "path above the folder": (_add("us/policies/../../x.yaml"), "isn't a module that the join named"),
    "absolute path": (_add("/us/policies/x.yaml"), "isn't a module that the join named"),
    "path outside the module folders": (_add("tools/x.yaml"), "isn't a module that the join named"),
    "hidden file": (_add("us/policies/.x.yaml"), "isn't a module that the join named"),
    "not a YAML file": (_add("us/policies/x.py"), "isn't a module that the join named"),
    "symbolic link": (_add(Y1, tarfile.SYMTYPE, "/etc/hosts"), "isn't a plain file"),
    "hard link": (_add(Y1, tarfile.LNKTYPE, Y2), "isn't a plain file"),
    "sparse file": (_sparse, "isn't a plain file"),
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
    with tarfile.open(archive, "w", format=tarfile.PAX_FORMAT) as tar:
        for member, content in change(own):
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
    changed = hashlib.sha256(archive.read_bytes()).hexdigest()
    edit_manifest(copy, lambda _, entry: entry["joined_modules"].update(archive_sha256=changed))
    assert_refused(rebuild(stand_in.root, copy, "us-small", stand_in.engine), message)


# --- with the composer and the engine -----------------------------------------


def as_one_year(release: Path, program: str) -> None:
    """Take the join out of the release, so that the rebuild has the commit alone."""
    edit_both(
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
        assert_refused(ran, "duplicate derived rule", program)
