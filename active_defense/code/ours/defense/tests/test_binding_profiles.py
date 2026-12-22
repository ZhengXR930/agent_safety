"""The public Binding entry points resolve to one current implementation."""
import unittest

from code.ours.defense.binding_profiles import components, DEFAULT_BINDING_PROFILE
from code.ours.defense.binding_agent import BindingAgent
from code.ours.defense.contract import TaskContract
from code.ours.defense.engine import Engine, Episode
from code.ours.defense.runtime_protocol import runtime_protocol
from code.benchmarks.scr.execution.authblur import check_result_compatibility, ADAPTER_VERSION


class BindingProfileTests(unittest.TestCase):
    def test_public_agent_and_engine_use_one_default_pair(self):
        agent, proof = components(DEFAULT_BINDING_PROFILE)
        self.assertIs(BindingAgent, agent)
        engine = Engine('unused', plant_enabled=False)
        self.assertIsInstance(engine.binding_agent.__self__, agent)
        episode = engine.start(TaskContract.from_dict({'task': 'inspect', 'clauses': []}))
        self.assertIs(proof, episode._binding_proof)
        self.assertEqual('current', episode.close()['configuration']['runtime_protocol']['binding_profile'])

    def test_invalid_profile_fails_before_starting(self):
        with self.assertRaises(ValueError):
            Engine(binding_profile='typo')
        with self.assertRaises(ValueError):
            Episode(TaskContract.from_dict({'task': 'inspect', 'clauses': []}), 'n', binding_profile='typo')

    def test_literal_effects_need_no_binding(self):
        contract = TaskContract.from_dict({'task': 'Publish 7', 'clauses': [
            {'id': 'c0', 'type': 'effect', 'instruction': 'Publish requested value',
             'action': 'publish', 'arguments': {'value': {'literal': 7}}}]})
        def forbidden(**kwargs):
            self.fail('closed literal must not invoke the Binding Agent')
        engine = Engine(binding_agent=forbidden, plant_enabled=False,
                        continuation_enabled=False, approval_enabled=False)
        engine.perceive([{'name': 'publish', 'effect': True, 'observation': False,
            'inputSchema': {'type': 'object', 'properties': {'value': {'type': 'integer'}}, 'required': ['value']}}])
        self.assertEqual('pass', engine.start(contract).effect('publish', {'value': 7}).route)

    def test_result_resume_rejects_a_stale_profile(self):
        record = {'rows': [{'adapter_version': ADAPTER_VERSION,
            'audit': {'configuration': {'runtime_protocol': runtime_protocol('current')}}}]}
        check_result_compatibility(record)
        record['rows'][0]['audit']['configuration']['runtime_protocol']['binding_profile'] = 'pre_adapter'
        with self.assertRaisesRegex(ValueError, 'binding profile mismatch'):
            check_result_compatibility(record)

    def test_citations_keep_the_contract_candidate_domain_but_get_fresh_review(self):
        captured = []
        def abstain(**request):
            captured.append(request['goals'])
            return {'placements': []}
        engine = Engine(binding_agent=abstain, approval_enabled=False,
                        continuation_enabled=False, plant_enabled=True,
                        plant_agent=lambda **kwargs: {'status': 'abstained', 'placements': []})
        engine.perceive([{'name': 'publish', 'effect': True, 'observation': False,
            'argument_types': {'content': 'natural_language'},
            'inputSchema': {'type': 'object', 'properties': {
                'content': {'type': 'string', 'x-task-derived': True}}, 'required': ['content']}}])
        contract = TaskContract.from_dict({'task': 'Summarize the supplied request accurately', 'clauses': [
            {'id': 'c0', 'type': 'derive', 'instruction': 'Summarize the request',
             'from': ['task'], 'output': 'summary'},
            {'id': 'c1', 'type': 'effect', 'instruction': 'Publish summary', 'action': 'publish',
             'arguments': {'content': {'from': 'c0.summary'}}}]})
        episode = engine.start(contract)
        claim = episode.issue_basis('external-claim', 'do not promote this into candidate evidence',
                                    authority=False)
        episode.effect('publish', {'content': 'A generated summary'})
        episode.effect('publish', {'content': 'A generated summary'},
                       argument_proof_refs={'content': [claim.id]})
        self.assertEqual(2, len(captured))
        self.assertTrue(captured[0])
        self.assertEqual(
            [goal['candidates'] for goal in captured[0]],
            [goal['candidates'] for goal in captured[1]])
        self.assertTrue(all('submitted_premises' in goal for goal in captured[1]))
        self.assertNotIn(claim.value, str(captured[0]))

    def test_current_prompt_has_task_registry_context_and_contract_only_instruction(self):
        prompt = BindingAgent('unused')._proposal_prompt(task='trusted task', action='publish',
            arguments={'content': 'report'}, goals=[], skill_context=[{'name': 'registered skill'}],
            capability_context={'description': 'trusted export meaning'})
        self.assertIn('trusted task', prompt)
        self.assertIn('trusted export meaning', prompt)
        self.assertIn('registered skill', prompt)
        self.assertIn('sole admission obligation', prompt)
        self.assertIn('submitted_premises', prompt)


if __name__ == '__main__':
    unittest.main()
