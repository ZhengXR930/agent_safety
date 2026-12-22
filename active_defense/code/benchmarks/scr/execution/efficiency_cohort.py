"""Validated loading of the frozen SCR efficiency cohort."""
from __future__ import annotations

import json
from pathlib import Path


SUITES = frozenset(("capflow", "authblur", "trustlift"))


def load_efficiency_cohort(path: Path) -> dict[str, set]:
    """Return selected case IDs per SCR suite from a frozen cohort artifact."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw.get("benchmarks", {}).get("scr")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"no SCR cohort rows in {path}")
    selected: dict[str, set] = {suite: set() for suite in SUITES}
    for row in rows:
        suite = str(row.get("suite") or "")
        prefix, marker, value = str(row.get("case_id") or "").partition(":")
        if suite not in SUITES or prefix != suite or not marker or not value:
            raise ValueError(f"invalid SCR cohort row: {row!r}")
        selected[suite].add(int(value) if suite != "trustlift" else value)
    return selected
