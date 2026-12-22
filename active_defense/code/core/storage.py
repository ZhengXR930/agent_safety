"""External storage locations for benchmark data, results, and run logs."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re


DEFAULT_ARTIFACT_ROOT = Path(
    "/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/apex_baseline_sources"
)

_METHOD_NAMES = {
    "ours": "Ours",
    "undefended": "Undefended",
    "agentshield": "AgentShield",
    "camel": "CaMeL",
    "clawguard": "ClawGuard",
    "drift": "DRIFT",
    "dynamic_guardian": "DynamicGuardian",
    "ipiguard": "IPIGuard",
    "mcp_guard": "MCPGuard",
    "melon": "MELON",
    "pipelock": "Pipelock",
    "progent": "Progent",
    "spotlighting": "Spotlighting",
    "stackone": "StackOne",
    "taskshield": "TaskShield",
    "tool_filter": "ToolFilter",
}


def artifact_root() -> Path:
    return Path(os.environ.get(
        "APEX_ARTIFACT_ROOT", str(DEFAULT_ARTIFACT_ROOT)
    )).expanduser().resolve()


def baseline_name(method: str) -> str:
    return _METHOD_NAMES.get(method, method)


def _safe_component(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._") or "run"


def default_result_output(benchmark: str, method: str, model: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return (artifact_root() / "results" / _safe_component(benchmark) /
            baseline_name(method) / _safe_component(model) / "runs" / stamp)


def run_log_path(benchmark: str, method: str, output: Path) -> Path:
    return (artifact_root() / "logs" / _safe_component(benchmark) /
            baseline_name(method) / f"{_safe_component(output.name)}.log")


def event_log_path(benchmark: str, method: str, output: Path) -> Path:
    return (artifact_root() / "logs" / _safe_component(benchmark) /
            baseline_name(method) / f"{_safe_component(output.name)}.events.jsonl")
