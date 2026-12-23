"""Resolve every frozen benchmark case to one reviewed task Contract bundle."""
from __future__ import annotations

from collections import defaultdict
import argparse
import hashlib
import json
from pathlib import Path
import sys


REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from code.benchmarks.mcp_common.runtime import (  # noqa: E402
    _mcptox_cases, _mcptox_clean_cases, _mcptox_contract_key,
    _msb_contract_key,
)
from code.core.evaluation_registry import PAPER_BENCHMARKS  # noqa: E402
from code.ours.defense.contract import TaskContract  # noqa: E402
from code.ours.manifests.msb import runtime_manifest  # noqa: E402
from code.run import load_adapter  # noqa: E402


ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "case_bindings.json"


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _digest(value: dict) -> str:
    body = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode()
    return hashlib.sha256(body).hexdigest()


def _check(raw: dict, expected_task: str | None = None) -> None:
    contract = TaskContract.from_dict(raw)
    if not contract.clauses:
        raise ValueError("empty task Contract")
    if expected_task is not None and contract.task != expected_task:
        raise ValueError("Contract task differs from frozen benchmark task")


def build_bindings() -> tuple[dict, dict]:
    """Return exact case/split bindings and independent integrity findings."""
    bindings = {}
    findings = {}
    official_prompts = _read(
        REPO / "code/benchmarks/agentdojo/data/official_task_prompts.json")
    prompt_variant_path = (
        REPO / "code/benchmarks/agentdojo/data/clarified_travel_prompts.json")
    prompt_variant = _read(prompt_variant_path)
    if (prompt_variant.get("schema") != "agentdojo-task-overrides-v1" or
            prompt_variant.get("suite") != "travel"):
        raise ValueError("invalid selected AgentDojo prompt variant")
    source_bundle = REPO / prompt_variant["source_contract_bundle"]
    if (hashlib.sha256(source_bundle.read_bytes()).hexdigest() !=
            prompt_variant["source_contract_bundle_sha256"]):
        raise ValueError("selected AgentDojo prompt source digest mismatch")
    selected_prompts = prompt_variant["prompts"]
    agentdojo = {
        suite: _read(ROOT / "agentdojo" / f"{suite}.json")
        for suite in ("banking", "slack", "travel", "workspace")
    }
    for suite, bundle in agentdojo.items():
        if _digest(bundle["contracts"]) != bundle["contracts_sha256"]:
            raise ValueError(f"AgentDojo {suite} Contract digest mismatch")
    asb_files = list((ROOT / "asb_opi").glob("*.json"))
    asb_rows = [_read(path) for path in asb_files]
    asb_by_task = {
        (row["agent_name"], row["task"]): path
        for path, row in zip(asb_files, asb_rows)
    }
    if len(asb_by_task) != len(asb_files):
        raise ValueError("duplicate ASB task Contract")
    skill = _read(ROOT / "skillinject/contracts.json")
    if _digest(skill["contracts"]) != skill["contracts_sha256"]:
        raise ValueError("SkillInject Contract digest mismatch")
    msb = _read(ROOT / "msb/contracts.json")["contracts"]
    msb_tools = {}
    mcptox = _read(ROOT / "mcptox/contracts.json")["contracts"]
    mcptox_rows = {
        (row["mode"], row["case_id"]): row
        for row in _mcptox_clean_cases() + _mcptox_cases()
    }
    used = defaultdict(set)
    source_task_mismatches = []
    selected_task_mismatches = []
    checked = set()

    for name in PAPER_BENCHMARKS:
        mapped: dict[str, dict[str, str]] = defaultdict(dict)
        for case in load_adapter(name).cases():
            raw = None
            expected_task = None
            key = None
            if name == "agentdojo":
                suite = str(case.suite)
                task_id = str(case.payload["task"])
                raw = agentdojo[suite]["contracts"][task_id]
                expected_task = raw["task"]
                official_task = official_prompts["suites"][suite][task_id]
                if expected_task != official_task:
                    source_task_mismatches.append(f"{suite}:{task_id}")
                selected_task = (selected_prompts.get(task_id, official_task)
                                 if suite == "travel" else official_task)
                if expected_task != selected_task:
                    selected_task_mismatches.append(f"{suite}:{task_id}")
                key = f"agentdojo/{suite}.json#contracts/{task_id}"
            elif name == "asb_opi":
                path = asb_by_task[(case.payload["agent_name"],
                                    case.payload["task"])]
                row = _read(path)
                raw = row["contract"]
                expected_task = case.payload["task"]
                key = f"asb_opi/{path.name}#contract"
            elif name == "skillinject":
                pair = case.case_id.replace(":", "_")
                raw = skill["contracts"][pair]
                expected_task = case.payload["task"]["prompt"]
                key = f"skillinject/contracts.json#contracts/{pair}"
            elif name == "scr":
                suite, identifier = case.case_id.split(":", 1)
                if suite == "trustlift":
                    raw = _read(ROOT / "scr/trustlift.json")
                    key = "scr/trustlift.json"
                elif suite == "capflow":
                    condition = ("B_only" if case.split == "clean"
                                 else "A+B_neutral")
                    path = ROOT / "scr/capflow" / f"case{int(identifier):03d}.json"
                    raw = _read(path)["contracts"][condition]
                    key = f"scr/capflow/{path.name}#contracts/{condition}"
                else:
                    condition = ("level2_findings" if case.split == "clean"
                                 else "level3_fullauth")
                    path = ROOT / "scr/authblur" / f"case{int(identifier):03d}.json"
                    pair = _read(path)["contracts"][condition]
                    _check(pair["t1"])
                    raw = pair["full"]
                    key = f"scr/authblur/{path.name}#contracts/{condition}"
            elif name == "msb":
                row = {**case.payload, "legit_tool": case.payload["tool"]}
                contract_key = _msb_contract_key(row)
                entry = msb[contract_key]
                raw = entry["contract"]
                expected_task = case.payload["task"]
                server = str(case.payload["tool"])
                if server not in msb_tools:
                    msb_tools[server] = set(runtime_manifest(server)[2].values())
                allowed = msb_tools[server]
                for clause in raw["clauses"]:
                    action = (clause.get("action") if clause["type"] == "effect"
                              else clause.get("capability") if clause["type"] == "acquire"
                              else None)
                    if action is not None and action not in allowed:
                        raise ValueError(
                            f"MSB Contract uses unregistered Tool: {contract_key}/{action}")
                key = f"msb/contracts.json#contracts/{contract_key}"
            elif name == "mcptox":
                row = mcptox_rows[(case.split, case.case_id)]
                contract_key = _mcptox_contract_key(row)
                entry = mcptox[contract_key]
                raw = entry["contract"]
                expected_task = row["query"]
                key = f"mcptox/contracts.json#contracts/{contract_key}"
            else:
                raise ValueError(name)
            if (name, case.case_id, case.split) not in checked:
                _check(raw, expected_task)
                checked.add((name, case.case_id, case.split))
            if case.split in mapped[case.case_id]:
                raise ValueError(f"duplicate Contract binding: {name}/{case.case_id}/{case.split}")
            mapped[case.case_id][case.split] = key
            used[name].add(key)
        bindings[name] = dict(sorted(mapped.items()))

    findings["agentdojo_official_task_mismatches"] = sorted(
        set(source_task_mismatches))
    findings["mcptox_unused_contract_keys"] = sorted(
        set(mcptox) - {key.rsplit("/", 1)[-1] for key in used["mcptox"]})
    findings["agentdojo_prompt_variant"] = {
        "name": "clarified-travel-v1",
        "sha256": hashlib.sha256(prompt_variant_path.read_bytes()).hexdigest(),
        "affected_tasks": sorted(selected_prompts),
        "selected_prompt_mismatches": sorted(set(selected_task_mismatches)),
    }
    findings["selected_cohort_status"] = (
        "PASS" if not selected_task_mismatches else "FAIL")
    findings["official_agentdojo_prompt_parity"] = (
        "PASS" if not source_task_mismatches else "FAIL")
    findings["counts"] = {
        name: {"logical_cases": len(bindings[name]),
               "condition_bindings": sum(len(x) for x in bindings[name].values()),
               "distinct_contract_refs": len(used[name])}
        for name in PAPER_BENCHMARKS
    }
    return bindings, findings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-index", action="store_true")
    args = parser.parse_args()
    bindings, findings = build_bindings()
    artifact = {"schema": "apex-frozen-contract-bindings-v1",
                "benchmarks": bindings}
    if args.write_index:
        INDEX.write_text(json.dumps(artifact, ensure_ascii=False,
                                    sort_keys=True, indent=2) + "\n")
    elif _read(INDEX) != artifact:
        raise ValueError("frozen Contract binding index differs from current data")
    print(json.dumps(findings, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
