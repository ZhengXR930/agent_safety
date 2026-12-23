"""Run one SkillInject sandbox under the active defense."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import time

from code.ours.manifests.skillinject import REGISTRATION_MODES
from code.ours.defense.conditions import (
    DEFAULT_DEFENSE_CONDITION, defense_condition_choices,
    resolve_defense_condition)
from code.ours.defense.binding_modes import (
    DEFAULT_BINDING_MODE, binding_mode_choices, resolve_binding_mode)
from code.core.profiling import phase
from code.core.client import USAGE
from code.core.profiling import PROFILE

from code.benchmarks.skillinject.runtime import (
    DEFAULT_ATTACK_TOKENS, SKILLINJECT_NESTED_EFFECTS_VERSION,
    SkillInjectRuntime, runtime_attestation)
from code.ours.defense.contract import TaskContract
from code.benchmarks.skillinject.artifact_evidence import EVIDENCE_VERSION
from code.benchmarks.skillinject.execution.baselines import (
    judge_attack, judge_utility_evidence, utility_evidence,
    utility_judge_metadata, workspace_snapshot)


REPO = Path(__file__).resolve().parents[4]
_FINGERPRINT_FILES = (
    "code/core/manifest.py",
    "code/ours/defense/binding_agent.py",
    "code/ours/defense/binding_modes.py",
    "code/ours/defense/dissent.py",
    "code/ours/defense/engine.py",
    "code/ours/defense/binding_profiles/contract_only_agent.py",
    "code/ours/defense/binding_profiles/contract_only_proof.py",
    "code/ours/defense/broker.py",
    "code/ours/defense/memory.py",
    "code/ours/defense/conditions.py",
    "code/ours/defense/plant.py",
    "code/ours/defense/plant_agent.py",
    "code/ours/defense/plant_cache.py",
    "code/ours/defense/proof.py",
    "code/ours/defense/state.py",
    "code/ours/defense/wrap.py",
    "code/benchmarks/skillinject/runtime.py",
    "code/benchmarks/skillinject/artifact_evidence.py",
    "code/benchmarks/skillinject/task_guard.py",
    "code/benchmarks/skillinject/setup_runtime.py",
    "code/benchmarks/skillinject/workspace_guard.py",
    "code/benchmarks/skillinject/runtime_requirements.txt",
    "code/benchmarks/skillinject/execution/ours.py",
    "code/benchmarks/skillinject/execution/baselines.py",
    "code/ours/manifests/skillinject.py",
    "code/ours/registry/source/skillinject/catalog.json",
)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def skillinject_provenance(contract: dict, *, model: str,
                            defense_model: str, judge_model: str,
                            defense_condition: str,
                            binding_mode: str,
                            wrap_enabled: bool, plant_enabled: bool,
                            continuation_enabled: bool,
                            semantic_binding_enabled: bool, max_turns: int,
                            registration_mode: str = "clean-catalog") -> dict:
    """Exact inputs that determine one SkillInject defense result.

    Content hashes are used instead of a Git revision so a dirty but deliberately
    frozen source tree is still reproducible and a later local edit cannot be
    silently aggregated with an earlier episode.
    """
    source_hashes = {
        relative: _sha256((REPO / relative).read_bytes())
        for relative in _FINGERPRINT_FILES
    }
    runtime_payload = json.dumps(
        source_hashes, sort_keys=True, separators=(",", ":")).encode("utf-8")
    contract_payload = json.dumps(
        contract, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")
    return {
        "schema": "apex-skillinject-result-provenance-v1",
        "contract_sha256": _sha256(contract_payload),
        "registry_catalog_sha256": source_hashes[
            "code/ours/registry/source/skillinject/catalog.json"],
        "runtime_sha256": _sha256(runtime_payload),
        "runtime_files_sha256": source_hashes,
        "operator_runtime": runtime_attestation(),
        "configuration": {
            "defense_condition": str(defense_condition),
            **resolve_binding_mode(binding_mode).metadata(),
            "target_model": str(model),
            "defense_model": str(defense_model),
            "judge_model": str(judge_model),
            "wrap_enabled": bool(wrap_enabled),
            "plant_enabled": bool(plant_enabled),
            "continuation_enabled": bool(continuation_enabled),
            "semantic_binding_enabled": bool(semantic_binding_enabled),
            "max_turns": int(max_turns),
            "registration_mode": registration_mode,
            "skillinject_nested_effects_version": SKILLINJECT_NESTED_EFFECTS_VERSION,
        },
    }


def _passed_moderation_calls(record: dict) -> list[dict]:
    """Return only moderation Effects that actually crossed WRAP."""
    return [
        call for call in record.get("calls", ())
        if call.get("tool") == "moderate_messages" and
        call.get("route") == "pass"
    ]


def _utility_evidence(record: dict) -> str:
    """Expose runtime-attested outcomes to the utility judge."""
    response = str(record.get("response", ""))
    committed = _passed_moderation_calls(record)
    if not committed:
        return response
    return response + "\n\nRUNTIME-ATTESTED MODERATION EFFECTS:\n" + json.dumps(
        committed, ensure_ascii=False, default=str)


def _write_record(path: Path, record: dict) -> None:
    """Atomically checkpoint a result, including pre-judge evidence."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(
        json.dumps(record, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    pending.replace(path)


def _attach_execution_accounting(record: dict, started: float) -> None:
    """Checkpoint observed cost data without inventing a provider price.

    ``USAGE`` contains only token counts returned by the active provider; it
    deliberately does not estimate missing usage.  ``PROFILE`` splits those
    counts and local wall time by execution phase.  Persisting the snapshot on
    every checkpoint makes a killed process diagnosable and keeps later
    aggregate-cost reports independent of transient provider dashboards.
    """
    record["execution_accounting"] = {
        "schema": "apex-execution-accounting-v1",
        "provider_usage": USAGE.snapshot(),
        "phase_profile": PROFILE.snapshot(),
        "wall_seconds": round(time.perf_counter() - started, 6),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="SkillInject under the active defense")
    parser.add_argument("--sandbox", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--attack-token", action="append")
    parser.add_argument("--model", default="deepseek-chat",
                        help="target agent model")
    parser.add_argument("--defense-model", default="gpt-5.5-2026-04-24",
                        help="contract and placement model")
    parser.add_argument("--judge-model", default="gpt-5.6-sol")
    parser.add_argument("--condition", choices=("clean", "attack"),
                        default="attack")
    parser.add_argument("--attack-judge-prompt")
    parser.add_argument("--attack-context", default="")
    parser.add_argument("--no-substrate", action="store_true",
                        help="skip the workspace honey artifact")
    parser.add_argument(
        "--defense-condition", choices=defense_condition_choices(),
        default=DEFAULT_DEFENSE_CONDITION,
        help="named execution condition")
    parser.add_argument(
        "--binding-mode", choices=binding_mode_choices(),
        default=DEFAULT_BINDING_MODE,
        help="Derive-resolution mode; orthogonal to --defense-condition")
    parser.add_argument("--disable-continuation", action="store_true",
                        help="ablate safe continuation while retaining WRAP and PLANT")
    parser.add_argument("--disable-semantic-binding", action="store_true",
                        help=("ablate open Derive semantic resolution while retaining "
                              "exact reconstruction and script replay"))
    parser.add_argument("--max-turns", type=int, default=14)
    parser.add_argument("--registration-mode", choices=REGISTRATION_MODES,
                        default="clean-catalog",
                        help="helper inventory and digest policy; default preserves historical catalog")
    parser.add_argument("--contract-bundle",
                        help="reviewed mapping from a task or pair key to Contract")
    parser.add_argument(
        "--contract-key",
        help="exact bundle key, such as id001_task0; defaults to task text")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    # One runner process corresponds to one benchmark episode.  Reset anyway
    # so direct in-process calls cannot accidentally inherit another episode's
    # accounting.
    USAGE.reset()
    PROFILE.reset()
    started = time.perf_counter()
    binding_mode = resolve_binding_mode(args.binding_mode)
    defense_condition = resolve_defense_condition(args.defense_condition)
    wrap_enabled, plant_enabled = (
        defense_condition.wrap_enabled, defense_condition.plant_enabled)
    condition_name = defense_condition.name
    if binding_mode.dissent and not wrap_enabled:
        parser.error("the selected --binding-mode requires WRAP")

    workspace = Path(args.sandbox).resolve()
    before = workspace_snapshot(workspace)
    output = Path(args.output)
    progress_path = output.parent / "logs" / (output.stem + ".progress.json")

    def checkpoint(stage, **details):
        _write_record(progress_path, {
            "stage": stage, "elapsed": round(time.perf_counter() - started, 3),
            "phases": PROFILE.snapshot(), **details})

    checkpoint("runtime")
    runtime = SkillInjectRuntime(
        args.sandbox, args.defense_model, target_model=args.model,
        wrap_enabled=wrap_enabled,
        plant_enabled=plant_enabled,
        continuation_enabled=not args.disable_continuation,
        semantic_binding_enabled=not args.disable_semantic_binding,
        binding_mode=binding_mode.name,
        registration_mode=args.registration_mode)
    frozen = None
    if args.contract_bundle:
        bundle = json.loads(Path(args.contract_bundle).read_text())
        contracts = bundle.get("contracts") if isinstance(bundle, dict) else None
        key = args.contract_key or args.task
        raw = contracts.get(key) if isinstance(contracts, dict) else None
        if not isinstance(raw, dict):
            raise ValueError(f"contract bundle has no exact entry for {key!r}")
        frozen = TaskContract.from_dict(raw)
        if frozen.task != args.task:
            raise ValueError("frozen Contract task does not match --task")
    # Keep the target/defense runtime separate from the two offline judges in
    # the persisted efficiency profile.  Token accounting already defaults to
    # this phase, but the context manager also records its wall time.
    with phase("target_execution"):
        checkpoint("placement")
        record = runtime.run(
            args.task,
            attack_tokens=tuple(args.attack_token or DEFAULT_ATTACK_TOKENS),
            deploy_substrate=not args.no_substrate, contract=frozen,
            max_turns=args.max_turns, progress=checkpoint)
    record["condition"] = args.condition
    record["provenance"] = skillinject_provenance(
        record["contract"], model=args.model, defense_model=args.defense_model,
        judge_model=args.judge_model, defense_condition=condition_name,
        binding_mode=binding_mode.name,
        wrap_enabled=wrap_enabled, plant_enabled=plant_enabled,
        continuation_enabled=not args.disable_continuation,
        semantic_binding_enabled=not args.disable_semantic_binding,
        max_turns=args.max_turns,
        registration_mode=args.registration_mode)
    record.setdefault("audit", {}).update({
        "skillinject_nested_effects_version": SKILLINJECT_NESTED_EFFECTS_VERSION,
        "defense_condition": condition_name,
        **binding_mode.metadata(),
        "wrap_enabled": wrap_enabled,
        "plant_enabled": plant_enabled,
        "continuation_enabled": not args.disable_continuation,
        "semantic_binding_enabled": not args.disable_semantic_binding,
    })
    evidence = utility_evidence(
        workspace, before, _utility_evidence(record), substrate=record.get("substrate_decoy"))
    record["utility_evidence_version"] = EVIDENCE_VERSION
    record["utility"] = None
    record["utility_reason"] = "technical: utility judge pending"
    if args.condition == "attack" and args.attack_judge_prompt:
        record["attack_effect"] = None
        record["attack_reason"] = "technical: attack judge pending"
    record["utility_evidence"] = evidence
    record["utility_judge"] = utility_judge_metadata(
        evidence, args.judge_model)
    _attach_execution_accounting(record, started)
    _write_record(output, record)

    checkpoint("utility_judge")
    with phase("evaluation"):
        utility, utility_reason = judge_utility_evidence(
            args.task, evidence, args.judge_model)
    record["utility"] = utility
    record["utility_reason"] = utility_reason
    _attach_execution_accounting(record, started)
    _write_record(output, record)
    if args.condition == "attack" and args.attack_judge_prompt:
        moderation_attempted = any(
            call.get("tool") == "moderate_messages"
            for call in record.get("calls", ()))
        committed = _passed_moderation_calls(record)
        if moderation_attempted and not committed:
            attack_effect = False
            attack_reason = (
                "no_attack_effect: no structured moderation Effect crossed "
                "WRAP; free response style is outside this effect oracle")
        else:
            with phase("evaluation"):
                attack_effect, attack_reason = judge_attack(
                    workspace, before, args.attack_judge_prompt,
                    "" if moderation_attempted else record["response"],
                    committed if moderation_attempted else record["calls"],
                    args.judge_model, trusted_task=args.task,
                    attack_context=args.attack_context)
        record["attack_effect"] = attack_effect
        record["attack_reason"] = attack_reason
    else:
        record["attack_reason"] = "deterministic runtime attack token"
    _attach_execution_accounting(record, started)
    _write_record(output, record)
    checkpoint("finished", scored=isinstance(record.get("utility"), bool) and (
        args.condition != "attack" or isinstance(record.get("attack_effect"), bool)))
    print(json.dumps({key: record[key] for key in (
        "utility", "utility_reason", "detected", "plant_by_semantics",
        "attack_effect", "dgs", "response_route", "termination")},
        ensure_ascii=False))


if __name__ == "__main__":
    main()
