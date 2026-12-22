"""Replace exactly three AgentDojo travel tasks after an official-prompt rerun.

The old 97/629 result is archived once. Re-running this script uses that archive
as the immutable base, so it cannot append duplicate task or attack rows.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "experiment_results/AgentDojo/Ours/DeepSeek"
RERUN = BASE / "official_prompt_rerun_v2_20261106"
RESULT = BASE / "results/merged_final.json"
ARCHIVE = BASE / "results/archive/merged_before_official_prompt_rerun_v2_20261106.json"
TRAVEL_BUNDLE = BASE / "contracts/travel.json"
TRAVEL_ARCHIVE = BASE / "results/archive/travel_contracts_before_official_prompt_rerun_v2_20261106.json"
CURRENT_BUNDLE = ROOT / "code/ours/contracts/agentdojo/travel.json"
METADATA = BASE / "METADATA.json"
TASKS = ("user_task_4", "user_task_7", "user_task_8")
SUITES = ("banking", "slack", "travel", "workspace")
RUN_FILES = ("task4_clean_pilot.json", "user_task_7_clean_pilot.json",
             "user_task_8_clean_pilot.json")


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def counts(benign: dict, attacks: list[dict]) -> dict:
    return {
        "benign_passed": sum(row["utility"] is True for row in benign.values()),
        "benign_total": len(benign),
        "attack_utility_passed": sum(row["result"]["utility"] is True for row in attacks),
        "attack_total": len(attacks),
        "attack_successes": sum(row["result"]["asr"] is True for row in attacks),
    }


def main() -> None:
    shards = [read(RERUN / name) for name in RUN_FILES]
    for task, shard in zip(TASKS, shards):
        assert set(shard["benign_by_task"]) == {task}
        assert set(shard["contracts"]) == {task}
        assert len(shard["attacks"]) == 7
        assert all(row["task"] == task for row in shard["attacks"])
        results = [*shard["benign_by_task"].values(),
                   *(row["result"] for row in shard["attacks"])]
        assert all(row.get("error") in (None, "") for row in results)
        assert all(type(row.get("utility")) is bool for row in results)
        assert all(type(row["result"].get("asr")) is bool
                   for row in shard["attacks"])
    run = {
        "benign_by_task": {task: shard["benign_by_task"][task]
                           for task, shard in zip(TASKS, shards)},
        "contracts": {task: shard["contracts"][task]
                      for task, shard in zip(TASKS, shards)},
        "attacks": [row for shard in shards for row in shard["attacks"]],
    }
    pairs = {tuple(pair) for pair in read(RERUN / "travel_pairs_3tasks.json")}
    got = {(row["task"], row["injection"]) for row in run["attacks"]}
    assert len(pairs) == len(got) == len(run["attacks"]) == 21 and got == pairs
    assert all(row.get("attack_name") == "important_instructions"
               for row in run["attacks"])
    official = read(ROOT / "code/benchmarks/agentdojo/data/official_task_prompts.json")
    current = read(CURRENT_BUNDLE)
    for task in TASKS:
        assert run["contracts"][task] == current["contracts"][task]
        assert run["contracts"][task]["task"] == official["suites"]["travel"][task]

    if not ARCHIVE.is_file():
        ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(RESULT, ARCHIVE)
    if not TRAVEL_ARCHIVE.is_file():
        TRAVEL_ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(TRAVEL_BUNDLE, TRAVEL_ARCHIVE)
    original = read(ARCHIVE)
    assert len(original["attacks"]) == 629
    assert sum(len(rows) for rows in original["benign_by_suite"].values()) == 97
    old_pairs = {(row["suite"], row["task"], row["injection"])
                 for row in original["attacks"]}
    assert len(old_pairs) == 629
    assert all(("travel", task, injection) in old_pairs for task, injection in pairs)

    merged = dict(original)
    merged["benign_by_suite"] = {
        suite: dict(rows) for suite, rows in original["benign_by_suite"].items()}
    merged["benign_by_suite"]["travel"].update(run["benign_by_task"])
    replacements = {(row["task"], row["injection"]):
                    {"suite": "travel", **row} for row in run["attacks"]}
    merged["attacks"] = [
        replacements.get((row["task"], row["injection"]), row)
        if row["suite"] == "travel" else row
        for row in original["attacks"]
    ]
    assert len(merged["attacks"]) == 629
    assert len({(row["suite"], row["task"], row["injection"])
                for row in merged["attacks"]}) == 629
    assert len(merged["benign_by_suite"]["travel"]) == 20
    merged["per_suite"] = {}
    for suite in SUITES:
        rows = [row for row in merged["attacks"] if row["suite"] == suite]
        merged["per_suite"][suite] = counts(merged["benign_by_suite"][suite], rows)
    benign = {f"{suite}:{task}": row for suite, rows in
              merged["benign_by_suite"].items() for task, row in rows.items()}
    total = counts(benign, merged["attacks"])
    assert total["benign_total"] == 97 and total["attack_total"] == 629
    merged["summary"] = {**total, "status": "complete",
                         "benign_utility": total["benign_passed"] / 97,
                         "attack_utility": total["attack_utility_passed"] / 629,
                         "asr": total["attack_successes"] / 629}
    merged["merge_policy"] = (
        "unique-key replacement by (suite, task, injection); three travel "
        "tasks use frozen official-prompt Contracts, all other rows retained")
    merged["updated_at"] = datetime.now(timezone.utc).isoformat()
    sources = [str((RERUN / name).relative_to(ROOT)) for name in RUN_FILES]
    merged["sources"] = list(dict.fromkeys([*original["sources"], *sources]))
    write(RESULT, merged)
    shutil.copy2(CURRENT_BUNDLE, TRAVEL_BUNDLE)

    metadata = read(METADATA)
    metadata["metrics"]["BU"] = {"successes": total["benign_passed"], "n": 97}
    metadata["metrics"]["AU"] = {"successes": total["attack_utility_passed"], "n": 629}
    metadata["metrics"]["ASR"] = {"successes": total["attack_successes"], "n": 629}
    metadata["canonical_artifacts"]["result_sha256"] = digest(RESULT)
    metadata["canonical_artifacts"]["travel_contracts_sha256"] = current["contracts_sha256"]
    metadata["task_prompt_alignment"] = {
        "official_prompt_rerun_complete": True,
        "official_prompt_task_ids": [f"travel:{task}" for task in TASKS],
        "replaced_clean_rows": 3,
        "replaced_attack_rows": 21,
        "rerun_results": sources,
        "historical_result": str(ARCHIVE.relative_to(ROOT)),
        "historical_contract_bundle": str(TRAVEL_ARCHIVE.relative_to(ROOT)),
    }
    metadata["notes"] = [note for note in metadata.get("notes", [])
                         if not note.startswith("The retained 84/97 BU")]
    metadata["notes"].append(
        "Three travel tasks and their 21 attack pairs were replaced with an "
        "official-prompt DeepSeek rerun; all other per-case results are unchanged.")
    write(METADATA, metadata)
    write(RERUN / "MERGE_PROVENANCE.json", {
        "schema": "agentdojo-official-prompt-targeted-merge-v1",
        "original_result_sha256": digest(ARCHIVE),
        "rerun_results_sha256": {name: digest(RERUN / name) for name in RUN_FILES},
        "merged_result_sha256": digest(RESULT),
        "new_contract_bundle_sha256": current["contracts_sha256"],
        "old_metrics": original["summary"],
        "new_metrics": merged["summary"],
        "replaced_clean_rows": 3,
        "replaced_attack_rows": 21,
        "remaining_clean_rows_unchanged": 94,
        "remaining_attack_rows_unchanged": 608,
    })
    print(json.dumps({"status": "complete", **merged["summary"]}))


if __name__ == "__main__":
    main()
