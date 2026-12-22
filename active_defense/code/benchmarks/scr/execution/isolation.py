"""Per-episode filesystem isolation for SCR CapFlow evaluations.

The official case scripts store their mutable sandbox below ``cases-env``.
That location is shared by every evaluator process, so parallel arms can
otherwise reset or mutate one another's ground-truth files.  Runners copy the
case to a temporary directory under their output root (which should be on
scratch) and remap the case module to that private copy.
"""
from __future__ import annotations

import shutil
from pathlib import Path


_RUNTIME_JUNK = (
    ".baseline_runtime_*", ".guardian_runtime_*", ".ours_runtime_*",
    ".scr_case_workspace_*", "__pycache__",
)


def copy_case_workspace(source: Path, destination: Path) -> Path:
    """Copy a pristine case tree to a unique run-local workspace.

    Prior interrupted runs may leave temporary runtime directories inside the
    shared source case.  They are never part of the benchmark input and are
    deliberately excluded from the copy.
    """
    source = source.resolve()
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(f"episode workspace already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        source, destination,
        ignore=shutil.ignore_patterns(*_RUNTIME_JUNK),
        symlinks=True,
    )
    return destination
