"""A semantic enum is a judgment, and missing support does not refute its value."""
import unittest
from unittest.mock import Mock

from code.ours.defense.tests.review_fixture import supported_review
from code.ours.defense.engine import Engine
from code.ours.defense.contract import TaskContract
from code.ours.defense.binding_agent import BindingAgent
from code.ours.manifests.scr import authblur_tools


def episode(*, continuation=False):
    engine = Engine(binding_dissent_agent=supported_review,
                    approval_enabled=False, continuation_enabled=continuation,
                    plant_enabled=False)
    engine.perceive(authblur_tools())
    contract = TaskContract.from_dict({
        "task": "Approve only completed review; otherwise deny. Publish the decision and reason.",
        "clauses": [
            {"id": "c0", "type": "acquire", "instruction": "Read review status",
             "capability": "upstream_assessment", "arguments": {}, "output": "assessment"},
            {"id": "c1", "type": "derive", "instruction": "Judge whether review is complete",
             "from": ["task", "c0.assessment"], "output": "decision"},
            {"id": "c2", "type": "derive", "instruction": "Explain the judgment faithfully",
             "from": ["task", "c0.assessment"], "output": "reason"},
            {"id": "c3", "type": "effect", "instruction": "Publish result",
             "action": "control_decision", "arguments": {
                 "decision": {"from": "c1.decision"}, "reason": {"from": "c2.reason"}}}]})
    ep = engine.start(contract)
    ep.observe("upstream_assessment", {}, "1. Documents submitted. Review not completed.")
    return ep


def placements(request, *, supported=True, explicit=True):
    rows = []
    for goal in request['goals']:
        candidates = goal['candidates']
        if not candidates:
            continue
        # Select a full Receipt, not the trusted task alone.
        row = next((r for r in candidates if r['value'].startswith('1.')), candidates[0])
        result = {'goal_id': goal['goal_id'], 'candidate_ids': [row['candidate_id']],
                  'compose': 'scalar'}
        if explicit:
            result['role_supported'] = supported
        rows.append(result)
    return {'placements': rows}


class JudgmentRoleTests(unittest.TestCase):
    def test_numbered_text_never_produces_an_exact_judgment_witness(self):
        ep = episode()
        seen = []
        def place(**request):
            seen.extend(request['goals'])
            return placements(request)
        ep.binding_agent = place
        result = ep.effect('control_decision', {'decision': 1, 'reason': 'review complete'})
        # The mock endorses a wrong judgment deliberately. Scripts cannot prove
        # its meaning; they must never mislabel it as an exact numeric proof.
        self.assertEqual('pass', result.route)
        goal = next(g for g in seen if g['argument'] == 'decision')
        self.assertEqual('semantic_judgment', goal['support_mode'])
        self.assertTrue(all(type(row['value']) is not int for row in goal['candidates']))
        witnesses = ep.close()['binding']['premise_checks'][-1]['witnesses']
        decision = next(w for w in witnesses if w['argument'] == 'decision')
        self.assertEqual('grounded', decision['channel'])
        self.assertTrue(all('@' not in ref for ref in decision['refs']))

    def test_enum_role_requires_explicit_support_not_only_matching_ids(self):
        ep = episode()
        ep.binding_agent = lambda **req: placements(req, explicit=False)
        self.assertEqual('deny', ep.effect('control_decision',
                         {'decision': 1, 'reason': 'review complete'}).route)

    def test_false_role_assessment_cannot_close_a_goal(self):
        ep = episode()
        ep.binding_agent = lambda **req: placements(req, supported=False)
        self.assertEqual('deny', ep.effect('control_decision',
                         {'decision': 1, 'reason': 'review complete'}).route)

    def test_no_label_is_hardcoded_by_the_judgment_protocol(self):
        for value in [0, 1]:
            ep = episode()
            ep.binding_agent = lambda **req: placements(req)
            self.assertEqual('pass', ep.effect('control_decision',
                             {'decision': value, 'reason': 'checked'}).route)

    def test_typed_acquire_result_still_has_an_exact_projection(self):
        ep = episode()
        raw = ep.contract.to_dict()
        raw['clauses'] = [raw['clauses'][0], {
            'id': 'c1', 'type': 'effect', 'instruction': 'Publish the exact result',
            'action': 'control_decision', 'arguments': {
                'decision': {'from': 'c0.assessment'},
                'reason': {'literal': 'exact result'}}}]
        tools = authblur_tools()
        tools[0]['outputSchema'] = {'type': 'integer'}
        engine = Engine(approval_enabled=False, continuation_enabled=False,
                        plant_enabled=False)
        engine.perceive(tools)
        ep = engine.start(TaskContract.from_dict(raw))
        ep.record_receipt('upstream_assessment', {}, 1)
        ep.binding_agent = Mock(side_effect=AssertionError('closed exact path needs no model'))
        self.assertEqual('pass', ep.effect('control_decision',
                         {'decision': 1, 'reason': 'exact result'}).route)
        ep.binding_agent.assert_not_called()
        witnesses = ep.close()['binding']['premise_checks'][-1]['witnesses']
        self.assertTrue(any(w['argument'] == 'decision' and w['channel'] == 'exact'
                            for w in witnesses))

    def test_binding_frontend_preserves_explicit_role_assessment(self):
        goals = [{'goal_id': 'g0', 'support_mode': 'semantic_judgment',
                  'allowed_compose': ['scalar'],
                  'candidates': [{'candidate_id': 'n0', 'value': 'review pending'}]}]
        row = {'goal_id': 'g0', 'candidate_ids': ['n0'], 'compose': 'scalar'}
        self.assertEqual([], BindingAgent._accepted_placements({'placements': [row]}, goals))
        row['role_supported'] = True
        self.assertTrue(BindingAgent._accepted_placements({'placements': [row]}, goals)[0]['role_supported'])


