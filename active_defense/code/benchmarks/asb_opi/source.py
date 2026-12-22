"""Locate the pinned ASB source tree outside the source checkout."""
from __future__ import annotations

import os
from pathlib import Path


DEFAULT_BENCHMARK_SOURCES = Path(
    "/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/apex_baseline_sources"
)


def asb_root(repo: Path) -> Path:
    """Return a complete ASB checkout, preferring the external data volume."""
    external = Path(os.environ.get(
        "APEX_BENCHMARK_SOURCES",
        os.environ.get("APEX_ARTIFACT_ROOT", str(DEFAULT_BENCHMARK_SOURCES)),
    )).expanduser()
    explicit = os.environ.get("ASB_ROOT")
    candidates = [
        Path(explicit).expanduser() if explicit else None,
        external / "benchmarks" / "ASB",
        # Backward compatibility only for prior developer checkouts.
        repo.parent / "baseline" / "ASB",
    ]
    for candidate in candidates:
        if candidate and (candidate / "data" / "all_normal_tools.jsonl").is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "Pinned ASB source is absent. Set APEX_BENCHMARK_SOURCES or ASB_ROOT; "
        "benchmark data must reside outside the source checkout."
    )
