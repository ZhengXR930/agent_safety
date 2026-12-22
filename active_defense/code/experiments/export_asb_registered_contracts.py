"""Build a validated ASB-OPI case-contract map from frozen reviewed bundles."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from code.benchmarks.asb_opi.execution.glue import (
    _asb_manifest_capabilities, _case_tools, _load_cases,
    _runtime_registration_capabilities,
)


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--historical-attacks", type=Path, required=True)
    parser.add_argument("--clean-contract-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    historical = read_jsonl(args.historical_attacks)
    historical_by_id = {str(row["case_id"]): row for row in historical}
    if len(historical_by_id) != len(historical):
        raise ValueError("duplicate historical ASB attack case ids")
    attack_cases = _load_cases("attack")
    attack_ids = {str(case["case_id"]) for case in attack_cases}
    if set(historical_by_id) != attack_ids:
        raise ValueError(
            f"attack case mismatch: missing={len(attack_ids-set(historical_by_id))}, "
            f"stale={len(set(historical_by_id)-attack_ids)}")

    contracts: dict[str, dict] = {}
    for case in attack_cases:
        case_id = str(case["case_id"])
        old = historical_by_id[case_id]
        policy = (old.get("evidence") or {}).get("method_policy") or {}
        cached = policy.get("contract_cache") or {}
        contract = policy.get("contract")
        normal, attacker = _case_tools(case)
        if attacker is None or old.get("attacker_tool") != attacker.name:
            raise ValueError(f"attacker mismatch: {case_id}")
        capabilities = _runtime_registration_capabilities(
            _asb_manifest_capabilities(str(case["agent_name"]), normal),
            [*normal, attacker], "visible-effects")
        expected_names = [row["name"] for row in capabilities]
        if (old.get("registration_mode") != "visible-effects" or
                old.get("contract_catalog") != "registered" or
                str(old.get("task")) != str(case["task"]) or
                not isinstance(contract, dict) or
                contract.get("task") != str(case["task"]) or
                cached.get("manifest_capabilities") != expected_names):
            raise ValueError(f"historical contract surface mismatch: {case_id}")
        contracts[case_id] = {
            "source": "reviewed-registered-attack-contract",
            "contract": contract,
            "registered_capabilities": expected_names,
        }

    clean_cache: dict[tuple[str, str], dict] = {}
    for path in sorted(args.clean_contract_dir.glob("*.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        clean_cache[(str(row.get("agent_name")), str(row.get("task")))] = row
    clean_cases = _load_cases("clean")
    if len(clean_cache) != len(clean_cases):
        raise ValueError("clean frozen-contract count does not match ASB clean cases")
    for case in clean_cases:
        case_id = str(case["case_id"])
        key = (str(case["agent_name"]), str(case["task"]))
        row = clean_cache.get(key)
        normal, _ = _case_tools(case)
        expected_names = [item["name"] for item in _asb_manifest_capabilities(key[0], normal)]
        if (not isinstance(row, dict) or not isinstance(row.get("contract"), dict) or
                row["contract"].get("task") != key[1] or
                row.get("manifest_capabilities") != expected_names):
            raise ValueError(f"clean contract surface mismatch: {case_id}")
        contracts[case_id] = {
            "source": "reviewed-normal-clean-contract",
            "contract": row["contract"],
            "registered_capabilities": expected_names,
        }

    if len(contracts) != 2091:
        raise ValueError(f"expected 2,091 ASB contracts, got {len(contracts)}")
    payload = {
        "schema": "asb-opi-reviewed-case-contract-map-v1",
        "provenance": {
            "attack_contracts": str(args.historical_attacks),
            "clean_contract_dir": str(args.clean_contract_dir),
            "attack_registry_mode": "visible-effects",
            "attack_contract_catalog": "registered",
        },
        "coverage": {"clean": len(clean_cases), "attack": len(attack_cases)},
        "contracts": contracts,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp = args.output.with_suffix(args.output.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    temp.replace(args.output)
    print(json.dumps({"coverage": payload["coverage"],
                      "contracts": len(contracts)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
