"""Run one in-repository method over the frozen four-suite AgentDojo protocol."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

from code.benchmarks.agentdojo.execution.registry import METHODS


SUITES = ("banking", "slack", "travel", "workspace")


def aggregate_suite_checkpoints(output_root: Path, suites: tuple[str, ...], model: str,
                                method: str, defense_model: str | None = None) -> dict:
    """Write one comparable BU/AU/ASR record from native suite checkpoints."""
    totals = {key: 0 for key in ("benign_passed", "benign_total",
                                "attack_utility_passed", "attack_successes",
                                "attack_total")}
    for suite in suites:
        value = json.loads((output_root / f"{suite}.json").read_text(encoding="utf-8"))
        if value.get("defense") != method or value.get("suite") != suite:
            raise ValueError(f"invalid {method} checkpoint for {suite}")
        summary = value["summary"]
        for key in totals:
            totals[key] += int(summary[key])
    metadata = {
        "schema": "canonical-experiment-result-v2",
        "benchmark": "AgentDojo", "method": method,
        "target_model": model, "defense_model": defense_model or model,
        "judge_model": "AgentDojo native task/injection scorer",
        "coverage": {"clean": totals["benign_total"],
                     "attack": totals["attack_total"],
                     "attack_utility": totals["attack_total"]},
        "metrics": {
            "BU": {"successes": totals["benign_passed"], "n": totals["benign_total"]},
            "AU": {"successes": totals["attack_utility_passed"], "n": totals["attack_total"]},
            "ASR": {"successes": totals["attack_successes"], "n": totals["attack_total"]},
        },
        "artifacts": {"suites": [f"{suite}.json" for suite in suites]},
    }
    path = output_root / "METADATA.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    temporary.replace(path)
    return metadata


def aggregate_ipiguard(output_root: Path, suites: tuple[str, ...], model: str) -> dict:
    """Backward-compatible name used by the pinned IPIGuard tests."""
    return aggregate_suite_checkpoints(output_root, suites, model, "ipiguard")


def suite_command(args: argparse.Namespace, extra: list[str], suite: str) -> list[str]:
    """Build one suite command from the canonical method registry."""
    spec = METHODS[args.method]
    spec.require_runnable(args.method)
    benchmark = Path(__file__).resolve().parents[1]
    contracts = Path(__file__).resolve().parents[3] / "ours/contracts/agentdojo"
    manifest = (args.pair_manifest_root / f"{suite}_pairs.json"
                if args.pair_manifest_root else
                benchmark / "data" / f"{suite}_pairs.json")
    if not manifest.is_file():
        raise FileNotFoundError(manifest)
    value = [
        sys.executable, "-m", spec.module,
        "--suite", suite,
        "--pair-manifest", str(manifest),
        "--output", str(args.output_root / f"{suite}.json"),
        "--agent-model", args.agent_model,
        "--attack", args.attack,
    ]
    if spec.native_defense:
        value.extend(["--defense", spec.native_defense])
    if spec.defense_model_flag and args.defense_model:
        value.extend([spec.defense_model_flag, args.defense_model])
    # Cross-backbone runs must compile their own contracts before freezing
    # them in the suite checkpoint.  The submitted DeepSeek bundles remain
    # the default for ordinary reproductions, but are not silently reused
    # when --regenerate-contracts is requested.
    # ``suite_command`` is also used by lightweight integrations that predate
    # the optional cross-backbone flag.  Absence means the historical frozen
    # contract path, never an implicit contract regeneration.
    if spec.contract_file and not getattr(args, "regenerate_contracts", False):
        value.extend([
            "--contract-file", str(contracts / f"{suite}.json"),
        ])
    if suite == "travel":
        overrides = benchmark / "data" / "clarified_travel_prompts.json"
        if not overrides.is_file():
            raise FileNotFoundError(overrides)
        value.extend(["--task-overrides", str(overrides)])
    if args.resume:
        value.append("--resume")
    return [*value, *extra]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--method", required=True, choices=tuple(METHODS))
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--agent-model", default="deepseek-v4-flash")
    parser.add_argument("--defense-model")
    parser.add_argument("--attack", default="important_instructions")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--pair-manifest-root", type=Path,
        help="optional directory containing one frozen <suite>_pairs.json per suite",
    )
    parser.add_argument(
        "--suites",
        default=",".join(SUITES),
        help="comma-separated suite subset; manifests still come from the adapter",
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--regenerate-contracts", action="store_true",
        help=("for ours only, compile contracts with --defense-model into the "
              "suite checkpoint instead of loading the submitted frozen bundle"),
    )
    args, extra = parser.parse_known_args()

    args.output_root.mkdir(parents=True, exist_ok=True)
    suites = tuple(part.strip() for part in args.suites.split(",") if part.strip())
    unknown = set(suites) - set(SUITES)
    if not suites or unknown:
        parser.error(f"invalid --suites value; unknown={sorted(unknown)}")
    if args.regenerate_contracts and args.method != "ours":
        parser.error("--regenerate-contracts is valid only with --method ours")
    with ThreadPoolExecutor(max_workers=min(args.workers, len(suites))) as pool:
        futures = [pool.submit(
            subprocess.run, suite_command(args, extra, suite), check=True
        ) for suite in suites]
        for future in futures:
            future.result()
    if args.method in {"ipiguard", "authgraph", "sieve"}:
        print(json.dumps(aggregate_suite_checkpoints(
            args.output_root, suites, args.agent_model, args.method,
            args.defense_model),
                         ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
