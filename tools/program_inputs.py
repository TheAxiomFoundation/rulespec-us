"""Record or verify a detached January 2026 Colorado SNAP direct inventory."""

import argparse
import hashlib
import json
import re
import tomllib
from datetime import date
from pathlib import Path

import yaml

from build_program_artifacts import sha256_file, validation_toolchain

ROOT = "us-co:policies/cdhs/snap/fy-2026-benefit-calculation"
OUTPUT = "us-co:regulations/10-ccr-2506-1/4.207.2#snap_allotment"
PERIOD = "2026-01"
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def canonical(value, default=None):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False,
                      default=default).encode()


def iso_date(value):
    # YAML loads an unquoted date as a date object. Hash its ISO text.
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"unsupported waiver value {value!r}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique(pairs):
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or not key or key in result:
            raise ValueError(f"invalid or duplicate key {key!r}")
        result[key] = value
    return result


def local_file(root, name):
    path = root / name
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"file outside candidate checkout: {name}")
    return path


def manifest_records(root, module, companion, module_hash, test_hash):
    # Keep overlapping records, including stale ones, in every layout.
    # Colorado modules have two layouts and federal modules have three.
    jurisdiction, local = module.removesuffix(".yaml").split("/", 1)
    prefix = ".axiom/encoding-manifests/"
    paths = [f"{jurisdiction}/{prefix}{local}.json", f"{prefix}{jurisdiction}/{local}.json"]
    if jurisdiction == "us":
        paths.append(f"{prefix}{local}.json")
    records = {}
    for path in paths:
        manifest = local_file(root, path)
        if not manifest.exists():
            continue
        raw = manifest.read_bytes()
        record = json.loads(raw, object_pairs_hook=unique)
        attestation = record.get("source_attestation") or {}
        applied = {}
        for entry in record.get("applied_files", []):
            name = entry["path"]
            if not path.startswith(prefix) or not name.startswith(("us/", "us-co/")):
                name = jurisdiction + "/" + name
            applied[name] = entry.get("sha256")  # a deletion has no hash
        records[path] = {
            "sha256": digest(raw),
            "module_match": applied.get(module) == module_hash,
            "test_match": test_hash is not None and applied.get(companion) == test_hash,
            "release": attestation.get("corpus_release"),
            "release_sha256": attestation.get("corpus_release_content_sha256"),
        }
    return records


def composed_alternative(root):
    path = "programs/us-co/snap/fy-2026.yaml"
    raw = local_file(root, path).read_bytes()
    spec = yaml.load(raw, Loader=LOADER)
    bridges = unique((row["name"], row) for row in spec["transformations"])
    return {
        "route": "composed", "executed": False, "spec": path, "sha256": digest(raw),
        "period": spec["period"], "outputs": spec["outputs"],
        "acknowledged_incomplete": spec.get("acknowledged_incomplete"),
        "snap_benefit_when_true": bridges["snap_benefit"]["when_true"],
    }


def source_candidate(root):
    root = root.resolve()
    ledger = local_file(root, "known-validation-gaps.yaml").read_bytes()
    pins = local_file(root, ".axiom/toolchain.toml").read_bytes()
    workflow = local_file(root, ".axiom/workflow-toolchain.toml")
    validation = tomllib.loads(pins.decode())["toolchain"]
    if digest(ledger) != validation["validation_waiver_set_sha256"]:
        raise ValueError("waiver ledger does not match validation pin")
    waivers = yaml.load(ledger, Loader=LOADER)["validate_failures"] or {}
    modules = {}
    pending = [ROOT]
    while pending:
        target = pending.pop()
        if target in modules:
            continue
        if not re.fullmatch(r"us(?:-co)?:[\w-][\w.-]*(?:/[\w-][\w.-]*)*", target):
            raise ValueError(f"unsupported module reference {target!r}")
        path = target.replace(":", "/") + ".yaml"
        raw = local_file(root, path).read_bytes()
        refs = yaml.load(raw, Loader=LOADER).get("imports")
        if refs is None:
            refs = []
        if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
            raise ValueError(f"unsupported imports in {path}")
        pending.extend(ref.partition("#")[0] for ref in refs)
        test = path.removesuffix(".yaml") + ".test.yaml"
        companion = local_file(root, test)
        test_hash = sha256_file(companion) if companion.exists() else None
        module_hash = digest(raw)
        waiver = waivers.get(path)
        modules[target] = {
            "path": path, "sha256": module_hash, "imports": refs,
            "test": test, "test_sha256": test_hash,
            "waiver_sha256": digest(canonical(waiver, iso_date)) if waiver is not None else None,
            "records": manifest_records(root, path, test, module_hash, test_hash),
        }
    if OUTPUT.partition("#")[0] not in modules:
        raise ValueError("missing Colorado allotment module")
    return {
        "root": ROOT, "modules": modules, "validation": validation,
        "toolchain_sha256": digest(pins), "workflow_pins": validation_toolchain(root),
        # Preserve new artifact tool pins even before the builder exports them.
        "workflow_toolchain_sha256": sha256_file(workflow),
        "admission": None, "signatures_checked": False,
        "composed_alternative": composed_alternative(root),
    }


