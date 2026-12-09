"""Compare registered live oracle suites at a RuleSpec base and candidate."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import tomllib

TOOLCHAIN = ".axiom/workflow-toolchain.toml"
WORKFLOW_PATHS = {
    TOOLCHAIN,
    ".github/workflows/pr-oracle-validation.yml",
    "tools/pr_oracle_validation.py",
}
DISTRIBUTIONS = {
    "policyengine_us": "policyengine-us",
    "policyengine_core": "policyengine-core",
    "spm_calculator": "spm-calculator",
}


class PipelineError(RuntimeError):
    """A failed setup or comparison stage."""

    def __init__(self, stage: str, error: Exception):
        super().__init__(str(error))
        self.stage = stage


def git(repo: Path, *command: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *command], text=True
    ).strip()


def sha(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("Expected a full lowercase commit SHA")
    return value


def read_at(repo: Path, revision: str, path: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(repo), "show", f"{revision}:{path}"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except subprocess.CalledProcessError:
        return None


def suite_sources(
    repo: Path, revision: str, modules: list[str]
) -> tuple[set[str], bool]:
    """Follow module imports and include their companion fixtures."""
    import yaml

    paths: set[str] = set()
    legacy_citations = False
    pending = list(modules)
    while pending:
        path = pending.pop()
        if path in paths:
            continue
        paths.update((path, path.removesuffix(".yaml") + ".test.yaml"))
        source = read_at(repo, revision, path)
        if source is None:
            continue
        module = yaml.safe_load(source)
        source_verification = (module.get("module") or {}).get(
            "source_verification"
        ) or {}
        legacy_citations |= "corpus_citation_paths" in source_verification
        for reference in module.get("imports") or []:
            if not isinstance(reference, str) or ":" not in reference:
                raise ValueError(f"{path}: expected absolute RuleSpec import")
            pending.append(reference.split("#", 1)[0].replace(":", "/", 1) + ".yaml")
    return paths, legacy_citations


def plan(repo: Path, target: str, candidate: str, oracles: Path) -> dict:
    for revision in (target, candidate):
        if (
            git(repo, "rev-parse", "--verify", f"{sha(revision)}^{{commit}}")
            != revision
        ):
            raise ValueError(f"{revision} did not resolve to the requested commit")
    base = git(repo, "merge-base", target, candidate)
    changed = set(
        git(repo, "diff", "--no-renames", "--name-only", "-z", base, candidate).split(
            "\0"
        )
    ) - {""}
    toolchain = tomllib.loads(git(repo, "show", f"{target}:{TOOLCHAIN}"))[
        "workflow_toolchain"
    ]
    toolchain_engine = sha(toolchain["axiom_rules_engine_ref"])
    registry = tomllib.loads(
        (oracles / "comparisons/pr-oracle-suites.toml").read_text()
    )["suites"]
    affected = {
        row["suite"]: row
        for row in json.loads((oracles / "comparisons/affected_map.json").read_text())[
            "suites"
        ]
    }
    common = {
        "schema_version": 2,
        "target": target,
        "base": base,
        "candidate": candidate,
    }
    suites = {}
    for name, config in registry.items():
        scope = affected[config["affected_suite"]]
        if "TheAxiomFoundation/rulespec-us" not in scope["repos"]:
            continue
        previous, base_legacy = suite_sources(repo, base, config["modules"])
        current, candidate_legacy = suite_sources(repo, candidate, config["modules"])
        selected = sorted(changed & (previous | current | WORKFLOW_PATHS))
        if not selected:
            continue
        override = config.get("legacy_citation_engine")
        use_legacy = bool(override and base_legacy and candidate_legacy)
        suites[name] = {
            **common,
            "suite": name,
            "selected_paths": selected,
            "engine_commit": sha(override) if use_legacy else toolchain_engine,
            "toolchain_engine_commit": toolchain_engine,
            "engine_mode": "legacy_citation_compatibility"
            if use_legacy
            else "toolchain",
        }
    return {
        **common,
        "suites": suites,
        "status": "selected" if suites else "not_compared",
    }


def case_key(row: dict) -> tuple[str, str]:
    return row["concept"], row["case_id"]


def compare_reports(base: dict, candidate: dict) -> dict:
    """Score same-fact pairs and check regressions and coverage independently."""
    if base["engines"] != candidate["engines"]:
        raise ValueError("Oracle versions changed between the two runs")
    indexed = []
    for report in (base, candidate):
        cases = report["cases"]
        rows = {case_key(case): case for case in cases}
        if len(rows) != len(cases):
            raise ValueError("Each run must report unique case/output pairs")
        indexed.append(rows)
    before, after = indexed
    if not before:
        raise ValueError("Base report has no case/output pairs")

    reviewed = {
        case_key(row): row["disposition"]["id"]
        for row in candidate.get("mismatches", [])
        if row.get("disposition", {}).get("disposition")
        not in (None, "unexplained", "axiom_encoding_gap")
    }
    missing = sorted(before.keys() - after.keys())
    added = sorted(after.keys() - before.keys())
    inputs_changed = []
    observations = []
    new_disagreements = [key for key in added if not after[key]["matched"]]
    for key in sorted(before.keys() & after.keys()):
        left, right = before[key], after[key]
        if (left["period"], left["inputs"]) != (right["period"], right["inputs"]):
            inputs_changed.append(key)
            continue
        if left["policyengine"] != right["policyengine"]:
            raise ValueError(
                f"Oracle returned different values for the same facts: {key}"
            )
        if not right["matched"] and (
            left["matched"] or left.get("axiom") != right.get("axiom")
        ):
            new_disagreements.append(key)
        observations.append(
            {
                "concept": key[0],
                "case_id": key[1],
                "base_matched": left["matched"],
                "candidate_matched": right["matched"],
            }
        )

    unexplained = [key for key in new_disagreements if key not in reviewed]
    resolved = sum(
        not row["base_matched"] and row["candidate_matched"] for row in observations
    )
    blockers = [
        kind
        for kind, cases in (
            ("unexplained_regression", unexplained),
            ("missing_pairs", missing),
            ("changed_inputs", inputs_changed),
        )
        if cases
    ]
    if unexplained:
        status = "regressed"
    elif missing or added or inputs_changed:
        status = "coverage_changed"
    elif new_disagreements:
        status = "dispositioned"
    elif resolved:
        status = "improved"
    else:
        status = "unchanged"
    return {
        "status": status,
        "blockers": blockers,
        "paired": len(observations),
        "base_matches": sum(row["base_matched"] for row in observations),
        "candidate_matches": sum(row["candidate_matched"] for row in observations),
        "new_disagreements": len(new_disagreements),
        "unexplained_new_disagreements": [
            {"concept": concept, "case_id": case_id} for concept, case_id in unexplained
        ],
        "dispositioned_new_disagreements": [
            {
                "concept": concept,
                "case_id": case_id,
                "disposition": reviewed[(concept, case_id)],
            }
            for concept, case_id in new_disagreements
            if (concept, case_id) in reviewed
        ],
        "resolved_disagreements": resolved,
        "missing_pairs": missing,
        "added_pairs": added,
        "changed_inputs": inputs_changed,
        "observations": observations,
    }


def setup_runtime(
    oracles: Path, config: dict, workspace: Path
) -> tuple[Path, dict, str]:
    python = workspace / "oracle-venv/bin/python"
    lock = oracles / config["requirements"]
    versions = {
        pkg["name"]: pkg["version"]
        for pkg in tomllib.loads(lock.read_text())["packages"]
    }
    uv = ["uv", "--no-config"]
    subprocess.run(
        [*uv, "venv", "--python", config["python"], str(python.parent.parent)],
        check=True,
    )
    subprocess.run(
        [
            *uv,
            "pip",
            "sync",
            "--require-hashes",
            "--no-build",
            "--python",
            str(python),
            str(lock),
        ],
        check=True,
    )
    return python, versions, hashlib.sha256(lock.read_bytes()).hexdigest()


def run_side(
    args: argparse.Namespace,
    selection: dict,
    config: dict,
    workspace: Path,
    python: Path,
    versions: dict,
    side: str,
) -> dict:
    root = workspace / side / "rulespec-us"
    root.parent.mkdir()
    try:
        git(
            args.rulespec,
            "clone",
            "--quiet",
            "--shared",
            "--no-checkout",
            str(args.rulespec),
            str(root),
        )
        git(
            root,
            "remote",
            "set-url",
            "origin",
            "https://github.com/TheAxiomFoundation/rulespec-us.git",
        )
        git(root, "checkout", "--quiet", "--detach", selection[side])
        if git(root, "rev-parse", "HEAD") != selection[side]:
            raise ValueError(f"{side} checkout does not match the selected SHA")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise PipelineError("checkout", exc) from exc

    output = args.output / f"{side}.json"
    command = [
        str(python),
        "-I",
        str(args.oracles / config["generator"]),
        "--rulespec-root",
        str(root),
        "--axiom-engine",
        str(args.engine),
        "--output",
        str(output),
        *config.get("generator_args", []),
    ]
    if config.get("standalone_policyengine_us"):
        command.extend(
            (
                "--standalone-policyengine-us",
                *(versions[name] for name in DISTRIBUTIONS.values()),
            )
        )
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, cwd=args.oracles
        )
    except OSError as exc:
        raise PipelineError("launch", exc) from exc
    print(result.stdout, end="")
    if result.returncode:
        print(result.stderr, end="", file=sys.stderr)
        raise PipelineError(
            "suite_execution", RuntimeError(result.stderr.strip()[-3000:])
        )
    try:
        return json.loads(output.read_text())
    except (OSError, ValueError) as exc:
        raise PipelineError("suite_report", exc) from exc


def run(args: argparse.Namespace, selection: dict) -> dict:
    sys.path.insert(0, str(args.oracles))
    from axiom_oracles.comparison.dispositions import (
        apply_dispositions,
        load_dispositions,
    )
    from axiom_oracles.engine_identity import engine_receipt

    report = dict(selection)
    errors = (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError)
    with tempfile.TemporaryDirectory(prefix="rulespec-pr-oracle-") as scratch:
        workspace = Path(scratch)
        try:
            config = tomllib.loads(
                (args.oracles / "comparisons/pr-oracle-suites.toml").read_text()
            )["suites"][selection["suite"]]
            report["axiom_oracles_commit"] = git(args.oracles, "rev-parse", "HEAD")
            receipt = engine_receipt(args.engine)
            if receipt["commit"] != selection["engine_commit"]:
                raise ValueError(
                    "Engine receipt does not match the comparison engine selection"
                )
            report["engine_binary_sha256"] = receipt["binary_sha256"]
            python, versions, lock_hash = setup_runtime(args.oracles, config, workspace)
            report["oracle_lock_sha256"] = lock_hash
        except errors as exc:
            return {
                **report,
                "status": "infrastructure_error",
                "blockers": ["runtime_setup"],
                "error": str(exc),
            }

        reports = {}
        failed = []
        for side in ("base", "candidate"):
            try:
                reports[side] = run_side(
                    args, selection, config, workspace, python, versions, side
                )
            except PipelineError as exc:
                failed.append({"side": side, "stage": exc.stage, "error": str(exc)})
        if failed:
            if any(error["stage"] in {"checkout", "launch"} for error in failed):
                status = "infrastructure_error"
            elif len(failed) == 2:
                status = "both_sides_failed"
            else:
                status = f"{failed[0]['side']}_suite_failed"
            return {
                **report,
                "status": status,
                "blockers": ["suite_failed"],
                "failed_sides": failed,
            }

        try:
            if disposition_path := config.get("dispositions"):
                dispositions = load_dispositions(
                    args.oracles / disposition_path, repo_root=args.oracles
                )
                reports["candidate"] = apply_dispositions(
                    reports["candidate"],
                    dispositions,
                    dispositions_file=disposition_path,
                )
                (args.output / "candidate.json").write_text(
                    json.dumps(reports["candidate"], indent=2) + "\n"
                )
            report["oracle_versions"] = reports["candidate"]["engines"]["versions"]
            report.update(compare_reports(reports["base"], reports["candidate"]))
        except errors as exc:
            return {
                **report,
                "status": "comparison_error",
                "blockers": ["comparison_error"],
                "error": str(exc),
            }
    return report


def write_summary(output: Path, report: dict) -> None:
    (output / "pr-oracle-summary.json").write_text(json.dumps(report, indent=2) + "\n")
    lines = [f"Live oracle validation: {report['status']}"]
    if report["status"] == "not_compared":
        lines.append("No live suite is registered for the changed paths.")
    if "paired" in report:
        lines.append(
            f"Base {report['base_matches']}/{report['paired']} match, "
            f"candidate {report['candidate_matches']}/{report['paired']} match. "
            f"{report['new_disagreements']} new disagreements, "
            f"{report['resolved_disagreements']} resolved disagreements."
        )
    if blockers := report.get("blockers"):
        lines.append(f"Blocking findings: {', '.join(blockers)}.")
    for error in report.get("failed_sides", []):
        lines.append(
            f"{error['side']} failed in {error['stage']}. See the comparison artifact."
        )
    if report.get("engine_mode") == "legacy_citation_compatibility":
        lines.append(
            "Compared with the legacy citation engine. The workflow toolchain is incompatible with these sources."
        )
    print("\n".join(lines))
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step_summary, "a") as handle:
            handle.write(
                "## RuleSpec oracle validation\n\n" + "\n\n".join(lines) + "\n"
            )
            if report.get("suite"):
                handle.write(
                    f"\nBase: \x60{report['base']}\x60 · Candidate: \x60{report['candidate']}\x60\n"
                )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rulespec", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--oracles", type=Path, required=True)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--suite")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    args.rulespec = args.rulespec.resolve()
    args.oracles = args.oracles.resolve()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)

    selection = plan(args.rulespec, args.target, args.candidate, args.oracles)
    if args.plan:
        if github_output := os.environ.get("GITHUB_OUTPUT"):
            matrix = {
                "include": [
                    {"suite": name, "engine": suite["engine_commit"]}
                    for name, suite in selection["suites"].items()
                ]
            }
            with open(github_output, "a") as handle:
                handle.write(f"selected={str(bool(matrix['include'])).lower()}\n")
                handle.write(f"matrix={json.dumps(matrix, separators=(',', ':'))}\n")
        write_summary(args.output, selection)
        return 0

    if not args.engine or args.suite not in selection["suites"]:
        parser.error("--engine and a selected --suite are required")
    args.engine = args.engine.resolve()
    report = run(args, selection["suites"][args.suite])
    write_summary(args.output, report)
    return int(bool(report.get("blockers")))


if __name__ == "__main__":
    sys.exit(main())
