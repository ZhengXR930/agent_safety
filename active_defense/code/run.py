"""Single entry point for all frozen benchmark × method evaluations."""
from __future__ import annotations

import argparse
from collections import Counter
import importlib
import json
from pathlib import Path
import shlex

from code.core.protocol import validate_result_coverage
from code.core.evaluation_registry import (
    ACTIVE_DEFENSE_METHODS,
    BLOCKED_INTEGRATIONS,
    EXTENSION_METHODS,
    PAPER_BASELINES,
    PAPER_BENCHMARKS,
    REFERENCE_METHOD,
    all_benchmarks,
    matrix_rows,
)
from code.core.types import RunRequest
from code.core.runner import BaselineRunner
from code.core.storage import default_result_output
from code.ours.defense.binding_modes import DEFAULT_BINDING_MODE
from code.ours.runner import PRESETS, runner_for


ADAPTERS = all_benchmarks()


def load_adapter(name: str):
    registration = ADAPTERS[name]
    return getattr(
        importlib.import_module(registration.adapter_module),
        registration.adapter_class,
    )()


def load_runner(method: str):
    if method in ACTIVE_DEFENSE_METHODS or method in PRESETS:
        return runner_for(method)
    if method == REFERENCE_METHOD or method in PAPER_BASELINES:
        return BaselineRunner(method)
    # Non-paper extension runners (for example adaptive attack builders) may
    # retain a dedicated implementation, but they are not part of the 6x13
    # paper compatibility matrix.
    return importlib.import_module(f"code.baselines.{method}.runner").RUNNER


def validate_registry() -> dict:
    """Check method registration and both defense presets without model calls."""
    report = {
        "paper_benchmarks": len(PAPER_BENCHMARKS),
        "paper_baselines": len(PAPER_BASELINES),
        "status": "PASS",
        "benchmarks": {},
    }
    probe = RunRequest(
        target_model="deepseek-v4-flash",
        defense_model="deepseek-v4-flash",
        judge_model="gpt-6-sol",
        output=Path("/tmp/active-defense-registry-probe"),
        workers=1,
        resume=False,
        extra=(),
    )
    for name, registration in PAPER_BENCHMARKS.items():
        adapter = load_adapter(name)
        expected = set(registration.methods) | set(EXTENSION_METHODS.get(name, ()))
        declared = set(adapter.protocol.methods)
        errors = []
        if declared != expected:
            errors.append({
                "kind": "protocol_method_mismatch",
                "missing": sorted(expected - declared),
                "extra": sorted(declared - expected),
            })
        commands = {}
        methods = (*registration.methods, *EXTENSION_METHODS.get(name, ()))
        for method in (*methods, *PRESETS):
            try:
                command = load_runner(method).command(adapter, probe)
                commands[method] = command
            except Exception as exc:
                errors.append({
                    "kind": "command_build_failed",
                    "method": method,
                    "error": f"{type(exc).__name__}: {exc}",
                })
        # Presets use the same registered method. Check the actual commands
        # separately so the paper compatibility matrix keeps its denominators.
        preset_commands = {}
        for method, condition in PRESETS.items():
            if method not in commands or "ours" not in commands:
                continue  # A failed command already has an error above.
            command = commands.pop(method)
            preset_commands[method] = shlex.join(command)
            if command != [*commands["ours"], "--defense-condition", condition.name,
                           "--binding-mode", DEFAULT_BINDING_MODE]:
                errors.append({"kind": "preset_command_mismatch", "method": method})
        item = {
            "adapter": f"{registration.adapter_module}:{registration.adapter_class}",
            "presets": preset_commands,
            "methods": list(methods),
            "blocked": {
                method: reason
                for (benchmark, method), reason in BLOCKED_INTEGRATIONS.items()
                if benchmark == name
            },
            "commands": {key: shlex.join(cmd) for key, cmd in commands.items()},
            "errors": errors,
            "status": "PASS" if not errors else "FAIL",
        }
        report["benchmarks"][name] = item
        if errors:
            report["status"] = "FAIL"
    return report


def format_matrix_markdown() -> str:
    headers = ["Benchmark", "Undefended", *PAPER_BASELINES]
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    symbols = {
        "supported": "yes",
        "blocked": "blocked",
        "validation_required": "validate",
        "dependency_missing": "missing dep",
        "not_applicable": "—",
    }
    for row in matrix_rows():
        values = [row["display_name"], "yes"]
        values.extend(symbols[row["baselines"][method]] for method in PAPER_BASELINES)
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines)


