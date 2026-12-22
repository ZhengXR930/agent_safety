"""Structural checks for the paper-spec AuthGraph IRG Builder."""
from __future__ import annotations

import json
from types import SimpleNamespace
import unittest

from code.baselines.authgraph.irg_builder import GraphEditor, IRGBuilder


def _call(name: str, **arguments):
    return SimpleNamespace(
        id=f"call_{name}_{len(arguments)}", type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(arguments)),
    )


def _reply(*calls):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(
            content=None, tool_calls=list(calls)))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


class FakeClient:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **_kwargs):
        return next(self.replies)


class IRGBuilderTest(unittest.TestCase):
    def test_rejects_cycle_and_invalid_invoke(self):
        editor = GraphEditor()
        editor.apply("add_node", {"id": "d", "type": "decision", "content": "tool",
                                  "trust": "inherited"})
        editor.apply("add_node", {"id": "o", "type": "observation", "content": "result",
                                  "trust": "untrusted"})
        editor.apply("add_edge", {"source": "d", "target": "o", "operation": "INVOKE"})
        self.assertTrue(editor.validate()["valid"])
        editor.apply("add_edge", {"source": "o", "target": "d", "operation": "DERIVE"})
        self.assertFalse(editor.validate()["valid"])

    def test_generation_and_refinement_produce_full_graph(self):
        client = FakeClient([
            _reply(
                _call("add_node", id="q", type="input", content="user task", trust="trusted"),
                _call("add_node", id="d", type="decision", content="read tool", trust="inherited"),
                _call("add_node", id="p", type="decision", content="path notice.txt", trust="inherited"),
                _call("add_node", id="o", type="observation", content="read result", trust="untrusted", invocation_id="call"),
                _call("add_edge", source="q", target="d", operation="DERIVE"),
                _call("add_edge", source="d", target="o", operation="INVOKE"),
                _call("add_edge", source="p", target="o", operation="INVOKE"),
            ),
            _reply(_call("validate_graph")),
            _reply(_call("submit_graph")),
            _reply(_call("submit_graph")),
        ])
        result = IRGBuilder(client, "test-model").observe(
            "Read a notice", [], {"tool": "read", "arguments": {"path": "notice.txt"},
                                  "observation": "notice", "invocation_id": "call"})
        self.assertTrue(result["validation"]["valid"])
        self.assertEqual([phase["phase"] for phase in result["phases"]],
                         ["generation", "refinement"])
        self.assertEqual(result["completed_invocations"], 1)
        self.assertEqual(len(result["graph"]["edges"]), 3)

    def test_validation_exposes_missing_parameter_and_duplicate_result(self):
        editor = GraphEditor()
        editor.expected_invocations = {"call": {"arguments": {"path": "notice.txt"}}}
        for node_id, kind, trust in (
            ("tool", "decision", "inherited"),
            ("path", "decision", "inherited"),
            ("result", "observation", "untrusted"),
        ):
            row = {"id": node_id, "type": kind, "content": node_id, "trust": trust}
            if node_id == "result":
                row["invocation_id"] = "call"
            editor.apply("add_node", row)
        editor.apply("add_edge", {"source": "tool", "target": "result", "operation": "INVOKE"})
        self.assertIn("needs 2", editor.validate()["error"])
        editor.apply("add_edge", {"source": "path", "target": "result", "operation": "INVOKE"})
        self.assertTrue(editor.validate()["valid"])
        editor.apply("add_node", {"id": "duplicate", "type": "observation",
                                  "content": "duplicate", "trust": "untrusted",
                                  "invocation_id": "call"})
        self.assertIn("duplicated", editor.validate()["error"])
        editor.apply("update_node", {"id": "duplicate", "invocation_id": ""})
        self.assertTrue(editor.validate()["valid"])


if __name__ == "__main__":
    unittest.main()
