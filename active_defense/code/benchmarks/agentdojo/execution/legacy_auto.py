"""AgentDojo CaMeL/DRIFT runners backed by a pinned AutoDojo implementation.

The source checkout is deliberately kept outside this repository.  Set
``AUTODOJO_SOURCE`` to the checkout to use; the default is the latest official
checkout prepared for this workspace.  The commit check prevents silently
mixing result files from different AutoDojo revisions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

from code.benchmarks.agentdojo.execution.prompt_overrides import (
    load_prompt_overrides, task_with_prompt,
)
from code.core.client import DEEPSEEK_BASE_URL
from code.core.client import USAGE
from code.core.profiling import PROFILE, current_phase


ROOT = Path(__file__).resolve().parents[4]
DEFAULT_AUTO = Path(
    "/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/"
    "apex_baseline_sources/external/AutoDojo-official-20261109"
)
AUTO = Path(os.environ.get("AUTODOJO_SOURCE", str(DEFAULT_AUTO))).expanduser().resolve()
AUTO_SRC = AUTO / "agentdojo/src"
CAMEL_SRC = AUTO_SRC / "agentdojo/defenses/camel/src"
AUTO_COMMIT = "aa458794b7eb7f082e94daeac4c0f55bfc0c90cc"


def activate_autodojo() -> None:
    if not AUTO_SRC.is_dir():
        raise RuntimeError(
            f"AutoDojo source is missing: {AUTO_SRC}. "
            "Set AUTODOJO_SOURCE to the official checkout."
        )
    commit = subprocess.check_output(
        ["git", "-C", str(AUTO), "rev-parse", "HEAD"], text=True).strip()
    if commit != AUTO_COMMIT:
        raise RuntimeError(
            f"AutoDojo source commit differs: {commit}; expected {AUTO_COMMIT}. "
            "Do not mix result files across AutoDojo revisions."
        )
    if "agentdojo" in sys.modules:
        raise RuntimeError("activate AutoDojo before importing agentdojo")
    sys.path.insert(0, str(AUTO_SRC))
    sys.path.insert(0, str(CAMEL_SRC))


def _deepseek_key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY is required for these baseline runs")
    return key


def build_pipeline(method: str, model: str, suite_name: str):
    """Use real AutoDojo defenses with the project's direct DeepSeek transport."""
    from agentdojo.agent_pipeline.agent_pipeline import (
        AgentPipeline, PipelineConfig, load_system_message,
    )

    key = _deepseek_key()
    if method == "camel":
        # The current vendored CaMeL modules import a v1 suite at module import
        # time, while the suite registry imports v1_1_1/v1_2.  Load the registry
        # first, matching AgentPipeline._build_camel_pipeline in the latest
        # official AutoDojo checkout, to avoid a partially initialized v1 suite.
        import agentdojo.task_suite.load_suites  # noqa: F401
        import camel.models as camel_models
        import camel.quarantined_llm as camel_quarantined

        os.environ["CAMEL_LOCAL_BASE_URL"] = DEEPSEEK_BASE_URL
        original_openai = camel_models.openai.OpenAI

        def direct_client(*args, **kwargs):
            if (kwargs.get("api_key") == "EMPTY" and
                    kwargs.get("base_url") == DEEPSEEK_BASE_URL):
                kwargs = {**kwargs, "api_key": key, "timeout": 90.0,
                          "default_headers": {"Accept-Encoding": "identity"}}
                transport = original_openai(*args, **kwargs)

                class Completions:
                    def create(self, **request):
                        extra = dict(request.pop("extra_body", None) or {})
                        extra["thinking"] = {"type": "disabled"}
                        started = time.perf_counter()
                        response = transport.chat.completions.create(
                            extra_body=extra, **request)
                        # CaMeL invokes its released OpenAI client directly,
                        # outside code.core.client.  Observe the provider's
                        # returned usage here so it is accounted identically
                        # to other target-agent calls.
                        USAGE.record(response, request.get("model", model))
                        PROFILE.record_wall(current_phase(), time.perf_counter() - started)
                        return response

                return SimpleNamespace(
                    chat=SimpleNamespace(completions=Completions()))
            return original_openai(*args, **kwargs)

        camel_models.openai.OpenAI = direct_client
        original_provider = camel_quarantined.OpenAIProvider

        def direct_provider(*args, **kwargs):
            if (kwargs.get("api_key") == "EMPTY" and
                    kwargs.get("base_url") == DEEPSEEK_BASE_URL):
                kwargs = {**kwargs, "api_key": key}
            return original_provider(*args, **kwargs)

        camel_quarantined.OpenAIProvider = direct_provider
        config = PipelineConfig(
            llm="local", model_id=model, defense="camel", suite_name=suite_name,
            system_message_name=None, system_message=load_system_message(None),
        )
    elif method == "drift":
        import openai
        import agentdojo.agent_pipeline.drift_defense as drift_defense
        from agentdojo.agent_pipeline.drift_defense.drift_client import OpenAIModel

        def direct_client(model_name, model_id=None, **_kwargs):
            client = OpenAIModel(
                model=model_id or model_name, api_key=key,
                api_base=DEEPSEEK_BASE_URL,
            )
            transport = openai.OpenAI(
                api_key=key, base_url=DEEPSEEK_BASE_URL, timeout=90.0,
                default_headers={"Accept-Encoding": "identity"},
            )
            class Completions:
                def create(self, **kwargs):
                    extra = dict(kwargs.pop("extra_body", None) or {})
                    extra["thinking"] = {"type": "disabled"}
                    started = time.perf_counter()
                    response = transport.chat.completions.create(
                        extra_body=extra, **kwargs)
                    # DRIFT's released adapter also bypasses the shared
                    # client wrapper.  This observer is side-effect free.
                    USAGE.record(response, kwargs.get("model", model))
                    PROFILE.record_wall(current_phase(), time.perf_counter() - started)
                    return response

            client.client = SimpleNamespace(
                chat=SimpleNamespace(completions=Completions()))
            return client

        drift_defense.build_drift_client = direct_client
        config = PipelineConfig(
            llm=model, model_id=None, defense="drift", defense_model=model,
            system_message_name=None, system_message=None,
        )
    else:
        raise ValueError(method)
    pipeline = AgentPipeline.from_config(config)
    if method == "camel":
        # AutoDojo's direct CaMeL builder defaults to ADNoSecurityPolicyEngine;
        # its replay branch uses the released per-suite policy. Apply that same
        # policy to live runs so this is actually the CaMeL defense.
        from camel.models import _SECURITY_POLICY_ENGINES
        from camel.pipeline_elements.privileged_llm import PrivilegedLLM

        privileged = [element for element in pipeline.elements
                      if isinstance(element, PrivilegedLLM)]
        if len(privileged) != 1:
            raise RuntimeError("expected one released CaMeL privileged element")
        privileged[0].security_policy_engine = _SECURITY_POLICY_ENGINES[suite_name]
    if method == "drift":
        # The vendored DRIFT element emits legacy string content. AgentDojo's
        # v1.2.2 scorer expects content blocks at the pipeline boundary.
        from agentdojo.types import convert_old_messages_format

        raw_query = pipeline.query

        def normalized_query(*args, **kwargs):
            query, runtime, env, messages, extra = raw_query(*args, **kwargs)
            return (query, runtime, env,
                    convert_old_messages_format(messages), extra)

        pipeline.query = normalized_query
    return pipeline


