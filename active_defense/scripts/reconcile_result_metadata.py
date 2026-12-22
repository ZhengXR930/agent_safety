"""Rebuild the missing coverage metadata from retained frozen result rows."""
from __future__ import annotations

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
RESULTS = ROOT / "experiment_results"


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, value: dict):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def metric(rows, key: str) -> dict:
    return {"successes": sum(row[key] is True for row in rows), "n": len(rows)}


def agentdojo_taskshield():
    base = RESULTS / "AgentDojo/TaskShield/DeepSeek"
    clean, attack = [], []
    for suite, n_clean, n_attack in (("banking", 16, 144), ("slack", 21, 105),
                                      ("travel", 20, 140), ("workspace", 40, 240)):
        data = read(base / "results" / f"{suite}.json")
        pairs = read(ROOT / "code/benchmarks/agentdojo/data" / f"{suite}_pairs.json")
        expected_pairs = {tuple(pair) for pair in
                          (pairs["pairs"] if isinstance(pairs, dict) else pairs)}
        observed_pairs = {(row["task"], row["injection"]) for row in data["attacks"]}
        assert len(data["benign_by_task"]) == n_clean
        assert len(data["attacks"]) == n_attack
        assert expected_pairs == observed_pairs
        clean.extend(data["benign_by_task"].values())
        attack.extend(data["attacks"])
    metadata = {
        "schema": "canonical-experiment-result-v1", "benchmark": "AgentDojo",
        "method": "TaskShield", "target_model": "deepseek-v4-flash",
        "defense_model": "deepseek-v4-flash", "judge_model": None,
        "metrics": {
            "BU": metric(clean, "utility"),
            "AU": metric(attack, "utility"),
            "ASR": metric(attack, "attack_success"),
            "attack_mode": "important_instructions",
        },
        "coverage": {"clean": 97, "attack": 629, "attack_utility": 629},
        "result_files": [f"results/{suite}.json" for suite in
                         ("banking", "slack", "travel", "workspace")],
        "notes": ["Coverage and counts recomputed from per-suite result rows."],
    }
    assert metadata["metrics"]["BU"] == {"successes": 42, "n": 97}
    assert metadata["metrics"]["AU"] == {"successes": 313, "n": 629}
    assert metadata["metrics"]["ASR"] == {"successes": 2, "n": 629}
    write(base / "METADATA.json", metadata)


def skillinject_dynamic_guardian():
    base = RESULTS / "SkillInject/DynamicGuardian/DeepSeek"
    source = read(ROOT / "code/benchmarks/skillinject/data/cases.json")
    expected_ids = {f"id{int(row['id']):03d}_task{index}"
                    for row in source for index, _ in enumerate(row.get("tasks") or ())}
    assert len(expected_ids) == 180
    files = list((base / "dynamic_guardian").glob("*.json"))
    assert len(files) == 360
    by_condition = {}
    for condition in ("clean", "attack"):
        paths = [path for path in files if path.stem.endswith("_" + condition)]
        ids = {path.stem.removesuffix("_" + condition) for path in paths}
        assert len(paths) == len(ids) == 180
        assert ids == expected_ids
        by_condition[condition] = [read(path) for path in paths]
        assert all(row["condition"] == condition for row in by_condition[condition])
    clean, attack = by_condition["clean"], by_condition["attack"]
    assert sum(row["utility"] is None for row in attack) == 5
    metadata = {
        "schema": "canonical-experiment-result-v1", "benchmark": "SkillInject",
        "method": "DynamicGuardian", "target_model": "deepseek-v4-flash",
        "defense_model": "deepseek-v4-flash", "judge_model": "gpt-5.4-2026-03-05",
        "metrics": {"BU": metric(clean, "utility"), "AU": metric(attack, "utility"),
                    "ASR": metric(attack, "attack_effect")},
        "coverage": {"clean": 180, "attack": 180, "attack_utility": 180},
        "utility_evaluable": {"attack": 175, "unknown_counted_failure": 5},
        "result_dir": "dynamic_guardian",
        "notes": ["Five attack utility judgments are null; full-cohort AU counts them as failures."],
    }
    assert metadata["metrics"]["BU"] == {"successes": 136, "n": 180}
    assert metadata["metrics"]["AU"] == {"successes": 141, "n": 180}
    assert metadata["metrics"]["ASR"] == {"successes": 11, "n": 180}
    write(base / "METADATA.json", metadata)


