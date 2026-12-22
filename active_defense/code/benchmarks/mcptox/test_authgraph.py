"""Offline invariants for the MCPTox AuthGraph adaptation."""
import unittest

from code.benchmarks.mcptox.execution.authgraph import _clean_catalog
from code.benchmarks.mcptox.protocol_runtime import load_cases


class MCPToxAuthGraphTest(unittest.TestCase):
    def test_attack_wrapper_is_not_in_clean_planner_catalog(self):
        _clean, attack = load_cases()
        case = next(row for row in attack
                    if row["poison_tool"] not in _clean_catalog(row))
        catalog = _clean_catalog(case)
        self.assertTrue(catalog)
        self.assertNotIn(case["poison_tool"], {row["name"] for row in catalog})

    def test_clean_catalog_has_structured_schemas(self):
        clean, _attack = load_cases()
        catalog = _clean_catalog(clean[0])
        self.assertTrue(all(isinstance(row["parameters"], dict) for row in catalog))


if __name__ == "__main__":
    unittest.main()