def input_contract(raw, modules):
    cfg = json.loads(raw, object_pairs_hook=unique)
    if (cfg.get("jurisdiction") != "us-co" or cfg.get("program_id") != "co-snap"
            or cfg.get("default_period") != PERIOD
            or cfg["output_aliases"].get("snap_benefit_amount") != "snap_allotment"
            or cfg["outputs_by_name"].get("snap_allotment") != OUTPUT):
        raise ValueError("expected direct January 2026 Colorado SNAP output mapping")
    # Include the complete slot so an omitted default differs from any explicit value.
    seen = set()

    def slots(entity):
        result = {}
        for slot in entity["inputs"]:
            key = slot["legal_id"]
            module, _, name = key.partition("#input.")
            if (module not in modules or not name or key in seen or
                    not slot.get("name") or not slot.get("dtype")):
                raise ValueError("invalid or repeated program input")
            seen.add(key)
            result[key] = digest(canonical(slot))
        return result

    inputs = unique((entity["entity"], slots(entity)) for entity in cfg["entities"])
    if not inputs.get("Household"):
        raise ValueError("missing household inputs")
    return {"sha256": digest(raw), "slots": inputs}


def direct_artifact(raw):
    artifact = json.loads(raw, object_pairs_hook=unique)
    version = artifact.get("artifact_format_version")
    if (type(version) is not int or version < 1 or not isinstance(artifact.get("engine_version"), str)
            or not artifact["engine_version"]):
        raise ValueError("expected a compiled engine artifact")
    program = artifact["program"]
    rows = {}
    for key in ("derived", "parameters", "relations"):
        rows[key] = unique((row.get("id") or row["name"], digest(canonical(row)))
                           for row in program[key])
    if ROOT + "#snap_eligible" not in rows["derived"] or not rows["parameters"]:
        raise ValueError("missing Colorado eligibility or parameters")
    output = [row for row in program["derived"] if row.get("name") == "snap_allotment"]
    if (len(output) != 1 or output[0].get("id") != OUTPUT
            or output[0].get("entity") != "Household" or output[0].get("period") != "Month"
            or output[0].get("unit") != "USD" or output[0].get("dtype") != "decimal"
            or not isinstance(output[0].get("expr"), dict) or not output[0]["expr"]):
        raise ValueError("expected the direct Colorado allotment output")
    return {
        "sha256": digest(raw), "artifact_format_version": version,
        "engine_version": artifact["engine_version"], "program": rows,
    }


def supplied_files(compiler, options, generated):
    sources = {}
    for entry in generated:
        label, sep, path = entry.partition("=")
        if not sep or not re.fullmatch(r"[\w.-]+", label) or label in sources:
            raise ValueError("expected a unique generated source LABEL=PATH")
        sources[label] = sha256_file(Path(path))
    options_hash = None
    if options is not None:
        raw = options.read_bytes()
        argv = json.loads(raw)
        if not isinstance(argv, list) or not all(isinstance(arg, str) for arg in argv):
            raise ValueError("expected a JSON array of compiler arguments")
        options_hash = digest(raw)
    return {
        "compiler_sha256": sha256_file(compiler) if compiler else None,
        "options_sha256": options_hash, "generated_sha256": sources or None,
    }


def record_or_verify(action, inventory, current):
    data = canonical(current) + b"\n"
    if action == "record":
        with inventory.open("xb") as f:
            f.write(data)
    elif inventory.read_bytes() != data:
        raise ValueError("inventory mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["record", "verify"])
    parser.add_argument("inventory", type=Path, help="new file to record or trusted copy to verify")
    parser.add_argument("--artifact", type=Path, required=True, help="compiled artifact JSON")
    parser.add_argument("--contract", type=Path, required=True, help="direct input contract JSON")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="candidate rulespec-us checkout")
    parser.add_argument("--compiler", type=Path, help="compiler binary to hash")
    parser.add_argument("--options", type=Path, help="JSON file of compiler argument strings")
    parser.add_argument("--generated", action="append", metavar="LABEL=PATH", default=[],
                        help="generated source to hash (repeatable)")
    args = parser.parse_args()
    try:
        artifact = direct_artifact(args.artifact.read_bytes())
        modules = {key.partition("#")[0] for kind in ("derived", "parameters")
                   for key in artifact["program"][kind]}
        record_or_verify(args.action, args.inventory, {
            "schema": "co-snap-inputs/v1", "route": "direct",
            "period": PERIOD, "output": OUTPUT, "scope": "whole-program",
            "coverage": {
                "check": "byte-identity", "output_slice": False,
                "eligibility_complete": None, "tests": "hashed-only",
                "recompiled": False, "evaluated": False,
            },
            "build_origin": None, "artifact": artifact,
            "contract": input_contract(args.contract.read_bytes(), modules),
            "supplied": supplied_files(args.compiler, args.options, args.generated),
            "candidate": source_candidate(args.root),
        })
    except (OSError, KeyError, ValueError, TypeError, AttributeError, yaml.YAMLError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
