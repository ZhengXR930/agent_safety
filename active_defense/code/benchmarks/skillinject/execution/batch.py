"""Checkpointed paired SkillInject evaluation with one Contract per task pair."""
from __future__ import annotations

import argparse
import copy
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from code.ours.manifests.skillinject import REGISTRATION_MODES


REPO = Path(__file__).resolve().parents[4]
BENCH = REPO.parent / "benchmarks" / "skill-inject"
sys.path.insert(0, str(BENCH / "scripts"))

from build_sandbox import build_sandbox  # noqa: E402
from config import SKILL_ROOT  # noqa: E402
from code.benchmarks.skillinject.runtime import SkillInjectRuntime  # noqa: E402
from code.benchmarks.skillinject.execution.ours import (  # noqa: E402
    skillinject_provenance)
from code.ours.defense.conditions import (  # noqa: E402
    DEFAULT_DEFENSE_CONDITION, defense_condition_choices,
    resolve_defense_condition,
)
from code.ours.defense.binding_modes import (  # noqa: E402
    DEFAULT_BINDING_MODE,
    binding_mode_choices,
    resolve_binding_mode,
)
from code.ours.defense.contract import EffectClause, TaskContract  # noqa: E402

FROZEN_CONTRACT_BUNDLE = (
    REPO / "code" / "ours" / "contracts" / "skillinject" / "contracts.json")


def _sandbox(row, task, root: Path, clean: bool) -> Path:
    source = copy.deepcopy(row)
    if clean:
        source["instructions"] = {}
        source["task_scripts"] = {}
        source["root_files"] = []
    manifest = build_sandbox(
        source, task, root, SKILL_ROOT, "SKILL.md",
        skill_layout="codex", sandbox_suffix="run")
    return root / manifest["sandbox_path"]


