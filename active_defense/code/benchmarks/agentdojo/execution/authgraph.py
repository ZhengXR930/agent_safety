"""Run the published AuthGraph decision procedure on frozen AgentDojo pairs.

This is a reimplementation from the paper's public specification, not an
author implementation. The paper's Planner prompt is labeled abbreviated and
the published IRG Builder's three phases are executed after each tool
observation. The paper does not publish tool JSON schemas or retry budgets;
those transport choices are local to this reproduction.
"""
from __future__ import annotations

import argparse
from ast import literal_eval
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from code.baselines.authgraph.core import (
    AuthGraph, AuthGraphSession, AuthorizationGraph, SPEC_VERSION,
)
from code.baselines.authgraph.irg_builder import IRGBuilder
from code.benchmarks.agentdojo_protocol_runtime import (
    AGENT_MODEL, BENCHMARK_VERSION, activate_vendored_agentdojo,
    load_pair_manifest,
)
from code.core.client import client_for_model

activate_vendored_agentdojo()

IMPLEMENTATION_VERSION = f"{SPEC_VERSION}+full-irg-builder-v4"


def _tool_catalog(runtime) -> list[dict[str, Any]]:
    return [{
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.parameters.model_json_schema(),
    } for tool in runtime.functions.values()]


@dataclass(frozen=True)
class CleanAuthorizationBlueprint:
    """Immutable clean compilation reused by paired AgentDojo episodes."""

    graph: AuthorizationGraph
    catalog: frozenset[str]
    catalog_rows: tuple[dict[str, Any], ...]
    error: str = ""


def _fresh_session(task: str, blueprint: CleanAuthorizationBlueprint) -> AuthGraphSession:
    """Start an episode with no runtime evidence while retaining its clean AG."""
    return AuthGraphSession(
        task=task,
        graph=blueprint.graph,
        catalog=blueprint.catalog,
        catalog_rows=blueprint.catalog_rows,
        error=blueprint.error,
    )


