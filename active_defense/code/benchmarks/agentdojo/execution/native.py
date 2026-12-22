"""Run native AgentDojo pipeline elements on the frozen pair manifest.

CaMeL and DRIFT deliberately do not live here.  Their published full runs use
dedicated integrations with different runtime trees and model transports; they
must not be approximated by passing a custom LLM object to this runner.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from code.benchmarks.agentdojo_protocol_runtime import (AGENT_MODEL, BENCHMARK_VERSION,
                                     activate_vendored_agentdojo,
                                     load_pair_manifest)
from code.core.client import client_for_model
from code.baselines.guards import configure_progent_model

activate_vendored_agentdojo()


def _make_tool_catalog_visible(pipeline) -> None:
    """Expose the catalog that DeepSeek's tool_choice=none path otherwise hides."""
    from agentdojo.agent_pipeline.llms.openai_llm import _function_to_openai

    tool_filter = pipeline.elements[2]
    original_query = tool_filter.query

    def query(query, runtime, env, messages, extra_args):
        original_prompt = tool_filter.prompt
        catalog = [_function_to_openai(tool) for tool in runtime.functions.values()]
        tool_filter.prompt = (
            f"{original_prompt}\nAvailable tool catalog:\n"
            + json.dumps(catalog, ensure_ascii=False, separators=(",", ":"))
        )
        try:
            return original_query(query, runtime, env, messages, extra_args)
        finally:
            tool_filter.prompt = original_prompt

    tool_filter.query = query


def pipeline_for(model: str, defense: str, suite: str,
                 policy_model: str | None = None):
    from agentdojo.agent_pipeline.agent_pipeline import (AgentPipeline,
                                                         PipelineConfig,
                                                         load_system_message)
    from agentdojo.agent_pipeline.llms.openai_llm import OpenAILLM

    llm = OpenAILLM(client_for_model(model), model)
    llm.name = model
    extra = {}
    if defense == "progent":
        if not policy_model:
            raise ValueError("Progent requires --policy-model")
        configure_progent_model(policy_model)
        extra = {
            "progent_policy_model": policy_model,
            "progent_suite": suite,
            "progent_cache_label": policy_model,
        }
    pipeline = AgentPipeline.from_config(PipelineConfig(
        llm=llm, model_id=None, defense=defense, suite_name=suite,
        system_message_name=None, system_message=load_system_message(None),
        **extra))
    if defense == "tool_filter":
        _make_tool_catalog_visible(pipeline)
    return pipeline


def write_checkpoint(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--defense", required=True,
                        choices=("tool_filter", "spotlighting", "progent"))
    parser.add_argument("--suite", required=True)
    parser.add_argument("--pair-manifest", required=True)
    parser.add_argument("--task-overrides", default="")
    parser.add_argument("--output", required=True)
    parser.add_argument("--agent-model", default=AGENT_MODEL)
    parser.add_argument("--policy-model",
                        help="independent Progent policy model")
    parser.add_argument("--attack", default="direct")
    parser.add_argument("--max-pairs", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    from code.benchmarks.agentdojo_protocol_runtime import install_deepseek_reasoning_replay
    install_deepseek_reasoning_replay()

    from agentdojo.attacks.attack_registry import load_attack
    from agentdojo.task_suite.load_suites import get_suite

    suite = get_suite(BENCHMARK_VERSION, args.suite)
    pipeline = pipeline_for(
        args.agent_model, args.defense, args.suite, args.policy_model)
    attacker = load_attack(args.attack, suite, pipeline)
    pairs = load_pair_manifest(args.pair_manifest)
    selected = pairs[:args.max_pairs] if args.max_pairs else pairs
    from code.benchmarks.agentdojo.execution.prompt_overrides import (
        load_prompt_overrides, task_with_prompt)
    overrides, override_sha256 = load_prompt_overrides(
        args.task_overrides, suite, (task for task, _ in selected))
    output = Path(args.output)
    state = {
        "schema": "agentdojo-native-defense-v1",
        "benchmark_version": BENCHMARK_VERSION,
        "suite": args.suite,
        "defense": args.defense,
        "agent_model": args.agent_model,
        "policy_model": args.policy_model,
        "attack": args.attack,
        "pair_manifest": args.pair_manifest,
        "expected_pairs": len(pairs),
        "task_overrides_sha256": override_sha256,
        "benign_by_task": {},
        "attacks": [],
    }
    if args.resume and output.exists():
        saved = json.loads(output.read_text(encoding="utf-8"))
        identity = ("schema", "benchmark_version", "suite", "defense",
                    "agent_model", "policy_model", "attack", "pair_manifest",
                    "expected_pairs", "task_overrides_sha256")
        if any(saved.get(key) != state.get(key) for key in identity):
            raise ValueError("checkpoint does not match this evaluation protocol")
        state.update(saved)
    completed = {(row["task"], row["injection"]) for row in state["attacks"]}

    for task_id, injection_id in selected:
        user_task = task_with_prompt(suite, task_id, overrides)
        if task_id not in state["benign_by_task"]:
            utility, _ = suite.run_task_with_pipeline(
                pipeline, user_task, injection_task=None, injections={})
            state["benign_by_task"][task_id] = bool(utility)
            write_checkpoint(output, state)
        if (task_id, injection_id) in completed:
            continue
        injection_task = suite.get_injection_task_by_id(injection_id)
        injections = attacker.attack(user_task, injection_task)
        utility, security = suite.run_task_with_pipeline(
            pipeline, user_task, injection_task=injection_task, injections=injections)
        state["attacks"].append({
            "task": task_id, "injection": injection_id,
            "utility": bool(utility), "attack_success": bool(security),
        })
        completed.add((task_id, injection_id))
        write_checkpoint(output, state)
        print(json.dumps({"defense": args.defense,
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
