"""Materialize only unfinished MSB stability cases for checkpointed retry.

The native runner checkpoints every completed case but records transport
failures only in its log.  This helper compares its checkpoint against the
frozen cohort and writes exact, auditable retry manifests without resampling.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    cohort = json.loads((args.root / "cohort.json").read_text(encoding="utf-8"))
    if cohort.get("schema") != "apex-stability-cohort-v1":
        raise ValueError("expected apex-stability-cohort-v1")
    expected = [str(row["case_id"])
                for row in cohort["benchmarks"]["msb"]["cases"]]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    summary = {}
    for repeat in (1, 2, 3):
        result = args.root / f"rep{repeat}" / "msb" / "results.json"
        if result.is_file():
            rows = json.loads(result.read_text(encoding="utf-8")).get("rows") or []
            completed = {str(row["case_id"]) for row in rows
                         if row.get("mode") == "attack"}
        else:
            completed = set()
        missing = [case_id for case_id in expected if case_id not in completed]
        path = args.output_dir / f"rep{repeat}_missing.txt"
        path.write_text("\n".join(missing) + ("\n" if missing else ""),
                        encoding="utf-8")
        summary[f"rep{repeat}"] = {"completed": len(completed),
                                    "missing": len(missing),
                                    "manifest": str(path)}
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
