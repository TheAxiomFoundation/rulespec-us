"""Propose a PolicyEngine runtime pin bump with its per-output oracle differences.

`.axiom/policyengine-runtime.toml` pins the PolicyEngine/policyengine-us commit
that axiom-encode admits for `--oracle policyengine`. This tool does the three
pure steps of a reviewed bump; the workflow
`.github/workflows/policyengine-runtime-bump.yml` runs them:

    resolve   print the candidate release as JSON: the newest PyPI release of
              policyengine-us, the "Update PolicyEngine US" commit whose
              pyproject.toml carries that version, and the policyengine-core
              version that commit's uv.lock pins (the runtime admits exactly
              that pair)
    pin       rewrite the pin file for a resolved candidate
    report    compare two oracle runs (current pin, candidate) and write the
              pull request body; exit 3 when the candidate must not be
              proposed (a setup or adapter error, or no comparable output, in
              either run)

An oracle run is the JSON `axiom-encode` writes for one runtime (schema
`ORACLE_RUN_SCHEMA`): the runtime identity and one record per compared output.
Every record whose PolicyEngine value or verdict differs between the two runs
is listed in the body. Nothing here adopts a value: a person reviews and
merges the pull request.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import tomllib
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

PIN_SCHEMA = "axiom-policyengine-runtime-pin/v1"
ORACLE_RUN_SCHEMA = "axiom-encode/policyengine-oracle-run/v1"
PE_REPO = "PolicyEngine/policyengine-us"
BUMP_MESSAGE = "Update PolicyEngine US"
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
BLOCKING_COVERAGE = ("setup_errors", "adapter_errors")
MAX_LISTED = 400

PIN_TEMPLATE = """\
# PolicyEngine runtime for axiom-encode oracle comparisons (`--oracle policyengine`).
# git_commit is the PolicyEngine/policyengine-us release commit whose pyproject.toml
# version is {version} (uv.lock: policyengine-core {core}). Bump it only through a
# reviewed pull request that carries the per-output oracle differences
# (tools/policyengine_runtime_bump.py).
[policyengine_runtime]
schema = "{schema}"
git_commit = "{commit}"
"""


class BumpError(ValueError):
    """A candidate cannot be resolved or proposed."""


# ---------------------------------------------------------------------------
# resolve


def pyproject_version(text: str) -> str:
    project = tomllib.loads(text).get("project") or {}
    version = project.get("version")
    if not isinstance(version, str) or VERSION_RE.fullmatch(version) is None:
        raise BumpError(f"pyproject.toml has no plain release version: {version!r}")
    return version


def locked_core_version(lock_text: str) -> str:
    packages = tomllib.loads(lock_text).get("package") or []
    versions = {
        item.get("version")
        for item in packages
        if isinstance(item, dict) and item.get("name") == "policyengine-core"
    }
    if len(versions) != 1:
        raise BumpError("uv.lock must pin exactly one policyengine-core version")
    return str(versions.pop())


def release_commit(
    commits: Sequence[Mapping[str, str]],
    version: str,
    read_pyproject: Callable[[str], str],
) -> str:
    """Return the bump commit whose pyproject.toml carries ``version``.

    ``commits`` are GitHub commit records (``sha``, ``message``) that touch
    pyproject.toml, newest first. Exactly one bump commit may carry the version.
    """

    found = []
    for commit in commits:
        sha = commit.get("sha", "")
        if not commit.get("message", "").startswith(BUMP_MESSAGE):
            continue
        if COMMIT_RE.fullmatch(sha) is None:
            raise BumpError(f"malformed commit SHA from GitHub: {sha!r}")
        if pyproject_version(read_pyproject(sha)) == version:
            found.append(sha)
    if len(found) != 1:
        raise BumpError(
            f"expected one {BUMP_MESSAGE!r} commit for {version}, found {len(found)}"
        )
    return found[0]


def _get(url: str, token: str | None) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "rulespec-us-bump"})
    if token and url.startswith("https://api.github.com/"):
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def resolve(token: str | None = None) -> dict[str, str]:
    pypi = json.loads(_get("https://pypi.org/pypi/policyengine-us/json", None))
    version = pypi["info"]["version"]
    if VERSION_RE.fullmatch(version) is None:
        raise BumpError(f"PyPI latest is not a plain release: {version!r}")
    raw = f"https://raw.githubusercontent.com/{PE_REPO}"
    listing = json.loads(
        _get(
            f"https://api.github.com/repos/{PE_REPO}/commits"
            "?path=pyproject.toml&per_page=100",
            token,
        )
    )
    commits = [
        {"sha": item["sha"], "message": item["commit"]["message"]} for item in listing
    ]
    commit = release_commit(
        commits,
        version,
        lambda sha: _get(f"{raw}/{sha}/pyproject.toml", None).decode("utf-8"),
    )
    core = locked_core_version(_get(f"{raw}/{commit}/uv.lock", None).decode("utf-8"))
    return {"policyengine_us": version, "git_commit": commit, "policyengine_core": core}


# ---------------------------------------------------------------------------
# pin


def read_pin(text: str) -> str:
    table = tomllib.loads(text).get("policyengine_runtime") or {}
    commit = table.get("git_commit")
    if table.get("schema") != PIN_SCHEMA or not isinstance(commit, str):
        raise BumpError("pin file does not have the admitted shape")
    if COMMIT_RE.fullmatch(commit) is None:
        raise BumpError("pin git_commit is not a lowercase 40-character SHA")
    return commit


def render_pin(candidate: Mapping[str, str]) -> str:
    commit = candidate["git_commit"]
    if COMMIT_RE.fullmatch(commit) is None:
        raise BumpError(f"candidate commit is malformed: {commit!r}")
    for key in ("policyengine_us", "policyengine_core"):
        if VERSION_RE.fullmatch(candidate[key]) is None:
            raise BumpError(f"candidate {key} is malformed: {candidate[key]!r}")
    return PIN_TEMPLATE.format(
        version=candidate["policyengine_us"],
        core=candidate["policyengine_core"],
        schema=PIN_SCHEMA,
        commit=commit,
    )


# ---------------------------------------------------------------------------
# report


def _key(record: Mapping[str, Any]) -> tuple[str, str, str]:
    return (str(record["legal_id"]), str(record["test"]), str(record["period"]))


def _load_run(payload: Mapping[str, Any], label: str) -> dict[tuple, dict]:
    if payload.get("schema") != ORACLE_RUN_SCHEMA:
        raise BumpError(f"{label} oracle run has schema {payload.get('schema')!r}")
    coverage = payload.get("coverage") or {}
    blocking = {name: coverage.get(name, 0) for name in BLOCKING_COVERAGE}
    if any(blocking.values()):
        raise BumpError(f"{label} oracle run has errors: {blocking}")
    if not coverage.get("comparable"):
        raise BumpError(f"{label} oracle run compared no output")
    records: dict[tuple, dict] = {}
    for record in payload.get("outputs") or []:
        key = _key(record)
        if key in records:
            raise BumpError(f"{label} oracle run repeats output {key}")
        records[key] = dict(record)
    return records


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isclose(float(left), float(right), rel_tol=0.0, abs_tol=1e-9)
    return left == right


def compare(current: Mapping[str, Any], candidate: Mapping[str, Any]) -> dict:
    """Return every output whose PolicyEngine value or verdict differs."""

    before = _load_run(current, "current")
    after = _load_run(candidate, "candidate")
    changed, added, removed = [], [], []
    for key in sorted(set(before) | set(after)):
        if key not in after:
            removed.append(before[key])
        elif key not in before:
            added.append(after[key])
        elif not _same(
            before[key].get("policyengine"), after[key].get("policyengine")
        ) or (before[key].get("verdict") != after[key].get("verdict")):
            changed.append({"before": before[key], "after": after[key]})
    return {
        "changed": changed,
        "added": added,
        "removed": removed,
        "compared": len(set(before) & set(after)),
        "verdicts": {
            label: _verdict_counts(records)
            for label, records in (("current", before), ("candidate", after))
        },
    }


def _verdict_counts(records: Mapping[tuple, Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for record in records.values():
        verdict = str(record.get("verdict"))
        counts[verdict] = counts.get(verdict, 0) + 1
    return dict(sorted(counts.items()))


def _cell(value: Any) -> str:
    return "—" if value is None else str(value).replace("|", "\\|")


def render_body(
    current: Mapping[str, Any], candidate: Mapping[str, Any], diff: Mapping[str, Any]
) -> str:
    cur = current.get("runtime") or {}
    new = candidate.get("runtime") or {}
    lines = [
        (
            f"Move the PolicyEngine runtime pin from policyengine-us "
            f"{cur.get('policyengine_us')} (`{cur.get('git_commit')}`) to "
            f"{new.get('policyengine_us')} (`{new.get('git_commit')}`), "
            f"policyengine-core {cur.get('policyengine_core')} -> "
            f"{new.get('policyengine_core')}."
        ),
        "",
        (
            "Both runtimes ran the axiom-encode PolicyEngine oracle on every "
            f"comparable output. {diff['compared']} outputs ran on both; "
            f"{len(diff['changed'])} changed value or verdict, "
            f"{len(diff['added'])} ran only on the candidate, "
            f"{len(diff['removed'])} only on the current pin."
        ),
        "",
        (
            f"Verdicts, current: {diff['verdicts']['current']}; "
            f"candidate: {diff['verdicts']['candidate']}."
        ),
        "",
        (
            "A changed PolicyEngine value is a reviewed decision, not a silent "
            "adoption: check each row before merging. Do not merge while a row "
            "moves from `match` to `mismatch` without an explanation in this "
            "pull request."
        ),
    ]
    rows = [
        (
            "changed",
            item["after"],
            item["before"].get("policyengine"),
            item["before"].get("verdict"),
        )
        for item in diff["changed"]
    ]
    rows += [("added", item, None, None) for item in diff["added"]]
    rows += [
        (
            "removed",
            {**item, "policyengine": None, "verdict": None},
            item.get("policyengine"),
            item.get("verdict"),
        )
        for item in diff["removed"]
    ]
    if rows:
        lines += [
            "",
            "| change | legal ID | test | period | RuleSpec | PE before | PE after | verdict before | verdict after |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for change, record, pe_before, verdict_before in rows[:MAX_LISTED]:
            lines.append(
                "| "
                + " | ".join(
                    _cell(value)
                    for value in (
                        change,
                        record.get("legal_id"),
                        record.get("test"),
                        record.get("period"),
                        record.get("expected"),
                        pe_before,
                        record.get("policyengine"),
                        verdict_before,
                        record.get("verdict"),
                    )
                )
                + " |"
            )
        if len(rows) > MAX_LISTED:
            lines.append(
                f"\n{len(rows) - MAX_LISTED} more rows are in the workflow "
                "artifact `policyengine-runtime-bump`."
            )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# command line


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    resolve_parser = sub.add_parser("resolve")
    resolve_parser.add_argument("--github-token", default=None)
    pin_parser = sub.add_parser("pin")
    pin_parser.add_argument("candidate", type=Path)
    pin_parser.add_argument("pin_file", type=Path)
    report_parser = sub.add_parser("report")
    report_parser.add_argument("current", type=Path)
    report_parser.add_argument("candidate", type=Path)
    report_parser.add_argument("--body", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "resolve":
            print(json.dumps(resolve(args.github_token), sort_keys=True))
        elif args.command == "pin":
            candidate = json.loads(args.candidate.read_text())
            read_pin(args.pin_file.read_text())
            args.pin_file.write_text(render_pin(candidate))
        else:
            current = json.loads(args.current.read_text())
            candidate = json.loads(args.candidate.read_text())
            diff = compare(current, candidate)
            args.body.write_text(render_body(current, candidate, diff))
    except BumpError as exc:
        print(f"policyengine-runtime-bump: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
