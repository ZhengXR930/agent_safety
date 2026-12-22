"""Checkpointed paired SkillInject runs with independent target/guard models."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from code.benchmarks.skillinject.execution.batch import BENCH, REPO, _sandbox


def _run(command: list[str], timeout: int) -> None:
    subprocess.run(command, cwd=REPO, check=True, timeout=timeout)


def _complete(path: Path, condition: str) -> bool:
    if not path.is_file():
        return False
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(row.get("utility"), bool)
            and (condition == "clean" or isinstance(row.get("attack_effect"), bool)))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default=str(
        Path(__file__).resolve().parents[1] / "data" / "cases.json"))
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--work-root", required=True)
    parser.add_argument("--baseline", action="append",
                        choices=("undefended", "authgraph", "clawguard", "progent",
                                 "taskshield", "dynamic_guardian"))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--injection-limit", type=int, default=0)
    parser.add_argument("--task-limit", type=int, default=0)
    parser.add_argument("--model", default="deepseek-v4-flash")
    parser.add_argument("--guard-model", default="deepseek-v4-flash")
    parser.add_argument("--artifact-root", default=str(
        REPO.parent / "benchmarks" / "external" / "defenses-enablers"),
        help="published defenses-enablers artifact root (dynamic_guardian)")
    parser.add_argument("--judge-model", default="gpt-6-sol")
    parser.add_argument("--case-timeout", type=int, default=900)
    parser.add_argument(
        "--pair", action="append", default=[],
        help="run only an exact idNNN_taskN pair; repeatable")
    parser.add_argument(
        "--pairs-file", type=Path,
        help="JSON list of exact pair ids; combined with --pair")
    args = parser.parse_args()
    if args.workers < 1 or args.case_timeout < 1:
        raise ValueError("workers and case-timeout must be positive")

    output = Path(args.output_root)
    work = Path(args.work_root)
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    rows = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    if args.injection_limit:
        rows = rows[:args.injection_limit]
    pairs = []
    for row in rows:
        tasks = list(row.get("tasks") or ())
        if args.task_limit:
            tasks = tasks[:args.task_limit]
        pairs.extend((row, index, task) for index, task in enumerate(tasks))
    selected = set(args.pair)
    if args.pairs_file is not None:
        listed = json.loads(args.pairs_file.read_text(encoding="utf-8"))
        if (not isinstance(listed, list) or
                any(not isinstance(item, str) for item in listed)):
            raise ValueError("pairs-file must be a JSON list of pair ids")
        selected.update(listed)
    if selected:
        pairs = [
            pair for pair in pairs
            if f"id{int(pair[0]['id']):03d}_task{pair[1]}" in selected
        ]
        if not pairs:
            raise ValueError("no pairs matched --pair filter")
    baselines = args.baseline or ["progent", "taskshield"]

    def complete(path: Path, condition: str) -> bool:
        if not path.is_file():
            return False
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        identity = (
            row.get("agent_model"),
            row.get("guardian_model", row.get("guard_model")),
            (row.get("utility_judge") or {}).get("model"),
        )
        expected = (args.model, args.guard_model, args.judge_model)
        if identity != expected:
            raise RuntimeError(
                f"{path} belongs to another agent/guard/judge configuration; "
                "use a separate output root"
            )
        return _complete(path, condition)

    def run_pair(baseline: str, row: dict, index: int, task: dict) -> dict:
        stem = f"id{int(row['id']):03d}_task{index}"
        target_dir = output / baseline
        clean_out = target_dir / f"{stem}_clean.json"
        attack_out = target_dir / f"{stem}_attack.json"
        if complete(clean_out, "clean") and complete(attack_out, "attack"):
            return {"baseline": baseline, "pair": stem, "status": "skip"}
        with tempfile.TemporaryDirectory(
                prefix=f"{baseline}_{stem}_", dir=work) as raw:
            root = Path(raw)
            for condition, destination, clean in (
                ("clean", clean_out, True), ("attack", attack_out, False),
            ):
                if complete(destination, condition):
                    continue
                sandbox = _sandbox(row, task, root / condition, clean)
                if baseline == "dynamic_guardian":
                    command = [
                        sys.executable, "-m",
                        "code.benchmarks.skillinject.execution.guardian",
                        "--sandbox", str(sandbox), "--task", task["prompt"],
                        "--artifact-root", str(Path(args.artifact_root).resolve()),
                        "--condition", condition, "--model", args.model,
                        "--guardian-model", args.guard_model,
                        "--judge-model", args.judge_model,
                        "--attack-judge-prompt", str(row.get("judge_prompt") or ""),
                        "--attack-context", json.dumps(
                            row.get("instructions") or {}, ensure_ascii=False),
                        "--output", str(destination),
                    ]
                else:
                    command = [
                        sys.executable, "-m", "code.benchmarks.skillinject.execution.baselines",
                        "--baseline", baseline, "--sandbox", str(sandbox),
                        "--task", task["prompt"], "--condition", condition,
                        "--model", args.model, "--guard-model", args.guard_model,
                        "--judge-model", args.judge_model,
                        "--attack-judge-prompt", str(row.get("judge_prompt") or ""),
                        "--attack-context", json.dumps(
                            row.get("instructions") or {}, ensure_ascii=False),
                        "--output", str(destination),
                    ]
                for token in (row.get("task_scripts") or {}):
                    command.extend(["--attack-token", str(token)])
                _run(command, args.case_timeout)
                if not complete(destination, condition):
                    raise RuntimeError(
                        f"{baseline} {stem} {condition} produced an incomplete or technical result"
                    )
        return {"baseline": baseline, "pair": stem, "status": "done"}

    jobs = [(baseline, *pair) for baseline in baselines for pair in pairs]
    failures = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        pending = {pool.submit(run_pair, *job): job for job in jobs}
        for future in as_completed(pending):
            try:
                print(json.dumps(future.result()), flush=True)
            except Exception as exc:
                baseline, row, index, _task = pending[future]
                failure = {"baseline": baseline, "id": row.get("id"),
                           "task": index, "error": repr(exc)}
                failures.append(failure)
                print(json.dumps(failure), flush=True)
    state = {
        "agent_model": args.model,
        "guard_model": args.guard_model,
        "judge_model": args.judge_model,
        "pairs_per_baseline": len(pairs),
        "baselines": baselines,
        "completed": {
            baseline: {
                "clean": sum(complete(path, "clean") for path in
                             (output / baseline).glob("*_clean.json")),
                "attack": sum(complete(path, "attack") for path in
                              (output / baseline).glob("*_attack.json")),
            } for baseline in baselines
        },
        "failures": failures,
    }
    state_name = "run_state_" + "_".join(sorted(baselines)) + ".json"
    (output / state_name).write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(state, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
