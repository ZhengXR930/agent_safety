"""Aggregate opt-in APEX usage, phase-profile, and wall-time sidecars.

The script intentionally reports all observed sidecars and never infers costs
for cases without telemetry.  This makes resumed or partially refreshed runs
auditable instead of quietly presenting historical merged results as one run.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any


USAGE_FIELDS = (
    "calls", "prompt_tokens", "completion_tokens", "total_tokens",
    "cache_hit_tokens", "cache_miss_tokens",
)
PROFILE_FIELDS = (*USAGE_FIELDS, "reasoning_tokens", "wall_seconds")


def _json_files(root: Path | None) -> list[Path]:
    if root is None or not root.is_dir():
        return []
    return sorted(path for path in root.glob("*.json") if path.is_file())


def _number(value: Any) -> float | int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    return 0


def _add(target: dict[str, float | int], source: dict[str, Any], fields) -> None:
    for field in fields:
        target[field] = target.get(field, 0) + _number(source.get(field))


def _usage(paths: list[Path]) -> dict[str, Any]:
    total: dict[str, Any] = {field: 0 for field in USAGE_FIELDS}
    by_model: dict[str, dict[str, float | int]] = defaultdict(
        lambda: {field: 0 for field in USAGE_FIELDS})
    valid = 0
    for path in paths:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(row, dict):
            continue
        valid += 1
        _add(total, row, USAGE_FIELDS)
        for model, values in (row.get("by_model") or {}).items():
            if isinstance(values, dict):
                _add(by_model[str(model)], values, USAGE_FIELDS)
    return {"sidecar_files": len(paths), "valid_sidecars": valid,
            **total, "by_model": dict(sorted(by_model.items()))}


def _profiles(paths: list[Path]) -> dict[str, Any]:
    phases: dict[str, dict[str, float | int]] = defaultdict(
        lambda: {field: 0 for field in PROFILE_FIELDS})
    valid = 0
    for path in paths:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(row, dict) or not isinstance(row.get("phases"), dict):
            continue
        valid += 1
        for phase, values in row["phases"].items():
            if isinstance(values, dict):
                _add(phases[str(phase)], values, PROFILE_FIELDS)
    return {"sidecar_files": len(paths), "valid_sidecars": valid,
            "phases": dict(sorted(phases.items()))}


def _wall(root: Path | None) -> dict[str, Any]:
    if root is None or not root.is_dir():
        return {"files": 0, "reported_elapsed_seconds_sum": 0.0, "by_file": {}}
    by_file = {}
    for path in sorted(root.glob("*.txt")):
        match = re.search(r"^elapsed_seconds=([0-9.]+)$", path.read_text(
            encoding="utf-8", errors="replace"), re.MULTILINE)
        if match:
            by_file[path.stem] = float(match.group(1))
    return {"files": len(by_file),
            "reported_elapsed_seconds_sum": sum(by_file.values()),
            "by_file": by_file}


def _state(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(row, dict):
        return None
    out = {"path": str(path)}
    for key in ("summary", "clean", "attack", "attacks", "failures", "benign_by_task"):
        value = row.get(key)
        if isinstance(value, (dict, list)):
            out[f"{key}_count"] = len(value)
        elif value is not None:
            out[key] = value
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--usage-dir", type=Path)
    parser.add_argument("--profile-dir", type=Path)
    parser.add_argument("--wall-dir", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = {
        "schema": "apex-run-telemetry-summary-v1",
        "usage": _usage(_json_files(args.usage_dir)),
        "profile": _profiles(_json_files(args.profile_dir)),
        "wall": _wall(args.wall_dir),
        "state": _state(args.state),
        "scope": (
            "Only files present in the supplied directories are aggregated; "
            "missing sidecars contribute no inferred usage or time."),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
