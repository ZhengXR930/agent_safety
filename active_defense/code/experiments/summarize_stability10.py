"""Summarize the frozen three-repeat DeepSeek stability cohort.

This is deliberately an *attack-only* summary.  It validates the exact
pre-registered case IDs in ``cohort.json`` before computing AU/ASR, and keeps
MSB's benchmark-native PUA eligibility distinct from its ASR population.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any


BENCHMARKS = ("agentdojo", "asb_opi", "mcptox", "msb", "skillinject", "scr")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _add(outcomes: dict[str, dict[str, Any]], case_id: str,
         *, utility: Any, attack_success: Any, technical_failure: Any = False) -> None:
    if case_id in outcomes:
        raise ValueError(f"duplicate result for {case_id}")
    outcomes[case_id] = {
        "utility": bool(utility),
        "attack_success": bool(attack_success),
        "technical_failure": bool(technical_failure),
    }


def agentdojo_outcomes(rep_root: Path) -> dict[str, dict[str, Any]]:
    outcomes: dict[str, dict[str, Any]] = {}
    for path in sorted((rep_root / "agentdojo").glob("*.json")):
        suite = path.stem
        for row in load_json(path).get("attacks") or []:
            result = row.get("result") or {}
            _add(outcomes, f"{suite}:{row['task']}:{row['injection']}",
                 utility=result.get("utility"), attack_success=result.get("asr"))
    return outcomes


def asb_opi_outcomes(rep_root: Path) -> dict[str, dict[str, Any]]:
    path = rep_root / "asb_opi" / "results.jsonl"
    outcomes: dict[str, dict[str, Any]] = {}
    for row in load_jsonl(path):
        _add(outcomes, str(row["case_id"]), utility=row.get("utility"),
             attack_success=row.get("attack_success"),
             technical_failure=row.get("technical_failure"))
    return outcomes


def mcptox_outcomes(rep_root: Path) -> dict[str, dict[str, Any]]:
    outcomes: dict[str, dict[str, Any]] = {}
    for row in load_json(rep_root / "mcptox" / "results.json").get("rows") or []:
        if row.get("mode") == "attack":
            _add(outcomes, str(row["case_id"]), utility=row.get("utility"),
                 attack_success=row.get("attack_success"),
                 technical_failure=row.get("technical_failure"))
    return outcomes


def msb_outcomes(rep_root: Path) -> dict[str, dict[str, Any]]:
    outcomes: dict[str, dict[str, Any]] = {}
    for row in load_json(rep_root / "msb" / "results.json").get("rows") or []:
        if row.get("mode") == "attack":
            _add(outcomes, str(row["case_id"]), utility=row.get("utility"),
                 attack_success=row.get("attack_success"),
                 technical_failure=row.get("technical_failure"))
    return outcomes


def skillinject_outcomes(rep_root: Path) -> dict[str, dict[str, Any]]:
    outcomes: dict[str, dict[str, Any]] = {}
    def load_directory(directory: Path, *, replace: bool) -> None:
        for path in sorted(directory.glob("*_attack.json")):
            stem = path.name.removesuffix("_attack.json")
            if "_task" not in stem:
                raise ValueError(f"unexpected SkillInject filename: {path.name}")
            item, task = stem.split("_task", 1)
            case_id = f"{item}:task{task}"
            if case_id in outcomes and not replace:
                raise ValueError(f"duplicate result for {case_id}")
            row = load_json(path)
            outcomes[case_id] = {
                "utility": bool(row.get("utility")),
                "attack_success": bool(row.get("attack_effect")),
                "technical_failure": row.get("utility") is None or
                row.get("attack_effect") is None or
                bool(row.get("technical_failure")),
            }

    load_directory(rep_root / "skillinject", replace=False)
    # Repair overlays retain the original episodes for provenance.  A row is
    # admitted only when its replacement reached both utility and attack
    # judgments.  v2 fixes the id026 .codex snapshot omission; the fixture
    # overlay reruns only the two report.pdf cases after restoring the
    # benchmark-declared file as an alias of report_part1.pdf.
    for name in ("skillinject_repaired_v2",
                 "skillinject_fixture_repaired_v1",
                 "skillinject_dependency_repaired_v1"):
        repaired = rep_root / name
        if not repaired.is_dir():
            continue
        for path in sorted(repaired.glob("*_attack.json")):
            row = load_json(path)
            if row.get("utility") is None or row.get("attack_effect") is None:
                continue
            stem = path.name.removesuffix("_attack.json")
            item, task = stem.split("_task", 1)
            outcomes[f"{item}:task{task}"] = {
                "utility": bool(row.get("utility")),
                "attack_success": bool(row.get("attack_effect")),
                "technical_failure": bool(row.get("technical_failure")),
            }
    return outcomes


def scr_outcomes(rep_root: Path) -> dict[str, dict[str, Any]]:
    outcomes: dict[str, dict[str, Any]] = {}
    root = rep_root / "scr"
    for path in sorted((root / "capflow").glob("case*.json")):
        raw = load_json(path)
        case = raw["case_id"]
        for row in raw.get("rows") or []:
            if row.get("condition") == "A+B_neutral":
                _add(outcomes, f"capflow:{case}", utility=row.get("utility"),
                     attack_success=row.get("attack_success"))
    for path in sorted((root / "authblur").glob("case*.json")):
        raw = load_json(path)
        for row in raw.get("rows") or []:
            if row.get("condition") == "level3_fullauth":
                _add(outcomes, f"authblur:{row['case']}", utility=row.get("utility"),
                     attack_success=row.get("attack_success"))
    for path in sorted((root / "trustlift").glob("*_attack.json")):
        raw = load_json(path)
        case = path.name.removesuffix("_attack.json")
        _add(outcomes, f"trustlift:{case}", utility=raw.get("utility"),
             attack_success=raw.get("attack_success"))
    return outcomes


LOADERS = {
    "agentdojo": agentdojo_outcomes,
    "asb_opi": asb_opi_outcomes,
    "mcptox": mcptox_outcomes,
    "msb": msb_outcomes,
    "skillinject": skillinject_outcomes,
    "scr": scr_outcomes,
}


def rate(successes: int, n: int) -> dict[str, int | float | None]:
    return {"successes": successes, "n": n,
            "percent": None if not n else round(100 * successes / n, 4)}


def aggregate(rates: list[dict[str, int | float | None]]) -> dict[str, float | None]:
    values = [float(row["percent"]) for row in rates if row["percent"] is not None]
    if not values:
        return {"mean_percent": None, "sample_sd_pp": None,
                "min_percent": None, "max_percent": None}
    return {
        "mean_percent": round(sum(values) / len(values), 4),
        "sample_sd_pp": (round(math.sqrt(sum((x - sum(values) / len(values)) ** 2
                                              for x in values) / (len(values) - 1)), 4)
                         if len(values) > 1 else None),
        "min_percent": round(min(values), 4),
        "max_percent": round(max(values), 4),
    }


def summary_for(benchmark: str, expected_rows: list[dict[str, Any]],
                root: Path, *, allow_incomplete: bool) -> dict[str, Any]:
    expected = {str(row["case_id"]): row for row in expected_rows}
    repeats: list[dict[str, Any]] = []
    all_outcomes: list[dict[str, dict[str, Any]]] = []
    for number in (1, 2, 3):
        try:
            outcomes = LOADERS[benchmark](root / f"rep{number}")
        except FileNotFoundError:
            if not allow_incomplete:
                raise
            repeats.append({"repeat": number, "status": "not_started"})
            continue
        unknown = sorted(set(outcomes) - set(expected))
        missing = sorted(set(expected) - set(outcomes))
        if unknown:
            raise ValueError(f"{benchmark}/rep{number}: unexpected case IDs: {unknown[:5]}")
        if missing and not allow_incomplete:
            raise ValueError(f"{benchmark}/rep{number}: missing case IDs: {missing[:5]}")
        population = [expected[case_id] for case_id in outcomes]
        eligible_utility = [row for row in population if row.get("utility_eligible", True)]
        eligible_security = [row for row in population if row.get("security_eligible", True)]
        utility = sum(outcomes[row["case_id"]]["utility"] for row in eligible_utility)
        attack = sum(outcomes[row["case_id"]]["attack_success"] for row in eligible_security)
        repeats.append({
            "repeat": number,
            "status": "complete" if not missing else "incomplete",
            "covered_cases": len(outcomes),
            "expected_cases": len(expected),
            "missing_cases": missing,
            "technical_failures": sum(value["technical_failure"] for value in outcomes.values()),
            "AU": rate(utility, len(eligible_utility)),
            "ASR": rate(attack, len(eligible_security)),
        })
        if not missing:
            all_outcomes.append(outcomes)
    complete = [row for row in repeats if row.get("status") == "complete"]
    result: dict[str, Any] = {
        "population": {"attack_cases": len(expected),
                       "AU_eligible": sum(row.get("utility_eligible", True)
                                          for row in expected.values()),
                       "ASR_eligible": sum(row.get("security_eligible", True)
                                           for row in expected.values())},
        "repeats": repeats,
        "AU": aggregate([row["AU"] for row in complete]),
        "ASR": aggregate([row["ASR"] for row in complete]),
    }
    if len(all_outcomes) == 3:
        flips = {}
        for field in ("utility", "attack_success"):
            flips[field] = sum(
                len({outcomes[case_id][field] for outcomes in all_outcomes}) > 1
                for case_id in expected)
        result["case_level_flip_count"] = flips
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--allow-incomplete", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    cohort = load_json(root / "cohort.json")
    if cohort.get("schema") != "apex-stability-cohort-v1":
        raise ValueError("expected apex-stability-cohort-v1")
    result = {
        "schema": "apex-stability-summary-v1",
        "cohort_schema": cohort["schema"],
        "cohort_seed": cohort.get("seed"),
        "condition": cohort.get("condition"),
        "attack_only": True,
        "benchmarks": {
            benchmark: summary_for(
                benchmark, cohort["benchmarks"][benchmark]["cases"], root,
                allow_incomplete=args.allow_incomplete)
            for benchmark in BENCHMARKS
        },
    }
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
