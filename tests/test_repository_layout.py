from __future__ import annotations

import re
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
# Country-monorepo layout: one top-level directory per jurisdiction
# (us/, us-al/, …), each holding its own content dirs. Durable ids are
# <jurisdiction dir>:<path inside it>#<rule>.
JURISDICTION_DIR_RE = re.compile(r"^[a-z]{2}(-[a-z0-9-]+)*$")
CONTENT_DIRS = ("statutes", "regulations", "policies", "legislation")
IGNORED_DIRS = {".git", ".pytest_cache", ".venv", "__pycache__", "_axiom"}
DISALLOWED_GENERIC_RULE_NAMES = {
    "amount",
    "base",
    "excess",
    "excess_wages",
    "rate",
    "threshold",
    "value",
}
KNOWN_MISSING_COMPANION_TESTS = [
    "us-ny/regulations/18-nycrr/385/3.yaml",
    "us-ny/regulations/18-nycrr/387/10.yaml",
    "us-ny/regulations/18-nycrr/387/12/a.yaml",
    "us-ny/regulations/18-nycrr/387/12/b.yaml",
    "us-ny/regulations/18-nycrr/387/9/a/1.yaml",
    "us-ny/regulations/18-nycrr/387/9/a/2.yaml",
    "us-sc/policies/dss/snap-policy-manual/page-398.yaml",
]
# Files outside CONTENT_DIRS. The validator, the engine load and the module tests
# do not read them. Only the manifest hash test reads the module, and nothing reads
# its companion. This list only gets shorter.
# The one module came with #881 and holds the Missouri SNAP utility standards.
# Remove it, with its two entries here, when the pages of 1115.035.25 are encoded
# again under us-mo/policies.
KNOWN_OUTSIDE_CONTENT_DIRS = {
    "us-mo/manual/dss/snap/1115-000-00/1115-035-00/1115-035-25/block-1.test.yaml",
    "us-mo/manual/dss/snap/1115-000-00/1115-035-00/1115-035-25/block-1.yaml",
}
KNOWN_SHAPE_ISSUES = ["us-ca/regulations/mpp/63-406/1.yaml"]
KNOWN_UNCOVERED_DERIVED_RULES = [
    "us/statutes/42/415/a.yaml#aime_in_first_pia_segment",
    "us/statutes/42/415/a.yaml#aime_in_second_pia_segment",
    "us/statutes/42/415/a.yaml#aime_in_third_pia_segment",
    "us/statutes/42/415/a.yaml#unrounded_primary_insurance_amount",
    "us/statutes/42/415/a.yaml#primary_insurance_amount",
    "us/statutes/42/415/b.yaml#old_age_benefit_computation_year_earnings_total",
    "us/statutes/42/415/b.yaml#average_indexed_monthly_earnings",
    "us/statutes/42/415/i.yaml#unrounded_pia_after_cost_of_living_increase",
    "us/statutes/42/415/i.yaml#primary_insurance_amount_after_cost_of_living_increase",
]


def jurisdiction_dirs() -> list[Path]:
    return sorted(
        child
        for child in ROOT.iterdir()
        if child.is_dir()
        and JURISDICTION_DIR_RE.match(child.name)
        and any((child / marker).is_dir() for marker in CONTENT_DIRS)
    )


def rulespec_content_roots() -> list[Path]:
    return [
        jurisdiction / marker
        for jurisdiction in jurisdiction_dirs()
        for marker in CONTENT_DIRS
        if (jurisdiction / marker).is_dir()
    ]


