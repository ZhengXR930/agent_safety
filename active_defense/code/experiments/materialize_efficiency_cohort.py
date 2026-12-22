"""Materialize runner-specific views of a frozen efficiency cohort.

The canonical cohort is deliberately runner-agnostic.  This utility creates
the small, validated manifest files required by benchmark runners without
choosing new episodes.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
AGENTDOJO_DATA = REPO / "code" / "benchmarks" / "agentdojo" / "data"
AGENTDOJO_SUITES = ("banking", "slack", "travel", "workspace")


def _rows(raw: dict, benchmark: str, count: int) -> list[dict]:
    rows = raw.get("benchmarks", {}).get(benchmark)
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError(
            f"cohort has {len(rows) if isinstance(rows, list) else 0} "
            f"{benchmark} rows; expected exactly {count}")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--count", type=int, required=True)
    args = parser.parse_args()
    raw = json.loads(args.cohort.read_text(encoding="utf-8"))
    if int(raw.get("count_per_benchmark", -1)) != args.count:
        parser.error("cohort count_per_benchmark does not match --count")
    agentdojo_rows = _rows(raw, "agentdojo", args.count)
    msb_rows = _rows(raw, "msb", args.count)
    by_suite: dict[str, list[list[str]]] = defaultdict(list)
    for row in agentdojo_rows:
        suite, task, injection = str(row["case_id"]).split(":", 2)
        if suite not in AGENTDOJO_SUITES or str(row.get("suite")) != suite:
            raise ValueError(f"invalid AgentDojo cohort row: {row!r}")
        pair = [task, injection]
        canonical = json.loads((AGENTDOJO_DATA / f"{suite}_pairs.json").read_text(
            encoding="utf-8"))
        if pair not in canonical:
            raise ValueError(f"AgentDojo pair absent from canonical manifest: {row!r}")
        by_suite[suite].append(pair)
    out = args.output_root
    dojo = out / "agentdojo"
    dojo.mkdir(parents=True, exist_ok=True)
    for suite in AGENTDOJO_SUITES:
        rows = by_suite[suite]
        if not rows:
            raise ValueError(f"cohort has no AgentDojo rows for {suite}")
        (dojo / f"{suite}_pairs.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    msb_ids = []
    for row in msb_rows:
        value = str(row.get("case_id") or "")
        if not value:
            raise ValueError(f"invalid MSB cohort row: {row!r}")
        msb_ids.append(value)
    (out / "msb_case_ids.txt").write_text("\n".join(msb_ids) + "\n",
                                                encoding="utf-8")
    # These runners accept canonical JSON lists. Keeping the projections
    # beside the AgentDojo/MSB views prevents a driver from selecting a new
    # sample and makes the frozen cohort directly auditable.
    projections = {}
    for benchmark in ("mcptox", "asb_opi", "skillinject"):
        selected = _rows(raw, benchmark, args.count)
        values = [str(row.get("case_id") or "") for row in selected]
        if any(not value for value in values):
            raise ValueError(f"invalid {benchmark} cohort row")
        (out / f"{benchmark}_case_ids.json").write_text(
            json.dumps(values, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        projections[benchmark] = len(values)
        if benchmark == "skillinject":
            (out / "skillinject_pairs.json").write_text(
                json.dumps([value.replace(":", "_") for value in values],
                           ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
    (out / "materialization.json").write_text(json.dumps({
        "schema": "apex-efficiency-cohort-materialization-v1",
        "source": str(args.cohort.resolve()), "count": args.count,
        "agentdojo": {key: len(value) for key, value in by_suite.items()},
        "msb": len(msb_ids),
        **projections,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