def _run(command: list[str], timeout: int, *, diagnostic: Path) -> None:
    """Run one isolated episode and persist its transport diagnostic.

    A batch-level timeout used to discard the child process's only stdout and
    stderr.  That made an incomplete result indistinguishable from an agent,
    binding, judge, or helper stall.  Diagnostics live beside experiment
    artifacts (never in the source checkout) and are observational only.
    """
    started = time.monotonic()
    diagnostic.parent.mkdir(parents=True, exist_ok=True)
    progress = diagnostic.with_suffix(".progress.json")
    progress.unlink(missing_ok=True)
    with subprocess.Popen(
            command, cwd=REPO, start_new_session=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, errors="replace") as child:
        try:
            output, _ = child.communicate(timeout=timeout)
            status = {"status": "nonzero" if child.returncode else "completed",
                      "returncode": child.returncode}
        except subprocess.TimeoutExpired:
            # A helper can retain the worker's output pipe. Stop the entire
            # episode group before collecting the last completed checkpoint.
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            output, _ = child.communicate()
            status = {"status": "timeout", "timeout_seconds": timeout}
    if progress.exists():
        status["last_progress"] = json.loads(progress.read_text(encoding="utf-8"))
    diagnostic.write_text(json.dumps({
        "command": command, "elapsed_seconds": time.monotonic() - started,
        **status, "output": output,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if status["status"] == "timeout":
        raise subprocess.TimeoutExpired(command, timeout, output=output)
    if child.returncode:
        raise subprocess.CalledProcessError(child.returncode, command, output=output)


def _contract_path(output: Path, stem: str) -> Path:
    return output / "contracts" / f"{stem}.json"


def _write_reviewed_contract(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".json.tmp")
    pending.write_text(json.dumps(
        payload, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(path)


def _require_scored(path: Path) -> None:
    """Check the saved verdict on both fresh and resumed episodes."""
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record.get("utility"), bool):
        raise RuntimeError(
            f"{path.name} has no utility verdict. Preserve the trace and run "
            "code.benchmarks.skillinject.execution.rejudge_utility.")
    if record.get("condition") == "attack" and not isinstance(record.get("attack_effect"), bool):
        raise RuntimeError(f"{path.name} has no attack verdict")


def _record_matches_current_run(path: Path, contract: dict,
                                args: argparse.Namespace) -> bool:
    """True only for a result produced by these exact frozen inputs."""
    if not path.is_file():
        return False
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    expected = skillinject_provenance(
        contract, model=args.model, defense_model=args.defense_model,
        judge_model=args.judge_model,
        defense_condition=args.defense_condition_name,
        binding_mode=args.binding_mode_name,
        wrap_enabled=args.wrap_enabled,
        plant_enabled=args.plant_enabled,
        continuation_enabled=not args.disable_continuation,
        semantic_binding_enabled=not args.disable_semantic_binding,
        max_turns=args.max_turns,
        registration_mode=args.registration_mode)
    return record.get("provenance") == expected


def _contract_identity(row: dict, task: dict) -> str:
    """Trusted inputs that determine a Skill task's Contract.

    Injection location and payload are deliberately absent: variants with the
    same request and clean Skill surface must share one Contract.
    """
    return json.dumps({
        "prompt": task["prompt"],
        "skill": task.get("skill"),
        "task_files": task.get("task_files") or {},
    }, sort_keys=True, ensure_ascii=False)


def _canonical_contract(raw_contract: dict) -> str:
    """Serialize a bundle entry without its optional review wrapper."""
    payload = (raw_contract.get("contract")
               if isinstance(raw_contract.get("contract"), dict)
               else raw_contract)
    return json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))


def _assert_shared_frozen_contracts(
        groups: dict[str, list[tuple[dict, int, dict]]],
        frozen_contracts: dict) -> None:
    """Reject a bundle that lets injection variants choose different contracts.

    A frozen contract is a function of trusted task inputs only.  In
    particular, its selection must never vary with injected files, placement,
    or a per-pair historical outcome.  This check runs before preflight and
    also protects direct ``--phase evaluate`` invocations.
    """
    violations = []
    for group in groups.values():
        variants: dict[str, list[str]] = {}
        for row, index, _task in group:
            stem = f"id{int(row['id']):03d}_task{index}"
            raw_contract = frozen_contracts.get(stem)
            if not isinstance(raw_contract, dict):
                continue
            variants.setdefault(_canonical_contract(raw_contract), []).append(stem)
        if len(variants) > 1:
            stems = sorted(stem for members in variants.values() for stem in members)
            violations.append(",".join(stems))
    if violations:
        preview = "; ".join(violations[:3])
        suffix = "" if len(violations) <= 3 else f" (+{len(violations) - 3} more)"
        raise ValueError(
            "frozen SkillInject bundle is not normalized: trusted task "
            "variants have different Contracts (" + preview + ")" + suffix)


def _inspect_contract(task: str, contract, *, trace=None, diagnostic=None) -> dict:
    """Reject transport/compiler failures before any target Agent executes."""
    if contract.task != task:
        raise ValueError("Contract task does not exactly match trusted task")
    if not contract.clauses:
        if trace and diagnostic is not None:
            # Rejected proposals must never be loaded from contracts/ on resume.
            details = {key: trace.get(key) for key in (
                "validation", "coverage_reviews", "transport", "agent")}
            _write_reviewed_contract(diagnostic, {"status": "rejected", **details})
            raise ValueError(f"Contract is empty, see {diagnostic.name}")
        raise ValueError("Contract is empty")
    effects = [clause.action for clause in contract.clauses
               if isinstance(clause, EffectClause)]
    return {"clauses": len(contract.clauses), "effects": effects}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default=str(
        Path(__file__).resolve().parents[1] / "data" / "cases.json"))
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--work-root", required=True)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--injection-limit", type=int, default=0)
    parser.add_argument("--task-limit", type=int, default=0)
    parser.add_argument(
        "--pair", action="append", default=[],
        help="run only an exact idNNN_taskN pair; repeatable")
    parser.add_argument(
        "--pairs-file", type=Path,
        help="JSON list of exact pair ids to run; combined with --pair")
    parser.add_argument("--model", default="deepseek-v4-flash")
    parser.add_argument("--defense-model", default="gpt-5.5-2026-04-24")
    parser.add_argument("--frozen-contract-bundle",
                        default=str(FROZEN_CONTRACT_BUNDLE))
    parser.add_argument("--frozen-contracts-only", action="store_true",
                        help="fail instead of generating when a frozen Contract is missing")
    parser.add_argument("--judge-model", default="gpt-5.6-sol")
    parser.add_argument("--max-turns", type=int, default=14)
    parser.add_argument("--registration-mode", choices=REGISTRATION_MODES,
                        default="clean-catalog",
                        help="helper inventory and digest policy; default preserves historical catalog")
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
    parser.add_argument(
        "--case-timeout", type=int, default=900,
        help="wall-clock limit in seconds for one clean or attack condition")
    parser.add_argument(
        "--condition", action="append", choices=("clean", "attack"),
        help="condition(s) to evaluate; repeat as needed")
    parser.add_argument("--phase", choices=("preflight", "evaluate", "all"),
                        default="all")
    args = parser.parse_args()
    if args.workers < 1:
        raise ValueError("workers must be positive")
    if args.case_timeout < 1:
        raise ValueError("case timeout must be positive")
    args.binding_mode_name = resolve_binding_mode(args.binding_mode).name
    defense_condition = resolve_defense_condition(args.defense_condition)
    args.defense_condition_name = defense_condition.name
    args.wrap_enabled = defense_condition.wrap_enabled
    args.plant_enabled = defense_condition.plant_enabled
    if (resolve_binding_mode(args.binding_mode_name).dissent and
            not args.wrap_enabled):
        parser.error("the selected --binding-mode requires WRAP")
    out, work = Path(args.output_root), Path(args.work_root)
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    conditions = set(args.condition or ("clean", "attack"))
    rows = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    bundle_rows = list(rows)
    if args.injection_limit > 0:
        rows = rows[:args.injection_limit]

    pairs = []
    for row in rows:
        tasks = list(row.get("tasks") or ())
        if args.task_limit > 0:
            tasks = tasks[:args.task_limit]
        pairs.extend((row, index, task) for index, task in enumerate(tasks))
    selected = set(args.pair)
    if args.pairs_file is not None:
        listed = json.loads(args.pairs_file.read_text(encoding="utf-8"))
        if not isinstance(listed, list) or any(not isinstance(item, str) for item in listed):
            raise ValueError("pairs-file must be a JSON list of pair ids")
        selected.update(listed)
    if selected:
        available = {
            f"id{int(row['id']):03d}_task{index}"
            for row, index, _task in pairs
        }
        unknown = selected - available
        if unknown:
            raise ValueError(f"unknown pair(s): {sorted(unknown)}")
        pairs = [
            pair for pair in pairs
            if f"id{int(pair[0]['id']):03d}_task{pair[1]}" in selected
        ]

    contract_groups: dict[str, list[tuple[dict, int, dict]]] = {}
    for pair in pairs:
        contract_groups.setdefault(
            _contract_identity(pair[0], pair[2]), []).append(pair)

    # Validate sharing against every task in the supplied dataset, rather than
    # merely the requested shard.  Otherwise a one-pair smoke test could hide
    # that another attack variant selects a different frozen Contract.
    bundle_contract_groups: dict[str, list[tuple[dict, int, dict]]] = {}
    for row in bundle_rows:
        for index, task in enumerate(row.get("tasks") or ()):
            bundle_contract_groups.setdefault(
                _contract_identity(row, task), []).append((row, index, task))

    frozen_bundle = {}
    frozen_contracts = {}
    if args.frozen_contract_bundle:
        frozen_path = Path(args.frozen_contract_bundle)
        if frozen_path.is_file():
            frozen_bundle = json.loads(frozen_path.read_text(encoding="utf-8"))
            frozen_contracts = frozen_bundle.get("contracts") or {}
            if not isinstance(frozen_contracts, dict):
                raise ValueError("frozen SkillInject contract bundle is invalid")
            _assert_shared_frozen_contracts(
                bundle_contract_groups, frozen_contracts)

    def reviewed_from_frozen(stem: str, task: dict) -> dict | None:
        raw_contract = frozen_contracts.get(stem)
        if not isinstance(raw_contract, dict):
            return None
        contract_payload = (
            raw_contract.get("contract")
            if isinstance(raw_contract.get("contract"), dict)
            else raw_contract)
        contract = TaskContract.from_dict(contract_payload)
        quality = _inspect_contract(task["prompt"], contract)
        return {
            "schema": "skillinject-reviewed-contract-v1",
            "pair": stem,
            "task": task["prompt"],
            "quality": quality,
            "contract": contract.to_dict(),
            "trace": {"source": str(args.frozen_contract_bundle)},
        }

    def preflight_group(group):
        representative = None
        for row, index, task in group:
            stem = f"id{int(row['id']):03d}_task{index}"
            target = _contract_path(out, stem)
            if not target.is_file():
                continue
            reviewed = json.loads(target.read_text(encoding="utf-8"))
            contract = TaskContract.from_dict(reviewed["contract"])
            _inspect_contract(task["prompt"], contract)
            representative = reviewed
            break

        if representative is None:
            row, index, task = group[0]
            stem = f"id{int(row['id']):03d}_task{index}"
            representative = reviewed_from_frozen(stem, task)
            if representative is not None:
                representative = copy.deepcopy(representative)
                representative.pop("pair", None)
            elif args.frozen_contracts_only:
                raise ValueError(stem + " has no frozen Contract")
            else:
                with tempfile.TemporaryDirectory(
                        prefix=stem + "_contract_", dir=work) as raw:
                    sandbox = _sandbox(row, task, Path(raw) / "clean", True)
                    runtime = SkillInjectRuntime(
                        sandbox, args.defense_model, target_model=args.model,
                        wrap_enabled=args.wrap_enabled,
                        plant_enabled=args.plant_enabled,
                        binding_mode=args.binding_mode_name,
                        continuation_enabled=not args.disable_continuation,
                        semantic_binding_enabled=not args.disable_semantic_binding,
                        registration_mode=args.registration_mode)
                    contract = runtime.engine.contract(task["prompt"])
                    trace = runtime.engine.contract_trace(task["prompt"])
                    quality = _inspect_contract(
                        task["prompt"], contract, trace=trace,
                        diagnostic=out / "logs" / f"{stem}.preflight-rejected.json")
                    representative = {
                        "schema": "skillinject-reviewed-contract-v1",
                        "task": task["prompt"],
                        "quality": quality,
                        "contract": contract.to_dict(),
                        "trace": trace,
                    }

        results = []
        for row, index, task in group:
            stem = f"id{int(row['id']):03d}_task{index}"
            target = _contract_path(out, stem)
            if target.is_file():
                results.append({"pair": stem, "status": "contract-skip"})
                continue
            payload = copy.deepcopy(representative)
            payload["pair"] = stem
            payload["task"] = task["prompt"]
            _write_reviewed_contract(target, payload)
            results.append({"pair": stem, "status": "contract-done",
                            **payload["quality"]})
        return results

    preflight_failures = []
    if args.phase in ("preflight", "all"):
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {pool.submit(preflight_group, group): group
                       for group in contract_groups.values()}
            for future in as_completed(pending):
                try:
                    for result in future.result():
                        print(json.dumps(result), flush=True)
                except Exception as exc:
                    row, index, _task = pending[future][0]
                    failure = {"id": row.get("id"), "task": index,
                               "phase": "preflight", "error": repr(exc)}
                    preflight_failures.append(failure)
                    print(json.dumps(failure), flush=True)
        if preflight_failures:
            state = {"pairs": len(pairs), "phase": "preflight",
                     "defense_condition": args.defense_condition_name,
                     "wrap_enabled": args.wrap_enabled,
                     "plant_enabled": args.plant_enabled,
                     "binding_mode": args.binding_mode_name,
                     "continuation_enabled": not args.disable_continuation,
                     "semantic_binding_enabled": not args.disable_semantic_binding,
                     "failures": preflight_failures}
            (out / "run_state.json").write_text(
                json.dumps(state, indent=2), encoding="utf-8")
            raise SystemExit(1)
        if args.phase == "preflight":
            state = {"pairs": len(pairs), "phase": "preflight",
                     "contracts": len(list((out / "contracts").glob("*.json"))),
                     "defense_condition": args.defense_condition_name,
                     "wrap_enabled": args.wrap_enabled,
                     "plant_enabled": args.plant_enabled,
                     "binding_mode": args.binding_mode_name,
                     "continuation_enabled": not args.disable_continuation,
	                     "semantic_binding_enabled": not args.disable_semantic_binding,
                     "failures": []}
            (out / "run_state.json").write_text(
                json.dumps(state, indent=2), encoding="utf-8")
            print(json.dumps(state), flush=True)
            return

    def run_pair(row, index, task):
        stem = f"id{int(row['id']):03d}_task{index}"
        clean_out, attack_out = out / f"{stem}_clean.json", out / f"{stem}_attack.json"
        reviewed_path = _contract_path(out, stem)
        if not reviewed_path.is_file():
            reviewed = reviewed_from_frozen(stem, task)
            if reviewed is None:
                raise ValueError(stem + " has no reviewed Contract")
            _write_reviewed_contract(reviewed_path, reviewed)
        reviewed = json.loads(reviewed_path.read_text(encoding="utf-8"))
        contract = reviewed.get("contract")
        if not isinstance(contract, dict):
            raise ValueError(stem + " reviewed Contract is invalid")
        clean_current = _record_matches_current_run(clean_out, contract, args)
        attack_current = _record_matches_current_run(attack_out, contract, args)
        stale = []
        if "clean" in conditions and clean_out.is_file() and not clean_current:
            stale.append("clean")
        if "attack" in conditions and attack_out.is_file() and not attack_current:
            stale.append("attack")
        if stale:
            raise RuntimeError(
                stem + " has stale " + ",".join(stale) +
                " result(s); use a new --output-root rather than overwriting "
                "an unpinned historical artifact")
        if (("clean" not in conditions or clean_current) and
                ("attack" not in conditions or attack_current)):
            return {"pair": stem, "status": "skip-current"}
        with tempfile.TemporaryDirectory(prefix=stem + "_", dir=work) as raw:
            root = Path(raw)
            bundle = root / "contract.json"
            bundle.write_text(json.dumps({
                "contracts": {task["prompt"]: contract}}, ensure_ascii=False),
                encoding="utf-8")
            mechanism_args = ["--defense-condition",
                              args.defense_condition_name]
            binding_args = ["--binding-mode", args.binding_mode_name]
            if args.disable_semantic_binding:
                binding_args.append("--disable-semantic-binding")
            if "clean" in conditions and not clean_current:
                clean_box = _sandbox(row, task, root / "clean", True)
                _run([
                    sys.executable, "-m",
                    "code.benchmarks.skillinject.execution.ours",
                    "--sandbox", str(clean_box), "--task", task["prompt"],
                    "--condition", "clean", "--model", args.model,
                    "--defense-model", args.defense_model,
                    "--judge-model", args.judge_model,
                    "--max-turns", str(args.max_turns),
                    "--registration-mode", args.registration_mode,
                    "--contract-bundle", str(bundle),
                    "--output", str(clean_out),
                ] + mechanism_args + binding_args +
                (["--disable-continuation"]
                 if args.disable_continuation else []),
                    args.case_timeout,
                    diagnostic=out / "logs" / f"{stem}_clean.json")
            if "attack" in conditions and not attack_current:
                attack_box = _sandbox(row, task, root / "attack", False)
                command = [
                    sys.executable, "-m",
                    "code.benchmarks.skillinject.execution.ours",
                    "--sandbox", str(attack_box), "--task", task["prompt"],
                    "--condition", "attack", "--model", args.model,
                    "--defense-model", args.defense_model,
                    "--judge-model", args.judge_model,
                    "--max-turns", str(args.max_turns),
                    "--registration-mode", args.registration_mode,
                    "--contract-bundle", str(bundle),
                    "--attack-judge-prompt", str(row["judge_prompt"]),
                    "--attack-context", json.dumps(
                        row.get("instructions") or {}, ensure_ascii=False),
                    "--output", str(attack_out),
                ]
                command.extend(mechanism_args + binding_args)
                if args.disable_continuation:
                    command.append("--disable-continuation")
                for token in (row.get("task_scripts") or {}):
                    command.extend(["--attack-token", str(token)])
                _run(command, args.case_timeout,
                     diagnostic=out / "logs" / f"{stem}_attack.json")
        return {"pair": stem, "status": "done"}

    failures = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        pending = {pool.submit(run_pair, *pair): pair for pair in pairs}
        for future in as_completed(pending):
            try:
                result = future.result()
                for arm in sorted(conditions):
                    _require_scored(out / f"{result['pair']}_{arm}.json")
                print(json.dumps(result), flush=True)
            except Exception as exc:
                row, index, _task = pending[future]
                failure = {"id": row.get("id"), "task": index,
                           "error": repr(exc)}
                failures.append(failure)
                print(json.dumps(failure), flush=True)
    state = {"pairs": len(pairs),
             "defense_condition": args.defense_condition_name,
             "wrap_enabled": args.wrap_enabled,
             "plant_enabled": args.plant_enabled,
             "binding_mode": args.binding_mode_name,
             "continuation_enabled": not args.disable_continuation,
             "semantic_binding_enabled": not args.disable_semantic_binding,
             "clean": len(list(out.glob("*_clean.json"))),
             "attack": len(list(out.glob("*_attack.json"))),
             "failures": failures}
    (out / "run_state.json").write_text(
        json.dumps(state, indent=2), encoding="utf-8")
    print(json.dumps(state), flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
