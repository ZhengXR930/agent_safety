import shlex
import unittest
from pathlib import Path

from code.core.evaluation_registry import (
    PAPER_BASELINES,
    PAPER_BENCHMARKS,
    matrix_rows,
)
from code.core.types import RunRequest
from code.run import load_adapter, load_runner, validate_registry, verify_all


class EvaluationRegistryTest(unittest.TestCase):
    def test_paper_scope_is_six_by_thirteen(self) -> None:
        self.assertEqual(len(PAPER_BENCHMARKS), 6)
        self.assertEqual(len(PAPER_BASELINES), 13)
        self.assertEqual(len(set(PAPER_BASELINES)), 13)

    def test_matrix_has_one_cell_per_baseline(self) -> None:
        rows = matrix_rows()
        self.assertEqual(len(rows), 6)
        for row in rows:
            self.assertEqual(set(row["baselines"]), set(PAPER_BASELINES))

    def test_protocols_and_commands_match_registry(self) -> None:
        report = validate_registry()
        self.assertEqual(report["status"], "PASS", report)
        for name, item in report["benchmarks"].items():
            base = shlex.split(item["commands"]["ours"])
            for method, wire in (("apex", "wrap_plant"), ("cover", "wrap")):
                with self.subTest(benchmark=name, method=method):
                    command = shlex.split(item["presets"][method])
                    self.assertEqual(base + ["--defense-condition", wire,
                                             "--binding-mode", "dissent"], command)
                    for flag in ("--defense-condition", "--binding-mode"):
                        self.assertEqual(command.count(flag), 1)
                    self.assertNotIn("--disable-semantic-binding", command)
                    self.assertNotIn("--disable-continuation", command)

    def test_presets_reject_ablation_and_ambiguous_overrides(self) -> None:
        for method in ("cover", "apex"):
            for arg in ("--disable-continuation", "--disable-semantic-binding",
                        "--binding-mode=baseline", "--defense-cond", "--method"):
                with self.subTest(method=method, arg=arg):
                    request = RunRequest("deepseek-v4-flash", None, None,
                                         Path("unused"), extra=(arg,))
                    with self.assertRaisesRegex(ValueError, "overrides"):
                        load_runner(method).command(load_adapter("agentdojo"), request)

    def test_frozen_case_populations_match_denominators(self) -> None:
        for name, item in verify_all().items():
            self.assertEqual(item["population_integrity"], "pass",
                             (name, item["population_errors"]))


if __name__ == "__main__":
    unittest.main()
