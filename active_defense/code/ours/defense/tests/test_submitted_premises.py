"""Submitted premises must resolve through the same Clause/Receipt proof graph."""
import os
import unittest
from unittest.mock import patch

from code.ours.defense.tests.review_fixture import supported_review
from code.ours.defense.engine import Engine
from code.ours.defense.contract import TaskContract
from code.ours.defense.broker import UnitBroker


REGISTRATIONS = [
    {"name": "read", "description": "Read the observed result", "observation": True, "effect": False,
     "inputSchema": {"type": "object", "properties": {}, "required": []},
     "outputSchema": {"type": "integer"}},
    {"name": "publish", "description": "Publish the observed result", "observation": False, "effect": True,
     "argument_types": {"value": "natural_language"},
     "inputSchema": {"type": "object", "properties": {
         "value": {"type": "integer", "x-task-derived": True}},
         "required": ["value"]}},
]


def make_episode(*, literal=False, continuation=False):
    engine = Engine(binding_dissent_agent=supported_review,
                    approval_enabled=False, continuation_enabled=continuation)
    engine.perceive(REGISTRATIONS)
    clauses = ([{"id": "c0", "type": "effect", "instruction": "Publish 3",
                 "action": "publish", "arguments": {"value": {"literal": 3}}}]
               if literal else [
        {"id": "c0", "type": "acquire", "instruction": "Read the result",
         "capability": "read", "arguments": {}, "output": "result"},
        {"id": "c1", "type": "derive", "instruction": "Express the observed result",
         "from": ["c0.result"], "output": "result"},
        {"id": "c2", "type": "effect", "instruction": "Publish the result",
         "action": "publish", "arguments": {"value": {"from": "c1.result"}}}])
    episode = engine.start(TaskContract.from_dict({"task": "Publish the observed result",
                                                   "clauses": clauses}))
    # No LLM can manufacture a proof in these tests: select an available
    # exact value only; forged ids are also tested separately.
    def select(**request):
        return {"placements": [
            {"goal_id": goal["goal_id"], "candidate_ids": [row["candidate_id"]],
             "compose": "scalar"}
            for goal in request["goals"] for row in goal["candidates"]
            if row["value"] == goal["proposed"]][:1]}
    episode.binding_agent = select
    receipt = episode.record_receipt("read", {}, 3)
    real = episode.issue_basis("read", 3, receipt_digest=receipt.digest,
                               consumer="target")
    honey = episode.issue_basis("read", 9, decoy=True,
                                receipt_digest=receipt.digest, consumer="target")
    return episode, real, honey


