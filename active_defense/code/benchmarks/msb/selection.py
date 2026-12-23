"""Exact MSB cohort selection shared by the native runners."""
import json
from pathlib import Path


def select_cases(cases, case_ids=None, case_ids_file: Path | None = None):
    ids = list(case_ids or ())
    if case_ids_file is not None:
        raw = case_ids_file.read_text(encoding="utf-8-sig").strip()
        if raw.startswith(("[", "{")):
            values = json.loads(raw)
            if isinstance(values, dict):
                values = values.get("case_ids")
        else:
            values = [line.strip() for line in raw.splitlines() if line.strip()]
        if not isinstance(values, list) or not values:
            raise ValueError("Expected a nonempty list of MSB case IDs")
        ids.extend(values)
    if any(not isinstance(i, str) or not i.strip() for i in ids):
        raise ValueError("MSB case IDs must be nonempty strings")
    requested = {i.strip() for i in ids}
    if requested:
        missing = requested.difference(row["case_id"] for row in cases)
        if missing:
            raise ValueError(f"MSB IDs absent from selected cohort: {sorted(missing)[:3]}")
        cases = [row for row in cases if row["case_id"] in requested]
    if not cases:
        raise ValueError("MSB selection is empty")
    return cases
