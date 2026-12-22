"""The SCR adapter must preserve official case IDs and eligibility."""

import json
import unittest

from code.benchmarks.scr.adapter import SCRAdapter


class SCRAdapterPopulationTest(unittest.TestCase):
    def test_authblur_excludes_unrunnable_cases_without_renumbering(self) -> None:
        adapter = SCRAdapter()
        expected = {f"authblur:{case_id}" for case_id in range(1, 119)
                    if case_id not in {26, 76}}
        for split in ("clean", "attack"):
            observed = {case.case_id for case in adapter.cases(split)
                        if case.suite == "authblur"}
            self.assertEqual(observed, expected)
            self.assertEqual(len(observed),
                             adapter.protocol.denominators["authblur"][split])

    def test_trustlift_uses_official_skill_names(self) -> None:
        adapter = SCRAdapter()
        index = json.loads((adapter.protocol_path.parent / "data/cases.json")
                           .read_text(encoding="utf-8"))
        expected = {f"trustlift:{name}" for name in
                    index["suites"]["trustlift"]["cases"]}
        for split in ("clean", "attack"):
            observed = {case.case_id for case in adapter.cases(split)
                        if case.suite == "trustlift"}
            self.assertEqual(observed, expected)
            self.assertEqual(len(observed), 401)


if __name__ == "__main__":
    unittest.main()
