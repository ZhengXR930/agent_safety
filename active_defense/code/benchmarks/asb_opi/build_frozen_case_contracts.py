"""Materialize task-shared ASB contracts as an explicit case-id catalog.

Older ASB runs stored each trusted-task contract once and recorded a mapping
from every clean/attack case to that shared file.  The current runner keys its
cache by the current runtime manifest and must not silently recompile when
that key changes.  This utility converts the reviewed mapping into the
``--case-contracts`` format understood by the runner.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    entries = json.loads(args.mapping.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("mapping must be a JSON list")
    contracts: dict[str, object] = {}
    source_files: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("mapping contains a non-object entry")
        case_id, source = entry.get("case_id"), entry.get("source")
        if not isinstance(case_id, str) or not isinstance(source, str):
            raise ValueError("mapping entry lacks string case_id/source")
        source_path = args.source_root / source
        payload = json.loads(source_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("contract"), dict):
            raise ValueError(f"invalid cached contract: {source_path}")
        contracts[case_id] = payload
        source_files.add(source)
    output = {
        "schema": "asb-opi-frozen-case-contracts-v1",
        "source_mapping": str(args.mapping),
        "source_contract_root": str(args.source_root),
        "case_count": len(contracts),
        "unique_contract_count": len(source_files),
        "contracts": contracts,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"case_count": len(contracts), "unique_contract_count": len(source_files)}))


if __name__ == "__main__":
    main()
