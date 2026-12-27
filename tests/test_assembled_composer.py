"""An assembled program is composed by its own composer, and every other one isn't.

The composer that the build imports and the one of assembled programs are stand-ins
here, and so is the engine. The last test uses the real ones; without them it skips,
unless ``AXIOM_REQUIRE_WIRING_EXECUTABLE=1`` (the program-artifacts workflow).
"""

from __future__ import annotations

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
    """A corpus with two programs, and a checkout of the composer for assembled ones."""
    checkout = tmp_path / "assembled-composer"
    package = checkout / "src/axiom_compose"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "cli.py").write_text(STAND_IN_COMPOSER)
    commit(checkout)
    ref = builder.git_output(checkout, "rev-parse", "HEAD")
    monkeypatch.setenv(CHECKOUT, str(checkout))
    root = two_programs(tmp_path)
    pin(root, ref)
    return SimpleNamespace(
        root=root, checkout=checkout, ref=ref, engine=stand_in.engine, before=stand_in.release
    )


def composed(release: Path, program: str) -> dict:
    return yaml.safe_load((release / f"{program}.rulespec.yaml").read_text())


# us/small lists two years, so its modules come from the joined copy.
@pytest.mark.parametrize(("assembled", "other"), [("single", "small"), ("small", "single")])
def test_only_the_assembled_program_gets_its_own_composer(
    two, tmp_path: Path, assembled: str, other: str
) -> None:
    assemble(two.root, f"us/{assembled}")
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 0
    assert composed(dist, f"us-{assembled}")["composed_from"] == "rulespec-us"
    assert composed(dist, f"us-{other}") == composed(two.before, f"us-{other}")

    entry = entry_of(dist, f"us-{assembled}")
    text = json.loads((dist / entry["artifact"]).read_text())
    assert entry["composer_ref"] == text["metadata"]["provenance"]["composer_ref"] == two.ref
    text = json.loads((dist / f"us-{other}.compiled.json").read_text())
    assert "composer_ref" not in entry_of(dist, f"us-{other}")
    assert "composer_ref" not in text["metadata"]["provenance"]

    assert (dist / "us-small.joined.tar").read_bytes() == (two.before / "us-small.joined.tar").read_bytes()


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
    edit_manifest(dist, lambda _, entry: entry.update(composer_ref="0" * 40))
    assert_refused(
        rebuild(two.root, dist, "us-small", two.engine), "provenance in ['composer_ref']"
    )


def test_without_an_assembled_program_nobody_needs_the_second_composer(
    two, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv(CHECKOUT)
    (two.root / ".axiom/workflow-toolchain.toml").unlink()
    dist = tmp_path / "dist"
    assert run_build(two.root, dist, two.engine) == 0
    for program in ("us-small", "us-single"):
        name = f"{program}.rulespec.yaml"
        assert (dist / name).read_bytes() == (two.before / name).read_bytes()


def _no_checkout(two, patch) -> None:
    patch.delenv(CHECKOUT)


def _another_commit(two, patch) -> None:
    pin(two.root, "0" * 40)


def _a_changed_checkout(two, patch) -> None:
    (two.checkout / "src/axiom_compose/more.py").write_text("")


def _no_pin(two, patch) -> None:
    (two.root / ".axiom/workflow-toolchain.toml").write_text("[workflow_toolchain]\n")


def _a_short_pin(two, patch) -> None:
    pin(two.root, two.ref[:12])


def _no_first_line(two, patch) -> None:
    file = two.root / "programs/us/single/fy-2026.yaml"
    file.write_text("# A line before it.\n" + file.read_text())


def _no_request(two, patch) -> None:
    (two.root / ".axiom/composer/us/single/fy-2026.slot-map.yaml").unlink()


def _a_module_is_missing(two, patch) -> None:
    file = two.root / "programs/us/single/fy-2026.yaml"
    file.write_text(file.read_text().replace("statutes/1", "statutes/2"))


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_no_checkout, f"needs {CHECKOUT}, a checkout of axiom-compose at"),
        (_another_commit, "isn't a clean checkout at " + "0" * 40),
        (_a_changed_checkout, "isn't a clean checkout at"),
        (_no_pin, f"needs a full commit in {PIN}"),
        (_a_short_pin, f"needs a full commit in {PIN}"),
        (_no_first_line, "asks for this program, and the file isn't an assembled one"),
        (_no_request, "says that it is assembled, and fy-2026.slot-map.yaml isn't in"),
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
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["build"]["steps"]
    names = [step.get("name") for step in steps]
    fetch = steps[names.index("Fetch the composer of assembled programs")]
    assert fetch["env"] == {"COMPOSER_REF": f"${{{{ steps.toolchain.outputs.{PIN} }}}}"}
    assert f'echo "{CHECKOUT}=$checkout" >> "$GITHUB_ENV"' in fetch["run"]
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
        "pattern": "sum_terms", "name": "answer", "entity": "Household", "period": "Month",
        "unit": "USD", "source": "a test", "terms": ["benefit"],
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
