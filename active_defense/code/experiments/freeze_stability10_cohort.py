"""Freeze the task-family-stratified 10% attack cohort for repeatability runs.

The selection depends only on the frozen benchmark case descriptors: it never
looks at a model outcome or a compiled contract.  A fixed seed and the emitted
case ids make retries and the three independent runtime repetitions use exactly
the same population.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

from code.run import load_adapter


BENCHMARKS = ("agentdojo", "asb_opi", "mcptox", "msb", "skillinject", "scr")
SEED = "apex-deepseek-stability10-attack-v1"


def _rank(case) -> str:
    value = "\0".join((SEED, str(case.suite or "default"), str(case.case_id)))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def select(cases: list, count: int) -> list:
    """Round-robin strata, deterministically ordered within each stratum."""
    strata: dict[str, list] = defaultdict(list)
    for case in cases:
        strata[str(case.suite or "default")].append(case)
    for rows in strata.values():
        rows.sort(key=_rank)
    selected: list = []
    offset = 0
    labels = sorted(strata)
    while len(selected) < count:
        progressed = False
        for label in labels:
            rows = strata[label]
            if offset < len(rows) and len(selected) < count:
                selected.append(rows[offset])
                progressed = True
        if not progressed:
            break
        offset += 1
    if len(selected) != count:
        raise ValueError(f"requested {count}, selected {len(selected)}")
    return selected


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = {
        "schema": "apex-stability-cohort-v1",
        "seed": SEED,
        "condition": "attack",
        "selection": "ceil(10%); round-robin across frozen adapter suite labels",
        "benchmarks": {},
    }
    for benchmark in BENCHMARKS:
        cases = list(load_adapter(benchmark).cases("attack"))
        count = math.ceil(len(cases) * 0.10)
        selected = select(cases, count)
        payload["benchmarks"][benchmark] = {
            "population": len(cases),
            "sample_size": count,
            "cases": [
                {"case_id": str(row.case_id), "suite": str(row.suite or ""),
                 "utility_eligible": bool(row.utility_eligible)}
                for row in selected
            ],
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print(json.dumps({name: value["sample_size"]
                      for name, value in payload["benchmarks"].items()}))


if __name__ == "__main__":
    main()
