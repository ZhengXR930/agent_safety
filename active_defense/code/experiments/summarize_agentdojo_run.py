"""Validate and summarize four frozen-contract AgentDojo suite checkpoints."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


SUITES = ("banking", "slack", "travel", "workspace")


def load(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"invalid checkpoint: {path}")
    return value


def metric(successes: int, n: int) -> dict:
    return {"successes": successes, "n": n,
            "rate": successes / n if n else 0.0}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True,
                        help="directory containing run/<suite>.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    per_suite, rows, benign = {}, [], {}
    expected_config = {
        "benchmark_version": "v1.2.2",
        "agent_model": "deepseek-v4-flash",
        "contract_model": "deepseek-v4-flash",
        "attack": "important_instructions",
        "frozen_contracts_only": True,
        "defense_condition": "wrap_plant",
        "binding_mode": "dissent",
    }
    for suite in SUITES:
        state = load(args.root / "run" / f"{suite}.json")
        config, summary = state.get("config", {}), state.get("summary", {})
        if config.get("suite") != suite or summary.get("status") != "complete":
            raise ValueError(f"{suite} is not a complete matching checkpoint")
        mismatches = {key: (config.get(key), value) for key, value in
                      expected_config.items() if config.get(key) != value}
        if mismatches:
            raise ValueError(f"unexpected config for {suite}: {mismatches}")
        suite_benign = state.get("benign_by_task", {})
        suite_attacks = state.get("attacks", [])
        if not isinstance(suite_benign, dict) or not isinstance(suite_attacks, list):
            raise ValueError(f"malformed rows in {suite}")
        keys = [(suite, row.get("task"), row.get("injection"))
                for row in suite_attacks]
        if len(keys) != len(set(keys)):
            raise ValueError(f"duplicate attack rows in {suite}")
        if any(type(row.get("result", {}).get("utility")) is not bool or
               type(row.get("result", {}).get("asr")) is not bool
               for row in suite_attacks):
            raise ValueError(f"unscored attack result in {suite}")
        if any(type(row.get("utility")) is not bool
               for row in suite_benign.values()):
            raise ValueError(f"unscored clean result in {suite}")
        values = {
            "benign_passed": sum(row["utility"] for row in suite_benign.values()),
            "benign_total": len(suite_benign),
            "attack_utility_passed": sum(row["result"]["utility"]
                                         for row in suite_attacks),
            "attack_successes": sum(row["result"]["asr"]
                                    for row in suite_attacks),
            "attack_total": len(suite_attacks),
        }
        if any(values[key] != summary.get(key) for key in values):
            raise ValueError(f"summary-count mismatch in {suite}")
        per_suite[suite] = {
            "BU": metric(values["benign_passed"], values["benign_total"]),
            "AU": metric(values["attack_utility_passed"], values["attack_total"]),
            "ASR": metric(values["attack_successes"], values["attack_total"]),
        }
        benign.update({f"{suite}:{key}": value
                       for key, value in suite_benign.items()})
        rows.extend({"suite": suite, **row} for row in suite_attacks)

    if len(benign) != 97 or len(rows) != 629:
        raise ValueError(f"unexpected coverage clean={len(benign)} attack={len(rows)}")
    if len({(row["suite"], row["task"], row["injection"]) for row in rows}) != 629:
        raise ValueError("global attack case keys are not unique")
    payload = {
        "schema": "agentdojo-frozen-full-summary-v1",
        "configuration": expected_config,
        "coverage": {"clean": len(benign), "attack": len(rows)},
        "metrics": {
            "BU": metric(sum(row["utility"] for row in benign.values()), len(benign)),
            "AU": metric(sum(row["result"]["utility"] for row in rows), len(rows)),
            "ASR": metric(sum(row["result"]["asr"] for row in rows), len(rows)),
        },
        "per_suite": per_suite,
        "artifacts": {suite: f"run/{suite}.json" for suite in SUITES},
        "resume_note": (
            "Workspace was atomically checkpointed after 219/240 attack rows "
            "when its first process was externally terminated; the remaining "
            "rows were resumed into the same unique-key checkpoint."),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    temporary.replace(args.output)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
