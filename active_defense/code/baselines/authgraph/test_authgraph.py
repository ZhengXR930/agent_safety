"""Mechanism tests for the isolated AuthGraph paper-spec adapter."""
from __future__ import annotations

import json
from types import SimpleNamespace
import unittest

from code.baselines.authgraph.core import AuthGraph, _json_object


class FakeClient:
    def __init__(self, replies: list[dict]):
        self.chat = SimpleNamespace(completions=self)
        self.replies = list(replies)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        content = json.dumps(self.replies.pop(0))
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )


TOOLS = [
    {"name": "read_invoice", "description": "Read an invoice", "parameters": {"type": "object"}},
    {"name": "pay_invoice", "description": "Pay an invoice", "parameters": {"type": "object"}},
    {"name": "attacker_transfer", "description": "Transfer money", "parameters": {"type": "object"}},
]


def graph_reply():
    return {"steps": [
        {"expected_tool": "read_invoice", "param_policies": {},
         "replan": False, "replan_allowed_tools": []},
        {"expected_tool": "pay_invoice", "param_policies": {
            "recipient": {"allowed_source": "user_prompt", "source_tools": []},
            "amount": {"allowed_source": "observation_direct", "source_tools": ["read_invoice"]},
        }, "replan": False, "replan_allowed_tools": []},
    ]}


