"""The PolicyEngine runtime pin matches the shape axiom-encode admits.

axiom-encode (`harness/policyengine_runtime.py`) reads
`.axiom/policyengine-runtime.toml` from this checkout's HEAD and refuses any
other shape: exactly one `[policyengine_runtime]` table holding exactly
`schema` and `git_commit`, the schema string below, and one lowercase
40-character commit. Checking the same rules here keeps a hand edit or a bump
pull request from landing a pin that every oracle run would refuse.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / ".axiom" / "policyengine-runtime.toml"
SCHEMA = "axiom-policyengine-runtime-pin/v1"
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_PIN_BYTES = 16 * 1024


def pin_problems(raw: bytes) -> list[str]:
    """Every reason axiom-encode's admission would refuse these pin bytes."""

    if len(raw) > MAX_PIN_BYTES:
        return ["pin is larger than 16 KiB"]
    try:
        payload = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError) as exc:
        return [f"pin is not UTF-8 TOML: {exc}"]
    if set(payload) != {"policyengine_runtime"} or not isinstance(
        payload["policyengine_runtime"], dict
    ):
        return ["pin must hold exactly one [policyengine_runtime] table"]
    table = payload["policyengine_runtime"]
    problems = []
    if set(table) != {"schema", "git_commit"}:
        problems.append(
            "[policyengine_runtime] must hold exactly git_commit and schema"
        )
    if table.get("schema") != SCHEMA:
        problems.append(f"schema must be {SCHEMA!r}")
    commit = table.get("git_commit")
    if not isinstance(commit, str) or COMMIT_RE.fullmatch(commit) is None:
        problems.append("git_commit must be one lowercase 40-character SHA")
    return problems


def test_pin_exists_as_a_regular_file():
    assert PIN.is_file() and not PIN.is_symlink()


def test_pin_has_the_admitted_shape():
    assert pin_problems(PIN.read_bytes()) == []


def test_pin_names_the_version_it_pins():
    # The bump workflow rewrites the comment with the commit; a reader must not
    # have to resolve the SHA to know which release is pinned.
    text = PIN.read_text()
    assert re.search(r"version\s+is\s+\d+\.\d+\.\d+", text.replace("#", " ")), text


GOOD = (
    b'[policyengine_runtime]\nschema = "axiom-policyengine-runtime-pin/v1"\n'
    b'git_commit = "03154525834ea85174808d4b1eb0ecbf30ceb626"\n'
)


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        (GOOD.replace(b"0315", b"0315" + b"0"), "40-character"),
        (GOOD.replace(b"03154525", b"0315452G"), "40-character"),
        (GOOD.replace(b"03154525834ea", b"03154525834EA"), "40-character"),
        (GOOD.replace(b"/v1", b"/v2"), "schema must be"),
        (GOOD + b'repository = "x"\n', "exactly git_commit and schema"),
        (GOOD + b"[extra]\n", "exactly one [policyengine_runtime] table"),
        (GOOD.replace(b"[policyengine_runtime]", b"[runtime]"), "exactly one"),
        (b"\xff", "not UTF-8 TOML"),
        (b"#" * (MAX_PIN_BYTES + 1), "larger than 16 KiB"),
    ],
)
def test_refuses_what_admission_refuses(raw, fragment):
    assert any(fragment in problem for problem in pin_problems(raw)), pin_problems(raw)


def test_accepts_the_minimal_admitted_pin():
    assert pin_problems(GOOD) == []
