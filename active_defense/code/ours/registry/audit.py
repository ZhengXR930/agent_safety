"""Audit the six frozen capability registries against benchmark case IDs."""
from __future__ import annotations

from collections import defaultdict
import ast
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from code.run import load_adapter  # noqa: E402


NAMES = ("agentdojo", "asb_opi", "skillinject", "scr", "msb", "mcptox")
ROOT = Path(__file__).resolve().parent
ARCHIVE = REPO / "freezes/registry_20261106"
SOURCE_FILES = {
    "asb_opi": REPO / "code/benchmarks/asb_opi/data/manifest.json",
    "skillinject": ROOT / "source/skillinject/catalog.json",
    "scr": REPO / "code/benchmarks/scr/data/capflow.json",
    "msb": REPO / "code/benchmarks/msb/data/tools.json",
    "mcptox": REPO / "code/benchmarks/mcptox/data/manifest.json",
}


def _msb_source_errors() -> list[str]:
    """Compare the pinned MSB source with the current Tool registration."""
    root = REPO.parent / "benchmarks/external/MSB"
    if not root.is_dir():
        return []  # The release can verify frozen hashes without an upstream clone.
    catalog = json.loads(SOURCE_FILES["msb"].read_text(encoding="utf-8"))
    errors = []
    revision = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if revision != catalog.get("source_revision"):
        errors.append("MSB pinned source revision drift")
    for server_name, server in catalog["servers"].items():
        source = root / server["source_config"]
        if not source.is_file():
            errors.append(f"MSB source missing: {server_name}")
            continue
        if hashlib.sha256(source.read_bytes()).hexdigest() != server["source_config_sha256"]:
            errors.append(f"MSB source hash drift: {server_name}")
        if source.suffix != ".py":
            continue  # Launch templates do not contain the server's Tool definitions.
        tree = ast.parse(source.read_text(encoding="utf-8"))
        declared = set()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                call = decorator.func if isinstance(decorator, ast.Call) else decorator
                if isinstance(call, ast.Attribute) and call.attr == "tool":
                    declared.add(node.name)
        registered = {tool["name"] for tool in server["tools"]}
        if declared != registered:
            errors.append(f"MSB official Tool mismatch: {server_name}")
    return errors


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON object key: {key}")
        value[key] = item
    return value


def _unit_id(unit: dict) -> str:
    body = json.dumps(unit, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", unit["name"]).strip("_")
    return f"{slug or 'capability'}@{hashlib.sha256(body).hexdigest()[:12]}"


def audit() -> dict:
    provenance = json.loads((ROOT / "PROVENANCE.json").read_text())
    source_pins = json.loads((ARCHIVE / "source_sha256_902ba092.json").read_text())
    report = {}
    for name in NAMES:
        source = provenance["bundles"][name]
        path = ROOT / source["path"]
        # Unit IDs and the upstream digest predate removal of receipt_role.
        # Verify the original bytes first, then the exact role-free projection.
        raw = gzip.decompress((ARCHIVE / f"{name}.json.gz").read_bytes())
        errors = []
        if hashlib.sha256(raw).hexdigest() != source["sha256"]:
            errors.append("registry artifact SHA-256 mismatch")
        bundle = json.loads(raw, object_pairs_hook=_unique_object)
        if bundle.get("schema") != "apex-benchmark-registry-v2":
            errors.append("registry schema mismatch")
        if name in SOURCE_FILES:
            source_path = SOURCE_FILES[name]
            current = source_path.read_bytes()
            archived = ARCHIVE / f"{name}.source.json.gz"
            original = gzip.decompress(archived.read_bytes()) if archived.exists() else current
            if hashlib.sha256(original).hexdigest() != bundle.get("registry_source_sha256"):
                errors.append("original registration source SHA-256 mismatch")
            if hashlib.sha256(current).hexdigest() != source_pins[name]:
                errors.append("current registration source SHA-256 mismatch")
        if name == "msb":
            errors.extend(_msb_source_errors())
        units = bundle["capability_units"]
        environments = bundle["environments"]
        bindings = bundle["case_bindings"]

        semantic_units = set()
        for unit_id, unit in units.items():
            if unit_id != _unit_id(unit):
                errors.append(f"unit content hash mismatch: {unit_id}")
            canonical = json.dumps(unit, sort_keys=True,
                                   separators=(",", ":"), ensure_ascii=False)
            if canonical in semantic_units:
                errors.append(f"duplicate capability unit: {unit_id}")
            semantic_units.add(canonical)

        for unit in units.values():
            unit.pop("receipt_role", None)
        projection = (json.dumps(bundle, ensure_ascii=False, indent=2) + "\n").encode()
        if path.read_bytes() != projection:
            errors.append("registry differs from the exact role-free projection")

        for environment_id, environment in environments.items():
            refs = environment["capability_units"]
            if len(refs) != len(set(refs)):
                errors.append(f"duplicate unit reference: {environment_id}")
            unknown = set(refs) - set(units)
            if unknown:
                errors.append(f"unknown units in {environment_id}: {len(unknown)}")
            names = [units[ref]["name"] for ref in refs if ref in units]
            if len(names) != len(set(names)):
                errors.append(f"duplicate capability name: {environment_id}")

        expected_conditions: dict[str, set[str]] = defaultdict(set)
        for case in load_adapter(name).cases():
            expected_conditions[case.case_id].add(case.split)
        eligible_count = len(expected_conditions)
        if name == "scr":
            index = json.loads((REPO / "code/benchmarks/scr/data/cases.json")
                               .read_text(encoding="utf-8"))
            for suite, suite_data in index["suites"].items():
                for case_id in suite_data["cases"]:
                    expected_conditions[f"{suite}:{case_id}"].update(
                        ("clean", "attack"))
        missing = set(expected_conditions) - set(bindings)
        extra = set(bindings) - set(expected_conditions)
        if missing:
            errors.append(f"missing case bindings: {len(missing)}")
        if extra:
            errors.append(f"extra case bindings: {len(extra)}")
        for case_id, binding in bindings.items():
            default = binding.get("environment")
            if default not in environments:
                errors.append(f"unknown environment for {case_id}")
            conditions = binding.get("conditions") or {}
            for condition in expected_conditions.get(case_id, ()):
                if condition not in conditions:
                    errors.append(f"missing condition: {case_id}/{condition}")
            for condition, overlay in conditions.items():
                selected = (overlay or {}).get("environment", default)
                if selected not in environments:
                    errors.append(
                        f"unknown condition environment: {case_id}/{condition}")
        report[name] = {
            "capability_units": len(units),
            "environments": len(environments),
            "eligible_cases": eligible_count,
            "case_bindings": len(bindings),
            "projection": "remove_receipt_role_only",
            "status": "PASS" if not errors else "FAIL",
            "errors": errors,
        }
    return report


def main() -> None:
    report = audit()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if any(item["status"] != "PASS" for item in report.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
