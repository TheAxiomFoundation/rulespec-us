"""An assembled program is composed by its own composer, and every other one isn't.

The composer that the build imports and the one of assembled programs are stand-ins
here, and so is the engine. The last test uses the real ones; without them it skips,
unless ``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (the program-artifacts workflow).
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import json
import os
import re
import shutil
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_rebuild_program import (  # noqa: F401  (three are fixtures)
    REQUIRE_EXECUTABLE,
    ROOT,
    STAND_IN_ENGINE,
    WORKFLOW,
    assert_refused,
    builder,
    commit,
    composer,
    edit_manifest,
    engine,
    entry_of,
    rebuild,
    run_build,
    stand_in,
    two_programs,
)

CHECKOUT = builder.ASSEMBLED_COMPOSER_CHECKOUT
PIN = builder.ASSEMBLED_COMPOSER_PIN
#: It writes the modules that it finds under its root, which the other stand-in doesn't.
STAND_IN_COMPOSER = """
import sys
from pathlib import Path
import yaml


def main():
    spec, _, out, _, root = sys.argv[1:]
    imports = [f"us:{path}" for path in yaml.safe_load(Path(spec).read_text())["scope"]["federal"]]
    found = [name for name in imports if (Path(root) / f"{name.replace(':', '/')}.yaml").is_file()]
    if found != imports:
        print("a warning", file=sys.stderr)
        sys.exit(f"no module for {sorted(set(imports) - set(found))}")
    text = {"imports": imports, "rules": [], "composed_from": Path(root).name}
    Path(out).write_text(yaml.safe_dump(text))
