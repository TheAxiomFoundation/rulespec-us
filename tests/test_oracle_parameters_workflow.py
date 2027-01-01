"""The report-only PolicyEngine parameter comparison: its pin file and its workflow.

`.axiom/oracle-findings.toml` names the axiom-mappings commit whose findings
explain differences (read by axiom-encode `oracle_findings.findings_pin_at`,
which reads the top-level `axiom_mappings_commit`) and the axiom-encode commit
the workflow runs. `.github/workflows/oracle-parameters.yml` must stay
read-only, secret-free and report-only.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / ".axiom" / "oracle-findings.toml"
WORKFLOW = ROOT / ".github" / "workflows" / "oracle-parameters.yml"
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


def test_pin_names_two_full_commits_at_the_top_level():
    payload = tomllib.loads(PIN.read_text())
    assert set(payload) == {"axiom_mappings_commit", "axiom_encode_commit"}
    for key, value in payload.items():
        assert isinstance(value, str) and COMMIT_RE.fullmatch(value), key


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def test_workflow_is_read_only_and_uses_no_secret():
    text = WORKFLOW.read_text()
    doc = _workflow()
    assert doc["permissions"] == {"contents": "read"}
    assert "permissions" not in doc["jobs"]["compare"]
    assert "secrets." not in text and "secrets: inherit" not in text
    assert "pull_request_target" not in text
    for step in doc["jobs"]["compare"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False


def test_workflow_pins_every_action_to_a_commit():
    for step in _workflow()["jobs"]["compare"]["steps"]:
        uses = step.get("uses")
        if uses:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses), uses


def test_workflow_reads_both_pins_and_runs_the_report_module():
    text = WORKFLOW.read_text()
    assert ".axiom/oracle-findings.toml" in text
    assert ".axiom/policyengine-runtime.toml" in text
    assert "python -I -m axiom_encode.oracle_parameter_report" in text
    assert "--locked --no-dev" in text  # the encoder's lock file, no extras
    # The mode lives in axiom-encode (ORACLE_GATE_MODE); the workflow neither
    # sets it nor swallows the command's exit status.
    assert "ORACLE_GATE_MODE" not in text.replace(
        "ORACLE_GATE_MODE in axiom-encode", ""
    )
    assert "continue-on-error" not in text and "|| true" not in text


def test_workflow_is_not_a_validation_job():
    """Report mode: it is its own workflow, not part of `validate / validate`."""
    doc = _workflow()
    assert set(doc["jobs"]) == {"compare"}
    assert doc["jobs"]["compare"]["name"] == "oracle parameters (report)"
