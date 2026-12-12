"""Exercise the real import closure without checking in compiled programs."""

import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import program_inputs as inventory  # noqa: E402


@pytest.fixture(scope="module")
def candidate():
    return inventory.source_candidate(ROOT)


def test_composed_bridge_is_a_separate_unexecuted_route(candidate):
    spec = candidate["composed_alternative"]
    assert spec["route"] == "composed" and spec["executed"] is False
    assert spec["sha256"] == inventory.digest((ROOT / spec["spec"]).read_bytes())
    assert spec["period"] == inventory.PERIOD
    assert "snap_eligible" in spec["acknowledged_incomplete"]
    assert "snap_benefit" in spec["outputs"] and "snap_allotment" not in spec["outputs"]
    assert spec["snap_benefit_when_true"] == "snap_monthly_allotment"


def test_transitive_substitution(tmp_path, monkeypatch, candidate):
    modules = candidate["modules"]
    parent = "us:statutes/7/2014/e/2"
    rate = parent + "/B"
    assert rate + "#snap_earned_income_deduction_rate" in modules[parent]["imports"]
    assert modules[rate]["test_sha256"]
    assert modules[inventory.ROOT]["records"]
    assert candidate["admission"] is None
    assert candidate["workflow_toolchain_sha256"] == inventory.digest(
        (ROOT / ".axiom/workflow-toolchain.toml").read_bytes()
    )

    saved = tmp_path / "inputs.json"
    inventory.record_or_verify("record", saved, candidate)
    inventory.record_or_verify("verify", saved, inventory.source_candidate(ROOT))
    with pytest.raises(FileExistsError):
        inventory.record_or_verify("record", saved, candidate)

    # Substitute another tracked module in memory, leaving the checkout untouched.
    read = Path.read_bytes
    path = ROOT / modules[rate]["path"]
    other = ROOT / modules[parent]["path"]
    monkeypatch.setattr(Path, "read_bytes", lambda p: read(other if p == path else p))
    changed = inventory.source_candidate(ROOT)
    assert changed["modules"][rate]["sha256"] != modules[rate]["sha256"]
    with pytest.raises(ValueError, match="inventory mismatch"):
        inventory.record_or_verify("verify", saved, changed)


def test_changed_waiver_even_with_updated_pin(tmp_path, monkeypatch, candidate):
    saved = tmp_path / "inputs.json"
    inventory.record_or_verify("record", saved, candidate)
    modules = candidate["modules"]
    target = "us:regulations/7-cfr/273/9"
    if target not in modules:
        target = inventory.ROOT
    ledger = ROOT / "known-validation-gaps.yaml"
    pins = ROOT / ".axiom/toolchain.toml"
    raw = ledger.read_bytes()
    waivers = yaml.safe_load(raw)
    # Also exercise an added waiver if the current one has since been retired.
    rows = waivers["validate_failures"] or {}
    waivers["validate_failures"] = rows
    active = rows.setdefault(modules[target]["path"], {}).setdefault("active", {})
    active["expires"] = "2099-01-02" if active.get("expires") == "2099-01-01" else "2099-01-01"
    changed = yaml.safe_dump(waivers).encode()
    replacements = {ledger: changed}
    read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: replacements[p] if p in replacements else read(p))
    with pytest.raises(ValueError, match="validation pin"):
        inventory.source_candidate(ROOT)
    replacements[pins] = read(pins).replace(inventory.digest(raw).encode(), inventory.digest(changed).encode())
    current = inventory.source_candidate(ROOT)
    assert current["modules"][target]["waiver_sha256"] != candidate["modules"][target]["waiver_sha256"]
    with pytest.raises(ValueError, match="inventory mismatch"):
        inventory.record_or_verify("verify", saved, current)


def test_contract_distinguishes_absent_default_and_rejects_wrapper():
    module = inventory.OUTPUT.partition("#")[0]
    slot = {"legal_id": module + "#input.value", "name": "value", "dtype": "bool"}
    contract = {
        "jurisdiction": "us-co", "program_id": "co-snap", "default_period": "2026-01",
        "outputs_by_name": {"snap_allotment": inventory.OUTPUT},
        "output_aliases": {"snap_benefit_amount": "snap_allotment"},
        "entities": [{"entity": "Household", "inputs": [slot]}],
    }
    before = inventory.input_contract(inventory.canonical(contract), {module})
    slot["default"] = False
    assert inventory.input_contract(inventory.canonical(contract), {module})["slots"] != before["slots"]
    with pytest.raises(ValueError, match="output mapping"):
        inventory.input_contract(inventory.canonical(dict(contract, default_period="2026-02")), {module})
    with pytest.raises(ValueError, match="invalid or repeated"):
        inventory.input_contract(inventory.canonical(contract), set())
    contract["output_aliases"]["snap_benefit_amount"] = "snap_benefit"
    with pytest.raises(ValueError, match="output mapping"):
        inventory.input_contract(inventory.canonical(contract), {module})


def test_reject_uncompiled_json_and_duplicate_keys():
    with pytest.raises(ValueError, match="compiled engine artifact"):
        inventory.direct_artifact(json.dumps({"name": "snap_allotment"}).encode())
    with pytest.raises(ValueError, match="duplicate key"):
        inventory.input_contract(b'{"entities": [], "entities": []}', set())


def test_supplied_files_bind_bytes_without_paths(tmp_path):
    assert not any(inventory.supplied_files(None, None, []).values())
    args = tmp_path / "options.json"
    args.write_bytes(b"[]")
    source = ROOT / "us/statutes/7/2014/e/2.yaml"
    files = inventory.supplied_files(None, args, [f"sample={source}"])
    assert files["generated_sha256"] == {"sample": inventory.digest(source.read_bytes())}
    args.write_bytes(b"[]\n")
    assert inventory.supplied_files(None, args, [])["options_sha256"] != files["options_sha256"]
    with pytest.raises(ValueError, match="unique"):
        inventory.supplied_files(None, args, [f"x={source}", f"x={source}"])
