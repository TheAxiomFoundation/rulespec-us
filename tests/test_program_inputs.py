"""Exercise the real import closure without checking in compiled programs.

Rule modules, manifests and waivers change often, so expected values come from
the files themselves or from made-up fixtures.
"""

import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml
from test_encoding_manifests import resolve_applied_path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import program_inputs as inventory  # noqa: E402

# Each manifest directory, then the prefix its applied file paths carry.
LAYOUTS = {
    "{}/.axiom/encoding-manifests/": "",
    ".axiom/encoding-manifests/{}/": "{}/",
    ".axiom/encoding-manifests/": "",
}


@pytest.fixture(scope="module")
def candidate():
    return inventory.source_candidate(ROOT)


def synthetic_artifact():
    """Return a made-up artifact. It carries no compiled policy."""
    row = {"id": inventory.OUTPUT, "name": "snap_allotment", "entity": "Household",
           "period": "Month", "unit": "USD", "dtype": "decimal", "expr": {"kind": "synthetic"}}
    return {
        "artifact_format_version": 1, "engine_version": "synthetic",
        "program": {
            "derived": [row, {"id": inventory.ROOT + "#snap_eligible", "name": "snap_eligible"}],
            "parameters": [{"name": "synthetic_parameter"}], "relations": [],
        },
    }


def synthetic_contract():
    module = inventory.OUTPUT.partition("#")[0]
    slot = {"legal_id": module + "#input.value", "name": "value", "dtype": "bool"}
    return {
        "jurisdiction": "us-co", "program_id": "co-snap", "default_period": "2026-01",
        "outputs_by_name": {"snap_allotment": inventory.OUTPUT},
        "output_aliases": {"snap_benefit_amount": "snap_allotment"},
        "entities": [{"entity": "Household", "inputs": [slot]}],
    }


def test_composed_bridge_is_a_separate_unexecuted_route(candidate):
    spec = candidate["composed_alternative"]
    raw = (ROOT / spec["spec"]).read_bytes()
    source = yaml.safe_load(raw)
    assert spec["route"] == "composed" and spec["executed"] is False
    assert spec["sha256"] == inventory.digest(raw)
    for key in ("period", "outputs", "acknowledged_incomplete"):
        assert spec[key] == source.get(key)
    (bridge,) = [row for row in source["transformations"] if row["name"] == "snap_benefit"]
    assert spec["snap_benefit_when_true"] == bridge["when_true"]


def test_transitive_substitution(tmp_path, monkeypatch, candidate):
    modules = candidate["modules"]
    imports = {target: {ref.partition("#")[0] for ref in row["imports"]}
               for target, row in modules.items()}
    assert set().union(*imports.values()) | {inventory.ROOT} == modules.keys()
    others = modules.keys() - {inventory.ROOT}
    indirect = min(others - imports[inventory.ROOT] or others)
    for row in modules.values():
        companion = ROOT / row["test"]
        raw = (ROOT / row["path"]).read_bytes()
        assert row["sha256"] == inventory.digest(raw)
        assert row["imports"] == (yaml.safe_load(raw).get("imports") or [])
        assert row["test_sha256"] == (
            inventory.digest(companion.read_bytes()) if companion.exists() else None)
    assert candidate["admission"] is None
    assert candidate["workflow_toolchain_sha256"] == inventory.digest(
        (ROOT / ".axiom/workflow-toolchain.toml").read_bytes()
    )

    saved = tmp_path / "inputs.json"
    inventory.record_or_verify("record", saved, candidate)
    inventory.record_or_verify("verify", saved, inventory.source_candidate(ROOT))
    with pytest.raises(FileExistsError):
        inventory.record_or_verify("record", saved, candidate)

    # Change an indirect import in memory, leaving the checkout untouched.
    read = Path.read_bytes
    path = ROOT / modules[indirect]["path"]
    monkeypatch.setattr(Path, "read_bytes", lambda p: read(p) + (b"\n# changed\n" if p == path else b""))
    changed = inventory.source_candidate(ROOT)
    assert changed["modules"][indirect]["sha256"] != modules[indirect]["sha256"]
    with pytest.raises(ValueError, match="inventory mismatch"):
        inventory.record_or_verify("verify", saved, changed)


def test_waiver_digests_match_the_ledger(candidate):
    ledger = yaml.safe_load((ROOT / "known-validation-gaps.yaml").read_bytes())
    waivers = ledger["validate_failures"] or {}
    odd = [key for key in waivers if not re.fullmatch(r"[a-z]{2}(-[a-z0-9]+)*/.+(?<!\.test)\.yaml", key)]
    assert not odd, "the tool looks up waivers by module path"
    expected = {}
    for target in candidate["modules"]:
        row = waivers.get(target.replace(":", "/") + ".yaml")
        text = json.dumps(row, sort_keys=True, separators=(",", ":"),
                          default=lambda day: day.isoformat())
        expected[target] = None if row is None else hashlib.sha256(text.encode()).hexdigest()
    assert {key: row["waiver_sha256"] for key, row in candidate["modules"].items()} == expected


def test_waiver_dates_hash_as_iso_text():
    quoted = inventory.canonical({"expires": "2099-01-01"})
    assert inventory.canonical({"expires": date(2099, 1, 1)}, inventory.iso_date) == quoted
    with pytest.raises(TypeError, match="unsupported waiver value"):
        inventory.canonical({"expires": b"2099-01-01"}, inventory.iso_date)


@pytest.mark.parametrize("expiry", [str, date.fromisoformat], ids=["quoted", "unquoted"])
def test_changed_waiver_even_with_updated_pin(tmp_path, monkeypatch, candidate, expiry):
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
    active["expires"] = expiry("2099-01-02" if str(active.get("expires")) == "2099-01-01" else "2099-01-01")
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


