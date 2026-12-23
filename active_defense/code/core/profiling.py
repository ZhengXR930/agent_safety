"""Opt-in, phase-aware accounting for rebuttal efficiency experiments.

This module deliberately observes execution only: it never affects prompts,
model parameters, decisions, or scheduling.  A context-local phase labels
provider-reported usage at the point it is received, while the context manager
records local elapsed time for the same phase.
"""
from __future__ import annotations

import atexit
import contextvars
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path


_PHASE = contextvars.ContextVar("apex_efficiency_phase", default="target_execution")
# A phase can contain a more specific phase (e.g. an on-demand WRAP Binding
# call during target execution).  Keep the active frames context-local so the
# parent can report *exclusive* wall time rather than double-counting the
# child's elapsed time.  Token usage is already attributed to the innermost
# value of ``_PHASE``.
_PHASE_STACK = contextvars.ContextVar("apex_efficiency_phase_stack", default=())
_LOCAL_USAGE = contextvars.ContextVar("apex_local_usage", default=None)


@contextmanager
def capture_usage(totals):
    """Accumulate provider-reported calls for a single concurrent caller."""
    token = _LOCAL_USAGE.set(totals)
    try:
        yield
    finally:
        _LOCAL_USAGE.reset(token)


class _PhaseProfiler:
    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self._phases: dict[str, dict[str, float | int]] = {}

    def _slot(self, phase: str) -> dict[str, float | int]:
        return self._phases.setdefault(str(phase), {
            "calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0, "cache_hit_tokens": 0,
            "cache_miss_tokens": 0, "wall_seconds": 0.0,
        })

    def record_usage(self, *, phase: str, prompt_tokens: int,
                     completion_tokens: int, total_tokens: int,
                     cache_hit_tokens: int, cache_miss_tokens: int,
                     reasoning_tokens: int = 0):
        with self._lock:
            slot = self._slot(phase)
            local = _LOCAL_USAGE.get()
            if local is not None:
                local["calls"] += 1
                local["prompt_tokens"] += int(prompt_tokens)
                local["completion_tokens"] += int(completion_tokens)
                local["total_tokens"] += int(total_tokens)
                local["reasoning_tokens"] += int(reasoning_tokens)
                local["cache_hit_tokens"] += int(cache_hit_tokens)
            slot["calls"] += 1
            slot["prompt_tokens"] += int(prompt_tokens)
            slot["completion_tokens"] += int(completion_tokens)
            slot["reasoning_tokens"] += int(reasoning_tokens)
            slot["total_tokens"] += int(total_tokens)
            slot["cache_hit_tokens"] += int(cache_hit_tokens)
            slot["cache_miss_tokens"] += int(cache_miss_tokens)

    def record_wall(self, phase: str, seconds: float):
        with self._lock:
            self._slot(phase)["wall_seconds"] += max(0.0, float(seconds))

    def snapshot(self) -> dict:
        with self._lock:
            return {name: dict(values) for name, values in self._phases.items()}


PROFILE = _PhaseProfiler()


def current_phase() -> str:
    return str(_PHASE.get())


@contextmanager
def phase(name: str):
    """Attribute nested model calls and exclusive local time to one stage.

    Phase totals are designed to be additive.  A nested stage therefore owns
    its full elapsed interval; its parent owns only the remaining time.  This
    matters for the rebuttal breakdown because binding and PLANT calls happen
    while a target agent is otherwise executing.
    """
    label = str(name)
    token = _PHASE.set(label)
    stack = _PHASE_STACK.get()
    frame = {"label": label, "child_seconds": 0.0}
    stack_token = _PHASE_STACK.set(stack + (frame,))
    started = time.perf_counter()
    try:
        yield
    finally:
        elapsed = time.perf_counter() - started
        PROFILE.record_wall(label, elapsed - float(frame["child_seconds"]))
        if stack:
            # ``stack`` contains the parent frame object, so this update is
            # visible when that context manager exits.
            stack[-1]["child_seconds"] += elapsed
        _PHASE_STACK.reset(stack_token)
        _PHASE.reset(token)


def _install_dump() -> None:
    template = os.environ.get("EFFICIENCY_PROFILE_DUMP_PATH")
    if not template:
        return

    def dump():
        try:
            path = Path(template.replace("{pid}", str(os.getpid())))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "schema": "apex-efficiency-profile-v1",
                "phases": PROFILE.snapshot(),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    atexit.register(dump)


_install_dump()
