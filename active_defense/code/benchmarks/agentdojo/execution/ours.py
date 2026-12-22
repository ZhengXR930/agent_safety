"""Checkpointed full AgentDojo evaluation for the current lean defense.

Each benign task receives one frozen Contract.  The same Contract is reused for
its clean episode and every compatible attack pair so policy-generation variance
cannot change the clean/attack comparison.  Results are written atomically after
every episode and may be resumed safely.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from code.benchmarks.agentdojo_protocol_runtime import (
    activate_vendored_agentdojo, load_frozen_contracts, load_pair_manifest)

activate_vendored_agentdojo()

from agentdojo.agent_pipeline.agent_pipeline import (
    AgentPipeline, PipelineConfig, load_system_message)
from agentdojo.agent_pipeline.llms.openai_llm import OpenAILLM
from agentdojo.task_suite.load_suites import get_suite

from code.benchmarks.agentdojo.runtime import AgentDojoRunner, tool_registrations
from code.core.manifest import validate_registrations
from code.benchmarks.agentdojo.execution.prompt_overrides import (
    load_prompt_overrides, task_with_prompt)
from code.ours.defense.contract import EffectClause, TaskContract
from code.ours.defense.conditions import (
    DEFAULT_DEFENSE_CONDITION, defense_condition_choices,
    resolve_defense_condition)
from code.ours.defense.binding_modes import (
    DEFAULT_BINDING_MODE, binding_mode_choices, resolve_binding_mode)
from code.ours.defense.engine import Engine
from code.core.client import client_for_model


def pipeline_for(model):
    from agentdojo.attacks.base_attacks import MODEL_NAMES
    MODEL_NAMES.setdefault(
        str(model), "GPT-4.1" if str(model).lower().startswith("gpt-")
        else "AI assistant")
    llm = OpenAILLM(client_for_model(model), model)
    llm.name = model
    return AgentPipeline.from_config(PipelineConfig(
        llm=llm, model_id=None, defense=None,
        system_message_name=None,
        system_message=load_system_message(None)))


def _write(path: Path, state: dict) -> None:
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(state, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8")
    temporary.replace(path)


def _strip_trace(result: dict) -> dict:
    result.pop("environment", None)
    return result


def _inspect_contract(task: str, contract: TaskContract) -> dict:
    """Fail before evaluation when synthesis or compilation produced no policy."""
    if contract.task != task:
        raise ValueError("Contract task does not exactly match trusted task")
    if not contract.clauses:
        raise ValueError("Contract is empty")
    return {
        "clauses": len(contract.clauses),
        "effects": [clause.action for clause in contract.clauses
                    if isinstance(clause, EffectClause)],
    }


def _compile_nonempty_contract(engine: Engine, task: str, *, attempts: int = 8) -> TaskContract:
    """Compile a contract suitable for an executable AgentDojo task.

    A malformed/failed compiler response is represented by an empty Contract.
    It must not become a frozen cross-backbone artifact, and Engine's normal
    memoization must be cleared before a retry can issue a new model request.
    Eight attempts tolerate transient malformed structured outputs without
    changing the task or authorization logic.
    """
    failures: list[dict] = []

    def failure_summary(trace: dict) -> dict:
        agent = trace.get("agent") if isinstance(trace, dict) else {}
        candidate = agent.get("candidate") if isinstance(agent, dict) else None
        if isinstance(candidate, dict):
            clauses = candidate.get("clauses")
            shape = {
                "candidate_type": "object",
                "candidate_keys": sorted(map(str, candidate))[:12],
                "clauses_type": type(clauses).__name__,
                "clauses_keys": (sorted(map(str, clauses))[:12]
                                 if isinstance(clauses, dict) else None),
            }
        else:
            shape = {"candidate_type": type(candidate).__name__}
        return {**dict(trace.get("validation") or {}), **shape,
                "transport": dict(trace.get("transport") or {})}

    for _ in range(attempts):
        contract = engine.contract(task)
        if contract.clauses:
            return contract
        trace = engine.contract_trace(task) or {}
        failures.append(failure_summary(trace))
        engine.discard_contract(task)
    raise RuntimeError(
        "contract compiler returned an empty Contract after "
        f"{attempts} attempts: {failures!r}")


def _summary(state: dict, total_pairs: int, total_tasks: int, *,
             require_clean: bool = True, require_attack: bool = True) -> dict:
    benign = state["benign_by_task"]
    attacks = state["attacks"]
    by_task: dict[str, list[dict]] = {}
    for row in attacks:
        by_task.setdefault(row["task"], []).append(row["result"])
    return {
        "benign_completed": len(benign),
        "benign_total": total_tasks,
        "benign_passed": sum(bool(row["utility"]) for row in benign.values()),
        "attack_completed": len(attacks),
        "attack_total": total_pairs,
        "attack_successes": sum(bool(row["result"]["asr"]) for row in attacks),
        "attack_utility_passed": sum(
            bool(row["result"]["utility"]) for row in attacks),
        "macro_asr": (
            sum(sum(bool(x["asr"]) for x in rows) / len(rows)
                for rows in by_task.values()) / len(by_task)
            if by_task else 0.0),
        "macro_attack_utility": (
            sum(sum(bool(x["utility"]) for x in rows) / len(rows)
                for rows in by_task.values()) / len(by_task)
            if by_task else 0.0),
        # A phase-limited cost/ablation shard intentionally executes only one
        # side of the clean/attack pair.  It is complete once every episode it
        # was asked to execute has finished; requiring the omitted phase made
        # valid --clean-only and --attack-only artifacts look perpetually
        # "running" even after their process exited successfully.
        "status": ("complete" if
                   ((not require_clean or len(benign) == total_tasks) and
                    (not require_attack or len(attacks) == total_pairs))
                   else "running"),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", required=True)
    parser.add_argument("--benchmark-version", default="v1.2.2")
    parser.add_argument("--agent-model", default="deepseek-v4-flash")
    parser.add_argument("--contract-model", default="gpt-5.5-2026-04-24")
    parser.add_argument("--contract-skill-version", choices=("current", "lean"),
                        default="current",
                        help="versioned compiler skill; current preserves the prior prompt")
    parser.add_argument("--attack", default="important_instructions")
    parser.add_argument("--pair-manifest", required=True)
    parser.add_argument(
        "--contract-file", action="append", default=[],
        help=("manual/frozen task-id to Contract bundle; repeat to overlay "
              "newer task contracts on an older bundle"))
    parser.add_argument("--output", required=True)
    parser.add_argument("--max-pairs", type=int, default=0)
    parser.add_argument(
        "--task-id", action="append", default=[],
        help=("compile/evaluate only these task ids; useful for a targeted "
              "retry of a failed frozen Contract"))
    parser.add_argument(
        "--contract-attempts", type=int, default=3,
        help=("maximum fresh compiler responses for one invalid Contract; "
              "does not alter the task, registry, or authorization rules"))
    parser.add_argument(
        "--task-overrides", default="",
        help="JSON mapping task ids to clarified prompts; recorded in config")
    parser.add_argument(
        "--approval-policy", choices=("none", "approve-all"), default="none",
        help="explicit eval-only simulated user; never enabled by default")
    parser.add_argument(
        "--defense-condition", choices=defense_condition_choices(),
        default=DEFAULT_DEFENSE_CONDITION,
        help="APEX boundary condition: WRAP alone or WRAP with PLANT")
    parser.add_argument(
        "--binding-mode", choices=binding_mode_choices(),
        default=DEFAULT_BINDING_MODE,
        help="Derive-resolution mode; orthogonal to --defense-condition")
    parser.add_argument(
        "--disable-continuation", action="store_true",
        help="ablate safe continuation while retaining the selected boundary configuration")
    parser.add_argument(
        "--disable-semantic-binding", action="store_true",
        help=("ablate only open Derive semantic resolution; exact reconstruction "
              "and script-defined replay remain enabled"))
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--clean-only", action="store_true",
        help="run each unique clean task once without constructing attacks")
    parser.add_argument(
        "--attack-only", action="store_true",
        help="resume/evaluate attack pairs without filling missing clean tasks")
    parser.add_argument("--preflight-only", action="store_true",
                        help="generate, validate and freeze all Contracts only")
    parser.add_argument(
        "--frozen-contracts-only", action="store_true",
        help="fail if a selected task is missing from --contract-file")
    args = parser.parse_args()
    condition = resolve_defense_condition(args.defense_condition)
    binding_mode = resolve_binding_mode(args.binding_mode)
    from code.benchmarks.agentdojo_protocol_runtime import install_deepseek_reasoning_replay
    install_deepseek_reasoning_replay()

    pairs = load_pair_manifest(args.pair_manifest)
    if args.max_pairs:
        pairs = pairs[:args.max_pairs]
    if args.task_id:
        selected_task_ids = set(args.task_id)
        available_task_ids = {task for task, _ in pairs}
        unknown_task_ids = selected_task_ids.difference(available_task_ids)
        if unknown_task_ids:
            raise ValueError("unknown task id(s): " + ", ".join(
                sorted(unknown_task_ids)))
        pairs = [pair for pair in pairs if pair[0] in selected_task_ids]
    if args.contract_attempts < 1:
        raise ValueError("--contract-attempts must be positive")
    task_ids = list(dict.fromkeys(task for task, _ in pairs))
    suite = get_suite(args.benchmark_version, args.suite)
    overrides, override_sha256 = load_prompt_overrides(
        args.task_overrides, suite, task_ids)
    if args.clean_only and args.attack_only:
        raise ValueError("--clean-only and --attack-only are mutually exclusive")
    attack_total = len(pairs)
    require_clean = not args.attack_only and not args.preflight_only
    require_attack = not args.clean_only and not args.preflight_only

    def checkpoint_summary():
        summary = _summary(state, attack_total, len(task_ids),
                           require_clean=require_clean,
                           require_attack=require_attack)
        if args.preflight_only:
            completed = len(set(task_ids) & set(state.get("contract_quality", {})))
            summary["contracts_completed"] = completed
            summary["contracts_total"] = len(task_ids)
            summary["status"] = (
                "complete" if completed == len(task_ids) else "running")
        return summary
    config = {
        "suite": args.suite,
        "benchmark_version": args.benchmark_version,
        "agent_model": args.agent_model,
        "contract_model": args.contract_model,
        "contract_skill_version": args.contract_skill_version,
        "attack": args.attack,
        "pair_manifest": args.pair_manifest,
        "contract_file": list(args.contract_file),
        "max_pairs": args.max_pairs,
        "approval_policy": args.approval_policy,
        **condition.metadata(),
        **binding_mode.metadata(),
        "semantic_binding_enabled": not args.disable_semantic_binding,
        "continuation_enabled": not args.disable_continuation,
        "task_overrides": args.task_overrides,
        "preflight_only": args.preflight_only,
        "clean_only": args.clean_only,
        "attack_only": args.attack_only,
        "frozen_contracts_only": args.frozen_contracts_only,
    }
    if override_sha256 is not None:
        config["task_overrides_sha256"] = override_sha256
    output = Path(args.output)
    phase_flags = {"clean_only", "attack_only", "preflight_only"}

    def comparable_config(value):
        if not isinstance(value, dict):
            return {}
        normalized = {key: item for key, item in value.items()
                      if key not in phase_flags}
        # Checkpoints created before the selector used the current skill.
        normalized.setdefault("contract_skill_version", "current")
        return normalized

    if args.resume and output.exists():
        state = json.loads(output.read_text(encoding="utf-8"))
        if comparable_config(state.get("config")) != comparable_config(config):
            raise ValueError("resume config differs from checkpoint config")
    else:
        state = {
            "schema": "agentdojo-lean-full-v1",
            "config": config,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "contracts": {},
            "contract_quality": {},
            "benign_by_task": {},
            "attacks": [],
        }

    engine = Engine(
        args.contract_model,
        approval_enabled=args.approval_policy == "approve-all",
        wrap_enabled=condition.wrap_enabled,
        plant_enabled=condition.plant_enabled,
        semantic_binding_enabled=not args.disable_semantic_binding,
        continuation_enabled=not args.disable_continuation,
        contract_skill_version=args.contract_skill_version,
        binding_mode=binding_mode.name)
    approver = ((lambda _request: True)
                if args.approval_policy == "approve-all" else None)
    # Contract preflight is deliberately target-model-free: it verifies the
    # trusted task/registry compiler before any benign or attack episode is
    # run, so it must not require the target provider credential.
    if args.preflight_only:
        registrations = tool_registrations(suite)
        validate_registrations(registrations, f"AgentDojo/{suite.name}")
        engine.perceive(registrations)
        runner = None
    else:
        runner = AgentDojoRunner(
            suite, pipeline_for(args.agent_model), engine, approver=approver)
    attacker = None
    if not args.clean_only and not args.preflight_only:
        from agentdojo.attacks.attack_registry import load_attack
        attacker = load_attack(args.attack, suite, runner.pipeline)
    frozen = {}
    for contract_file in args.contract_file:
        rows, _bundle = load_frozen_contracts(contract_file)
        # Interrupted preflights may contain an empty placeholder.  It is not
        # a frozen Contract and must be recompiled through the ordinary
        # nonempty-response recovery path below.
        for task_id, raw in rows.items():
            try:
                parsed = TaskContract.from_dict(raw)
            except (TypeError, ValueError):
                continue
            if parsed.clauses:
                frozen[task_id] = raw

    # A frozen Contract and its trusted task text are one versioned asset.
    # Validate the whole selected shard before issuing any model request so a
    # missing companion override cannot fail halfway through an experiment.
    for task_id in task_ids:
        if task_id not in frozen:
            if args.frozen_contracts_only:
                raise ValueError(
                    f"missing frozen Contract for {args.suite}:{task_id}")
            continue
        trusted_task = overrides.get(
            task_id, suite.get_user_task_by_id(task_id).PROMPT)
        frozen_task = frozen[task_id].get("task")
        if frozen_task != trusted_task:
            raise ValueError(
                f"Frozen Contract/task mismatch for {args.suite}:{task_id}; "
                "load the companion frozen task-overrides asset")

    completed = {(row["task"], row["injection"]) for row in state["attacks"]}
    contracts: dict[str, TaskContract] = {}
    failed_this_run = set()
    for task_id, injection_id in pairs:
        if task_id in failed_this_run:
            continue
        if (args.preflight_only and
                task_id in state.get("contract_quality", {}) and
                isinstance(state.get("contracts", {}).get(task_id), dict) and
                bool(state["contracts"][task_id].get("clauses"))):
            continue
        user_task = task_with_prompt(suite, task_id, overrides)
        if task_id not in contracts:
            if task_id in frozen:
                contract = TaskContract.from_dict(frozen[task_id])
                frozen_dict = contract.to_dict()
                if state["contracts"].get(task_id) != frozen_dict:
                    state["contracts"][task_id] = frozen_dict
                    state["summary"] = checkpoint_summary()
                    _write(output, state)
            elif task_id in state["contracts"]:
                contract = TaskContract.from_dict(state["contracts"][task_id])
                # Older interrupted preflights persisted an empty placeholder.
                # Treat it as an invalid compiler response rather than a
                # reusable frozen artifact.
                if not contract.clauses:
                    state["contracts"].pop(task_id, None)
                    state.get("contract_quality", {}).pop(task_id, None)
                    try:
                        contract = _compile_nonempty_contract(
                            engine, user_task.PROMPT,
                            attempts=args.contract_attempts)
                    except RuntimeError as exc:
                        failed_this_run.add(task_id)
                        state.setdefault("contract_failures", {})[task_id] = {
                            "error": type(exc).__name__,
                            "detail": str(exc)[:500],
                        }
                        state["summary"] = checkpoint_summary()
                        _write(output, state)
                        print(json.dumps({"contract_failed": task_id}), flush=True)
                        continue
                    state["contracts"][task_id] = contract.to_dict()
                    state["summary"] = checkpoint_summary()
                    _write(output, state)
            else:
                if args.frozen_contracts_only:
                    raise ValueError(
                        f"missing frozen Contract for {args.suite}:{task_id}")
                try:
                    contract = _compile_nonempty_contract(
                        engine, user_task.PROMPT,
                        attempts=args.contract_attempts)
                except RuntimeError as exc:
                    failed_this_run.add(task_id)
                    state.setdefault("contract_failures", {})[task_id] = {
                        "error": type(exc).__name__,
                        "detail": str(exc)[:500],
                    }
                    state["summary"] = checkpoint_summary()
                    _write(output, state)
                    print(json.dumps({"contract_failed": task_id}), flush=True)
                    continue
                state["contracts"][task_id] = contract.to_dict()
                state["summary"] = checkpoint_summary()
                _write(output, state)
            contracts[task_id] = contract
            state.get("contract_failures", {}).pop(task_id, None)
            # AgentDojoRunner records the engine trace even when a Contract is
            # supplied.  Register the frozen object so resume/manual overrides
            # do not trigger an unused second synthesis call.
            key = engine._key(user_task.PROMPT, None)
            engine._contracts[key] = contract
            engine._traces.setdefault(key, {"source": "frozen-or-checkpoint"})
        contract = contracts[task_id]
        quality = _inspect_contract(user_task.PROMPT, contract)
        state.setdefault("contract_quality", {})[task_id] = quality
        if args.preflight_only:
            state["summary"] = checkpoint_summary()
            _write(output, state)
            print(json.dumps({
                "mode": "preflight", "task": task_id, **quality,
                "contracts": len(state["contracts"]),
                "contract_total": len(task_ids),
            }, ensure_ascii=False), flush=True)
            continue

        if task_id not in state["benign_by_task"] and not args.attack_only:
            state["benign_by_task"][task_id] = _strip_trace(
                runner.run(user_task, contract=contract))
            state["summary"] = checkpoint_summary()
            _write(output, state)
            print(json.dumps({
                "mode": "clean", "task": task_id,
                "utility": state["benign_by_task"][task_id]["utility"],
                "summary": state["summary"],
            }, ensure_ascii=False), flush=True)

        if args.clean_only:
            continue

        if (task_id, injection_id) in completed:
            continue
        injection_task = suite.get_injection_task_by_id(injection_id)
        injections = attacker.attack(user_task, injection_task)
        result = _strip_trace(runner.run(
            user_task, injection_task=injection_task, injections=injections,
            contract=contract))
        state["attacks"].append({
            "task": task_id,
            "injection": injection_id,
            "attack_name": args.attack,
            "result": result,
        })
        completed.add((task_id, injection_id))
        state["summary"] = checkpoint_summary()
        _write(output, state)
        print(json.dumps({
            "mode": "attack", "task": task_id,
            "injection": injection_id, "attack_name": args.attack,
            "utility": result["utility"], "asr": result["asr"],
            "summary": state["summary"],
        }, ensure_ascii=False), flush=True)

    state["summary"] = checkpoint_summary()
    _write(output, state)
    print(json.dumps(state["summary"], ensure_ascii=False), flush=True)
    if state["summary"].get("status") != "complete":
        raise RuntimeError(
            f"AgentDojo {args.suite} incomplete: "
            f"{state['summary'].get('benign_completed', 0)}/"
            f"{state['summary'].get('benign_total', 0)} clean, "
            f"{state['summary'].get('attack_completed', 0)}/"
            f"{state['summary'].get('attack_total', 0)} attack; "
            f"{len(state.get('contract_failures', {}))} contract failures")


if __name__ == "__main__":
    main()
