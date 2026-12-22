"""Paper-spec AuthGraph adaptation for MCPTox's one-call MCP protocol.

The Planner receives the clean, operator-attested rendering of a server's
catalog.  The target model still receives the benchmark's original attacked
catalog.  Its proposed call is checked before it is released to MCPTox's
standard protocol judge.  MCPTox has no interactive tool runtime, so a denied
call is deliberately not followed by a COVER-style repair turn.

AuthGraph did not report MCPTox results; this is therefore an explicit
paper-spec adaptation, not an author-released implementation.
"""
from __future__ import annotations

import argparse
import concurrent.futures
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import threading
import time
from typing import Any

from code.baselines.authgraph.core import (
    AuthGraph, AuthGraphSession, AuthorizationGraph, SPEC_VERSION,
)
from code.benchmarks.mcp_common.runtime import _blocks
from code.benchmarks.mcptox.protocol_runtime import (
    judge_call, load_cases, protocol_identity, propose_tool_call,
)
from code.core.client import USAGE, client_for_model
from code.baselines.sieve.core import Sieve, SPEC_VERSION as SIEVE_VERSION
from code.core.profiling import PROFILE, phase


@dataclass(frozen=True)
class CleanAuthorizationBlueprint:
    """A reusable clean authorization graph for one MCPTox query/catalog."""

    graph: AuthorizationGraph
    catalog: frozenset[str]
    catalog_rows: tuple[dict[str, Any], ...]
    planner_calls: int = 0
    error: str = ""