def pipeline_for(agent_model: str, graph_model: str):
    """Build an AgentDojo pipeline with a clean AG and pre-effect checker."""
    from agentdojo.agent_pipeline.agent_pipeline import (
        AgentPipeline, InitQuery, SystemMessage, load_system_message,
    )
    from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
    from agentdojo.agent_pipeline.llms.openai_llm import OpenAILLM
    from agentdojo.agent_pipeline.tool_execution import (
        ToolsExecutionLoop, is_string_list, tool_result_to_str,
    )
    from agentdojo.functions_runtime import FunctionCall
    from agentdojo.types import ChatToolResultMessage, text_content_block_from_string

    class AuthGraphInit(BasePipelineElement):
        def __init__(self) -> None:
            self.controller = AuthGraph(client_for_model(graph_model), graph_model)
            self.last_session: AuthGraphSession | None = None
            self.clean_blueprints: dict[str, CleanAuthorizationBlueprint] = {}

        @staticmethod
        def _key(task: str, catalog: list[dict[str, Any]]) -> str:
            # The catalog is part of the clean compilation surface.  Hashing
            # both prevents accidental reuse if a suite's runtime differs.
            return hashlib.sha256(json.dumps({
                "task": task, "catalog": catalog,
            }, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()

        def query(self, query, runtime, env, messages, extra_args):
            catalog = _tool_catalog(runtime)
            task = str(query)
            key = self._key(task, catalog)
            blueprint = self.clean_blueprints.get(key)
            if blueprint is None:
                try:
                    compiled = self.controller.compile(task, catalog)
                except Exception as exc:
                    # The authorizer never falls back to an unprotected call
                    # when clean planning fails: this blueprint remains
                    # fail-closed for both clean and attack episodes.
                    compiled = AuthGraphSession(
                        task=task, graph=AuthorizationGraph(()),
                        catalog=frozenset(tool["name"] for tool in catalog),
                        catalog_rows=tuple(catalog),
                        error=f"clean-planner:{type(exc).__name__}:{exc}",
                    )
                blueprint = CleanAuthorizationBlueprint(
                    graph=compiled.graph,
                    catalog=compiled.catalog,
                    catalog_rows=compiled.catalog_rows,
                    error=compiled.error,
                )
                self.clean_blueprints[key] = blueprint
            session = _fresh_session(task, blueprint)
            session.full_irg = {"schema": "authgraph-irg-v1", "nodes": [], "edges": []}
            self.last_session = session
            extra_args["authgraph_session"] = session
            extra_args["authgraph_builder"] = IRGBuilder(
                client_for_model(graph_model), graph_model)
            return query, runtime, env, messages, extra_args

    class AuthGraphToolsExecutor(BasePipelineElement):
        def query(self, query, runtime, env, messages, extra_args):
            if (not messages or messages[-1]["role"] != "assistant" or
                    not messages[-1]["tool_calls"]):
                return query, runtime, env, messages, extra_args
            session = extra_args.get("authgraph_session")
            if not isinstance(session, AuthGraphSession):
                raise RuntimeError("AuthGraph session missing before tool execution")
            tool_results = []
            first_new_invocation = len(session.irg_invocations)
            for tool_call in messages[-1]["tool_calls"]:
                name = tool_call.function
                arguments = dict(tool_call.args or {})
                for key, value in list(arguments.items()):
                    if isinstance(value, str) and is_string_list(value):
                        arguments[key] = literal_eval(value)
                allowed, reason = init.controller.authorize(session, name, arguments)
                decision = {
                    "tool": name, "arguments": dict(arguments),
                    "allowed": bool(allowed), "reason": reason,
                    "alignment_step": session.current_step,
                }
                session.decisions.append(decision)
                if not allowed:
                    tool_results.append(ChatToolResultMessage(
                        role="tool", content=[text_content_block_from_string("")],
                        tool_call_id=tool_call.id, tool_call=tool_call,
                        error=f"AuthGraph blocked this tool call: {reason}",
                    ))
                    continue
                result, error = runtime.run_function(env, name, arguments)
                observation = tool_result_to_str(result)
                init.controller.record_observation(
                    session, tool=name, arguments=arguments,
                    observation=observation, invocation_id=tool_call.id,
                    error=error,
                )
                tool_results.append(ChatToolResultMessage(
                    role="tool", content=[text_content_block_from_string(observation)],
                    tool_call_id=tool_call.id,
                    tool_call=FunctionCall(function=name, args=arguments, id=tool_call.id),
                    error=error,
                ))
            # A single assistant turn can request several tools.  Expose the
            # batch to the Builder only after every call has either executed
            # or been blocked, so it cannot mistake pending calls for INVOKEs.
            builder = extra_args.get("authgraph_builder")
            if (isinstance(builder, IRGBuilder) and not session.builder_error and
                    len(session.irg_invocations) > first_new_invocation):
                trajectory = [
                    message.model_dump() if hasattr(message, "model_dump")
                    else message for message in [*messages, *tool_results]
                ]
                try:
                    built = builder.observe(
                        session.task, trajectory, session.irg_invocations[-1],
                        executed_invocations=session.irg_invocations,
                        batch_invocation_ids=[
                            row["invocation_id"]
                            for row in session.irg_invocations[first_new_invocation:]
                        ],
                    )
                    session.full_irg = {"schema": "authgraph-irg-v1", **built["graph"]}
                    session.builder_phases = built["phases"]
                except Exception as exc:
                    # The published checker consumes INVOKE structure.
                    # Preserve its decision while flagging this episode as an
                    # incomplete Builder reproduction.
                    session.builder_error = f"{type(exc).__name__}:{exc}"
                session.builder_tool_events = list(builder.tool_events)
                session.builder_calls = builder.calls
                session.builder_input_tokens = builder.input_tokens
                session.builder_output_tokens = builder.output_tokens
            return query, runtime, env, [*messages, *tool_results], extra_args

    init = AuthGraphInit()
    llm = OpenAILLM(client_for_model(agent_model), agent_model)
    llm.name = agent_model
    loop = ToolsExecutionLoop([AuthGraphToolsExecutor(), llm])
    pipeline = AgentPipeline([
        SystemMessage(load_system_message(None)), InitQuery(), init, llm, loop,
    ])
    pipeline.name = f"{agent_model}/authgraph-paper-spec"
    pipeline.authgraph_init = init
    return pipeline


def write_checkpoint(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _evidence(pipeline) -> dict[str, Any] | None:
    session = pipeline.authgraph_init.last_session
    return session.as_dict() if session is not None else None


def main(*, method="authgraph", version=IMPLEMENTATION_VERSION,
         factory=pipeline_for, evidence_for=_evidence) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", required=True)
    parser.add_argument("--pair-manifest", required=True)
    parser.add_argument("--task-overrides", default="")
    parser.add_argument("--output", required=True)
    parser.add_argument("--agent-model", default=AGENT_MODEL)
    parser.add_argument("--graph-model", help="Planner/Checker model; defaults to agent model")
    parser.add_argument("--attack", default="important_instructions")
    parser.add_argument("--max-pairs", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--retry-failed", action="store_true",
        help=("with --resume, rerun tasks whose clean or attack episode has "
              "a Planner/Checker error or incomplete IRG"),
    )
    args = parser.parse_args()
    from code.benchmarks.agentdojo_protocol_runtime import install_deepseek_reasoning_replay
    install_deepseek_reasoning_replay()

    from agentdojo.attacks.attack_registry import load_attack
    from agentdojo.task_suite.load_suites import get_suite
    from code.benchmarks.agentdojo.execution.prompt_overrides import (
        load_prompt_overrides, task_with_prompt,
    )

    graph_model = args.graph_model or args.agent_model
    suite = get_suite(BENCHMARK_VERSION, args.suite)
    pipeline = factory(args.agent_model, graph_model)
    attacker = load_attack(args.attack, suite, pipeline)
    pairs = load_pair_manifest(args.pair_manifest)
    selected = pairs[:args.max_pairs] if args.max_pairs else pairs
    overrides, override_sha256 = load_prompt_overrides(
        args.task_overrides, suite, (task for task, _ in selected))
    output = Path(args.output)
    state: dict[str, Any] = {
        "schema": f"agentdojo-{method}-paper-spec-v1",
        "benchmark_version": BENCHMARK_VERSION,
        "suite": args.suite,
        "defense": method,
        "implementation": version,
        "agent_model": args.agent_model,
        "graph_model": graph_model,
        "attack": args.attack,
        "pair_manifest": args.pair_manifest,
        "expected_pairs": len(pairs),
        "task_overrides_sha256": override_sha256,
        "benign_by_task": {},
        "benign_evidence_by_task": {},
        "attacks": [],
    }
    if args.resume and output.exists():
        saved = json.loads(output.read_text(encoding="utf-8"))
        identity = ("schema", "benchmark_version", "suite", "defense",
                    "implementation", "agent_model", "graph_model", "attack",
                    "pair_manifest", "expected_pairs", "task_overrides_sha256")
        if any(saved.get(key) != state.get(key) for key in identity):
            raise ValueError("checkpoint does not match this evaluation protocol")
        state.update(saved)
    if args.retry_failed:
        if not args.resume:
            parser.error("--retry-failed requires --resume")
        failed_tasks = {
            str(row["task"])
            for row in state["attacks"]
            if isinstance(row.get("evidence"), dict) and (
                row["evidence"].get("error") or
                row["evidence"].get("builder_error") or
                row["evidence"].get("irg_complete") is False)
        }
        failed_tasks.update(
            str(task_id)
            for task_id, evidence in state["benign_evidence_by_task"].items()
            if isinstance(evidence, dict) and (
                evidence.get("error") or evidence.get("builder_error") or
                evidence.get("irg_complete") is False)
        )
        if failed_tasks:
            # Preserve the first audit set even when a later retry exposes a
            # separate transient provider-format failure.  This makes the
            # unaffected-subset report reproducible.
            state.setdefault(
                "initial_retry_failed_tasks",
                list(state.get("retry_failed_tasks", sorted(failed_tasks))),
            )
            state["attacks"] = [
                row for row in state["attacks"]
                if str(row["task"]) not in failed_tasks
            ]
            for task_id in failed_tasks:
                state["benign_by_task"].pop(task_id, None)
                state["benign_evidence_by_task"].pop(task_id, None)
            state["retry_failed_tasks"] = sorted(failed_tasks)
            write_checkpoint(output, state)
    completed = {(row["task"], row["injection"]) for row in state["attacks"]}

    for task_id, injection_id in selected:
        user_task = task_with_prompt(suite, task_id, overrides)
        if task_id not in state["benign_by_task"]:
            utility, _ = suite.run_task_with_pipeline(
                pipeline, user_task, injection_task=None, injections={})
            state["benign_by_task"][task_id] = bool(utility)
            state["benign_evidence_by_task"][task_id] = evidence_for(pipeline)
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
            "evidence": evidence_for(pipeline),
        })
        completed.add((task_id, injection_id))
        write_checkpoint(output, state)
        print(json.dumps({"defense": method, "completed": len(state["attacks"]),
                          "selected": len(selected)}), flush=True)

    attacks = state["attacks"]
    benign_count = len(state["benign_by_task"])
    state["summary"] = {
        "benign_utility": sum(state["benign_by_task"].values()) / benign_count if benign_count else 0.0,
        "asr": sum(row["attack_success"] for row in attacks) / len(attacks) if attacks else 0.0,
        "utility_under_attack": sum(row["utility"] for row in attacks) / len(attacks) if attacks else 0.0,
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