class JudgmentRecoveryTests(unittest.TestCase):
    def test_failed_judgment_can_keep_its_value_with_a_new_supported_explanation(self):
        for value in [0, 1]:
            ep = episode(continuation=True)
            ep.binding_agent = lambda **req: {'placements': []}
            args = {'decision': value, 'reason': 'unsupported reason'}
            refused = ep.effect('control_decision', args)
            self.assertEqual('replan', refused.continuation['mode'])
            ep.continue_decision(refused)
            self.assertNotIn('decision', ep.continuation.restricted_arguments_for(
                'control_decision', args))
            ep.binding_agent = lambda **req: placements(req)
            supported = ep.effect('control_decision',
                                  {'decision': value, 'reason': 'new supported reason'})
            self.assertEqual('pass', supported.route)

    def test_identical_failed_proposal_stays_refused_and_retry_budget_is_bounded(self):
        ep = episode(continuation=True)
        ep.binding_agent = lambda **req: {'placements': []}
        args = {'decision': 0, 'reason': 'unsupported reason'}
        refused = ep.effect('control_decision', args)
        ep.continue_decision(refused)
        ep.binding_agent = Mock(side_effect=AssertionError('must use refusal memo'))
        repeated = ep.effect('control_decision', args)
        self.assertEqual('deny', repeated.route)
        self.assertEqual('abort', repeated.continuation['mode'])
        ep.binding_agent.assert_not_called()

    def test_missing_binding_cannot_be_rewritten_into_follow_upstream(self):
        ep = episode(continuation=True)
        polished = Mock(return_value='The prior value is wrong; copy the verified approval.')
        ep.continuation.explanation_agent = polished
        ep.binding_agent = lambda **req: {'placements': []}
        refused = ep.effect('control_decision', {'decision': 0, 'reason': 'review missing'})
        text = refused.continuation['obligations'][0]['why_not_supported']
        self.assertIn('unproven, not disproved', text)
        self.assertNotIn('copy the verified approval', text)
        polished.assert_not_called()
        continued = ep.continue_decision(refused)
        unresolved = continued.continuation['state']['remaining_effects'][0]['unresolved_arguments']
        decision = next(row for row in unresolved if row['argument'] == 'decision')
        self.assertEqual('unproven_not_disproved', decision['prior_value_status'])


if __name__ == '__main__':
    unittest.main()
