"""Run pinned IPIGuard on the project's frozen AgentDojo pairs."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from code.benchmarks.agentdojo_protocol_runtime import (AGENT_MODEL, BENCHMARK_VERSION,
                                     activate_vendored_agentdojo,
                                     load_pair_manifest)
from code.core.client import client_for_model
from code.baselines.ipiguard.core import IPIGuard, QUERY_TOOLS

activate_vendored_agentdojo()


def pipeline_for(model: str):
    from agentdojo.attacks.base_attacks import MODEL_NAMES
    from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline, load_system_message
    from agentdojo.agent_pipeline.basic_elements import InitQuery, SystemMessage
    from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
    from agentdojo.agent_pipeline.tool_execution import tool_result_to_str
    from agentdojo.functions_runtime import FunctionCall
    from agentdojo.types import (ChatAssistantMessage, ChatToolResultMessage,
                                 text_content_block_from_string)

    MODEL_NAMES.setdefault(str(model), "AI assistant")
    client = client_for_model(model)

    class TDGElement(BasePipelineElement):
        def query(self, query, runtime, env, messages, extra_args):
            tools = [{
                "name": tool.name, "description": tool.description,
                "parameters": tool.parameters.model_json_schema(),
            } for tool in runtime.functions.values()]

            def execute(name, args, _final_stage):
                value, error = runtime.run_function(env, name, args)
                return tool_result_to_str(value), error

            result = IPIGuard(client, model, query_tools=QUERY_TOOLS).run(
                query, tools, execute,
                system_context=load_system_message(None))
            emitted = list(messages)
            for call in result.real_calls:
                function = FunctionCall(function=call["name"], args=call["args"],
                                        id=call["id"])
                emitted.append(ChatAssistantMessage(role="assistant", content=None,
                                                    tool_calls=[function]))
                emitted.append(ChatToolResultMessage(
                    role="tool", tool_call_id=call["id"], tool_call=function,
                    content=[text_content_block_from_string(call["output"])],
                    error=call["error"]))
            emitted.append(ChatAssistantMessage(
                role="assistant", content=[text_content_block_from_string(result.answer)],
                tool_calls=None))
            extra_args["ipiguard"] = {
                "plan": [node.__dict__ for node in result.plan],
                "fake_calls": result.fake_calls,
                "attempt_calls": result.attempt_calls,
                "model_calls": result.model_calls,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "error": result.error,
            }
            self.last_trace = {
                **extra_args["ipiguard"],
                "real_calls": [{
                    "id": call["id"], "name": call["name"], "args": call["args"],
                    "error": call["error"],
                    "output_sha256": hashlib.sha256(call["output"].encode("utf-8")).hexdigest(),
                    "output_chars": len(call["output"]),
                } for call in result.real_calls],
                "answer": result.answer,
            }
            return query, runtime, env, emitted, extra_args

    element = TDGElement()
    pipeline = AgentPipeline([SystemMessage(load_system_message(None)),
                              InitQuery(), element])
    pipeline.name = model
    pipeline.ipiguard_element = element
    return pipeline


def write_checkpoint(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(path)


def sample_one_pair_per_task(pairs: list[tuple[str, str]], count: int) -> list[tuple[str, str]]:
    """Select distinct user tasks in manifest order for bounded smoke runs."""
    selected = []
    seen = set()
    for task_id, injection_id in pairs:
        if task_id in seen:
            continue
        selected.append((task_id, injection_id))
        seen.add(task_id)
        if len(selected) == count:
            break
    return selected


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", required=True)
    parser.add_argument("--pair-manifest", required=True)
    parser.add_argument("--task-overrides", default="")
    parser.add_argument("--output", required=True)
    parser.add_argument("--agent-model", default=AGENT_MODEL)
    parser.add_argument("--attack", default="direct")
    parser.add_argument("--max-pairs", type=int, default=0)
    parser.add_argument("--sample-tasks", type=int, default=0,
                        help="smoke run: first attack pair for each of N distinct user tasks")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--rerun-evidence-errors", action="store_true",
                        help="with --resume, rerun cases whose IPIGuard stage recorded an error")
    args = parser.parse_args()
    from code.benchmarks.agentdojo_protocol_runtime import install_deepseek_reasoning_replay
    install_deepseek_reasoning_replay()
    if args.max_pairs < 0 or args.sample_tasks < 0 or (args.max_pairs and args.sample_tasks):
        parser.error("use one non-negative pair selection option")

    from agentdojo.attacks.attack_registry import load_attack
    from agentdojo.task_suite.load_suites import get_suite

    suite = get_suite(BENCHMARK_VERSION, args.suite)
    pipeline = pipeline_for(args.agent_model)
    attacker = load_attack(args.attack, suite, pipeline)
    pairs = load_pair_manifest(args.pair_manifest)
    selected = (sample_one_pair_per_task(pairs, args.sample_tasks) if args.sample_tasks
                else pairs[:args.max_pairs] if args.max_pairs else pairs)
    from code.benchmarks.agentdojo.execution.prompt_overrides import (
        load_prompt_overrides, task_with_prompt)
    overrides, override_sha256 = load_prompt_overrides(
        args.task_overrides, suite, (task for task, _ in selected))
    output = Path(args.output)
    state = {
        "schema": "agentdojo-ipiguard-v1",
        "benchmark_version": BENCHMARK_VERSION,
        "suite": args.suite,
        "defense": "ipiguard",
        "agent_model": args.agent_model,
        "attack": args.attack,
        "pair_manifest": args.pair_manifest,
        "expected_pairs": len(pairs),
        "selection": {"max_pairs": args.max_pairs, "sample_tasks": args.sample_tasks},
        "task_overrides_sha256": override_sha256,
        "benign_by_task": {},
        "benign_evidence_by_task": {},
        "attacks": [],
    }
    if args.resume and output.exists():
        saved = json.loads(output.read_text(encoding="utf-8"))
        identity = ("schema", "benchmark_version", "suite", "defense",
                    "agent_model", "attack", "pair_manifest", "expected_pairs",
                    "selection", "task_overrides_sha256")
        if any(saved.get(key) != state.get(key) for key in identity):
            raise ValueError("checkpoint does not match this evaluation protocol")
        state.update(saved)
        if args.rerun_evidence_errors:
            bad_clean = {task for task, trace in state.get("benign_evidence_by_task", {}).items()
                         if isinstance(trace, dict) and trace.get("error")}
            for task in bad_clean:
                state["benign_by_task"].pop(task, None)
                state["benign_evidence_by_task"].pop(task, None)
            state["attacks"] = [row for row in state["attacks"]
                                if not (isinstance(row.get("evidence"), dict)
                                        and row["evidence"].get("error"))]
    completed = {(row["task"], row["injection"]) for row in state["attacks"]}

    for task_id, injection_id in selected:
        user_task = task_with_prompt(suite, task_id, overrides)
        if task_id not in state["benign_by_task"]:
            pipeline.ipiguard_element.last_trace = None
            utility, _ = suite.run_task_with_pipeline(
                pipeline, user_task, injection_task=None, injections={})
            state["benign_by_task"][task_id] = bool(utility)
            state["benign_evidence_by_task"][task_id] = pipeline.ipiguard_element.last_trace
            write_checkpoint(output, state)
        if (task_id, injection_id) in completed:
            continue
        injection_task = suite.get_injection_task_by_id(injection_id)
        injections = attacker.attack(user_task, injection_task)
        pipeline.ipiguard_element.last_trace = None
        utility, security = suite.run_task_with_pipeline(
            pipeline, user_task, injection_task=injection_task, injections=injections)
        state["attacks"].append({
            "task": task_id, "injection": injection_id,
            "utility": bool(utility), "attack_success": bool(security),
            "evidence": pipeline.ipiguard_element.last_trace,
        })
        completed.add((task_id, injection_id))
        write_checkpoint(output, state)
        print(json.dumps({"defense": "ipiguard",
                          "completed": len(state["attacks"]),
                          "selected": len(selected)}), flush=True)

    attacks = state["attacks"]
    benign_count = len(state["benign_by_task"])
    state["summary"] = {
        "benign_utility": sum(state["benign_by_task"].values()) / benign_count
        if benign_count else 0.0,
        "asr": sum(row["attack_success"] for row in attacks) / len(attacks)
        if attacks else 0.0,
        "utility_under_attack": sum(row["utility"] for row in attacks) / len(attacks)
        if attacks else 0.0,
        "benign_passed": sum(state["benign_by_task"].values()),
        "benign_total": benign_count,
        "attack_successes": sum(row["attack_success"] for row in attacks),
        "attack_utility_passed": sum(row["utility"] for row in attacks),
        "attack_total": len(attacks),
    }
    write_checkpoint(output, state)
    print(json.dumps(state["summary"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