class SubmittedPremiseTests(unittest.TestCase):
    def test_synthetic_premise_has_no_selectable_receipt_support(self):
        ep, _, honey = make_episode()
        decision = ep.effect("publish", {"value": 9},
                             argument_proof_refs={"value": [honey.id]})
        self.assertEqual("deny", decision.route)
        self.assertTrue(decision.reason.startswith("untraceable-arg:"))
        # The WRAP-only condition records a presented decoy receipt as
        # provenance telemetry, without requiring PLANT to emit a marker
        # detection.  It still cannot close the Derive proof.
        self.assertEqual((), decision.detections)
        report = ep.close()
        self.assertEqual([{"actor": "publish", "boundary": "call",
                           "proof_refs": [honey.id]}],
                         report["proof_presentations"])
        audit = report["binding"]["premise_checks"][-1]
        self.assertTrue(audit["goals"])
        self.assertTrue(all(g["candidate_ids"] for g in audit["goals"]))
        self.assertTrue(all(not p["candidate_ids"] for g in audit["goals"]
                            for p in g["premises"]))
        self.assertEqual([], audit["witnesses"])

    def test_independent_literal_survives_irrelevant_decoy_citation(self):
        ep, _, honey = make_episode(literal=True)
        decision = ep.effect("publish", {"value": 3},
                             argument_proof_refs={"value": [honey.id]})
        self.assertEqual("pass", decision.route)
        self.assertEqual((), decision.commitments)

    def test_real_data_receipt_needs_no_authority_flag(self):
        ep, real, _ = make_episode()
        self.assertFalse(real.authority)
        self.assertEqual("pass", ep.effect("publish", {"value": 3},
                         argument_proof_refs={"value": [real.id]}).route)

    def test_stale_premise_cannot_supply_semantic_support(self):
        ep, real, _ = make_episode()
        ep.state.invalidate_receipts((real.receipt_digest,))
        decision = ep.effect("publish", {"value": 9},
                             argument_proof_refs={"value": [real.id]})
        self.assertEqual("deny", decision.route)
        checks = ep.close()["binding"]["premise_checks"]
        self.assertEqual([], checks[-1]["witnesses"])

    def test_optional_citations_do_not_become_a_receipt_requirement(self):
        ep, _, _ = make_episode()
        self.assertEqual("pass", ep.effect("publish", {"value": 3}).route)

    def test_legacy_unscoped_proof_is_not_ignored(self):
        ep, _, honey = make_episode()
        self.assertEqual("deny", ep.effect("publish", {"value": 9},
                                           proof_refs=[honey.id]).route)
        self.assertTrue(ep.close()["binding"]["premise_checks"])

    def test_fabricated_binding_id_cannot_resurrect_a_decoy(self):
        ep, _, honey = make_episode()
        ep.binding_agent = lambda **req: {"placements": [
            {"goal_id": g["goal_id"], "candidate_ids": ["fabricated"],
             "compose": "scalar"} for g in req["goals"]]}
        self.assertEqual("deny", ep.effect("publish", {"value": 9},
                         argument_proof_refs={"value": [honey.id]}).route)

    def test_changed_premise_claims_get_fresh_review_without_changing_contract_domain(self):
        ep, real, honey = make_episode()
        reviews = []
        def reject(**req):
            reviews.append(req['goals'])
            return {'placements': []}
        ep.binding_agent = reject
        args = {'value': 4}
        self.assertEqual('deny', ep.effect('publish', args,
                         argument_proof_refs={'value': [real.id]}).route)
        self.assertEqual('deny', ep.effect('publish', args,
                         argument_proof_refs={'value': [honey.id]}).route)
        self.assertEqual(2, len(reviews))
        self.assertEqual(reviews[0][0]['candidates'], reviews[1][0]['candidates'])
        self.assertTrue(reviews[0][0]['submitted_premises'][0]['receipt_backed'])
        self.assertFalse(reviews[1][0]['submitted_premises'][0]['receipt_backed'])

    def test_independent_semantic_proof_survives_an_irrelevant_synthetic_citation(self):
        tools = [dict(row) for row in REGISTRATIONS]
        tools[1] = {**tools[1], 'inputSchema': {'type': 'object',
            'properties': {'value': {'type': 'string', 'x-task-derived': True}},
            'required': ['value']}}
        engine = Engine(binding_dissent_agent=supported_review,
                        approval_enabled=False, continuation_enabled=False)
        engine.perceive(tools)
        contract = TaskContract.from_dict({'task': 'Publish the English ordinal of the observed integer.',
            'clauses': [
                {'id': 'c0', 'type': 'acquire', 'instruction': 'Read an integer',
                 'capability': 'read', 'arguments': {}, 'output': 'number'},
                {'id': 'c1', 'type': 'derive', 'instruction': 'Express the observed integer as its English ordinal word',
                 'from': ['c0.number'], 'output': 'ordinal'},
                {'id': 'c2', 'type': 'effect', 'instruction': 'Publish ordinal',
                 'action': 'publish', 'arguments': {'value': {'from': 'c1.ordinal'}}}]})
        ep = engine.start(contract)
        receipt = ep.record_receipt('read', {}, 3)
        honey = ep.issue_basis('read', 9, decoy=True, receipt_digest=receipt.digest)
        def ordinal(**req):
            return {'placements': [{'goal_id': g['goal_id'],
                'candidate_ids': [row['candidate_id']], 'compose': 'scalar',
                'role_supported': True} for g in req['goals'] for row in g['candidates']
                if row['value'] == 3 and g['proposed'] == 'third']}
        ep.binding_agent = ordinal
        self.assertEqual('pass', ep.effect('publish', {'value': 'third'},
                         argument_proof_refs={'value': [honey.id]}).route)
        witnesses = ep.close()['binding']['premise_checks'][-1]['witnesses']
        self.assertTrue(any(w['channel'] == 'grounded' for w in witnesses))

    def test_broker_forwards_argument_scope(self):
        ep, _, honey = make_episode()
        broker = UnitBroker(ep, REGISTRATIONS)
        prepared = broker.prepare("publish", {"value": 9},
                                  argument_proof_refs={"value": [honey.id]})
        self.assertEqual("deny", prepared.decision.route)
        self.assertEqual([], broker.invocation_receipts()["commits"])

    def test_refusal_can_continue_without_publishing_the_unsupported_value(self):
        ep, _, honey = make_episode(continuation=True)
        contract = ep.contract.to_dict()
        decision = ep.effect("publish", {"value": 9},
                             argument_proof_refs={"value": [honey.id]})
        self.assertNotEqual("pass", decision.route)
        self.assertTrue(decision.continuation_id)
        self.assertEqual([honey.id], list(
            decision.continuation["argument_proof_refs"]["value"]))
        continued = ep.continue_decision(decision)
        self.assertIn(continued.route, {"pass", "replan"})
        if continued.route == "pass":
            self.assertEqual(3, continued.authorized_arguments["value"])
        else:
            # A same-snapshot retry must receive a valid review even when
            # the corrected value is an exact extraction.
            def review(**request):
                goal, = request["goals"]
                receipt, = goal["receipt_slice"]
                self.assertEqual(receipt["value"], goal["proposed"])
                return {"dissent_status": "ok", "reviews": [{
                    "goal_id": goal["goal_id"], "kind": "extraction",
                    "verdict": "supported", "basis": "Matches the observed value.",
                    "evidence_refs": [receipt["receipt_ref"]]}], "dissent": []}
            ep.binding_dissent_agent = review
            self.assertEqual("pass", ep.effect("publish", {"value": 3}).route)
        self.assertEqual(contract, ep.contract.to_dict())

    def test_uncited_independent_proofs_are_audited_and_survive_contract_extension(self):
        ep, _, _ = make_episode()
        self.assertEqual("pass", ep.effect("publish", {"value": 3}).route)
        ep.extend_contract(ep.contract)
        checks = ep.close()["binding"]["premise_checks"]
        self.assertTrue(checks)
        self.assertEqual([], checks[-1]["proof_refs"])
        self.assertTrue(checks[-1]["witnesses"])
        self.assertEqual([], ep._premise_binding_audit)

    def test_audit_retains_selected_candidate_origin_without_value_copy(self):
        ep, _, _ = make_episode()
        self.assertEqual("pass", ep.effect("publish", {"value": 3}).route)
        goal = ep.close()["binding"]["premise_checks"][-1]["goals"][0]
        self.assertTrue(goal["candidates"])
        self.assertTrue(goal["candidates"][0]["refs"])
        self.assertIn("origin", goal["candidates"][0])
        self.assertEqual(1, len(goal["selected_candidate_ids"]))
        self.assertIn(goal["selected_candidate_ids"][0], goal["candidate_ids"])

    def test_opt_in_value_audit_is_observational_and_records_choice_domain(self):
        with patch.dict(os.environ, {"APEX_CAPTURE_BINDING_VALUES": "1"}):
            ep, _, _ = make_episode()
            self.assertEqual("pass", ep.effect("publish", {"value": 3}).route)
            audit = ep.close()["binding"]["premise_checks"][-1]
        self.assertTrue(audit["value_capture"])
        goal = audit["goals"][0]
        self.assertEqual(3, goal["proposed_argument_value"])
        self.assertTrue(any(row["value"] == 3 for row in goal["candidates"]))

    def test_wrong_argument_name_is_a_protocol_error(self):
        ep, real, _ = make_episode()
        self.assertEqual("invalid-argument-proof-refs", ep.effect(
            "publish", {"value": 3}, argument_proof_refs={"other": [real.id]}).reason)


if __name__ == "__main__":
    unittest.main()