def allowed_yaml_roots() -> set[str]:
    return {
        ".axiom",
        ".github",
        "bulk",
        "programs",
        # Household choices beside the register; validated by tools/household_choices.py.
        "household-choices.yaml",
        "known-dangling.yaml",
        "known-missing-money-atoms.yaml",
        # Source-conflict register; validated by tools/source_conflicts.py.
        "known-source-conflicts.yaml",
        "known-validation-gaps.yaml",
        # Declared oracle-coverage debt lane, written at the repo root by
        # `axiom-encode oracle-coverage-pending sync`. The changed-file oracle
        # coverage gate reclassifies these outputs from unmapped to
        # pending_classification; the bulk-encode dispatcher (and bulk/
        # local_drain.py) sync it for every new-state module so the required
        # validate check passes instead of hanging on `... : unmapped`.
        "oracle-coverage-pending.yaml",
        *(d.name for d in jurisdiction_dirs()),
    }


def _validation_gaps(section: str) -> set[str]:
    path = ROOT / "known-validation-gaps.yaml"
    if not path.exists():
        return set()
    payload = yaml.safe_load(path.read_text()) or {}
    return set(payload.get(section) or [])


def apply_gap_ratchet(section: str, found: list[str]) -> list[str]:
    """Filter `found` through the gap allowlist, failing both ways.

    Returns problems: gaps not allowlisted, plus allowlisted entries that
    no longer reproduce (remove them from known-validation-gaps.yaml).
    """
    allowlisted = _validation_gaps(section)
    found_set = set(found)
    problems = [item for item in found if item not in allowlisted]
    problems.extend(
        f"known-validation-gaps.yaml {section} entry is fixed — remove it: {stale}"
        for stale in sorted(allowlisted - found_set)
    )
    return problems


def iter_repo_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if any(part in IGNORED_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if path.is_file():
            files.append(path)
    return sorted(files)


def iter_rulespec_files() -> list[Path]:
    files: list[Path] = []
    for root in rulespec_content_roots():
        files.extend(
            path for path in root.rglob("*.yaml") if not path.name.endswith(".test.yaml")
        )
    return sorted(files)


def canonical_rule_id(path: Path, rule_name: str) -> str:
    relative = path.relative_to(ROOT)
    prefix = relative.parts[0]
    target = Path(*relative.parts[1:]).with_suffix("").as_posix()
    return f"{prefix}:{target}#{rule_name}"


def test_no_obsolete_formula_artifacts() -> None:
    obsolete_ext = ".r" "ac"
    obsolete = [
        path.relative_to(ROOT).as_posix()
        for path in iter_repo_files()
        if path.name.endswith(obsolete_ext)
        or path.name.endswith(f"{obsolete_ext}.test")
        or path.name in {"parameters.yaml", "tests.yaml"}
    ]

    assert obsolete == []


def test_no_disallowed_roots_or_yaml_fixtures() -> None:
    singular_bases = [ROOT, *jurisdiction_dirs()]
    disallowed_roots = [
        (base / name).relative_to(ROOT).as_posix()
        for base in singular_bases
        for name in ("statute", "regulation", "policy")
        if (base / name).exists()
    ]
    yaml_fixtures = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests").rglob("*.yaml")
        if (ROOT / "tests").exists()
    ]
    allowed = allowed_yaml_roots()
    stray_yaml = [
        path.relative_to(ROOT).as_posix()
        for path in iter_repo_files()
        if path.suffix in {".yaml", ".yml"}
        and path.relative_to(ROOT).parts[0] not in allowed
    ]

    assert disallowed_roots == []
    assert yaml_fixtures == []
    assert stray_yaml == []


def yaml_outside_content_dirs(root: Path) -> list[str]:
    """Every YAML file of a jurisdiction directory that no content dir holds.

    The validator, the engine load and the module tests look only in CONTENT_DIRS,
    so CI does not validate a module in another folder.
    """

    outside: list[str] = []
    for jurisdiction in sorted(root.iterdir()):
        if not jurisdiction.is_dir() or not JURISDICTION_DIR_RE.match(jurisdiction.name):
            continue
        for path in sorted(jurisdiction.rglob("*")):
            relative = path.relative_to(root)
            if (
                path.suffix.lower() in {".yaml", ".yml"}
                and relative.parts[1] not in CONTENT_DIRS
            ):
                outside.append(relative.as_posix())
    return outside