@pytest.mark.parametrize("jurisdiction, count", [("us-co", 2), ("us", 3)])
def test_manifest_layouts_need_equal_hashes(tmp_path, jurisdiction, count):
    module, companion = f"{jurisdiction}/policies/x.yaml", f"{jurisdiction}/policies/x.test.yaml"
    for directory, stored in LAYOUTS.items():
        manifest = tmp_path / directory.format(jurisdiction) / "policies/x.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({"applied_files": [
            {"path": stored.format(jurisdiction) + "policies/x.yaml", "sha256": "module"},
            {"path": stored.format(jurisdiction) + "policies/x.test.yaml", "sha256": "test"},
        ]}))
    for module_hash, test_hash in [("module", "test"), ("changed", "test"), ("module", "changed")]:
        records = inventory.manifest_records(tmp_path, module, companion, module_hash, test_hash)
        assert len(records) == count
        for record in records.values():
            assert record["module_match"] is (module_hash == "module")
            assert record["test_match"] is (test_hash == "test")


def test_deletion_entries_match_nothing(tmp_path):
    manifest = tmp_path / ".axiom/encoding-manifests/us/policies/x.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"applied_files": [
        {"path": "us/policies/x.yaml", "deleted": True},
        {"path": "us/policies/x.test.yaml", "deleted": True},
    ]}))
    for test_hash in ("test", None):
        (record,) = inventory.manifest_records(
            tmp_path, "us/policies/x.yaml", "us/policies/x.test.yaml", "module", test_hash).values()
        assert record["module_match"] is False and record["test_match"] is False


def test_records_cover_every_manifest_and_agree_with_the_path_rule(candidate):
    assert any(row["records"] for row in candidate["modules"].values())
    for row in candidate["modules"].values():
        jurisdiction, local = row["path"].removesuffix(".yaml").split("/", 1)
        places = [directory.format(jurisdiction) + local + ".json" for directory in LAYOUTS
                  if "{}" in directory or jurisdiction == "us"]
        assert row["records"].keys() == {path for path in places if (ROOT / path).exists()}
        for path, record in row["records"].items():
            base = ROOT if path.startswith(".axiom/") else ROOT / path.split("/", 1)[0]
            applied = {resolve_applied_path(base, entry["path"]): entry.get("sha256")
                       for entry in json.loads((ROOT / path).read_bytes())["applied_files"]}
            assert record["module_match"] is (applied.get(ROOT / row["path"]) == row["sha256"])
            assert record["test_match"] is (
                row["test_sha256"] is not None
                and applied.get(ROOT / row["test"]) == row["test_sha256"])


def test_contract_distinguishes_absent_default_and_rejects_wrapper():
    contract = synthetic_contract()
    slot = contract["entities"][0]["inputs"][0]
    module = slot["legal_id"].partition("#")[0]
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


def test_direct_artifact_accepts_the_allotment_output():
    artifact = synthetic_artifact()
    raw = inventory.canonical(artifact)
    result = inventory.direct_artifact(raw)
    assert result["sha256"] == inventory.digest(raw)
    row = artifact["program"]["derived"][0]
    assert result["program"]["derived"][inventory.OUTPUT] == inventory.digest(inventory.canonical(row))


@pytest.mark.parametrize("change, message", [
    (lambda rows: rows[0].update(id=inventory.ROOT + "#snap_allotment"), "allotment output"),
    (lambda rows: rows.append(dict(rows[0], id="us:other#snap_allotment")), "allotment output"),
    (lambda rows: rows[0].update(dtype="integer"), "allotment output"),
    (lambda rows: rows[0].update(period="Year"), "allotment output"),
    (lambda rows: rows.pop(1), "missing Colorado eligibility"),
], ids=["output-id", "two-outputs", "dtype", "period", "no-eligibility"])
def test_direct_artifact_rejects(change, message):
    artifact = synthetic_artifact()
    change(artifact["program"]["derived"])
    with pytest.raises(ValueError, match=message):
        inventory.direct_artifact(inventory.canonical(artifact))


def test_main_records_then_rejects_changed_bytes(tmp_path, monkeypatch, capsys):
    saved, artifact, contract = (tmp_path / name for name in ("inputs", "artifact", "contract"))
    artifact.write_bytes(inventory.canonical(synthetic_artifact()))
    contract.write_bytes(inventory.canonical(synthetic_contract()))

    def run(action):
        monkeypatch.setattr(sys, "argv", ["program_inputs.py", action, str(saved), "--artifact",
                                          str(artifact), "--contract", str(contract)])
        inventory.main()

    run("record")
    run("verify")
    record = json.loads(saved.read_bytes())
    assert record["route"] == "direct" and record["output"] == inventory.OUTPUT
    assert record["contract"]["sha256"] == inventory.digest(contract.read_bytes())
    assert record["candidate"]["signatures_checked"] is False
    assert record["build_origin"] is None and record["candidate"]["admission"] is None
    assert record["coverage"] == {
        "check": "byte-identity", "output_slice": False, "eligibility_complete": None,
        "tests": "hashed-only", "recompiled": False, "evaluated": False,
    }
    for path, old, new in [(artifact, b'"synthetic"', b'"synthetiC"'), (contract, b'"bool"', b'"booL"')]:
        saved_bytes = path.read_bytes()
        path.write_bytes(saved_bytes.replace(old, new, 1))
        with pytest.raises(SystemExit) as stop:
            run("verify")
        assert stop.value.code == 2 and "inventory mismatch" in capsys.readouterr().err
        path.write_bytes(saved_bytes)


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
