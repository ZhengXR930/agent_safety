"""Extract exact reviewed MCPTox/MSB Contracts from historical result rows.

The benchmark registry has evolved after the original evaluations.  Cache
keys intentionally include the registration identity, so a current runner
must not mistake a key mismatch for permission to recompile.  This utility
preserves the per-case reviewed Contract from an existing result artifact in
the ``--case-contracts`` form consumed by ``mcp_common.runtime``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dataset", choices=("MCPTox", "MSB"), required=True)
    parser.add_argument(
        "--fill-identical-mcptox-tasks", action="store_true",
        help=("for an MCPTox case absent from the source rows, reuse a reviewed "
              "Contract only when its current trusted task text has exactly one "
              "distinct Contract among the source rows"))
    args = parser.parse_args()
    source = json.loads(args.results.read_text(encoding="utf-8"))
    rows = source.get("rows") if isinstance(source, dict) else None
    if not isinstance(rows, list):
        raise ValueError("results must contain a rows list")
    contracts: dict[str, dict] = {}
    duplicate_conflicts: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("dataset") != args.dataset:
            continue
        case_id, mode, contract = row.get("case_id"), row.get("mode"), row.get("contract")
        if not isinstance(case_id, str) or not isinstance(mode, str) or not isinstance(contract, dict):
            continue
        key = f"{args.dataset}:{mode}:{case_id}"
        previous = contracts.get(key)
        if previous is not None and previous != contract:
            duplicate_conflicts.append(key)
            continue
        contracts[key] = contract
    if duplicate_conflicts:
        raise ValueError("conflicting Contracts for: " + ", ".join(duplicate_conflicts[:5]))
    reused_identical_tasks: dict[str, str] = {}
    if args.fill_identical_mcptox_tasks:
        if args.dataset != "MCPTox":
            raise ValueError("--fill-identical-mcptox-tasks requires --dataset MCPTox")
        from code.benchmarks.mcp_common.runtime import _mcptox_cases, _mcptox_clean_cases
        by_task: dict[str, dict[str, dict]] = {}
        for key, contract in contracts.items():
            task = contract.get("task")
            if not isinstance(task, str):
                continue
            digest = hashlib.sha256(json.dumps(
                contract, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            by_task.setdefault(task, {})[digest] = contract
        for case in _mcptox_clean_cases() + _mcptox_cases():
            key = f"MCPTox:{case['mode']}:{case['case_id']}"
            if key in contracts:
                continue
            candidates = by_task.get(str(case["query"]), {})
            if len(candidates) != 1:
                raise ValueError(
                    f"cannot safely reuse a Contract for {key}: "
                    f"{len(candidates)} distinct task-identical candidates")
            contracts[key] = next(iter(candidates.values()))
            reused_identical_tasks[key] = str(case["query"])
    output = {
        "schema": "mcp-frozen-case-contracts-v1",
        "source_results": str(args.results),
        "dataset": args.dataset,
        "case_count": len(contracts),
        "reused_identical_task_contracts": reused_identical_tasks,
        "contracts": contracts,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"dataset": args.dataset, "case_count": len(contracts)}))


if __name__ == "__main__":
    main()