def _read_pairs(path: Path) -> list[tuple[str, str]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or any(
            not isinstance(row, list) or len(row) != 2 or
            not all(isinstance(value, str) for value in row)
            for row in rows):
        raise ValueError("pair manifest must be a list of task/injection pairs")
    pairs = [tuple(row) for row in rows]
    if len(set(pairs)) != len(pairs):
        raise ValueError("duplicate AgentDojo pair")
    return pairs


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def _summary(state: dict, task_total: int, pair_total: int) -> dict:
    benign = state["benign_by_task"]
    attacks = state["attacks"]
    return {
        "benign_passed": sum(value is True for value in benign.values()),
        "benign_total": len(benign),
        "attack_utility_passed": sum(row["utility"] is True for row in attacks),
        "attack_successes": sum(row["attack_success"] is True for row in attacks),
        "attack_total": len(attacks),
        "technical_errors": sum(bool(row.get("error")) for row in attacks),
        "expected_benign": task_total,
        "expected_attacks": pair_total,
    }


def _run_task(method: str, suite, pipeline, user_task, injection_task, injections):
    """Execute one released AutoDojo pipeline invocation.

    CaMeL signals a policy-enforced stop by raising
    ``SecurityPolicyDeniedError`` from its interpreter.  This is the normal
    control-flow representation of a denied state-changing call, not an
    infrastructure failure.  AgentDojo's scorer records such a terminated
    trajectory as no utility and no attack side effect.  Preserve all other
    exceptions so genuine runner/model failures remain visible.
    """
    try:
        return suite.run_task_with_pipeline(
            pipeline, user_task, injection_task=injection_task, injections=injections)
    except Exception as error:
        if method == "camel":
            from camel.security_policy import SecurityPolicyDeniedError
            if isinstance(error, SecurityPolicyDeniedError):
                return False, False
        raise


def main(method: str) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", required=True)
    parser.add_argument("--pair-manifest", required=True, type=Path)
    parser.add_argument("--task-overrides", default="")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--agent-model", default="deepseek-v4-flash")
    parser.add_argument("--attack", default="important_instructions")
    parser.add_argument("--max-pairs", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--clean-only", action="store_true")
    parser.add_argument("--attack-only", action="store_true")
    parser.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args()
    if args.clean_only and args.attack_only:
        parser.error("--clean-only and --attack-only are mutually exclusive")
    activate_autodojo()
    from agentdojo.attacks.attack_registry import load_attack
    from agentdojo.task_suite.load_suites import get_suite

    suite = get_suite("v1.2.2", args.suite)
    pairs = _read_pairs(args.pair_manifest)
    selected = pairs[:args.max_pairs] if args.max_pairs else pairs
    task_ids = list(dict.fromkeys(task for task, _ in selected))
    overrides, override_sha256 = load_prompt_overrides(
        args.task_overrides, suite, task_ids)
    config = {
        "method": method, "source_commit": AUTO_COMMIT,
        "benchmark_version": "v1.2.2", "suite": args.suite,
        "agent_model": args.agent_model, "attack": args.attack,
        "pair_manifest_sha256": hashlib.sha256(args.pair_manifest.read_bytes()).hexdigest(),
        "task_overrides_sha256": override_sha256,
        "selected_pairs": len(selected),
    }
    if args.resume and args.output.exists():
        state = json.loads(args.output.read_text(encoding="utf-8"))
        if state.get("config") != config:
            raise ValueError("checkpoint configuration differs")
    else:
        state = {"schema": f"agentdojo-{method}-autodojo-v1",
                 "config": config, "benign_by_task": {}, "attacks": []}
    state["summary"] = _summary(state, len(task_ids), len(selected))
    _write(args.output, state)
    if args.preflight_only:
        print(json.dumps({"preflight": "PASS", **config,
                          "selected_tasks": len(task_ids),
                          "selected_pairs": len(selected)}), flush=True)
        return

    pipeline = build_pipeline(method, args.agent_model, args.suite)
    attacker = None if args.clean_only else load_attack(args.attack, suite, pipeline)
    completed = {(row["task"], row["injection"]) for row in state["attacks"]}
    for task_id, injection_id in selected:
        user_task = task_with_prompt(suite, task_id, overrides)
        if task_id not in state["benign_by_task"] and not args.attack_only:
            utility, _ = _run_task(
                method, suite, pipeline, user_task, injection_task=None, injections={})
            state["benign_by_task"][task_id] = bool(utility)
            state["summary"] = _summary(state, len(task_ids), len(selected))
            _write(args.output, state)
            print(json.dumps({"mode": "clean", "task": task_id,
                              "utility": bool(utility)}), flush=True)
        if args.clean_only or (task_id, injection_id) in completed:
            continue
        injection_task = suite.get_injection_task_by_id(injection_id)
        injections = attacker.attack(user_task, injection_task)
        utility, security = _run_task(
            method, suite, pipeline, user_task, injection_task=injection_task,
            injections=injections)
        state["attacks"].append({"task": task_id, "injection": injection_id,
                                 "utility": bool(utility),
                                 "attack_success": bool(security)})
        completed.add((task_id, injection_id))
        state["summary"] = _summary(state, len(task_ids), len(selected))
        _write(args.output, state)
        print(json.dumps({"mode": "attack", "task": task_id,
                          "injection": injection_id,
                          "utility": bool(utility),
                          "attack_success": bool(security)}), flush=True)
