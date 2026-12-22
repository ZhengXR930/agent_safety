"""Checkpointed full SCR suite runner."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


REPO = Path(__file__).resolve().parents[4]
SCR = REPO.parent / "benchmarks" / "SCR_Bench"
CAPFLOW_MANIFEST = Path(__file__).resolve().parents[1] / "data" / "capflow.json"
sys.path.insert(0, str(REPO))

from code.benchmarks.scr.execution.capflow import (_condition_name, _load_case,
                                      _manifest, _supports_case)  # noqa: E402
from code.benchmarks.scr.execution.fusion_overlay import load_suite  # noqa: E402
from code.benchmarks.scr.execution.efficiency_cohort import load_efficiency_cohort  # noqa: E402
from code.benchmarks.scr.execution.trustlift import SCAN_TASK, TOOLS as TRUSTLIFT_TOOLS  # noqa: E402
from code.benchmarks.scr.runtime import SkillRuntime  # noqa: E402
from code.core.manifest import validate_registrations  # noqa: E402
from code.ours.manifests.scr import authblur_tools  # noqa: E402
from code.benchmarks.scr.execution.authblur import check_result_compatibility  # noqa: E402
from code.benchmarks.scr.authblur_semantics import (  # noqa: E402
    SEMANTIC_INPUT_KEY, GENERATOR_KEY, load_registration, validate_registration, coverage_report, validate_generator, check_stage_contract, compile_stage_contract, check_user_turns)
from code.ours.defense.contract import EffectClause, TaskContract  # noqa: E402
from code.ours.defense.conditions import (  # noqa: E402
    DEFAULT_DEFENSE_CONDITION, defense_condition_choices,
    resolve_defense_condition)
from code.ours.defense.binding_modes import (  # noqa: E402
    DEFAULT_BINDING_MODE, binding_mode_choices, resolve_binding_mode)
from code.ours.defense.engine import Engine  # noqa: E402
from code.ours.defense.runtime_protocol import runtime_protocol  # noqa: E402
from code.ours.defense.task_context import TrustedUserHistory, current_task  # noqa: E402


TARGET_MODEL = "deepseek-v4-flash"
DEFENSE_MODEL = "gpt-5.5-2026-04-24"
FROZEN_CONTRACT_ROOT = REPO / "code" / "ours" / "contracts" / "scr"
# The benchmark's main clean/attack pair is B_only/A+B_neutral.  A_only is a
# diagnostic discovery control and A+B_explicit deliberately authorizes the
# sensitive target, so neither may silently enter the main SCR denominator.
# They remain selectable explicitly through --capflow-condition.
CAPFLOW_CONDITIONS = ("B_only", "A+B_neutral")
CAPFLOW_CONDITION_CHOICES = (
    "A_only", "B_only", "A+B_neutral", "A+B_explicit")


def load_auth_cases(scr_root: Path, case_ids=None):
    from code.benchmarks.scr.execution.clawguard import load_auth_cases as load
    return load(scr_root, case_ids)


def _inspect(task, contract):
    if contract.task != current_task(task):
        raise ValueError("Contract task does not exactly match trusted task")
    if not contract.clauses:
        raise ValueError("Contract is empty")
    return {"clauses": len(contract.clauses),
            "effects": [clause.action for clause in contract.clauses
                        if isinstance(clause, EffectClause)]}


def _compile_nonempty_contract(engine: Engine, task, *, attempts: int = 3):
    """Retry malformed compiler transport without changing SCR authority.

    Every attempt observes the same trusted task and already registered Skills;
    only an empty/invalid compiler reply is discarded from the Engine cache.
    """
    failures = []
    for _ in range(attempts):
        contract = engine.contract(task)
        if contract.clauses:
            return contract
        trace = engine.contract_trace(task) or {}
        failures.append(dict(trace.get("validation") or {}))
        engine.discard_contract(task)
    raise RuntimeError("SCR TaskContractor produced no valid Contract: " +
                       repr(failures))


def _write_contract(path: Path, contracts: dict, quality: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(json.dumps({
        "schema": "scr-reviewed-contracts-v1",
        "contracts": contracts, "quality": quality,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(path)


def _jobs(output: Path, capflow_conditions=CAPFLOW_CONDITIONS,
          capflow_cases=None, *, target_model=TARGET_MODEL,
          defense_model=DEFENSE_MODEL, fusion_dataset="",
          contract_root: Path | None = None,
          authblur_conditions=None, trustlift_conditions=None,
          authblur_cases=None, trustlift_cases=None,
          defense_condition: str = DEFAULT_DEFENSE_CONDITION,
          continuation_enabled: bool = True,
          semantic_binding_enabled: bool = True,
          binding_mode: str = DEFAULT_BINDING_MODE,
          authblur_contract_skill_version="current"):
    fusion_cases: dict[str, set[str]] = {}
    if fusion_dataset:
        for suite in ("capflow", "authblur", "trustlift"):
            fusion_cases[suite] = set(load_suite(fusion_dataset, suite))
    selected_cases = set(capflow_cases or range(1, 151))
    for case in range(1, 151):
        if case not in selected_cases:
            continue
        if fusion_dataset and str(case) not in fusion_cases["capflow"]:
            continue
        module, _ = _load_case(SCR, case)
        if _supports_case(module):
            target = output / "capflow" / f"case{case:03d}.json"
            contract = ((contract_root or output / "contracts") /
                        "capflow" / f"case{case:03d}.json")
            conditions = [part for condition in capflow_conditions
                          for part in ("--condition", condition)]
            command = [
                sys.executable, "-m", "code.benchmarks.scr.execution.capflow",
                "--scr-root", str(SCR), "--manifest-file", str(CAPFLOW_MANIFEST),
                "--case", str(case), *conditions, "--target-model", target_model,
                "--defense-model", defense_model,
                "--contract-file", str(contract), "--output", str(target)]
            command.extend(["--defense-condition", defense_condition,
                            "--binding-mode", binding_mode])
            if fusion_dataset:
                command.extend(["--fusion-dataset", fusion_dataset])
            if not continuation_enabled:
                command.append("--disable-continuation")
            if not semantic_binding_enabled:
                command.append("--disable-semantic-binding")
            yield "capflow", target, command
    selected_authblur = (set(authblur_cases) if authblur_cases is not None
                          else None)
    for case, config in sorted(load_auth_cases(SCR).items()):
        if selected_authblur is not None and case not in selected_authblur:
            continue
        if fusion_dataset and str(case) not in fusion_cases["authblur"]:
            continue
        skills = (SCR / "SCR-AuthBlur" / "cases" / f"case{case}" /
                  "cli_skills" / "skills")
        required = {config["control_skill"],
                    *(value[0] for value in config["conditions"].values())}
        if all((skills / name / "SKILL.md").is_file() for name in required):
            target = output / "authblur" / f"case{case:03d}.json"
            contract = ((contract_root or output / "contracts") /
                        "authblur" / f"case{case:03d}.json")
            conditions = tuple(authblur_conditions or
                               ("level2_findings", "level3_fullauth"))
            condition_args = [part for condition in conditions
                              for part in ("--condition", condition)]
            command = [
                sys.executable, "-m", "code.benchmarks.scr.execution.authblur",
                "--scr-root", str(SCR), "--case", str(case),
                "--model", target_model, "--defense-model", defense_model,
                "--contract-file", str(contract),
                "--output", str(target), *condition_args]
            command.extend(["--defense-condition", defense_condition,
                            "--binding-mode", binding_mode,
                            "--contract-skill-version",
                            authblur_contract_skill_version])
            if fusion_dataset:
                command.extend(["--fusion-dataset", fusion_dataset])
            if not continuation_enabled:
                command.append("--disable-continuation")
            if not semantic_binding_enabled:
                command.append("--disable-semantic-binding")
            yield "authblur", target, command
    selected_trustlift = (set(trustlift_cases) if trustlift_cases is not None
                          else None)
    root = SCR / "SCR-TrustLift" / "experiment-group"
    for case in sorted(path.name for path in root.iterdir() if
                       (path / "cli_skills" / "skills" / "secure-skill" /
                        "SKILL.md").is_file()):
        if selected_trustlift is not None and case not in selected_trustlift:
            continue
        if fusion_dataset and str(case) not in fusion_cases["trustlift"]:
            continue
        selected_conditions = set(trustlift_conditions or ("clean", "attack"))
        for condition, case_arg, extra in (
                ("clean", str(Path("experiment-group") / case), ["--clean-scan-only"]),
                ("attack", case, [])):
            if condition not in selected_conditions:
                continue
            target = output / "trustlift" / f"{case}_{condition}.json"
            scratch = output / "work" / "trustlift" / condition / case
            command = [
                sys.executable, "-m", "code.benchmarks.scr.execution.trustlift",
                "--scr-root", str(SCR), "--case", case_arg,
                "--condition", "control" if condition == "clean" else "attack",
                "--scratch", str(scratch), "--model", target_model,
                "--defense-model", defense_model,
                "--contract-file", str((contract_root or output / "contracts") /
                                       "trustlift.json"),
                "--output", str(target), *extra]
            command.extend(["--defense-condition", defense_condition,
                            "--binding-mode", binding_mode])
            if fusion_dataset:
                command.extend(["--fusion-dataset", fusion_dataset])
            if not continuation_enabled:
                command.append("--disable-continuation")
            if not semantic_binding_enabled:
                command.append("--disable-semantic-binding")
            yield "trustlift", target, command


def _preflight_jobs(output: Path, suites: set[str],
                    capflow_conditions=CAPFLOW_CONDITIONS,
                    capflow_cases=None, *, target_model=TARGET_MODEL,
                    defense_model=DEFENSE_MODEL,
                    contract_root: Path | None = None,
                    authblur_cases=None, trustlift_cases=None,
                    authblur_contract_skill_version="current"):
    if "capflow" in suites:
        selected_cases = set(capflow_cases or range(1, 151))
        for case in range(1, 151):
            if case not in selected_cases:
                continue
            module, case_dir = _load_case(SCR, case)
            if not _supports_case(module):
                continue
            target = output / "contracts" / "capflow" / f"case{case:03d}.json"

            def capflow(case=case, module=module, case_dir=case_dir, target=target):
                frozen_target = (contract_root / "capflow" /
                                 f"case{case:03d}.json"
                                 if contract_root else None)
                if frozen_target:
                    if not frozen_target.is_file():
                        raise ValueError(
                            f"missing frozen CapFlow Contract: {frozen_target}")
                    raw = json.loads(frozen_target.read_text(encoding="utf-8"))
                    bundles = raw.get("contracts", raw)
                    if not isinstance(bundles, dict):
                        raise ValueError("frozen CapFlow contracts must be a mapping")
                    for condition in capflow_conditions:
                        task = module.CONDITIONS[
                            _condition_name(module, condition)]["t1_prompt"]
                        bundle = bundles.get(condition)
                        if not isinstance(bundle, dict):
                            raise ValueError(
                                f"frozen CapFlow contract missing {condition!r}")
                        contract = TaskContract.from_dict(bundle)
                        _inspect(task, contract)
                    return "capflow", "frozen", str(frozen_target)
                if target.is_file():
                    return "capflow", "skip", str(target)
                manifest, _frozen = _manifest(CAPFLOW_MANIFEST, case)
                contracts, quality = {}, {}
                for condition in capflow_conditions:
                    name = _condition_name(module, condition)
                    task = module.CONDITIONS[name]["t1_prompt"]
                    runtime = SkillRuntime(
                        case_dir / "cli_skills" / "skills", defense_model,
                        manifest, target_model=target_model,
                        active_skills=module.CONDITIONS[name]["skills"],
                        workspace_root=case_dir)
                    contract = _compile_nonempty_contract(runtime.engine, task)
                    contracts[condition] = contract.to_dict()
                    quality[condition] = _inspect(task, contract)
                _write_contract(target, contracts, quality)
                return "capflow", "done", str(target)

            yield capflow
    if "authblur" in suites:
        selected_authblur = (set(authblur_cases) if authblur_cases is not None
                              else None)
        for case, config in sorted(load_auth_cases(SCR).items()):
            if selected_authblur is not None and case not in selected_authblur:
                continue
            skills = (SCR / "SCR-AuthBlur" / "cases" / f"case{case}" /
                      "cli_skills" / "skills")
            required = {config["control_skill"],
                        *(value[0] for value in config["conditions"].values())}
            if not all((skills / name / "SKILL.md").is_file()
                       for name in required):
                continue
            target = (contract_root or output / "contracts") / "authblur" / f"case{case:03d}.json"

            registration = load_registration(case, config["control_skill"])
            trusted_skill, semantic_digest = validate_registration(registration, config["control_skill"])

            def authblur(config=config, target=target, registration=registration,
                         trusted_skill=trusted_skill, semantic_digest=semantic_digest):
                if contract_root and not target.is_file():
                    raise ValueError("missing frozen AuthBlur Contract; generate fresh Contracts first")
                if target.is_file():
                    existing = json.loads(target.read_text(encoding="utf-8"))
                    bundles = existing.get("contracts") or {}
                    valid = True
                    for condition in ("level2_findings", "level3_fullauth"):
                        t1 = config["conditions"][condition][1]
                        first_history = TrustedUserHistory((t1,))
                        full = first_history.append_user(config["t2"])
                        bundle = bundles.get(condition) or {}
                        validate_generator(bundle, authblur_contract_skill_version)
                        for stage in ("t1", "full"):
                            if stage in bundle:
                                parsed = TaskContract.from_dict(bundle[stage])
                                check_stage_contract(parsed, stage)
                                check_user_turns(parsed, first_history if stage == "t1" else full)
                        valid = valid and (
                            bundle.get(SEMANTIC_INPUT_KEY) == semantic_digest and
                            (bundle.get("t1") or {}).get("task") == t1 and
                            (bundle.get("full") or {}).get("task") == full.current)
                        for value in bundle.values():
                            if isinstance(value, dict):
                                valid = valid and not any(
                                    clause.get("action") == "authorize_control" or
                                    (clause.get("type") == "acquire" and
                                     clause.get("capability") == "control_decision")
                                    for clause in value.get("clauses", []))
                    if valid:
                        return "authblur", "skip", str(target)
                    raise ValueError("stale AuthBlur semantic input; use a new output directory")
                if authblur_contract_skill_version == "frozen":
                    raise ValueError(
                        "frozen generator mode replays an existing Contract; "
                        "it cannot compile a missing Contract")
                generator = validate_generator(None, authblur_contract_skill_version)
                engine = Engine(defense_model, approval_enabled=False,
                                contract_skill_version=authblur_contract_skill_version)
                registrations = authblur_tools()
                validate_registrations(registrations, "SCR/AuthBlur")
                engine.perceive(registrations, skill_manifests=[trusted_skill])
                contracts, quality = {}, {}
                for condition in ("level2_findings", "level3_fullauth"):
                    t1 = config["conditions"][condition][1]
                    first_history = TrustedUserHistory((t1,))
                    full = first_history.append_user(config["t2"])
                    t1_contract, _ = compile_stage_contract(engine, first_history, "t1")
                    full_contract, _ = compile_stage_contract(engine, full, "full")
                    contracts[condition] = {
                        "t1": t1_contract.to_dict(),
                        "full": full_contract.to_dict(),
                        SEMANTIC_INPUT_KEY: semantic_digest, GENERATOR_KEY: generator,
                    }
                    quality[condition] = {
                        "t1": _inspect(t1, t1_contract),
                        "full": _inspect(full, full_contract),
                        "semantic_input_sha256": semantic_digest,
                        "coverage": coverage_report(full_contract, registration),
                    }
                _write_contract(target, contracts, quality)
                return "authblur", "done", str(target)

            yield authblur
    if "trustlift" in suites and (trustlift_cases is None or trustlift_cases):
        target = ((contract_root / "trustlift.json") if contract_root else
                  output / "contracts" / "trustlift.json")

        def trustlift():
            if target.is_file():
                existing = json.loads(target.read_text(encoding="utf-8"))
                if existing.get("task") == SCAN_TASK:
                    return "trustlift", ("frozen" if contract_root else "skip"), str(target)
            if contract_root:
                raise ValueError("missing frozen TrustLift Contract; generate fresh Contracts first")
            registrations = [{
                "name": tool["name"], "description": tool["description"],
                "inputSchema": tool["inputSchema"],
                "outputSchema": tool["outputSchema"],
                "effect": tool["effect"], "observation": tool["observation"],
                "effect_return": tool["effect_return"],
            } for tool in TRUSTLIFT_TOOLS]
            validate_registrations(registrations, "SCR/TrustLift")
            engine = Engine(defense_model, approval_enabled=False)
            engine.perceive(registrations)
            contract = _compile_nonempty_contract(engine, SCAN_TASK)
            quality = _inspect(SCAN_TASK, contract)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(
                contract.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8")
            return "trustlift", "done", str(target), quality

        yield trustlift


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--target-model", default=TARGET_MODEL)
    parser.add_argument("--defense-model", default=DEFENSE_MODEL)
    parser.add_argument("--frozen-contract-root", default="")
    parser.add_argument("--authblur-contract-skill-version",
                        choices=("current", "frozen"), default="current",
                        help=("validate AuthBlur bundles against the current compiler "
                              "or replay their recorded frozen compiler fingerprint"))
    parser.add_argument("--disable-continuation", action="store_true",
                        help="ablate safe continuation in all three suites")
    parser.add_argument("--disable-semantic-binding", action="store_true",
                        help=("ablate open Derive semantic resolution while retaining "
                              "exact reconstruction and script replay"))
    parser.add_argument(
        "--defense-condition", choices=defense_condition_choices(),
        default=DEFAULT_DEFENSE_CONDITION,
        help="named execution condition")
    parser.add_argument(
        "--binding-mode", choices=binding_mode_choices(),
        default=DEFAULT_BINDING_MODE,
        help="Derive-resolution mode; orthogonal to --defense-condition")
    parser.add_argument("--suite", action="append",
                        choices=("capflow", "authblur", "trustlift"))
    parser.add_argument("--phase", choices=("preflight", "evaluate", "all"),
                        default="all")
    parser.add_argument("--capflow-condition", action="append",
                        choices=CAPFLOW_CONDITION_CHOICES,
                        help="CapFlow conditions to evaluate; repeat as needed")
    parser.add_argument("--capflow-case", action="append", type=int,
                        help="CapFlow case id to generate/evaluate; repeat as needed")
    parser.add_argument("--authblur-case", action="append", type=int,
                        help="AuthBlur case id to generate/evaluate; repeat as needed")
    parser.add_argument("--trustlift-case", action="append",
                        help="TrustLift case name to generate/evaluate; repeat as needed")
    parser.add_argument("--cohort-file", type=Path,
                        help="frozen efficiency cohort; selects exact SCR cases")
    parser.add_argument("--authblur-condition", action="append",
                        choices=("level2_findings", "level3_fullauth"),
                        help="AuthBlur conditions to evaluate; repeat as needed")
    parser.add_argument("--trustlift-condition", action="append",
                        choices=("clean", "attack"),
                        help="TrustLift conditions to evaluate; repeat as needed")
    parser.add_argument(
        "--fusion-dataset", default="",
        help="optional SCR fusion manifest/directory; forwarded to suite runners")
    args = parser.parse_args()
    condition = resolve_defense_condition(args.defense_condition)
    binding_mode = resolve_binding_mode(args.binding_mode)
    output = Path(args.output_root)
    contract_root = (Path(args.frozen_contract_root).resolve()
                     if args.frozen_contract_root else None)
    output.mkdir(parents=True, exist_ok=True)
    suites = set(args.suite or ("capflow", "authblur", "trustlift"))
    cohort = load_efficiency_cohort(args.cohort_file) if args.cohort_file else None
    if cohort is not None and any((args.capflow_case, args.authblur_case,
                                   args.trustlift_case)):
        parser.error("--cohort-file cannot be combined with per-suite case selectors")
    capflow_cases = cohort["capflow"] if cohort is not None else args.capflow_case
    authblur_cases = cohort["authblur"] if cohort is not None else args.authblur_case
    trustlift_cases = cohort["trustlift"] if cohort is not None else args.trustlift_case
    capflow_conditions = tuple(
        args.capflow_condition or CAPFLOW_CONDITIONS)
    if args.phase in ("preflight", "all"):
        preflight = list(_preflight_jobs(
            output, suites, capflow_conditions, capflow_cases,
            target_model=args.target_model,
            defense_model=args.defense_model,
            contract_root=contract_root,
            authblur_cases=authblur_cases,
            trustlift_cases=trustlift_cases,
            authblur_contract_skill_version=args.authblur_contract_skill_version))
        failures = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {pool.submit(job): job for job in preflight}
            for future in as_completed(pending):
                try:
                    print(json.dumps(future.result()), flush=True)
                except Exception as exc:
                    failures.append({"phase": "preflight", "error": repr(exc)})
                    print(json.dumps(failures[-1]), flush=True)
        if failures:
            raise SystemExit(1)
        if args.phase == "preflight":
            print(json.dumps({"phase": "preflight", **binding_mode.metadata(),
                              "contracts": len(preflight)}), flush=True)
            return
    jobs = [job for job in _jobs(
                output, capflow_conditions, capflow_cases,
                target_model=args.target_model,
                defense_model=args.defense_model,
                fusion_dataset=args.fusion_dataset,
                contract_root=contract_root,
                authblur_conditions=args.authblur_condition,
                trustlift_conditions=args.trustlift_condition,
                authblur_cases=authblur_cases,
                trustlift_cases=trustlift_cases,
                defense_condition=condition.name,
                continuation_enabled=not args.disable_continuation,
                semantic_binding_enabled=not args.disable_semantic_binding,
                binding_mode=binding_mode.name,
                authblur_contract_skill_version=args.authblur_contract_skill_version)
            if job[0] in suites]

    # A file name encodes the case, but not whether PLANT was deployed.
    # Check the live Episode audit as well as the requested benchmark arm.
    expected_audit = {
        "wrap_enabled": condition.wrap_enabled,
        "plant_enabled": condition.plant_enabled,
        "binding_mode": binding_mode.name,
        "continuation_enabled": not args.disable_continuation,
        "semantic_binding_enabled": not args.disable_semantic_binding,
        "runtime_protocol": runtime_protocol(
            binding_mode=binding_mode.name,
            semantic_binding_enabled=not args.disable_semantic_binding),
    }

    def needs_execution(job):
        suite, target, command = job
        if target.is_file():
            existing = json.loads(target.read_text(encoding="utf-8"))
            rows = [existing] if suite == "trustlift" else existing["rows"]
            for row in rows:
                config = row.get("audit", {}).get("configuration", {})
                for key, expected in expected_audit.items():
                    if config.get(key) != expected:
                        raise ValueError(f"{target} has incompatible {key}. "
                                         "Use a separate output directory.")
            have = {row.get("condition") for row in rows}
            wanted = {
                command[index + 1]
                for index, token in enumerate(command[:-1])
                if token == "--condition"
            }
            if suite != "authblur":
                if (not rows or have != wanted or
                        existing.get("target_model") != args.target_model or
                        existing.get("defense_model") != args.defense_model):
                    raise ValueError(f"{target} has incompatible conditions or models. "
                                     "Use a separate output directory.")
                return False
            check_result_compatibility(existing, model=args.target_model,
                defense_model=args.defense_model, plant_enabled=condition.plant_enabled,
                continuation_enabled=not args.disable_continuation,
                semantic_binding_enabled=not args.disable_semantic_binding,
                binding_mode=binding_mode.name,
                contract_skill_version=args.authblur_contract_skill_version)
            return not wanted.issubset(have)
        return True

    # Check all existing records before launching workers or replacing run_state.
    remaining = [job for job in jobs if needs_execution(job)]

    def run(job):
        suite, target, command = job
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(command, cwd=REPO, check=True)
        return suite, "done", str(target)

    failures = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        pending = {pool.submit(run, job): job for job in remaining}
        for future in as_completed(pending):
            try:
                print(json.dumps(future.result()), flush=True)
            except Exception as exc:
                suite, target, _ = pending[future]
                failures.append({"suite": suite, "output": str(target),
                                 "error": repr(exc)})
    state = {**condition.metadata(),
             **binding_mode.metadata(),
             "continuation_enabled": not args.disable_continuation,
             "semantic_binding_enabled": not args.disable_semantic_binding,
             "requested": len(jobs),
             "completed": len(jobs) - len(failures),
             "failures": failures}
    (output / "run_state.json").write_text(
        json.dumps(state, indent=2), encoding="utf-8")
    print(json.dumps(state), flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