"""


def assemble(root: Path, program: str) -> Path:
    """Make a program file one that the assembler wrote; returns its request."""
    file = root / "programs" / program / "fy-2026.yaml"
    file.write_text(f"{builder.ASSEMBLED} from slot map schema v2.\n{file.read_text()}")
    request = root / ".axiom/composer" / program / "fy-2026.slot-map.yaml"
    request.parent.mkdir(parents=True)
    request.write_text("asks: for the program\n")
    return request


def pin(root: Path, ref: str) -> None:
    (root / ".axiom/workflow-toolchain.toml").write_text(f'[workflow_toolchain]\n{PIN} = "{ref}"\n')


@pytest.fixture
def two(tmp_path: Path, stand_in, composer, monkeypatch) -> SimpleNamespace:  # noqa: F811
    """A corpus with two programs, and a clone of the composer for assembled ones."""
    checkout = tmp_path / "assembled-composer"
    package = checkout / "src/axiom_compose"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "cli.py").write_text(STAND_IN_COMPOSER)
    (checkout / "pyproject.toml").write_text('[project]\nversion = "2.0"\n')
    commit(checkout)
    ref = builder.git_output(checkout, "rev-parse", "HEAD")
    monkeypatch.setenv(CHECKOUT, str(checkout))
    root = two_programs(tmp_path)
    pin(root, ref)
    return SimpleNamespace(
        root=root, checkout=checkout, ref=ref, engine=stand_in.engine, before=stand_in.release
    )


def composed(release: Path, program: str) -> bytes:
    return (release / f"{program}.rulespec.yaml").read_bytes()


def provenance(release: Path, program: str) -> dict:
    return json.loads((release / f"{program}.compiled.json").read_text())["metadata"]["provenance"]


# us/small lists two years, so its modules come from the joined copy.
@pytest.mark.parametrize(("assembled", "other"), [("single", "small"), ("small", "single")])
def test_only_the_assembled_program_gets_its_own_composer(
    two, tmp_path: Path, assembled: str, other: str
) -> None:
    assemble(two.root, f"us/{assembled}")
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 0
    assert b"composed_from: rulespec-us" in composed(dist, f"us-{assembled}")
    assert composed(dist, f"us-{other}") == composed(two.before, f"us-{other}")

    # Both name the composer that ran, with its own version, and no other one.
    own, common = provenance(dist, f"us-{assembled}"), provenance(dist, f"us-{other}")
    assert own["composer"] == entry_of(dist, f"us-{assembled}")["composer"]
    assert own["composer"] == {"version": "2.0", "ref": two.ref}
    assert "composer_version" not in own
    assert common.keys() == provenance(two.before, f"us-{other}").keys()
    assert "composer" not in {*common, *entry_of(dist, f"us-{other}")}

    assert (dist / "us-small.joined.tar").read_bytes() == (two.before / "us-small.joined.tar").read_bytes()


@pytest.mark.parametrize("named", ["", "src"])
def test_the_composer_comes_out_of_the_commit(
    two, tmp_path: Path, monkeypatch, named: str
) -> None:
    # What stands in the folder doesn't count, tracked or not.
    (two.checkout / "src/axiom_compose/cli.py").write_text("raise SystemExit('changed')\n")
    (two.checkout / "src/yaml.py").write_text("raise SystemExit('new')\n")
    monkeypatch.setenv(CHECKOUT, str(two.checkout / named))
    assemble(two.root, "us/single")
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 0
    assert b"composed_from: rulespec-us" in composed(dist, "us-single")
    assert provenance(dist, "us-single")["composer"]["ref"] == two.ref


def test_the_composer_is_decided_once(two, tmp_path: Path, monkeypatch) -> None:
    assemble(two.root, "us/small")
    assemble(two.root, "us/single")

    def compile_and_change(*rest, run=builder.engine_compile):
        (two.checkout / "pyproject.toml").write_text('[project]\nversion = "3.0"\n')
        another = STAND_IN_COMPOSER.replace("Path(root).name", "'another composer'")
        assert another != STAND_IN_COMPOSER
        (two.checkout / "src/axiom_compose/cli.py").write_text(another)
        commit(two.checkout)
        pin(two.root, builder.git_output(two.checkout, "rev-parse", "HEAD"))
        monkeypatch.setattr(builder, "engine_compile", run)
        return run(*rest)

    monkeypatch.setattr(builder, "engine_compile", compile_and_change)
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 0
    for program in ("us-small", "us-single"):
        named = {"version": "2.0", "ref": two.ref}
        assert provenance(dist, program)["composer"] == entry_of(dist, program)["composer"] == named
        assert b"composed_from: rulespec-us" in composed(dist, program)


def test_a_program_is_built_from_the_file_that_was_found(two, tmp_path: Path, monkeypatch) -> None:
    # While the first program is compiled, somebody assembles the second one anew, from
    # one module less and with a rule that has a last day.
    file = two.root / "programs/us/small/fy-2026.yaml"

    def compile_and_change(*rest, run=builder.engine_compile):
        spec = yaml.safe_load(file.read_text())
        spec["scope"]["federal"].pop()
        dated = {"effective_from": "2026-01-01", "effective_to": "2026-12-31"}
        rule = {"pattern": "derived_formula", "name": "later", "formula": "1", **dated}
        spec["transformations"] = [*(spec.get("transformations") or []), rule]
        file.write_text(yaml.safe_dump(spec, sort_keys=False))
        assemble(two.root, "us/small")
        monkeypatch.setattr(builder, "engine_compile", run)
        return run(*rest)

    monkeypatch.setattr(builder, "engine_compile", compile_and_change)
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 0
    assert builder.is_assembled(two.root, found(two.root, "small"))
    assert composed(dist, "us-small") == composed(two.before, "us-small")
    now, before = entry_of(dist, "us-small"), entry_of(two.before, "us-small")
    # The program names the commit of its corpus, and this is another corpus.
    assert {**now, "artifact_sha256": ""} == {**before, "artifact_sha256": ""}


@pytest.mark.parametrize("assembled", [True, False])
def test_a_relative_output_path_reads_no_other_program(
    two, tmp_path: Path, monkeypatch, assembled: bool
) -> None:
    if assembled:
        assemble(two.root, "us/single")
    # What an earlier build could have left below the checkout.
    for folder in ("out/us-single.program", "out/us-single.rulespec.program"):
        (two.root / folder).mkdir(parents=True)
        (two.root / folder / "fy-2026.yaml").write_text("program: us/other\nscope: {federal: []}\n")
    (tmp_path / "out").mkdir()
    monkeypatch.chdir(tmp_path)
    files = Path("out/us-single.rulespec.yaml"), Path("out/us-single.compiled.json")
    state = importlib.import_module("axiom_compose").load_corpus_from_roots([two.root])
    builder.build_program(two.root, found(two.root, "single"), *files, state, two.engine)
    spec = yaml.safe_load((two.root / "programs/us/single/fy-2026.yaml").read_text())
    imports = yaml.safe_load(files[0].read_text())["imports"]
    assert imports == [f"us:{path}" for path in spec["scope"]["federal"]]
    assert sorted(path.name for path in Path("out").iterdir()) == sorted(path.name for path in files)


def test_a_link_is_refused_before_the_file_behind_it_is_read(two) -> None:
    file = two.root / "programs/us/single/fy-2026.yaml"
    file.rename(two.root / "elsewhere.yaml")
    (two.root / "elsewhere.yaml").write_text("[")
    file.symlink_to(two.root / "elsewhere.yaml")
    with pytest.raises(RuntimeError, match="fy-2026.yaml isn't a file of its own"):
        builder.discover_specs(two.root)


@pytest.mark.parametrize("known", ["another path", "another root", "no bytes"])
def test_a_caller_gets_the_file_that_it_names(two, tmp_path: Path, known: str) -> None:
    root, file = two.root, two.root / "programs/us/small/fy-2026.yaml"
    spec = yaml.safe_load(file.read_text())
    build = found(root, "small")
    spec["scope"]["federal"].pop()
    if known == "another root":
        root = tmp_path / "elsewhere" / root.name
        shutil.copytree(two.root, root)
        file = root / build.spec_path
    elif known == "another path":
        file = tmp_path / "spec.yaml"
        build = dataclasses.replace(build, spec_path=file)
    else:
        values = [getattr(build, field.name) for field in dataclasses.fields(build)]
        build = builder.SpecBuild(*values[:6])
    file.write_text(yaml.safe_dump(spec, sort_keys=False))
    files = tmp_path / "a.yaml", tmp_path / "a.json"
    state = importlib.import_module("axiom_compose").load_corpus_from_roots([root])
    builder.build_program(root, build, *files, state, two.engine)
    imports = yaml.safe_load(files[0].read_text())["imports"]
    assert imports == [f"us:{path}" for path in spec["scope"]["federal"]]


def test_the_ordinary_composer_gets_no_assembled_program(two, tmp_path: Path) -> None:
    out = tmp_path / "a.yaml"
    builder.compose_spec(two.root, found(two.root, "single"), out, None)
    out.unlink()
    assemble(two.root, "us/single")
    with pytest.raises(RuntimeError, match="is an assembled program"):
        builder.compose_spec(two.root, found(two.root, "single"), out, None)
    assert not out.exists()


def test_no_caller_brings_a_composer_of_its_own() -> None:
    assert "composer" not in inspect.signature(builder.build_program).parameters


def test_the_second_pin_is_read_once_also_if_it_is_no_good(
    two, tmp_path: Path, monkeypatch, capfd
) -> None:
    for program in ("us/small", "us/single"):
        assemble(two.root, program)
    pin(two.root, "0" * 40)

    def try_and_repair(*rest, run=builder.assembled_composer):
        try:
            return run(*rest)
        finally:
            pin(two.root, two.ref)

    monkeypatch.setattr(builder, "assembled_composer", try_and_repair)
    assert run_build(two.root, tmp_path / "dist", two.engine) == 1
    assert capfd.readouterr().err.count("has no axiom-compose at " + "0" * 40) >= 2
    assert not list((tmp_path / "dist").glob("*.compiled.json"))


def test_a_pin_never_gets_the_files_of_an_earlier_one(two, tmp_path: Path) -> None:
    assemble(two.root, "us/single")
    out = tmp_path / "out"
    out.mkdir()

    def build() -> bytes:
        files = out / "us-single.rulespec.yaml", out / "us-single.compiled.json"
        builder.build_program(two.root, found(two.root, "single"), *files, None, two.engine)
        return files[0].read_bytes()

    assert b"composed_from: rulespec-us" in build()
    _a_commit_without_the_composer(two, None)
    with pytest.raises(RuntimeError, match="axiom_compose"):
        build()


def test_the_joined_program_is_composed_from_the_joined_modules(
    two, tmp_path: Path, monkeypatch
) -> None:
    assemble(two.root, "us/small")
    roots = []
    monkeypatch.setattr(
        builder, "compose_assembled",
        lambda root, *rest, run=builder.compose_assembled: roots.append(root) or run(root, *rest),
    )
    assert run_build(two.root, tmp_path / "dist", two.engine) == 0
    [root] = roots
    assert root != two.root and root.parent.name == "us-small.joined"


def test_a_released_assembled_program_is_rebuilt(two, tmp_path: Path) -> None:
    assemble(two.root, "us/small")
    commit(two.root)
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 0
    ran = rebuild(two.root, dist, "us-small", two.engine)
    assert ran.returncode == 0, ran.stderr
    for change in ({"version": "3.0"}, {"version": "2.0", "ref": "0" * 40}):
        edit_manifest(dist, lambda _, entry, change=change: entry["composer"].update(change))
        assert_refused(rebuild(two.root, dist, "us-small", two.engine), "provenance in ['composer']")


def test_without_an_assembled_program_nobody_needs_the_second_composer(
    two, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv(CHECKOUT)
    (two.root / ".axiom/workflow-toolchain.toml").unlink()
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 0
    for program in ("us-small", "us-single"):
        assert composed(dist, program) == composed(two.before, program)


def found(root: Path, program: str) -> builder.SpecBuild:
    [build] = [build for build in builder.discover_specs(root) if build.program_id == program]
    return build


def test_an_assembled_file_is_known_with_a_byte_order_mark_and_a_whole_path(two) -> None:
    assemble(two.root, "us/single")
    file = two.root / "programs/us/single/fy-2026.yaml"
    file.write_text("\ufeff" + file.read_text(), encoding="utf-8")
    build = found(two.root, "single")
    for path in (build.spec_path, file):
        assert builder.is_assembled(two.root, dataclasses.replace(build, spec_path=path))


@pytest.mark.parametrize("assembled", [True, False])
@pytest.mark.parametrize(
    "path", ["us/small/../single/fy-2026.yaml", "us/jump/../single/fy-2026.yaml", "us/jump/fy-2026.yaml"]
)
def test_no_program_file_is_built_through_a_link(two, tmp_path: Path, path: str, assembled: bool) -> None:
    if assembled:
        assemble(two.root, "us/single")
    (two.root / "programs/us/jump").symlink_to(two.root / "programs/us/single")
    build = dataclasses.replace(found(two.root, "single"), spec_path=Path("programs", path))
    with pytest.raises(RuntimeError, match="isn't a file of its own"):
        builder.build_program(two.root, build, tmp_path / "a.yaml", tmp_path / "a.json", None, two.engine)
    assert not list(tmp_path.glob("a.*"))


def _no_checkout(two, patch) -> None:
    patch.delenv(CHECKOUT)


def _another_commit(two, patch) -> None:
    pin(two.root, "0" * 40)


def _a_commit_without_the_composer(two, patch) -> None:
    (two.checkout / "src/axiom_compose").rename(two.checkout / "src/another")
    commit(two.checkout)
    pin(two.root, builder.git_output(two.checkout, "rev-parse", "HEAD"))


def _a_folder_of_a_commit(two, patch) -> None:
    pin(two.root, builder.git_output(two.checkout, "rev-parse", "HEAD^{tree}"))


def _no_pin(two, patch) -> None:
    (two.root / ".axiom/workflow-toolchain.toml").write_text("[workflow_toolchain]\n")


def _a_short_pin(two, patch) -> None:
    pin(two.root, two.ref[:12])


def _not_the_first_line(two, patch) -> None:
    file = two.root / "programs/us/single/fy-2026.yaml"
    file.write_text("# A line before it.\n" + file.read_text())


def _no_line(two, patch) -> None:
    file = two.root / "programs/us/single/fy-2026.yaml"
    file.write_text(file.read_text().partition("\n")[2])


def _no_request(two, patch) -> None:
    (two.root / ".axiom/composer/us/single/fy-2026.slot-map.yaml").unlink()


def _no_request_and_a_byte_order_mark(two, patch) -> None:
    _no_request(two, patch)
    file = two.root / "programs/us/single/fy-2026.yaml"
    file.write_text("\ufeff" + file.read_text(), encoding="utf-8")


def _the_request_of_another_program(two, patch) -> None:
    request = two.root / ".axiom/composer/us/single/fy-2026.slot-map.yaml"
    request.unlink()
    other = two.root / ".axiom/composer/us/other/fy-2026.slot-map.yaml"
    other.parent.mkdir()
    other.write_text("asks: for another program\n")
    request.symlink_to(other)


def _a_module_is_missing(two, patch) -> None:
    file = two.root / "programs/us/single/fy-2026.yaml"
    file.write_text(file.read_text().replace("statutes/1", "statutes/2"))


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_no_checkout, f"needs {CHECKOUT}, a clone of axiom-compose with"),
        (_another_commit, "has no axiom-compose at " + "0" * 40),
        (_a_commit_without_the_composer, "axiom_compose"),
        (_a_folder_of_a_commit, f"{PIN} names a tree and not a commit"),
        (_no_pin, f"needs a full commit in {PIN}"),
        (_a_short_pin, f"needs a full commit in {PIN}"),
        (_not_the_first_line, "the file is assembled isn't its first one"),
        (_no_line, "asks for this program, and the file isn't an assembled one"),
        (_no_request, "says that it is assembled, and its request isn't in"),
        (_no_request_and_a_byte_order_mark, "says that it is assembled, and its request isn't in"),
        (_the_request_of_another_program, "isn't a file of its own"),
        (_a_module_is_missing, "no module for ['us:statutes/2']"),
    ],
)
def test_an_assembled_program_is_never_built_another_way(
    two, tmp_path: Path, monkeypatch, capfd, change, said: str
) -> None:
    assemble(two.root, "us/single")
    change(two, monkeypatch)
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 1
    assert "FAIL programs/us/single/fy-2026.yaml: " in (err := capfd.readouterr().err)
    assert said in err
    # The other program is built as ever.
    assert [path.name for path in dist.glob("*.compiled.json")] == ["us-small.compiled.json"]


def test_the_workflow_gives_the_build_the_pinned_composer() -> None:
    table = tomllib.loads((ROOT / ".axiom/workflow-toolchain.toml").read_text())["workflow_toolchain"]
    assert re.fullmatch(r"[0-9a-f]{40}", table[PIN])
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert ".axiom/composer/**" in workflow[True]["pull_request"]["paths"]  # YAML 1.1 reads "on" so.
    steps = workflow["jobs"]["build"]["steps"]
    names = [step.get("name") for step in steps]
    fetch = steps[names.index("Fetch the composer of assembled programs")]
    assert fetch["env"] == {"COMPOSER_REF": f"${{{{ steps.toolchain.outputs.{PIN} }}}}"}
    assert f'echo "{CHECKOUT}=$checkout" >> "$GITHUB_ENV"' in fetch["run"]
    # Every other program is compiled without it; the contracts need it.
    assert fetch["continue-on-error"] is True
    assert names.index(fetch["name"]) < names.index("Compile all program specs")


def test_the_real_composer_keeps_the_last_day(tmp_path: Path, engine: str) -> None:  # noqa: F811
    if not os.environ.get(CHECKOUT):
        assert not REQUIRE_EXECUTABLE, f"{CHECKOUT} isn't set"
        pytest.skip(f"{CHECKOUT} isn't set")
    root = two_programs(tmp_path)
    shutil.copyfile(ROOT / ".axiom/workflow-toolchain.toml", root / ".axiom/workflow-toolchain.toml")
    file = root / "programs/us/single/fy-2026.yaml"
    spec = yaml.safe_load(file.read_text())
    ends = {
        "pattern": "derived_formula", "name": "answer", "entity": "Household", "dtype": "Money",
        "period": "Month", "unit": "USD", "source": "a test", "formula": "benefit",
        "effective_from": "2025-10-01", "effective_to": "2026-09-30",
    }
    file.write_text(yaml.safe_dump({**spec, "transformations": [ends]}, sort_keys=False))
    assemble(root, "us/single")
    commit(root)
    assert run_build(root, tmp_path / "dist", engine) == 0
    program = json.loads((tmp_path / "dist/us-single.compiled.json").read_text())["program"]
    [answer] = [rule for rule in program["derived"] if rule["name"] == "answer"]
    [version] = answer["versions"]
    assert (version["effective_from"], version["effective_to"]) == ("2025-10-01", "2026-09-30")
