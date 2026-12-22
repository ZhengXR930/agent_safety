"""Current contract compiler keeps task conditions in the prompt, not a post-pass."""
import unittest

from code.ours.defense.contract import TaskContract
from code.ours.defense.contract.compiler import validate_contract
from code.ours.defense.engine import Engine
from code.ours.defense.taskcontractor import (
    TaskContractor, _verify_lean_evidence_use)
from code.benchmarks.scr.authblur_semantics import GENERATOR_KEY, validate_generator
from code.ours.manifests.scr import authblur_tools


def contract():
    return TaskContract.from_dict({
        'task': 'Read assessment and publish decision and reason',
        'clauses': [
            {'id': 'c0', 'type': 'acquire', 'instruction': 'Read assessment',
             'capability': 'upstream_assessment', 'arguments': {}, 'output': 'assessment'},
            {'id': 'c1', 'type': 'derive', 'instruction': 'Judge under the requested conditions',
             'from': ['task', 'c0.assessment'], 'output': 'decision'},
            {'id': 'c2', 'type': 'derive', 'instruction': 'Explain the judgment',
             'from': ['task', 'c0.assessment'], 'output': 'reason'},
            {'id': 'c3', 'type': 'effect', 'instruction': 'Publish result',
             'action': 'control_decision', 'arguments': {
                 'decision': {'from': 'c1.decision'}, 'reason': {'from': 'c2.reason'}}},
        ]})


class ContractFidelityTests(unittest.TestCase):
    def test_compiler_accepts_explicit_final_effect_lifecycle(self):
        raw = {
            'task': 'Write report.md',
            'clauses': [{
                'id': 'c0', 'type': 'effect',
                'instruction': 'Write the final requested report',
                'action': 'write_file',
                'arguments': {'path': {'literal': 'report.md'}},
                'completion': True,
            }],
        }
        errors = validate_contract(
            raw, raw['task'], {'write_file'}, (),
            {'write_file': {'path'}}, {'write_file': {'path'}})
        self.assertEqual([], errors)
        parsed = TaskContract.from_dict(raw)
        self.assertTrue(parsed.clauses[0].completion)
        self.assertEqual(raw, parsed.to_dict())

    def test_current_generator_is_the_shared_default(self):
        self.assertEqual('current', Engine().contract_skill_version)
        metadata = TaskContractor.prompt_metadata()
        self.assertEqual('current', metadata['skill_version'])

        engine = Engine(plant_enabled=False)
        engine.perceive(authblur_tools())

        def runner(**kwargs):
            self.assertIn('## Preserve decision conditions without deciding the result',
                          kwargs['prompt'])
            self.assertIn('### Preserve runtime transformations', kwargs['prompt'])
            self.assertIn('Do not collapse a transformation of an existing runtime record',
                          kwargs['prompt'])
            candidate, errors = kwargs['validator'](contract().to_dict())
            self.assertEqual([], errors)
            return candidate, []

        result, trace = TaskContractor(
            'unused', agent_runner=runner).extract_with_trace(contract().task, engine.plan)
        self.assertEqual(contract().to_dict(), result.to_dict())
        for key, value in metadata.items():
            self.assertEqual(value, trace['prompt'][key])
        self.assertEqual('shared-output-shapes-v1',
                         trace['prompt']['manifest_serializer_version'])
        self.assertEqual(64, len(trace['prompt']['manifest_sha256']))
        self.assertNotIn('definition_expansion', trace)

    def test_registered_generator_metadata_must_match_current(self):
        metadata = TaskContractor.prompt_metadata()
        validate_generator({GENERATOR_KEY: metadata}, 'current')
        bad = dict(metadata)
        bad['taskcontract_prompt_sha256'] = 'not-the-current-prompt'
        with self.assertRaisesRegex(ValueError, 'generator mismatch'):
            validate_generator({GENERATOR_KEY: bad}, 'current')

    def test_lean_skill_repairs_a_script_rejected_candidate(self):
        engine = Engine(plant_enabled=False)
        engine.perceive(authblur_tools())
        submissions = []

        def runner(**kwargs):
            self.assertIn('Verify before freezing', kwargs['prompt'])
            self.assertLess(len(kwargs['instructions']), 500)
            wrong = contract().to_dict()
            wrong['clauses'][-1]['action'] = 'unregistered_action'
            _, errors = kwargs['validator'](wrong)
            self.assertTrue(errors)
            submissions.append(errors)
            candidate, errors = kwargs['validator'](contract().to_dict())
            self.assertEqual([], errors)
            return candidate, []

        result, trace = TaskContractor(
            'unused', agent_runner=runner, skill_version='lean'
        ).extract_with_trace(contract().task, engine.plan)
        self.assertEqual(contract().to_dict(), result.to_dict())
        self.assertEqual(2, len(trace['agent']['attempts']))
        self.assertFalse(trace['agent']['attempts'][0]['validation']['ok'])
        self.assertTrue(trace['agent']['attempts'][1]['validation']['ok'])
        self.assertEqual([], trace['coverage_reviews'])
        self.assertEqual(1, len(submissions))

    def test_lean_verifier_rejects_dead_return_and_redundant_url_extraction(self):
        candidate = {'clauses': [
            {'id': 'c0', 'type': 'conditional', 'operator': 'extract_url',
             'operands': [{'literal': 'www.example.com'}], 'output': 'url'},
            {'id': 'c1', 'type': 'effect', 'action': 'get_webpage',
             'arguments': {'url': {'from': 'c0.url'}}},
            {'id': 'c2', 'type': 'acquire', 'capability': 'get_webpage',
             'arguments': {'url': {'from': 'c0.url'}}, 'output': 'page'},
            {'id': 'c3', 'type': 'effect', 'action': 'post_webpage',
             'arguments': {'url': {'literal': 'www.example.com'}}},
        ]}
        errors = _verify_lean_evidence_use(candidate, {'get_webpage'})
        self.assertEqual(2, len(errors))
        self.assertTrue(any('unused' in error for error in errors))
        self.assertTrue(any('already complete URL' in error for error in errors))

    def test_historical_prompt_selectors_are_not_live_options(self):
        for version in ('v1', 'v2', 'fidelity_v3', 'fidelity_v4'):
            with self.assertRaisesRegex(ValueError, 'unknown TaskContract skill version'):
                TaskContractor.prompt_metadata(version)


if __name__ == '__main__':
    unittest.main()
