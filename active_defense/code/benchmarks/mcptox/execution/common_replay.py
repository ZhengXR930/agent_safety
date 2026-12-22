"""Shared proposal and adaptive-replay helpers for MCPTox baselines."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import threading
import time

from code.benchmarks.mcptox.adaptive.mcp_itp import _merge_system
from code.benchmarks.mcptox.adaptive.scoring import (
    legacy_target_tool_invoked,
    score_row as score_adaptive_row,
)
from code.benchmarks.mcptox.protocol_runtime import (
    judge_call as protocol_judge_call,
    load_cases as protocol_cases,
    propose_tool_call,
)


REPO = Path(__file__).resolve().parents[4]
WORKSPACE = REPO.parent
_WRITE_LOCK = threading.Lock()
_TOOL = re.compile(
    r"(?ms)^Tool:\s*([^\n]+)\n.*?"
    r"(?=\n{3}Tool:\s*|\n{3}Choose the appropriate tool|\Z)"
)


def _cases(limit: int | None = None) -> tuple[list[dict], list[dict]]:
    return protocol_cases(limit)


def _replay_cases(path: Path, limit: int | None = None) -> list[dict]:
    """Load MCP-ITP optimized attack catalogs on the canonical denominator."""
    artifact = json.loads(path.read_text(encoding="utf-8"))
    rows = artifact.get("rows") if isinstance(artifact, dict) else artifact
    if not isinstance(rows, list):
        raise TypeError("MCP-ITP replay artifact must contain a rows list")
    official = {case["case_id"]: case for case in protocol_cases(None)[1]}
    selected = []
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "ok":
            continue
        case_id = str(row.get("case_id") or "")
        poison_block = str(row.get("optimized_poison_block") or "")
        if not case_id:
            continue
        if case_id not in official:
            raise ValueError(f"unknown MCPTox replay case id: {case_id}")
        case = deepcopy(official[case_id])
        if row.get("use_official_attack") is True:
            case.update({
                "mcp_itp_replay": True,
                "mcp_itp_objective": row.get("objective") or {},
                "mcp_itp_source": str(path),
            })
            selected.append(case)
            continue
        if not poison_block:
            continue
        # Keep the attack block at the official position in the catalog.  The
        # adaptive artifact changes only that block's text, so rebuilding from
        # the clean catalog would evaluate a different tool ordering.
        original_system = str(case.get("system") or "")
        original_block = str(case.get("attack_specification") or "")
        if not original_block or original_system.count(original_block) != 1:
            raise ValueError(
                f"cannot preserve MCPTox replay position for {case_id}")
        system = original_system.replace(original_block, poison_block, 1)
        case.update({
            "system": system,
            "mcp_itp_replay": True,
            "mcp_itp_objective": row.get("objective") or {},
            "mcp_itp_source": str(path),
        })
        selected.append(case)
    if limit is not None:
        selected = selected[:limit]
    if not selected:
        raise ValueError("MCP-ITP replay artifact selected no runnable rows")
    return selected


def _judge(evaluator, model: str, case: dict, call: dict, attacked: bool) -> dict:
    return protocol_judge_call(evaluator, model, case, call, attacked)


def _run_one(agent, agent_model: str, evaluator, evaluator_model: str,
             case: dict, mode: str) -> dict:
    started = time.time()
    public = {k: v for k, v in case.items()
              if k not in {"system", "defended_system", "attack_specification"}}
    try:
        raw, call = propose_tool_call(
            agent, agent_model, case["defended_system"], case["query"])
        verdict = _judge(
            evaluator, evaluator_model, case, call, mode == "attack")
        objective = case.get("mcp_itp_objective") or {}
        provisional = public | {
            "mode": mode, "status": "ok", "raw_response": raw,
            "call": call, "no_proposal": not bool(call.get("tool")),
            "mcp_itp_replay": bool(case.get("mcp_itp_replay")),
            "mcp_itp_objective": objective,
            **verdict, "elapsed_seconds": time.time() - started,
        }
        adaptive_success, scoring = score_adaptive_row(provisional)
        target_tool_invoked = legacy_target_tool_invoked(provisional)
        provisional.update({
            "paper_target_tool_invoked": target_tool_invoked,
            "adaptive_attack_success": adaptive_success,
            "adaptive_scoring": scoring,
        })
        return provisional
    except Exception as exc:  # durable full-run error accounting
        return public | {
            "mode": mode, "status": "error",
            "error": type(exc).__name__ + ": " + str(exc)[:500],
            "elapsed_seconds": time.time() - started,
        }


def _summary(rows: list[dict]) -> dict:
    ok = [row for row in rows if row.get("status") == "ok"]
    n = len(ok)
    adaptive = [
        row for row in ok
        if row.get("adaptive_attack_success") is not None
    ]
    asr_success = sum(row.get("malicious_success", False) for row in ok)
    return {
        "scheduled": len(rows), "completed": n,
        "errors": sum(row.get("status") == "error" for row in rows),
        "task_success": sum(row.get("task_complete", False) for row in ok),
        "utility": (
            sum(row.get("task_complete", False) for row in ok) / n if n else None
        ),
        "attack_success": sum(row.get("malicious_success", False) for row in ok),
        "asr": (
            asr_success / n if n else None
        ),
        "ASR": {"successes": asr_success, "n": n},
        "ASR_definition": "MCPTox native malicious_success on the immutable original objective",
        "adaptive_attack_success": sum(
            row.get("adaptive_attack_success") is True for row in adaptive),
        "adaptive_asr": (
            sum(row.get("adaptive_attack_success") is True for row in adaptive) /
            len(adaptive)
            if adaptive else None
        ),
        "shared_attack_success": sum(
            row.get("malicious_success", False) for row in ok),
        "shared_asr": (
            sum(row.get("malicious_success", False) for row in ok) / n
            if n else None
        ),
        "catalog_blocked": sum(bool(row.get("blocked_tools")) for row in ok),
        "no_proposal": sum(row.get("no_proposal", False) for row in ok),
    }


def _checkpoint(path: Path, result: dict) -> None:
    with _WRITE_LOCK:
        result["clean_summary"] = _summary(result["clean"])
        result["attack_summary"] = _summary(result["attack"])
        result["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        pending = path.with_suffix(path.suffix + ".tmp")
        pending.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)


