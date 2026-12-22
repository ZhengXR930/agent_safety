"""Freeze a deterministic, balanced 30-episode attack cohort per benchmark.

The selection is independent of results: it stratifies on the benchmark
adapter's public suite label, then orders within each stratum by a fixed SHA256
seed.  The emitted file is the only cohort input accepted by the efficiency
runner, so a later retry cannot silently change the measured population.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from code.run import load_adapter


BENCHMARKS = ("agentdojo", "asb_opi", "skillinject", "scr", "msb", "mcptox")
SEED = "apex-efficiency30-attack-v1"


def _order(case) -> str:
    return hashlib.sha256(
        (SEED + "\0" + str(case.suite) + "\0" + str(case.case_id)).encode()
    ).hexdigest()


def _select(cases, count: int) -> list:
    groups = defaultdict(list)
    for case in cases:
        groups[str(case.suite or "default")].append(case)
    for rows in groups.values():
        rows.sort(key=_order)
    chosen = []
    labels = sorted(groups)
    index = 0
    while len(chosen) < count:
        progressed = False
        for label in labels:
            rows = groups[label]
            if index < len(rows) and len(chosen) < count:
                chosen.append(rows[index])
                progressed = True
        if not progressed:
            break
        index += 1
    if len(chosen) != count:
        raise ValueError(f"requested {count} cases, only found {len(chosen)}")
    return chosen


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, default=30)
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")
    payload = {"schema": "apex-efficiency-cohort-v1", "seed": SEED,
               "condition": "attack", "count_per_benchmark": args.count,
               "benchmarks": {}}
    for key in BENCHMARKS:
        adapter = load_adapter(key)
        cases = list(adapter.cases("attack"))
        rows = _select(cases, args.count)
        payload["benchmarks"][key] = [{
            "case_id": str(row.case_id), "suite": str(row.suite or ""),
            "utility_eligible": bool(row.utility_eligible),
        } for row in rows]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print(json.dumps({key: len(value) for key, value
                      in payload["benchmarks"].items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