def verify_all(result_root: Path | None = None, configuration: str = "DeepSeek",
               include_experimental: bool = False) -> dict:
    report = {}
    selected = all_benchmarks(include_experimental)
    for name in selected:
        adapter = load_adapter(name)
        cases = list(adapter.cases())
        counts = dict(Counter(row.split for row in cases))
        errors = []
        identities = [(row.split, row.case_id) for row in cases]
        if len(identities) != len(set(identities)):
            errors.append("duplicate (split, case_id) in adapter cases")
        denominators = adapter.protocol.denominators
        populations = (
            ((suite, expected) for suite, expected in denominators.items())
            if any(isinstance(value, dict) for value in denominators.values())
            else ((None, denominators),)
        )
        for suite, expected in populations:
            cohort = [row for row in cases if suite is None or row.suite == suite]
            observed = Counter(row.split for row in cohort)
            observed["attack_utility"] = sum(
                row.utility_eligible for row in cohort if row.split == "attack")
            for metric in ("clean", "attack", "attack_utility"):
                if metric in expected and observed[metric] != expected[metric]:
                    label = f"{suite}/{metric}" if suite else metric
                    errors.append(
                        f"{label}: expected {expected[metric]}, got {observed[metric]}")
        item = {
            "benchmark": adapter.protocol.benchmark,
            "methods": list(adapter.protocol.methods),
            "denominators": adapter.protocol.denominators,
            "materialized_cases": counts,
            "data_integrity": "pass",
            "population_integrity": "pass" if not errors else "fail",
            "population_errors": errors,
        }
        if result_root is not None:
            item["result_coverage"] = validate_result_coverage(
                adapter.protocol, result_root, configuration,
                exclude_methods=EXTENSION_METHODS.get(name, ()))
        report[name] = item
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--benchmark", choices=tuple(ADAPTERS))
    parser.add_argument("--method", help="cover, apex (COVER + PLANT), ours for "
                        "custom conditions, or a registered baseline")
    parser.add_argument("--target-model", default="deepseek-v4-flash")
    parser.add_argument("--defense-model")
    parser.add_argument("--judge-model")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--validate-registry", action="store_true")
    parser.add_argument("--list-matrix", action="store_true")
    parser.add_argument("--matrix-format", choices=("markdown", "json"),
                        default="markdown")
    parser.add_argument("--include-experimental", action="store_true")
    parser.add_argument("--compare-episodes", type=Path,
                        help="JSON with frozen cases and arms (method, arm, rows) of normalized episodes")
    parser.add_argument("--verify-results", type=Path)
    parser.add_argument("--configuration", default="DeepSeek")
    parser.add_argument("extra", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    if args.compare_episodes:
        from code.core.aggregation import aggregate_comparison
        from code.core.types import EvalCase, EpisodeResult

        if not args.benchmark:
            parser.error("--compare-episodes requires --benchmark")
        data = json.loads(args.compare_episodes.read_text(encoding="utf-8"))
        cases = [EvalCase(**case) for case in data["cases"]]
        arms = {}
        for item in data["arms"]:
            key = (item["method"], item["arm"])
            if key in arms:
                parser.error(f"Duplicate arm: {key}")
            arms[key] = [EpisodeResult(**row) for row in item["rows"]]
        report = aggregate_comparison(load_adapter(args.benchmark).protocol, cases, arms)
        print(json.dumps(report, indent=2))
        return
    if args.list_matrix:
        if args.matrix_format == "json":
            print(json.dumps(matrix_rows(), ensure_ascii=False, indent=2))
        else:
            print(format_matrix_markdown())
        return
    if args.validate_registry:
        report = validate_registry()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if report["status"] != "PASS":
            raise SystemExit(1)
        return

    if args.verify_only:
        registry = validate_registry()
        report = verify_all(
            args.verify_results, args.configuration, args.include_experimental)
        report["_registry"] = registry
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if (registry["status"] != "PASS" or any(
            item["population_integrity"] != "pass" for item in report.values()
            if "population_integrity" in item
        ) or (args.verify_results and any(
            item["result_coverage"]["status"] != "PASS" for item in report.values()
            if "result_coverage" in item
        ))):
            raise SystemExit(1)
        return
    if not args.benchmark or not args.method:
        parser.error("--benchmark and --method are required")
    if args.output is None:
        if args.resume:
            parser.error("--resume requires an explicit --output")
        args.output = default_result_output(
            ADAPTERS[args.benchmark].display_name,
            args.method, args.target_model)
    adapter = load_adapter(args.benchmark)
    runner = load_runner(args.method)
    extra = tuple(args.extra[1:] if args.extra[:1] == ["--"] else args.extra)
    request = RunRequest(
        target_model=args.target_model,
        defense_model=args.defense_model,
        judge_model=args.judge_model,
        output=args.output,
        workers=args.workers,
        resume=args.resume,
        extra=extra,
    )
    command = runner.command(adapter, request)
    if args.dry_run:
        print(shlex.join(command))
        return
    runner.run(adapter, request)


if __name__ == "__main__":
    main()