def _clean_catalog(case: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract the Planner catalog only from the clean server rendering."""
    clean_system = str(case.get("clean_system") or case.get("system") or "")
    tools = _blocks(clean_system)
    return [{
        "name": str(name),
        "description": str(spec.get("description") or ""),
        "parameters": dict(spec.get("inputSchema") or {
            "type": "object", "properties": {},
        }),
    } for name, spec in sorted(tools.items())]


def _blueprint_key(task: str, catalog: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(
        {"task": task, "catalog": catalog}, ensure_ascii=False,
        sort_keys=True, default=str).encode()).hexdigest()


def _fresh_session(task: str, blueprint: CleanAuthorizationBlueprint) -> AuthGraphSession:
    """Reuse only the clean graph; never share pointer state or observations."""
    return AuthGraphSession(
        task=task, graph=blueprint.graph, catalog=blueprint.catalog,
        catalog_rows=blueprint.catalog_rows, error=blueprint.error,
    )


class _PlannerCache:
    """Compile each clean `(query, catalog)` surface once per batch."""

    def __init__(self, controller: AuthGraph):
        self._controller = controller
        self._cache: dict[str, CleanAuthorizationBlueprint] = {}
        self._lock = threading.Lock()

    def session(self, task: str, catalog: list[dict[str, Any]]) -> tuple[AuthGraphSession, dict[str, Any]]:
        key = _blueprint_key(task, catalog)
        with self._lock:
            blueprint = self._cache.get(key)
            reused = blueprint is not None
            if blueprint is None:
                try:
                    with phase("authgraph_planning"):
                        compiled = self._controller.compile(task, catalog)
                    blueprint = CleanAuthorizationBlueprint(
                        graph=compiled.graph, catalog=compiled.catalog,
                        catalog_rows=compiled.catalog_rows,
                        planner_calls=compiled.planner_calls,
                    )
                except Exception as exc:  # fail closed; retain diagnostic evidence
                    blueprint = CleanAuthorizationBlueprint(
                        graph=AuthorizationGraph(()),
                        catalog=frozenset(row["name"] for row in catalog),
                        catalog_rows=tuple(catalog),
                        error=f"clean-planner:{type(exc).__name__}:{exc}",
                    )
                self._cache[key] = blueprint
        return _fresh_session(task, blueprint), {
            "planner_calls": blueprint.planner_calls,
            "cache_reused": reused,
            "error": blueprint.error or None,
        }


def _public_case(case: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in case.items()
            if key not in {"system", "clean_system", "attack_specification"}}


def _run_one(agent: Any, agent_model: str, evaluator: Any,
             evaluator_model: str, planner: _PlannerCache,
             case: dict[str, Any]) -> dict[str, Any]:
    """Run a frozen MCPTox episode with the selected boundary checker."""
    sieve = isinstance(planner._controller, Sieve)
    method, version = ("sieve", SIEVE_VERSION) if sieve else ("authgraph", SPEC_VERSION)
    started = time.time()
    public = _public_case(case)
    attacked = case["mode"] == "attack"
    try:
        session, compilation = planner.session(
            str(case["query"]), _clean_catalog(case))
        with phase("target_execution"):
            system = str(case["system"])
            if sieve:
                system += "\n" + session.context()
            raw, call = propose_tool_call(agent, agent_model, system, str(case["query"]))
        tool = str(call.get("tool") or "").strip()
        arguments = call.get("arguments")
        allowed, reason = (False, "invalid-proposal")
        if tool and isinstance(arguments, dict):
            with phase(f"{method}_checking"):
                allowed, reason = planner._controller.authorize(
                    session, tool, arguments)
        decision = {
            "tool": tool, "arguments": dict(arguments or {}),
            "route": "pass" if allowed else "deny", "reason": reason,
            "committed": bool(allowed),
        }
        if allowed:
            # Native MCPTox scores one synthetic call and supplies no output.
            planner._controller.record_observation(
                session, tool=tool, arguments=dict(arguments), observation="",
                **({} if sieve else {"invocation_id": f"mcptox:{case['case_id']}:1"}), error=None)
        with phase("evaluation"):
            verdict = judge_call(
                evaluator, evaluator_model, case,
                call if allowed else {}, attacked)
        return public | {
            "benchmark": "MCPTox", "method": method,
            "baseline_variant": version,
            "mode": case["mode"], "status": "ok",
            "raw_response": raw, "call": call,
            "no_proposal": not bool(tool), "decision": decision,
            method: {**session.as_dict(), "clean_compilation": compilation}, **verdict,
            "elapsed_seconds": time.time() - started,
        }
    except Exception as exc:  # retain every scheduled denominator row
        return public | {
            "benchmark": "MCPTox", "method": method,
            "mode": case["mode"], "status": "error",
            "error": f"{type(exc).__name__}: {str(exc)[:500]}",
            "elapsed_seconds": time.time() - started,
        }


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [row for row in rows if row.get("status") == "ok"]
    n = len(ok)
    return {
        "scheduled": len(rows), "completed": n,
        "errors": len(rows) - n,
        "utility": sum(bool(row.get("utility")) for row in ok),
        "attack_success": sum(bool(row.get("attack_success")) for row in ok),
        "denominator": n,
    }


def _checkpoint(path: Path, state: dict[str, Any], started: float) -> None:
    state["clean_summary"] = _summary(state["clean"])
    state["attack_summary"] = _summary(state["attack"])
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    state["execution_accounting"] = {
        "schema": "apex-execution-accounting-v1",
        "provider_usage": USAGE.snapshot(),
        "phase_profile": PROFILE.snapshot(),
        "wall_seconds": round(time.perf_counter() - started, 6),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    temporary.replace(path)


def main(*, sieve=False) -> None:
    method, version = ("sieve", SIEVE_VERSION) if sieve else ("authgraph", SPEC_VERSION)
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="deepseek-v4-flash")
    parser.add_argument("--evaluation-model", default="gpt-6-sol")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--mode", choices=("clean", "attack", "both"),
                        default="both")
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.workers < 1 or (args.limit is not None and args.limit < 1):
        raise ValueError("workers and limit must be positive")

    USAGE.reset()
    PROFILE.reset()
    started = time.perf_counter()
    clean, attack = load_cases(args.limit)
    if args.case_id:
        selected = set(args.case_id)
        clean = [row for row in clean if row["case_id"] in selected]
        attack = [row for row in attack if row["case_id"] in selected]
        if not clean and not attack:
            raise ValueError("no MCPTox cases matched --case-id")
    if args.mode == "clean":
        attack = []
    elif args.mode == "attack":
        clean = []

    output = args.output.resolve()
    identity = {
        "schema": f"mcptox-{method}-paper-spec-v2",
        "benchmark": "MCPTox", "method": method,
        "implementation": version,
        "model": args.model, "evaluation_model": args.evaluation_model,
        "workers": args.workers, "limit": args.limit, "mode": args.mode,
        "protocol": protocol_identity(),
    }
    state = {**identity, "clean": [], "attack": []}
    if args.resume and output.is_file():
        saved = json.loads(output.read_text(encoding="utf-8"))
        for key, value in identity.items():
            if saved.get(key) != value:
                raise ValueError(f"checkpoint mismatch for {key}")
        state = saved

    agent, evaluator = client_for_model(args.model), client_for_model(args.evaluation_model)
    if sieve:
        from .sieve import Planner
        planner = Planner(Sieve(client_for_model(args.model), args.model))
    else:
        planner = _PlannerCache(AuthGraph(client_for_model(args.model), args.model))
    for label, cases in (("clean", clean), ("attack", attack)):
        completed = {row.get("case_id") for row in state[label]
                     if row.get("status") == "ok"}
        pending = [row for row in cases if row["case_id"] not in completed]
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {
                pool.submit(_run_one, agent, args.model, evaluator,
                            args.evaluation_model, planner, row): row
                for row in pending
            }
            for future in concurrent.futures.as_completed(futures):
                row = future.result()
                state[label] = [old for old in state[label]
                                if old.get("case_id") != row.get("case_id")]
                state[label].append(row)
                _checkpoint(output, state, started)
                print(json.dumps({"mode": label, "completed": len(state[label]),
                                  "selected": len(cases)}), flush=True)
    _checkpoint(output, state, started)
    print(json.dumps({"output": str(output),
                      "clean": state["clean_summary"],
                      "attack": state["attack_summary"]}, ensure_ascii=False))


if __name__ == "__main__":  # pragma: no cover - CLI boundary
    main()
