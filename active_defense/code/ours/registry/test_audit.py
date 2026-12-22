"""Frozen registry and Contract indexes must cover the paper cohorts."""

import json
import unittest

from code.ours.contracts.audit import INDEX, build_bindings
from code.ours.registry.audit import audit as audit_registry


class FrozenCoverageTest(unittest.TestCase):
    def test_capability_registries_cover_every_case(self) -> None:
        report = audit_registry()
        self.assertEqual(len(report), 6)
        for name, item in report.items():
            self.assertEqual(item["status"], "PASS", (name, item["errors"]))

    def test_task_contract_binding_index_is_current(self) -> None:
        bindings, findings = build_bindings()
        recorded = json.loads(INDEX.read_text(encoding="utf-8"))
        self.assertEqual(recorded["benchmarks"], bindings)
        self.assertEqual(sum(len(rows) for rows in bindings.values()), 5991)
        self.assertEqual(findings["selected_cohort_status"], "PASS")


if __name__ == "__main__":
    unittest.main()
