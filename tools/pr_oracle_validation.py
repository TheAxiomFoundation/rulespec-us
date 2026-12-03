"""Run a bounded, report-only comparison on a RuleSpec pull request."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SUITE = "us-snap-abawd-grid"
PE_US_VERSION = "2.165.5"
PE_CORE_VERSION = "3.42.0"
SPM_CALCULATOR_VERSION = "1.1.0"
# Module, direct import, and the fixture that supplies inputs to this suite.
SUITE_PATHS = {
    "us/regulations/7-cfr/273/7.yaml",
    "us/regulations/7-cfr/273/24.yaml",
    "us/regulations/7-cfr/273/24.test.yaml",
}
WORKFLOW_PATHS = {
    ".github/workflows/pr-oracle-validation.yml",
    "tools/pr_oracle_validation.py",
}


def git(repo: Path, *command: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *command], text=True
    ).strip()


def plan(repo: Path, target: str, candidate: str) -> dict:
    for revision in (target, candidate):
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("PR revisions must be full commit SHAs")
        if git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}") != revision:
            raise ValueError(f"{revision} did not resolve to the requested commit")
    base = git(repo, "merge-base", target, candidate)
    changed = set(
        git(repo, "diff", "--no-renames", "--name-only", "-z", base, candidate).split(
            "\0"
        )
    )
    changed.discard("")
    relevant = sorted(changed & (SUITE_PATHS | WORKFLOW_PATHS))
    return {
        "schema_version": 1,
        "target": target,
        "base": base,
        "candidate": candidate,
        "suite": SUITE if relevant else None,
        "selected_paths": relevant,
        "other_changed_paths": sorted(changed - set(relevant)),
    }


def compare_reports(base: dict, candidate: dict) -> dict:
    """Only score paired observations made with the same facts and oracle."""
    if base["engines"] != candidate["engines"]:
        raise ValueError("Oracle versions changed between the two runs")
    results = []
    indexed = []
    for report in (base, candidate):
        cases = report["cases"]
        rows = {(case["concept"], case["case_id"]): case for case in cases}
        if not rows or len(rows) != len(cases):
            raise ValueError("Each run must report nonempty, unique case/output pairs")
        indexed.append(rows)

    before, after = indexed
    missing = sorted(before.keys() - after.keys())
    added = sorted(after.keys() - before.keys())
    inputs_changed = []
    for key in sorted(before.keys() & after.keys()):
        left, right = before[key], after[key]
        if (left["period"], left["inputs"]) != (right["period"], right["inputs"]):
            inputs_changed.append(key)
            continue
        if left["policyengine"] != right["policyengine"]:
            raise ValueError(
                f"Oracle returned different values for the same facts: {key}"
            )
        results.append(
            {
                "concept": key[0],
                "case_id": key[1],
                "base_matched": left["matched"],
                "candidate_matched": right["matched"],
            }
        )
    regressed = sum(
        row["base_matched"] and not row["candidate_matched"] for row in results
    )
    improved = sum(
        not row["base_matched"] and row["candidate_matched"] for row in results
    )
    if missing or added or inputs_changed:
        status = "coverage_changed"
    elif regressed:
        status = "regressed"
    elif improved:
        status = "improved"
    else:
        status = "unchanged"
    return {
        "status": status,
        "paired": len(results),
        "base_matches": sum(row["base_matched"] for row in results),
        "candidate_matches": sum(row["candidate_matched"] for row in results),
        "new_disagreements": regressed,
        "resolved_disagreements": improved,
        "missing_pairs": missing,
        "added_pairs": added,
        "changed_inputs": inputs_changed,
        "observations": results,
    }


def run(args: argparse.Namespace, selection: dict) -> dict:
    # The pinned harness owns the mapping and simulations. This PR check
    # supplies a standalone oracle stack and evaluates both revisions with it.
    sys.path.insert(0, str(args.oracles))
    from axiom_oracles.engine_identity import engine_receipt
    from axiom_oracles.pinned_artifacts import PinnedArtifact, fetch

    report = dict(selection)
    report["axiom_oracles_commit"] = git(args.oracles, "rev-parse", "HEAD")
    receipt = engine_receipt(args.engine)
    if receipt["commit"] != args.engine_commit:
        raise ValueError("Engine receipt does not match the comparison engine pin")
    report["engine_commit"] = receipt["commit"]
    report["engine_binary_sha256"] = receipt["binary_sha256"]
    wheel = PinnedArtifact(
        name="policyengine-us",
        version=PE_US_VERSION,
        url=(
            "https://files.pythonhosted.org/packages/5c/29/"
            "ee4b6ab733e34a1d98342408e381d8c2df9a5e6431c10d3c045af1896dc3/"
            f"policyengine_us-{PE_US_VERSION}-py3-none-any.whl"
        ),
        sha256="e71f6242d5ebfe2a95a26f1b45d7872e085207540e24016bb492af35f5d80ac3",
        found_in="PyPI",
    )
    wheel_path = fetch(wheel)
    report["policyengine_us_wheel_sha256"] = wheel.sha256
    pins = [
        f"policyengine-us @ {wheel_path.resolve().as_uri()}",
        f"policyengine-core=={PE_CORE_VERSION}",
        f"spm-calculator=={SPM_CALCULATOR_VERSION}",
        "pyyaml==6.0.3",
    ]
    generator = args.oracles / "scripts" / "generate_snap_abawd_boundary.py"

    with tempfile.TemporaryDirectory(prefix="rulespec-pr-oracle-") as scratch:
        workspace = Path(scratch)
        venv = workspace / "oracle-venv"
        python = venv / "bin" / "python"
        subprocess.run(
            ["uv", "--no-config", "venv", "--python", "3.13", str(venv)],
            check=True,
        )
        subprocess.run(
            ["uv", "--no-config", "pip", "install", "--python", str(python), *pins],
            check=True,
        )
        reports = {}
        for side in ("base", "candidate"):
            root = workspace / side / "rulespec-us"
            root.parent.mkdir()
            # A scratch clone avoids worktree registrations in the caller's repo.
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--quiet",
                    "--shared",
                    "--no-checkout",
                    str(args.rulespec),
                    str(root),
                ],
                check=True,
            )
            # The compiler checks the canonical repository identity. The
            # objects above came from the workflow's rulespec-us checkout.
            git(
                root,
                "remote",
                "set-url",
                "origin",
                "https://github.com/TheAxiomFoundation/rulespec-us.git",
            )
            git(root, "checkout", "--quiet", "--detach", selection[side])
            if git(root, "rev-parse", "HEAD") != selection[side]:
                raise ValueError(f"{side} did not check out {selection[side]}")
            output = args.output / f"{side}.json"
            subprocess.run(
                [
                    str(python),
                    "-I",
                    str(generator),
                    "--rulespec-root",
                    str(root),
                    "--axiom-engine",
                    str(args.engine),
                    "--output",
                    str(output),
                    "--compare-work-requirements",
                    "--standalone-policyengine-us",
                    PE_US_VERSION,
                    PE_CORE_VERSION,
                    SPM_CALCULATOR_VERSION,
                ],
                check=True,
                cwd=args.oracles,
            )
            reports[side] = json.loads(output.read_text())
        report["oracle_versions"] = reports["candidate"]["engines"]["versions"]
        report.update(compare_reports(reports["base"], reports["candidate"]))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rulespec", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--oracles", type=Path)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--engine-commit")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    args.rulespec = args.rulespec.resolve()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    selection = plan(args.rulespec, args.target, args.candidate)
    if args.plan:
        selected = "true" if selection["suite"] else "false"
        if github_output := os.environ.get("GITHUB_OUTPUT"):
            with open(github_output, "a") as handle:
                handle.write(f"selected={selected}\n")
        summary = {
            **selection,
            "status": "selected" if selection["suite"] else "not_compared",
        }
    elif selection["suite"]:
        if not (args.oracles and args.engine and args.engine_commit):
            parser.error(
                "selected comparisons require --oracles, --engine and --engine-commit"
            )
        args.oracles = args.oracles.resolve()
        args.engine = args.engine.resolve()
        try:
            summary = run(args, selection)
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            subprocess.SubprocessError,
        ) as exc:
            summary = {**selection, "status": "execution_error"}
            summary["error"] = str(exc)
            print(f"Oracle execution failed: {exc}", file=sys.stderr)
    else:
        summary = {**selection, "status": "not_compared"}
    (args.output / "pr-oracle-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n"
    )

    line = f"Live oracle validation: {summary['status']}"
    if summary["status"] == "not_compared":
        line += ". No live suite is registered for the changed paths."
    if "paired" in summary:
        line += (
            f". Base {summary['base_matches']}/{summary['paired']} match, "
            f"candidate {summary['candidate_matches']}/{summary['paired']} match. "
            f"{summary['new_disagreements']} new disagreements, "
            f"{summary['resolved_disagreements']} resolved disagreements."
        )
    print(line)
    if (step_summary := os.environ.get("GITHUB_STEP_SUMMARY")) and summary[
        "status"
    ] != "selected":
        with open(step_summary, "a") as handle:
            handle.write(f"## RuleSpec oracle validation\n\n{line}\n\n")
            handle.write(
                f"Base: `{selection['base']}` · Candidate: `{selection['candidate']}`\n"
            )
    return 1 if summary["status"] == "execution_error" else 0


if __name__ == "__main__":
    sys.exit(main())
