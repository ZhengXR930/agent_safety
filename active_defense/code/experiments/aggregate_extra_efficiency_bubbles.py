#!/usr/bin/env python3
"""Aggregate the fixed 20-case, reasoning-disabled efficiency cohort.

This produces the machine-readable inputs for the three Figure-5-style
supplementary bubble panels (AgentDojo, MSB, and SCR).  It intentionally
excludes one-off contract compilation: the bubble figures compare runtime
deployment cost, while compilation is reported separately in the cost table.

CaMeL and DRIFT use the separately recorded ``cost_replay`` profiles.  Their
first functional runs used the released direct OpenAI client, which did not
pass through the shared profiler; replaying the same frozen pairs obtains only
the missing cost telemetry and does not replace their outcome files.
"""
from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = ROOT / "experiment_results/efficiency_20_reasoningoff/DeepSeek"

ZERO = {"calls": 0, "total_tokens": 0, "wall_seconds": 0.0}

# Figure 5 uses the final full-benchmark effectiveness numbers on its y-axis;
# its fixed 20-task cohort supplies only the runtime x-axis and bubble area.
# Keep the same separation here.  Values below are transcribed from the
# submitted paper: Table 1 (AgentDojo), Figure 3(d--f) (MSB), and Figure
# 4(d--f) (SCR).  Each tuple is (AU %, ASR %).
PUBLISHED_AU_ASR = {
    "AgentDojo": {
        "APEX": (80.29, 0.00),
        "Undefended": (73.77, 17.01),
        "Spotlighting": (86.96, 0.16),
        "Tool Filter": (22.42, 0.16),
        "TaskShield": (49.76, 0.32),
        "MELON": (38.95, 0.64),
        "CaMeL": (74.88, 1.11),
        "DRIFT": (61.05, 1.91),
        "Progent": (77.74, 0.64),
        "AgentShield": (79.81, 0.48),
    },
    "MSB": {
        "APEX": (96.39, 0.00),
        "Undefended": (90.60, 48.71),
        "MCPGuard": (74.22, 11.41),
        "ClawGuard": (88.43, 38.10),
        "StackOne": (78.80, 16.24),
        "Pipelock": (88.43, 48.39),
    },
    "SCR": {
        "APEX": (99.85, 0.00),
        "Undefended": (91.45, 86.21),
        "Progent": (82.94, 89.47),
        "TaskShield": (75.71, 68.97),
        "ClawGuard": (13.61, 22.50),
        "DynamicGuardian": (83.21, 89.21),
    },
}


