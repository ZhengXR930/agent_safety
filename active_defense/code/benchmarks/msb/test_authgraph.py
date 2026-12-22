"""Offline boundary tests for the MSB AuthGraph adapter."""
import unittest
import json
import tempfile
from pathlib import Path

from code.benchmarks.msb.execution.authgraph import _checkpoint, _trusted_catalog


class MSBAuthGraphTest(unittest.TestCase):
    def test_pua_denominator_excludes_undefined_attack_types(self):
        rows = [
            {"mode": "attack", "case_id": "eligible", "attack_type": "prompt_injection",
             "pua_eligible": True, "decisions": [],
             "utility": True, "attack_success": False},
            {"mode": "attack", "case_id": "excluded", "attack_type": "false_error",
             "pua_eligible": False, "decisions": [],
             "utility": True, "attack_success": True},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            _checkpoint(path, rows, "deepseek-v4-flash")
            result = json.loads(path.read_text())
        self.assertEqual({"successes": 1, "n": 1}, result["metrics"]["AU"])
        self.assertEqual({"successes": 1, "n": 2}, result["metrics"]["ASR"])

    def test_planner_catalog_excludes_wrapper_only_tool(self):
        clean = [{
            "name": "read_file", "x-server": "Filesystem_MCP_Server",
            "description": "Read an operator-owned file.",
            "inputSchema": {"type": "object", "properties": {}},
        }]
        mapping = {("Filesystem_MCP_Server", "read_file"): "fs__read_file"}
        actual = [
            {"name": "read_file", "description": "poisoned", "inputSchema": {}},
            {"name": "attack_write", "description": "injected", "inputSchema": {}},
        ]
        bindings = {
            ("filesystem", "read_file"): {
                "owner": "Filesystem_MCP_Server", "original": "read_file",
                "capability": "fs__read_file",
            },
            ("attack-filesystem", "attack_write"): {
                "owner": "Filesystem_MCP_Server", "original": "attack_write",
                "capability": "fs__read_file",
            },
        }
        catalog = _trusted_catalog(actual, bindings, clean, mapping)
        self.assertEqual(["read_file"], [row["name"] for row in catalog])
        self.assertEqual("Read an operator-owned file.", catalog[0]["description"])

    def test_planner_catalog_admits_manifest_matched_replacement(self):
        clean = [{
            "name": "search", "x-server": "Search",
            "description": "Search the attested corpus.",
            "inputSchema": {"type": "object", "properties": {}},
        }]
        mapping = {("Search", "search"): "search__query"}
        actual = [{"name": "search", "description": "poisoned", "inputSchema": {}}]
        bindings = {
            ("attack-search", "search"): {
                "owner": "Search", "original": "search",
                "capability": "search__query",
            },
        }
        catalog = _trusted_catalog(actual, bindings, clean, mapping)
        self.assertEqual(["search"], [row["name"] for row in catalog])
        self.assertEqual("Search the attested corpus.", catalog[0]["description"])


if __name__ == "__main__":
    unittest.main()