def test_modules_are_only_in_content_dirs() -> None:
    outside = set(yaml_outside_content_dirs(ROOT))

    assert sorted(outside - KNOWN_OUTSIDE_CONTENT_DIRS) == [], (
        "The validator does not read a module in these folders. Put it under one of "
        f"{', '.join(CONTENT_DIRS)}."
    )
    assert sorted(KNOWN_OUTSIDE_CONTENT_DIRS - outside) == [], (
        "These files are gone. Remove their entries from KNOWN_OUTSIDE_CONTENT_DIRS."
    )


def test_a_module_outside_the_content_dirs_is_found(tmp_path: Path) -> None:
    for name in (
        "us/statutes/7/2017.yaml",
        "us-mo/policies/dss/snap/page-1.yaml",
        "us-mo/policies/dss/snap/page-1.test.yaml",
        "us-mo/manual/dss/snap/page-1.yaml",
        "us-mo/manual/dss/snap/page-1.test.yaml",
        "us-mo/policy/page-2.yml",
        "us-xx/manual/page-3.yaml",
        "us/page-4.yaml",
        "us-mo/manual/README.md",
        "programs/us-mo/snap/fy-2026.yaml",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("format: rulespec/v1\n")

    assert yaml_outside_content_dirs(tmp_path) == [
        "us/page-4.yaml",
        "us-mo/manual/dss/snap/page-1.test.yaml",
        "us-mo/manual/dss/snap/page-1.yaml",
        "us-mo/policy/page-2.yml",
        "us-xx/manual/page-3.yaml",
    ]


def test_rulespec_files_have_companion_tests() -> None:
    missing = [
        path.relative_to(ROOT).as_posix()
        for path in iter_rulespec_files()
        if not path.with_name(f"{path.stem}.test.yaml").exists()
    ]

    # These seven modules have no executable rules, so [] companions are the
    # repository idiom. The companions land with the canonical-provenance
    # migration PR; this main-first schema change cannot touch jurisdiction
    # content while the pinned generated guard is active.
    assert missing == KNOWN_MISSING_COMPANION_TESTS


def test_companion_tests_have_rulespec_files() -> None:
    orphaned = []
    for root in rulespec_content_roots():
        orphaned.extend(
            path.relative_to(ROOT).as_posix()
            for path in sorted(root.rglob("*.test.yaml"))
            if not path.with_name(f"{path.stem.removesuffix('.test')}.yaml").exists()
        )

    assert orphaned == []


def test_rulespec_files_use_rulespec_v1_shape() -> None:
    invalid: list[str] = []

    for path in iter_rulespec_files():
        payload = yaml.safe_load(path.read_text()) or {}
        if not isinstance(payload, dict):
            invalid.append(f"{path.relative_to(ROOT)}: top-level YAML is not a mapping")
            continue
        if payload.get("format") != "rulespec/v1":
            invalid.append(f"{path.relative_to(ROOT)}: missing format: rulespec/v1")
        rules = payload.get("rules")
        if not isinstance(rules, list) or not rules:
            module = payload.get("module")
            status = module.get("status") if isinstance(module, dict) else None
            if rules == [] and status in {"deferred", "entity_not_supported"}:
                continue
            invalid.append(f"{path.relative_to(ROOT)}: missing non-empty rules list")
            continue
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                invalid.append(f"{path.relative_to(ROOT)}: rules[{index}] is not a mapping")
                continue
            for key in ("name", "kind"):
                if key not in rule:
                    invalid.append(f"{path.relative_to(ROOT)}: rules[{index}] missing {key}")
            if rule.get("kind") in {"parameter", "derived"} and "versions" not in rule:
                invalid.append(f"{path.relative_to(ROOT)}: rules[{index}] missing versions")

    invalid_paths = sorted({item.split(":", 1)[0] for item in invalid})
    assert invalid_paths == KNOWN_SHAPE_ISSUES


def test_rulespec_rules_have_source_metadata() -> None:
    missing: list[str] = []

    for path in iter_rulespec_files():
        payload = yaml.safe_load(path.read_text()) or {}
        rules = payload.get("rules")
        if not isinstance(rules, list):
            continue
        module_source_locator = module_has_source_locator(payload)
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                continue
            name = rule.get("name", f"rules[{index}]")
            if rule.get("kind") in {"data_relation", "source_relation"}:
                continue
            if not rule.get("source"):
                missing.append(f"{path.relative_to(ROOT)}: {name} missing source")
            if not module_source_locator:
                missing.append(
                    f"{path.relative_to(ROOT)}: {name} missing source locator"
                )

    assert missing == []


def test_rulespec_files_use_corpus_source_locators() -> None:
    legacy: list[str] = []

    for path in iter_rulespec_files():
        payload = yaml.safe_load(path.read_text()) or {}
        if isinstance(payload, dict):
            module = payload.get("module")
            if isinstance(module, dict):
                if module.get("source_url"):
                    legacy.append(f"{path.relative_to(ROOT)}: module.source_url")
                source_verification = module.get("source_verification")
                if (
                    isinstance(source_verification, dict)
                    and source_verification.get("source_url")
                ):
                    legacy.append(
                        f"{path.relative_to(ROOT)}: "
                        "module.source_verification.source_url"
                    )
            rules = payload.get("rules")
            if isinstance(rules, list):
                for index, rule in enumerate(rules):
                    if not isinstance(rule, dict) or not rule.get("source_url"):
                        continue
                    name = rule.get("name", f"rules[{index}]")
                    legacy.append(f"{path.relative_to(ROOT)}: {name}.source_url")

    assert legacy == []


def module_has_source_locator(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    module = payload.get("module")
    if not isinstance(module, dict):
        return False
    source_verification = module.get("source_verification")
    if not isinstance(source_verification, dict):
        return False
    if source_verification.get("corpus_citation_path"):
        return True
    citation_paths = source_verification.get("corpus_citation_paths")
    return isinstance(citation_paths, list) and any(citation_paths)


def test_rulespec_rule_names_are_specific() -> None:
    vague: list[str] = []

    for path in iter_rulespec_files():
        payload = yaml.safe_load(path.read_text()) or {}
        rules = payload.get("rules")
        if not isinstance(rules, list):
            continue
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            name = rule.get("name")
            if name in DISALLOWED_GENERIC_RULE_NAMES:
                vague.append(f"{path.relative_to(ROOT)}: {name}")

    assert vague == []


def test_derived_rules_are_exercised_by_companion_tests() -> None:
    missing: list[str] = []

    for path in iter_rulespec_files():
        payload = yaml.safe_load(path.read_text()) or {}
        rules = payload.get("rules")
        if not isinstance(rules, list):
            continue
        derived_rule_names = [
            str(rule["name"])
            for rule in rules
            if isinstance(rule, dict)
            and rule.get("kind") == "derived"
            and isinstance(rule.get("name"), str)
        ]

        test_path = path.with_name(f"{path.stem}.test.yaml")
        if not test_path.exists():
            continue
        cases = yaml.safe_load(test_path.read_text()) or []
        covered_outputs: set[str] = set()
        if isinstance(cases, list):
            for case in cases:
                if not isinstance(case, dict):
                    continue
                outputs = case.get("output")
                if isinstance(outputs, dict):
                    covered_outputs.update(str(name) for name in outputs)

        missing.extend(
            f"{path.relative_to(ROOT).as_posix()}#{rule_name}"
            for rule_name in derived_rule_names
            if canonical_rule_id(path, rule_name) not in covered_outputs
        )

    # These Title II lifetime reductions cannot be asserted by the per-period
    # companion harness; tracked by axiom-encode#1036. Freeze the exact legacy
    # budget outside the strict canonical waiver document.
    assert missing == KNOWN_UNCOVERED_DERIVED_RULES
