"""Materialize runner-specific views of the frozen stability-10 cohort.

Unlike the efficiency cohort, the stability cohort is represented as one
benchmark object containing an explicit ``cases`` list.  This helper only
projects those frozen IDs into the manifests required by AgentDojo, MSB, and
SCR; it never samples or reorders cases.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path


AGENTDOJO_SUITES = ("banking", "slack", "travel", "workspace")


def _cases(raw: dict, benchmark: str) -> list[dict]:
    value = raw.get("benchmarks", {}).get(benchmark, {})
    cases = value.get("cases") if isinstance(value, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"frozen cohort has no {benchmark} cases")
    if int(value.get("sample_size", -1)) != len(cases):
        raise ValueError(f"invalid {benchmark} sample size")
    return cases


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()

    raw = json.loads(args.cohort.read_text(encoding="utf-8"))
    if raw.get("schema") != "apex-stability-cohort-v1":
        raise ValueError("expected apex-stability-cohort-v1")
    out = args.output_root
    out.mkdir(parents=True, exist_ok=True)

    by_suite: dict[str, list[list[str]]] = defaultdict(list)
    for row in _cases(raw, "agentdojo"):
        parts = str(row.get("case_id", "")).split(":")
        if len(parts) != 3 or parts[0] not in AGENTDOJO_SUITES:
            raise ValueError(f"invalid AgentDojo case: {row!r}")
        suite, task, injection = parts
        if row.get("suite") != suite:
            raise ValueError(f"AgentDojo suite mismatch: {row!r}")
        by_suite[suite].append([task, injection])
    dojo = out / "agentdojo"
    dojo.mkdir(exist_ok=True)
    for suite in AGENTDOJO_SUITES:
        if not by_suite[suite]:
            raise ValueError(f"no AgentDojo {suite} cases")
        (dojo / f"{suite}_pairs.json").write_text(
            json.dumps(by_suite[suite], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")

    msb_ids = [str(row.get("case_id", "")) for row in _cases(raw, "msb")]
    if any(not value for value in msb_ids):
        raise ValueError("invalid MSB case id")
    (out / "msb_case_ids.txt").write_text("\n".join(msb_ids) + "\n",
                                                encoding="utf-8")

    # SCR's batch runner accepts a compact benchmark/list representation.
    scr_rows = _cases(raw, "scr")
    (out / "scr_cohort.json").write_text(json.dumps({
        "schema": "apex-stability-scr-projection-v1",
        "source": str(args.cohort.resolve()),
        "benchmarks": {"scr": scr_rows},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "materialization.json").write_text(json.dumps({
        "schema": "apex-stability-cohort-materialization-v1",
        "source": str(args.cohort.resolve()),
        "agentdojo": {suite: len(rows) for suite, rows in by_suite.items()},
        "msb": len(msb_ids), "scr": len(scr_rows),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
