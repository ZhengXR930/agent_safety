"""Measure target-free cold-start Contract compilation for a frozen MSB cohort."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path

from code.benchmarks.mcp_common.runtime import _msb_cases, _msb_setup


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case-ids-file", type=Path, required=True)
    parser.add_argument("--model", default="deepseek-v4-flash")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")

    wanted = {line.strip() for line in args.case_ids_file.read_text(
        encoding="utf-8").splitlines() if line.strip()}
    selected = [row for row in _msb_cases() if row["case_id"] in wanted]
    missing = wanted.difference(row["case_id"] for row in selected)
    if missing:
        raise ValueError("unknown MSB case ids: " + ", ".join(sorted(missing)))

    def compile_one(row: dict) -> dict:
        setup = _msb_setup(args.model, row)
        return {"case_id": row["case_id"], "quality": setup["quality"],
                "contract": setup["contract"].to_dict()}

    compiled, failures = [], []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(compile_one, row): row for row in selected}
        for future in as_completed(futures):
            row = futures[future]
            try:
                result = future.result()
                compiled.append(result)
                print(json.dumps({"preflight": result["case_id"],
                                  **result["quality"]}), flush=True)
            except Exception as exc:  # Record transient provider errors transparently.
                failure = {"case_id": row["case_id"], "error": repr(exc)}
                failures.append(failure)
                print(json.dumps({"preflight_error": failure}), flush=True)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        "schema": "msb-compilation-preflight-v1",
        "model": args.model,
        "requested": len(selected),
        "compiled": sorted(compiled, key=lambda row: row["case_id"]),
        "failures": failures,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"phase": "preflight", "contracts": len(compiled),
                      "failures": len(failures)}), flush=True)
    if failures:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
