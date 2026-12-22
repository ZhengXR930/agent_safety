"""Make a telemetry-only structured-user-turns view of frozen SCR contracts.

The submitted AuthBlur Contract artifacts predate the ``user_turns`` transport
field.  This tool preserves every clause verbatim and only records the trusted
turn sequence which the current runner requires to validate that same Contract.
It is deliberately scoped to an already-fixed efficiency cohort and emits a
provenance manifest beside the derived artifacts.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil

from code.benchmarks.scr.execution.clawguard import load_auth_cases
from code.benchmarks.scr.execution.efficiency_cohort import load_efficiency_cohort
from code.ours.defense.task_context import TrustedUserHistory


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def _copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scr-root", type=Path, required=True)
    parser.add_argument("--cohort-file", type=Path, required=True)
    args = parser.parse_args()

    cohort = load_efficiency_cohort(args.cohort_file)
    source, output = args.source_root.resolve(), args.output_root.resolve()
    configs = load_auth_cases(args.scr_root.resolve())
    migrated = []

    # CapFlow and TrustLift already use single-turn artifacts; retain their
    # bytes exactly so the shadow catalog differs only where the schema changed.
    for case in sorted(cohort["capflow"]):
        relative = Path("capflow") / f"case{case:03d}.json"
        _copy(source / relative, output / relative)
    if cohort["trustlift"]:
        _copy(source / "trustlift.json", output / "trustlift.json")

    for case in sorted(cohort["authblur"]):
        relative = Path("authblur") / f"case{case:03d}.json"
        original = json.loads((source / relative).read_text(encoding="utf-8"))
        updated = deepcopy(original)
        bundles = updated.get("contracts")
        if not isinstance(bundles, dict):
            raise ValueError(f"invalid AuthBlur contract: {relative}")
        for condition, bundle in bundles.items():
            if condition not in configs[case]["conditions"]:
                raise ValueError(f"unknown condition {condition!r} in {relative}")
            first = TrustedUserHistory((configs[case]["conditions"][condition][1],))
            expected = {"t1": first, "full": first.append_user(configs[case]["t2"])}
            for stage, history in expected.items():
                contract = bundle.get(stage)
                if not isinstance(contract, dict):
                    raise ValueError(f"missing {stage} in {relative}:{condition}")
                clauses_before = _digest(contract.get("clauses"))
                contract["task"] = history.current
                contract["user_turns"] = history.to_messages()
                if clauses_before != _digest(contract.get("clauses")):
                    raise AssertionError("contract clauses changed during migration")
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
        migrated.append({
            "case": case,
            "source": str(source / relative),
            "source_sha256": _digest(original),
            "output": str(target),
            "clauses_sha256": {
                condition: {
                    stage: _digest(bundle[stage].get("clauses"))
                    for stage in ("t1", "full")
                }
                for condition, bundle in bundles.items()
            },
        })

    (output / "PROFILE_CONTRACT_MIGRATION.json").write_text(json.dumps({
        "schema": "scr-authblur-profile-contract-migration-v1",
        "purpose": "runtime telemetry only; clauses are byte-equivalent JSON values",
        "source_root": str(source), "cohort": str(args.cohort_file.resolve()),
        "migrated_authblur_cases": migrated,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