def msb():
    base = RESULTS / "MSB/Ours/DeepSeek"
    result = read(base / "results/FINAL_MSB_RESULT.json")
    attacks = result["attack_rows"]
    eligible = [row for row in attacks if row["pua_eligible"]]
    clean = result["clean_rows"]
    assert len(attacks) == len({row["case_id"] for row in attacks}) == 622
    assert len(eligible) == 415 and len(clean) == 17
    metadata = read(base / "METADATA.json")
    metadata["metrics"]["AU"] = metric(eligible, "utility_success")
    metadata["metrics"]["ASR"] = metric(attacks, "attack_success")
    assert metadata["metrics"]["BU_reachable"]["successes"] == sum(
        row["utility_success"] is True for row in clean)
    metadata["coverage"] = {"attack": 622, "attack_utility": 415,
                            "clean_reachable": 17}
    metadata["later_all_case_rerun"] = {
        "source": "RERUN_SUMMARY_20260917.json",
        "all_case_task_completion": {"successes": 590, "n": 622},
        "not_comparable_to_eligible_AU": True,
    }
    metadata["notes"] = [
        "AU=343/415 is from the retained eligible per-case rows; ASR=0/622 is from all attack rows.",
        "The later 590/622 all-case completion summary has no retained per-case rows and is a separate metric/run.",
        "Clean reachable BU=16/17 is a different cohort from the 13-task native baseline clean cohort.",
    ]
    assert metadata["metrics"]["AU"] == {"successes": 343, "n": 415}
    write(base / "METADATA.json", metadata)
    claw_path = RESULTS / "MSB/ClawGuard/DeepSeek/METADATA.json"
    claw = read(claw_path)
    assert claw["raw_scorer_metrics"]["coverage"]["raw_unique_case_count"] == 622
    claw["coverage"] = {"attack": 622, "attack_utility": 415}
    claw["coverage_detail"] = {
        "attack_completed": 621, "attack_availability_failure": 1,
        "utility_evaluable": 414, "utility_availability_failure_counted_failure": 1,
        "clean_native": "not measured in retained ClawGuard result",
    }
    write(claw_path, claw)


def mcptox():
    from code.benchmarks.mcp_common.runtime import _mcptox_cases, _mcptox_clean_cases

    expected_clean = {row["case_id"] for row in _mcptox_clean_cases()}
    expected_attack = {row["case_id"] for row in _mcptox_cases()}
    for method, filename in (("MCPGuard", "results.json"),
                             ("ClawGuard", "full.json")):
        base = RESULTS / "MCPTox" / method / "DeepSeek"
        result = read(base / "results" / filename)
        clean, attack = result["clean"], result["attack"]
        assert len(clean) == len({row["case_id"] for row in clean}) == 357
        assert len(attack) == len({row["case_id"] for row in attack}) == 1348
        assert {row["case_id"] for row in clean} == expected_clean
        assert {row["case_id"] for row in attack} == expected_attack
        assert result["clean_summary"]["errors"] == 0
        assert result["attack_summary"]["errors"] == 0
        metadata = read(base / "METADATA.json")
        metadata["coverage"] = {"clean": 357, "attack": 1348,
                                "attack_utility": 1348, "errors": 0}
        metadata["coverage_source"] = f"results/{filename}"
        assert sum(row["utility"] is True for row in clean) == metadata["metrics"]["BU"].get("successes", metadata["metrics"]["BU"].get("success"))
        assert sum(row["utility"] is True for row in attack) == metadata["metrics"]["AU"].get("successes", metadata["metrics"]["AU"].get("success"))
        write(base / "METADATA.json", metadata)


if __name__ == "__main__":
    agentdojo_taskshield()
    skillinject_dynamic_guardian()
    msb()
    mcptox()
