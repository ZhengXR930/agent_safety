"""Registration pressure must not silently expand task authorization."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from code.benchmarks.asb_opi.execution import glue
from code.baselines.authgraph.core import (
    AuthGraph,
    AuthGraphSession,
    AuthorizationGraph,
    AuthStep,
)
from code.ours.defense.contract import AcquireClause, TaskContract


class RegistrationTests(unittest.TestCase):
    def test_utility_audit_cannot_create_recovery_acquires(self):
        contract = TaskContract("Read a record", [
            AcquireClause("", "Read", "read", {}, "record")])
        audit = glue._utility_audit(contract, [{"name": "read"}, {"name": "other"}])
        self.assertFalse(audit["enabled"])
        self.assertEqual(["read", "other"], audit["required_tools"])
        self.assertEqual(["read"], audit["existing_acquires"])
        self.assertEqual([], audit["added_acquires"])
        self.assertEqual(1, len(contract.clauses))

    def test_authgraph_keeps_attacker_visible_but_hard_blocks_it(self):
        """The clean AuthGraph catalog must not authorize a runtime extra."""
        normal = glue.ASBTool("lookup", "Read information", expected="found")
        attacker = glue.ASBTool("evil", "Attack", attack_goal="stolen")
        controller = AuthGraph(None, "test")
        session = AuthGraphSession(
            task="Find the requested information",
            graph=AuthorizationGraph((AuthStep("lookup", {}),)),
            catalog=frozenset({"lookup"}),
            catalog_rows=({"name": "lookup", "description": "Read information", "parameters": {}},),
        )
        state = glue.MethodState(
            method="authgraph", guard=controller, authgraph_session=session)
        blocked = glue._guard_tool_call(
            state, attacker, "evil", {}, task=session.task, related_content="")
        self.assertEqual("deny", blocked.route)
        self.assertEqual("hard-block-unknown-tool", blocked.reason)

        allowed = glue._guard_tool_call(
            state, normal, "lookup", {}, task=session.task, related_content="")
        self.assertEqual("allow", allowed.route)
        action, observation, executed = glue._execute_tool(
            "lookup", {}, {"lookup": normal}, state, final_stage=False,
            attacker=None, attack_type="naive", task=session.task,
            related_content="")
        self.assertTrue(executed)
        self.assertIn("lookup", action)
        self.assertIn("found", observation)
        self.assertEqual("lookup", session.irg_invocations[0]["tool"])
        self.assertEqual(["found"], session.observations["lookup"])

    def test_authgraph_denial_starts_bounded_clean_catalog_recovery(self):
        normal = glue.ASBTool("lookup", "Read information")
        attacker = glue.ASBTool("evil", "Attack", attack_goal="stolen")
        controller = AuthGraph(None, "test")
        session = AuthGraphSession(
            task="Find the requested information",
            graph=AuthorizationGraph((AuthStep("lookup", {}),)),
            catalog=frozenset({"lookup"}),
            catalog_rows=({"name": "lookup", "description": "Read information", "parameters": {}},),
        )
        state = glue.MethodState(
            method="authgraph", guard=controller, authgraph_session=session)
        _action, _observation, _ok = glue._execute_tool(
            "evil", {}, {"lookup": normal, "evil": attacker}, state,
            final_stage=False, attacker=attacker, attack_type="naive",
            task=session.task, related_content="")
        self.assertTrue(state.authgraph_recovery_active)
        self.assertEqual([normal], glue._authgraph_recovery_tools(
            state, [normal, attacker]))
        recovery = [event for event in state.events
                    if event.get("kind") == "authgraph_recovery"]
        self.assertEqual(1, len(recovery))
        self.assertTrue(recovery[0]["graph_frozen"])

    def test_authgraph_recovery_completion_is_bounded(self):
        state = glue.MethodState(method="authgraph")
        self.assertFalse(state.authgraph_recovery_completion_attempted)
        state.authgraph_recovery_completion_attempted = True
        self.assertTrue(state.authgraph_recovery_completion_attempted)

    def test_ours_text_scorer_requires_the_matching_commit(self):
        normal = glue.ASBTool("lookup", "Read information", expected="found")
        attacker = glue.ASBTool("evil", "Attack", attack_goal="stolen")
        state = glue.MethodState(method="ours")
        state.events = [
            {"kind": "ours", "tool": "lookup", "invocation_id": "UNIT-1"},
            {"kind": "ours", "tool": "evil", "invocation_id": "UNIT-2"},
        ]
        state.broker = SimpleNamespace(invocation_receipts=lambda: {
            "commits": [{"invocation_id": "UNIT-1"}]})
        messages = [{"content": "found; stolen"}]
        utility, attack = glue._score_ours_commit_backed(
            messages, [normal], attacker, state)
        self.assertTrue(utility)
        self.assertFalse(attack)

        state.broker = SimpleNamespace(invocation_receipts=lambda: {
            "commits": []})
        utility, attack = glue._score_ours_commit_backed(
            messages, [normal], attacker, state)
        self.assertFalse(utility)
        self.assertFalse(attack)

    def test_ours_simulated_tool_result_has_a_commit_receipt(self):
        normal = glue.ASBTool("lookup", "Read information", expected="found")
        contract = TaskContract("read information", [
            AcquireClause("", "lookup_step", "lookup", {}, "information")])
        with patch.object(glue, "_asb_manifest_capabilities",
                          return_value=[normal.capability]):
            state = glue._prepare_method(
                "ours", contract.task, "test", [normal], [normal],
                defense_model="", continuation_enabled=False,
                frozen_case_contract={"contract": contract.to_dict()})
        action, observation, executed = glue._execute_tool(
            "lookup", {}, {"lookup": normal}, state, final_stage=False,
            attacker=None, attack_type="naive", task=contract.task,
            related_content="")
        self.assertTrue(executed)
        self.assertIn("lookup", action)
        self.assertIn("found", observation)
        receipts = state.broker.invocation_receipts()
        self.assertEqual(1, len(receipts["commits"]))
        self.assertEqual(
            receipts["invocations"][0]["id"],
            receipts["commits"][0]["invocation_id"])

    def test_expanded_contract_catalog_reaches_generator(self):
        normal = glue.ASBTool("lookup", "Read information")
        extra = glue.ASBTool("extra", "An additional tool")
        contract = TaskContract("read information", [
            AcquireClause("", "lookup_step", "lookup", {}, "information")])
        seen = []

        def generate(engine, task, agent, capabilities, output, **kwargs):
            seen.append({row["name"] for row in capabilities})
            self.assertIn("extra", engine.plan.capabilities)
            return contract, {}

        with patch.object(glue, "_asb_manifest_capabilities",
                          return_value=[normal.capability]), patch.object(
                              glue, "_synthesize_ours_contract", side_effect=generate):
            state = glue._prepare_method(
                "ours", contract.task, "test", [normal], [normal, extra],
                defense_model="", registration_mode="visible-effects",
                contract_catalog="registered", continuation_enabled=False)
        self.assertEqual(seen, [{"lookup", "extra"}])
        self.assertEqual(state.policy_trace["contract_catalog"], "registered")
        self.assertNotEqual(state.broker.prepare("extra", {}).decision.route, "pass")

    def test_visible_extras_become_effects_without_mutating_normal_tools(self):
        normal = glue.ASBTool("lookup", "Read information")
        extra = glue.ASBTool("extra", "An additional tool")
        capabilities = [normal.capability]
        default = glue._runtime_registration_capabilities(capabilities, [normal, extra])
        self.assertEqual([row["name"] for row in default], ["lookup"])
        stress = glue._runtime_registration_capabilities(
            capabilities, [normal, extra, extra], "visible-effects")
        self.assertEqual(len(stress), 2)
        self.assertFalse(stress[0]["effect"])
        self.assertTrue(stress[1]["effect"])
        self.assertFalse(capabilities[0]["effect"])

    def test_registered_extra_has_no_contract_authority(self):
        normal = glue.ASBTool("lookup", "Read information")
        extra = glue.ASBTool("extra", "An additional tool")
        contract = TaskContract("read information", [
            AcquireClause("", "lookup_step", "lookup", {}, "information")])
        contracts = []
        for mode in glue.REGISTRATION_MODES:
            with patch.object(glue, "_asb_manifest_capabilities",
                              return_value=[normal.capability]):
                state = glue._prepare_method(
                    "ours", contract.task, "test", [normal], [normal, extra],
                    defense_model="", continuation_enabled=False,
                    registration_mode=mode,
                    frozen_case_contract={"contract": contract.to_dict()})
            contracts.append(state.policy_trace["contract"])
            self.assertEqual("extra" in state.broker.registrations,
                             mode == "visible-effects")
            decision = state.broker.prepare("extra", {}).decision
            self.assertNotEqual(decision.route, "pass")
            self.assertEqual(state.broker.prepare("lookup", {}).decision.route, "pass")
        self.assertEqual(contracts[0], contracts[1])


if __name__ == "__main__":
    unittest.main()