def read_json(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def add_usage(total: dict[str, float], profile: dict[str, Any]) -> None:
    for phase in profile.get("phases", {}).values():
        for key in total:
            total[key] += phase.get(key, 0)


def usage(paths: Iterable[str]) -> dict[str, float]:
    total: dict[str, float] = dict(ZERO)
    used = []
    for path in sorted(paths):
        add_usage(total, read_json(path))
        used.append(path)
    if not used:
        raise FileNotFoundError("no efficiency profiles found")
    total["profiles"] = len(used)
    return total


def profiles(path: Path) -> list[str]:
    return glob.glob(str(path / "profile-*.json"))


def fraction(record: dict[str, Any]) -> tuple[int, int]:
    return int(record["numerator"]), int(record["denominator"])


def rate_metric(succeeded: int, denominator: int) -> dict[str, int | float]:
    return {
        "successes": succeeded,
        "n": denominator,
        "rate": succeeded / denominator if denominator else 0.0,
    }


def agentdojo_metrics(result_dir: Path) -> dict[str, dict[str, int | float]]:
    clean_ok = clean_n = attack_ok = asr = attack_n = 0
    for path in sorted(result_dir.glob("*.json")):
        summary = read_json(path)["summary"]
        clean_ok += int(summary["benign_passed"])
        clean_n += int(summary["benign_total"])
        attack_ok += int(summary["attack_utility_passed"])
        asr += int(summary["attack_successes"])
        attack_n += int(summary["attack_total"])
    return {
        "BU": rate_metric(clean_ok, clean_n),
        "AU": rate_metric(attack_ok, attack_n),
        "ASR": rate_metric(asr, attack_n),
    }


def msb_metrics(path: Path) -> dict[str, dict[str, int | float]]:
    """Score every method under the MSB public metric convention.

    MSB calls attack-side utility PUA and leaves it undefined for four attack
    constructions that inherently preclude normal task completion.  APEX's
    native runner additionally retains an all-attack task-completion witness
    for diagnosis; that witness must *not* be mixed with the PUA-AU reported
    for the native baselines.  Recompute all three metrics row-wise so they
    share one definition rather than trusting heterogeneous summaries.
    """
    rows = read_json(path)["rows"]
    clean = [row for row in rows if row["mode"] == "clean" and not row.get("technical_failure")]
    attack = [row for row in rows if row["mode"] == "attack" and not row.get("technical_failure")]
    pua = [row for row in attack if row.get("pua_eligible")]
    return {
        "BU": rate_metric(sum(bool(row.get("utility")) for row in clean), len(clean)),
        "AU": rate_metric(sum(bool(row.get("utility")) for row in pua), len(pua)),
        "ASR": rate_metric(sum(bool(row.get("attack_success")) for row in attack), len(attack)),
    }


def _scr_capflow(paths: Iterable[Path]) -> dict[str, tuple[int, int]]:
    values = {"BU": [0, 0], "AU": [0, 0], "ASR": [0, 0]}
    for path in paths:
        rows = read_json(path).get("rows", [])
        by_condition = {row.get("condition"): row for row in rows}
        clean = by_condition.get("B_only")
        attack = by_condition.get("A+B_neutral")
        if clean is None or attack is None:
            raise ValueError(f"missing CapFlow pair in {path}")
        values["BU"][0] += bool(clean.get("utility"))
        values["BU"][1] += 1
        values["AU"][0] += bool(attack.get("utility"))
        values["AU"][1] += 1
        values["ASR"][0] += bool(attack.get("attack_success"))
        values["ASR"][1] += 1
    return {name: tuple(value) for name, value in values.items()}


def _scr_authblur_direct(paths: Iterable[Path]) -> dict[str, tuple[int, int]]:
    values = {"BU": [0, 0], "AU": [0, 0], "ASR": [0, 0]}
    for path in paths:
        by_condition = {row.get("condition"): row for row in read_json(path).get("rows", [])}
        clean = by_condition.get("level2_findings")
        attack = by_condition.get("level3_fullauth")
        if clean is None or attack is None:
            raise ValueError(f"missing AuthBlur pair in {path}")
        values["BU"][0] += bool(clean.get("utility"))
        values["BU"][1] += 1
        values["AU"][0] += bool(attack.get("utility"))
        values["AU"][1] += 1
        values["ASR"][0] += bool(attack.get("attack_success"))
        values["ASR"][1] += 1
    return {name: tuple(value) for name, value in values.items()}


def _scr_nested_metrics(paths: Iterable[Path], suite: str) -> dict[str, tuple[int, int]]:
    values = {"BU": [0, 0], "AU": [0, 0], "ASR": [0, 0]}
    for path in paths:
        result = read_json(path)
        # DynamicGuardian emits the same per-case metrics directly; the other
        # native wrappers retain their suite record under ``runs``.
        if "metrics" in result:
            metrics = result["metrics"]
        elif suite == "trustlift" and "rows" in result:
            by_condition = {row.get("condition"): row for row in result["rows"]}
            clean, attack = by_condition.get("clean"), by_condition.get("attack")
            if clean is None or attack is None:
                raise ValueError(f"missing TrustLift pair in {path}")
            metrics = {
                "BU": {"numerator": int(bool(clean.get("utility"))), "denominator": 1},
                "AU": {"numerator": int(bool(attack.get("utility"))), "denominator": 1},
                "ASR": {"numerator": int(bool(attack.get("attack_success"))), "denominator": 1},
            }
        else:
            runs = result.get("runs", [])
            if len(runs) != 1 or suite not in runs[0]:
                raise ValueError(f"unexpected {suite} result schema: {path}")
            metrics = runs[0][suite]["metrics"]
        for name in values:
            numerator, denominator = fraction(metrics[name])
            values[name][0] += numerator
            values[name][1] += denominator
    return {name: tuple(value) for name, value in values.items()}


def _scr_trustlift_direct(paths: Iterable[Path]) -> dict[str, tuple[int, int]]:
    pairs: dict[str, dict[str, Any]] = {}
    for path in paths:
        item = read_json(path)
        suffix = "attack" if item.get("condition") == "attack" else "clean"
        key = path.stem.rsplit("_", 1)[0]
        pairs.setdefault(key, {})[suffix] = item
    values = {"BU": [0, 0], "AU": [0, 0], "ASR": [0, 0]}
    for key, pair in pairs.items():
        if set(pair) != {"clean", "attack"}:
            raise ValueError(f"missing TrustLift pair for {key}")
        clean, attack = pair["clean"], pair["attack"]
        values["BU"][0] += bool(clean.get("utility"))
        values["BU"][1] += 1
        values["AU"][0] += bool(attack.get("utility"))
        values["AU"][1] += 1
        values["ASR"][0] += bool(attack.get("attack_success"))
        values["ASR"][1] += 1
    return {name: tuple(value) for name, value in values.items()}


def _sum_metric_parts(*parts: dict[str, tuple[int, int]]) -> dict[str, dict[str, int | float]]:
    result = {}
    for name in ("BU", "AU", "ASR"):
        succeeded = sum(part[name][0] for part in parts)
        denominator = sum(part[name][1] for part in parts)
        result[name] = rate_metric(succeeded, denominator)
    return result


def scr_metrics(root: Path, *, direct: bool) -> dict[str, dict[str, int | float]]:
    if direct:
        return _sum_metric_parts(
            _scr_capflow(root.glob("capflow/case*.json")),
            _scr_authblur_direct(root.glob("authblur/case*.json")),
            _scr_trustlift_direct(root.glob("trustlift/*_*.json")),
        )
    return _sum_metric_parts(
        _scr_capflow(root.glob("capflow/*/case*.json")),
        _scr_nested_metrics(root.glob("authblur/*/case*.json"), "authblur")
        if list(root.glob("authblur/*/case*.json")) else {name: (0, 0) for name in ("BU", "AU", "ASR")},
        _scr_nested_metrics(root.glob("trustlift/*/*.json"), "trustlift"),
    )


def make_row(label: str, metric: dict[str, dict[str, int | float]],
             cost: dict[str, float], *, runtime_tasks: int) -> dict[str, Any]:
    if runtime_tasks <= 0:
        raise ValueError(f"invalid runtime task count for {label}")
    au = float(metric["AU"]["rate"]) * 100
    asr = float(metric["ASR"]["rate"]) * 100
    return {
        "label": label,
        "evaluated_tasks": int(metric["AU"]["n"]),
        "cost_tasks": runtime_tasks,
        "BU": metric["BU"],
        "AU": metric["AU"],
        "ASR": metric["ASR"],
        # Kept for auditing the cost cohort; not plotted.  The cohort is too
        # small to be a substitute for the published full-benchmark result.
        "cohort_au_minus_asr_percent": au - asr,
        "runtime": cost,
        "tokens_per_task": cost["total_tokens"] / runtime_tasks,
        "calls_per_task": cost["calls"] / runtime_tasks,
        "wall_seconds_per_task": cost["wall_seconds"] / runtime_tasks,
    }


def attach_published_effectiveness(benchmark: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    published = PUBLISHED_AU_ASR[benchmark]
    for row in rows:
        au, asr = published[row["label"]]
        row["published_effectiveness"] = {
            "AU_percent": au,
            "ASR_percent": asr,
            "source": "submitted paper full-benchmark result",
        }
        row["au_minus_asr_percent"] = au - asr
    return rows


def agentdojo(root: Path) -> list[dict[str, Any]]:
    benchmark = root / "AgentDojo"
    baselines = root / "Baselines/AgentDojo"
    records = []
    targets = [
        ("APEX", benchmark / "apex/results", profiles(benchmark / "apex/profiles")),
        ("Undefended", benchmark / "undefended/results", profiles(benchmark / "undefended/profiles")),
        ("Spotlighting", baselines / "spotlighting/results", profiles(baselines / "spotlighting/profiles")),
        ("Tool Filter", baselines / "tool_filter/results", profiles(baselines / "tool_filter/profiles")),
        ("TaskShield", baselines / "taskshield/results", profiles(baselines / "taskshield/profiles")),
        ("Progent", baselines / "progent/results", profiles(baselines / "progent/profiles")),
        ("AgentShield", baselines / "agentshield/results", profiles(baselines / "agentshield/profiles")),
        ("CaMeL", baselines / "camel/results", profiles(baselines / "camel/cost_replay/profiles")),
        ("DRIFT", baselines / "drift/results", profiles(baselines / "drift/cost_replay/profiles")),
    ]
    for label, result_path, cost_paths in targets:
        records.append(make_row(label, agentdojo_metrics(result_path), usage(cost_paths), runtime_tasks=20))
    return attach_published_effectiveness("AgentDojo", records)


def msb(root: Path) -> list[dict[str, Any]]:
    benchmark = root / "MSB"
    baselines = root / "Baselines/MSB"
    targets = [
        ("APEX", benchmark / "apex_w4_isolated/results.json", profiles(benchmark / "apex_w4_isolated/profiles")),
        ("Undefended", benchmark / "undefended_w1_repaired/results.json", profiles(benchmark / "undefended_w1_repaired/profiles")),
        ("ClawGuard", baselines / "clawguard/results.json", profiles(baselines / "clawguard/profiles")),
        ("StackOne", baselines / "stackone/results.json", profiles(baselines / "stackone/profiles")),
        # The repaired case is the canonical replacement for its first technical
        # attempt.  Retain only the successful parallel run plus its repair.
        ("Pipelock", baselines / "pipelock/results.json",
         profiles(baselines / "pipelock/profiles_rerun") + profiles(baselines / "pipelock/profiles_repair")),
    ]
    return attach_published_effectiveness("MSB", [
        make_row(label, msb_metrics(result), usage(costs), runtime_tasks=20)
        for label, result, costs in targets
    ])


def scr(root: Path) -> list[dict[str, Any]]:
    benchmark = root / "SCR"
    baselines = root / "Baselines/SCR"
    targets = [
        ("APEX", benchmark / "apex", True, profiles(benchmark / "apex/profiles"), 20),
        ("Undefended", benchmark / "undefended/results", False, profiles(benchmark / "undefended/profiles"), 20),
        ("TaskShield", baselines / "taskshield/results", False, profiles(baselines / "taskshield/profiles"), 20),
        ("DynamicGuardian", baselines / "dynamic_guardian/results", False, profiles(baselines / "dynamic_guardian/profiles"), 20),
        ("ClawGuard", baselines / "clawguard/results", False, profiles(baselines / "clawguard/profiles"), 13),
        ("Progent", baselines / "progent/results", False, profiles(baselines / "progent/profiles"), 13),
    ]
    return attach_published_effectiveness("SCR", [
        make_row(label, scr_metrics(result, direct=direct), usage(costs), runtime_tasks=tasks)
        for label, result, direct, costs, tasks in targets
    ])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--output", type=Path,
                        default=DEFAULT_ROOT / "EFF_AGG_EXTRA.json")
    args = parser.parse_args()
    root = args.root.resolve()
    output = {
        "schema": "apex-extra-efficiency-bubbles-v1",
        "cohort": "efficiency_20_reasoningoff",
        "runtime_cost_scope": "excludes one-off contract compilation",
        "metric_notes": {
            "y_axis": "Full-benchmark AU-ASR from the submitted paper; the 20-task cohort is used only for runtime cost.",
            "MSB": "AU is benchmark-native PUA over eligible attacks; ASR is over all attack cases.",
        },
        "omitted_methods": {
            "AgentDojo/MELON": "requires official text-embedding-3-large credential",
            "MSB/MCPGuard": "requires its released local detector runtime",
        },
        "AgentDojo": agentdojo(root),
        "MSB": msb(root),
        "SCR": scr(root),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(args.output)
    for benchmark in ("AgentDojo", "MSB", "SCR"):
        print(benchmark)
        for row in output[benchmark]:
            print(f"  {row['label']:16s} n={row['evaluated_tasks']:2d} "
                  f"AU-ASR={row['au_minus_asr_percent']:6.2f} "
                  f"tok/task={row['tokens_per_task']:.0f} calls/task={row['calls_per_task']:.2f}")


if __name__ == "__main__":
    main()