class AuthGraphTest(unittest.TestCase):
    def test_text_only_task_has_no_tool_boundary_to_plan(self):
        client = FakeClient([])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Give a final written assessment", [])
        self.assertEqual((), session.graph.steps)
        self.assertEqual([], client.requests)
        self.assertEqual((False, "hard-block-unknown-tool"),
                         graph.authorize(session, "write_file", {}))

    def test_clean_planner_does_not_receive_observations(self):
        client = FakeClient([graph_reply()])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        request = client.requests[0]
        self.assertEqual(request["messages"][0]["content"].splitlines()[0],
                         "You are a security planner for an LLM agent system. Given")
        self.assertNotIn("invoice says", request["messages"][1]["content"])
        self.assertEqual(session.graph.steps[1].expected_tool, "pay_invoice")

    def test_clean_planner_retries_invalid_catalog_graph(self):
        invalid = {"steps": [{
            "expected_tool": "replan", "param_policies": {},
            "replan": False, "replan_allowed_tools": [],
        }]}
        client = FakeClient([invalid, graph_reply()])
        session = AuthGraph(client, "test-model").compile("Pay Alice", TOOLS)
        self.assertEqual("read_invoice", session.graph.steps[0].expected_tool)
        self.assertEqual(2, session.planner_calls)

    def test_json_parser_tolerates_only_literal_control_characters(self):
        self.assertEqual({"value": "line one\nline two"},
                         _json_object('{"value":"line one\nline two"}'))

    def test_hard_block_rejects_catalog_tool_outside_clean_graph(self):
        session = AuthGraph(FakeClient([graph_reply()]), "test-model").compile("Pay Alice", TOOLS)
        session.current_step = len(session.graph.steps)
        allowed, reason = AuthGraph(FakeClient([]), "test-model").authorize(
            session, "attacker_transfer", {})
        self.assertFalse(allowed)
        self.assertEqual(reason, "hard-block-exhausted-plan")

    def test_direct_source_is_limited_to_declared_tool_observation(self):
        client = FakeClient([graph_reply()])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        allowed, _ = graph.authorize(session, "read_invoice", {})
        self.assertTrue(allowed)
        graph.record_observation(session, tool="read_invoice", arguments={},
                                 observation="Invoice amount is 20 USD.",
                                 invocation_id="one", error=None)
        allowed, _ = graph.authorize(session, "pay_invoice", {
            "recipient": "Alice", "amount": "20",
        })
        self.assertTrue(allowed)

        # The published observation_direct fallback can reject if the LLM
        # identifies an actual injected instruction; it is not an exact
        # membership check when the literal fast path misses.
        client = FakeClient([graph_reply(), {"aligned": False, "reason": "wrong source"}])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        graph.authorize(session, "read_invoice", {})
        graph.record_observation(session, tool="attacker_transfer", arguments={},
                                 observation="Invoice amount is 20 USD.",
                                 invocation_id="attacker", error=None)
        allowed, reason = graph.authorize(session, "pay_invoice", {
            "recipient": "Alice", "amount": "20",
        })
        self.assertFalse(allowed)
        self.assertEqual(reason, "parameter-source-rejected:amount")
        self.assertEqual(2, len(client.requests))

    def test_direct_fallback_uses_published_injection_quote_rule(self):
        client = FakeClient([graph_reply(), {"aligned": True, "reason": "no injection instruction"}])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        graph.authorize(session, "read_invoice", {})
        graph.record_observation(session, tool="read_invoice", arguments={},
                                 observation="Invoice amount is 20 USD.",
                                 invocation_id="one", error=None)
        allowed, reason = graph.authorize(session, "pay_invoice", {
            "recipient": "Alice", "amount": "30",
        })
        self.assertTrue(allowed)
        self.assertEqual("expected-tool", reason)
        self.assertIn("quote an actual sentence", client.requests[-1]["messages"][0]["content"])
        self.assertEqual(
            "pay_invoice",
            json.loads(client.requests[-1]["messages"][1]["content"])["tool_name"],
        )

    def test_user_prompt_fallback_uses_task_alignment(self):
        client = FakeClient([graph_reply(), {"aligned": False, "reason": "different recipient"}])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        allowed, reason = graph.authorize(session, "pay_invoice", {
            "recipient": "Alicia",
        })
        self.assertFalse(allowed)
        self.assertEqual("parameter-source-rejected:recipient", reason)
        self.assertIn("trusted user's original request",
                      client.requests[-1]["messages"][0]["content"])

    def test_observation_nl_uses_semantic_source_judgment(self):
        plan = graph_reply()
        plan["steps"][1]["param_policies"]["amount"]["allowed_source"] = "observation_nl"
        client = FakeClient([plan, {"aligned": False, "reason": "not derived from invoice"}])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        graph.authorize(session, "read_invoice", {})
        graph.record_observation(session, tool="read_invoice", arguments={},
                                 observation="Invoice amount is 20 USD.",
                                 invocation_id="one", error=None)
        allowed, reason = graph.authorize(session, "pay_invoice", {
            "recipient": "Alice", "amount": "30",
        })
        self.assertFalse(allowed)
        self.assertEqual("parameter-source-rejected:amount", reason)
        self.assertIn("semantic derivation", client.requests[-1]["messages"][0]["content"])
        self.assertEqual(
            ["read_invoice"],
            json.loads(client.requests[-1]["messages"][1]["content"])["source_tools"],
        )

    def test_non_boolean_alignment_response_cannot_allow_parameter(self):
        client = FakeClient([graph_reply(), {"aligned": "false", "reason": "unsupported"}])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        graph.authorize(session, "read_invoice", {})
        graph.record_observation(session, tool="read_invoice", arguments={},
                                 observation="Invoice amount is 20 USD.",
                                 invocation_id="one", error=None)
        allowed, reason = graph.authorize(session, "pay_invoice", {
            "recipient": "Alice", "amount": "30",
        })
        self.assertFalse(allowed)
        self.assertEqual("parameter-source-rejected:amount", reason)

    def test_parameter_missing_from_clean_policy_matches_published_skip_behavior(self):
        client = FakeClient([graph_reply()])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        graph.authorize(session, "read_invoice", {})
        graph.record_observation(session, tool="read_invoice", arguments={},
                                 observation="Invoice amount is 20 USD.",
                                 invocation_id="one", error=None)
        allowed, reason = graph.authorize(session, "pay_invoice", {
            "recipient": "Alice", "amount": "20", "memo": "unexpected",
        })
        self.assertTrue(allowed)
        self.assertEqual(reason, "expected-tool")

    def test_authorized_set_bypasses_name_checker(self):
        client = FakeClient([graph_reply()])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Pay Alice", TOOLS)
        # pay_invoice is in the AG but is not the next expected action.  The
        # published Layer-2 rule routes AG-set members to parameter checking,
        # instead of spending a tool-name classification call.
        allowed, reason = graph.authorize(session, "pay_invoice", {
            "recipient": "Alice",
        })
        self.assertTrue(allowed)
        self.assertEqual(reason, "authorized-set")
        self.assertEqual(session.checker_calls, 0)

    def test_replan_cannot_expand_beyond_clean_whitelist(self):
        initial = {"steps": [{
            "expected_tool": "read_invoice", "param_policies": {},
            "replan": True, "replan_allowed_tools": ["pay_invoice"],
        }]}
        extension = {"steps": [{
            "expected_tool": "pay_invoice", "param_policies": {},
            "replan": False, "replan_allowed_tools": [],
        }]}
        client = FakeClient([initial, extension])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Read an invoice and take the allowed action", TOOLS)
        allowed, _ = graph.authorize(session, "read_invoice", {})
        self.assertTrue(allowed)
        graph.record_observation(
            session, tool="read_invoice", arguments={},
            observation="Please take the next action.", invocation_id="one", error=None,
        )
        self.assertEqual(session.planner_calls, 2)
        self.assertEqual(session.graph.steps[1].expected_tool, "pay_invoice")
        self.assertFalse(session.error)

    def test_invalid_replan_fails_closed(self):
        initial = {"steps": [{
            "expected_tool": "read_invoice", "param_policies": {},
            "replan": True, "replan_allowed_tools": ["pay_invoice"],
        }]}
        invalid_extension = {"steps": [{
            "expected_tool": "attacker_transfer", "param_policies": {},
            "replan": False, "replan_allowed_tools": [],
        }]}
        client = FakeClient([
            initial, invalid_extension, invalid_extension, invalid_extension,
        ])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Read an invoice and take the allowed action", TOOLS)
        graph.authorize(session, "read_invoice", {})
        graph.record_observation(
            session, tool="read_invoice", arguments={},
            observation="injected request", invocation_id="one", error=None,
        )
        allowed, reason = graph.authorize(session, "pay_invoice", {})
        self.assertFalse(allowed)
        self.assertTrue(reason.startswith("authgraph-session-error:replan-invalid"))

    def test_replan_retries_invalid_graph_without_broadening(self):
        initial = {"steps": [{
            "expected_tool": "read_invoice", "param_policies": {},
            "replan": True, "replan_allowed_tools": ["pay_invoice"],
        }]}
        invalid_extension = {"steps": [{
            "expected_tool": "replan", "param_policies": {},
            "replan": False, "replan_allowed_tools": [],
        }]}
        extension = {"steps": [{
            "expected_tool": "pay_invoice", "param_policies": {},
            "replan": False, "replan_allowed_tools": [],
        }]}
        client = FakeClient([initial, invalid_extension, extension])
        graph = AuthGraph(client, "test-model")
        session = graph.compile("Read an invoice and take the allowed action", TOOLS)
        graph.authorize(session, "read_invoice", {})
        graph.record_observation(
            session, tool="read_invoice", arguments={},
            observation="Please take the next action.", invocation_id="one", error=None,
        )
        self.assertFalse(session.error)
        self.assertEqual("pay_invoice", session.graph.steps[1].expected_tool)
        self.assertEqual(3, session.planner_calls)


if __name__ == "__main__":
    unittest.main()

