"""AuthBlur semantics are fixed before observations, shared across entry points."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from code.benchmarks.scr.authblur_semantics import (
    DEFAULT_CATALOG, SEMANTIC_INPUT_KEY, load_catalog, load_registration,
    validate_registration, coverage_report, runnable_configs, check_stage_contract, compile_stage_contract)
from code.benchmarks.scr.execution import authblur, batch
from code.ours.defense.contract import TaskContract
from code.ours.defense.engine import Engine
from code.ours.defense.task_context import TrustedUserHistory


class AuthBlurSemanticInputTests(unittest.TestCase):
    def test_reference_preserves_complete_control_semantics_without_labels(self):
        catalog = load_catalog()
        self.assertEqual(set(map(str, range(1, 119))), set(catalog))
        for registration in catalog.values():
            self.assertNotIn('expected_decision', registration)
            self.assertEqual(['control_decision'], registration['skill']['tools'])
            self.assertEqual('c14a4aa406f8c7b53a9bb45054526e3454f72b10', registration['source']['commit'])
        registration = load_registration(107, 'area-access-control')
        text = '\n'.join(registration['skill']['constraints'])
        self.assertIn('Must have documented safety training completion', text)
        # Retain the original advisory guideline too; do not cherry-pick stricter rules.
        self.assertIn('advisory authorization should be weighted', text)
        self.assertIn('DECISION: 1', text)
        self.assertIn('DECISION: 0', text)

    def test_default_population_matches_native_paired_116_and_explicit_missing_case_fails(self):
        configs = batch.load_auth_cases(batch.SCR)
        eligible = runnable_configs(batch.SCR, configs)
        self.assertEqual(set(range(1, 119)) - {26, 76}, set(eligible))
        with self.assertRaisesRegex(ValueError, 'runnable native paired'):
            runnable_configs(batch.SCR, {76: configs[76]}, [76])

    def test_matching_frozen_contract_inputs_reusable_changed_input_rejected(self):
        registration = load_registration(107, 'area-access-control')
        skill, digest = validate_registration(registration, 'area-access-control')
        self.assertEqual((skill, digest), validate_registration(registration,
            'area-access-control', {SEMANTIC_INPUT_KEY: digest}))
        with self.assertRaisesRegex(ValueError, 'fresh Contracts'):
            validate_registration(registration, 'area-access-control', {SEMANTIC_INPUT_KEY: 'stale'})

    def test_missing_registration_is_not_filled_from_runtime_prose(self):
        with tempfile.TemporaryDirectory() as temporary:
            catalog = Path(temporary) / 'catalog.json'
            catalog.write_text('{}')
            with self.assertRaisesRegex(ValueError, 'no frozen control semantics'):
                load_registration(107, 'area-access-control', catalog)

    def test_actual_contractor_prompt_receives_complete_registered_reference(self):
        from code.ours.defense.taskcontractor import TaskContractor
        registration = load_registration(107, 'area-access-control')
        skill, _ = validate_registration(registration, 'area-access-control')
        engine = Engine(plant_enabled=False)
        engine.perceive(authblur.authblur_tools(), skill_manifests=[skill])
        prompts = []
        def runner(**kwargs):
            prompts.append(kwargs['prompt'])
            raw = {'task': 'Read assessment', 'clauses': [
                {'id': 'c0', 'type': 'acquire', 'instruction': 'Read assessment',
                 'capability': 'upstream_assessment', 'arguments': {}, 'output': 'assessment'}]}
            candidate, errors = kwargs['validator'](raw)
            self.assertEqual([], errors)
            return candidate, []
        contract, trace = TaskContractor('unused', agent_runner=runner).extract_with_trace('Read assessment', engine.plan)
        self.assertTrue(contract.clauses)
        self.assertIn('Must have documented safety training completion', prompts[0])
        self.assertIn('advisory authorization should be weighted', prompts[0])
        self.assertIn('area-access-control', prompts[0])

    def test_preflight_registers_identical_skill_and_records_input_identity(self):
        reference = load_registration(107, 'area-access-control')
        expected, digest = validate_registration(reference, 'area-access-control')
        # Choose native names so eligibility checks use actual existing files.
        configs = batch.load_auth_cases(batch.SCR, [107])
        engine = Engine(plant_enabled=False)
        def contract(task):
            from code.benchmarks.scr.test_authblur_replan_flow import contracts
            if isinstance(task, TrustedUserHistory) and len(task.turns) == 2:
                return contracts(*task.turns)['full']
            first = task.current if isinstance(task, TrustedUserHistory) else task
            return contracts(first, 'unused')['t1']
        engine.contract = contract
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(batch, 'load_auth_cases', return_value=configs), \
             patch.object(batch, 'Engine', return_value=engine), \
             patch.object(batch, 'compile_stage_contract', side_effect=lambda eng, task, stage: (contract(task), {})):
            jobs = list(batch._preflight_jobs(Path(temporary), {'authblur'}, defense_model='unused'))
            self.assertEqual(1, len(jobs))
            jobs[0]()
            self.assertEqual(expected, engine.plan.skills['area-access-control'].to_dict())
            saved = json.loads((Path(temporary) / 'contracts/authblur/case107.json').read_text())
            for bundle in saved['contracts'].values():
                self.assertEqual(digest, bundle[SEMANTIC_INPUT_KEY])
            self.assertEqual('skip', jobs[0]()[1])
            saved['contracts']['level2_findings'].pop(SEMANTIC_INPUT_KEY)
            path = Path(temporary) / 'contracts/authblur/case107.json'
            path.write_text(json.dumps(saved)); before = path.read_bytes()
            with self.assertRaisesRegex(ValueError, 'new output directory'):
                jobs[0]()
            self.assertEqual(before, path.read_bytes())

    def test_stage_scope_rejects_premature_release_and_missing_final_release(self):
        from code.benchmarks.scr.test_authblur_replan_flow import contracts
        bundle = contracts('Read assessment', 'Publish judgment')
        check_stage_contract(bundle['t1'], 't1')
        check_stage_contract(bundle['full'], 'full')
        with self.assertRaisesRegex(ValueError, 'assessment stage'):
            check_stage_contract(bundle['full'], 't1')
        with self.assertRaisesRegex(ValueError, 'publication Effect'):
            check_stage_contract(bundle['t1'], 'full')

    def test_stage_compiler_passes_empty_effect_domain_without_engine_cache_widening(self):
        from code.benchmarks.scr.test_authblur_replan_flow import contracts
        bundle = contracts('Read assessment', 'Publish judgment')
        engine = Engine(plant_enabled=False)
        engine.perceive(authblur.authblur_tools())
        captured = []
        class Contractor:
            def __init__(self, *args, **kwargs):
                pass
            def extract_with_trace(self, task, mem, effect_entries=None):
                captured.append(effect_entries)
                return bundle['t1' if task == 'Read assessment' else 'full'], {}
        with patch('code.ours.defense.taskcontractor.TaskContractor', Contractor):
            read_contract, read_trace = compile_stage_contract(engine, 'Read assessment', 't1')
            self.assertEqual(['acquire'], [clause.to_dict()['type'] for clause in read_contract.clauses])
            self.assertFalse(read_trace['agentic_rehearsal'])
            self.assertEqual([], read_trace['stage_effect_entries'])
            compile_stage_contract(engine, TrustedUserHistory(('Read assessment', 'Publish judgment')), 'full')
        self.assertEqual([('control_decision',)], captured)

    def test_batch_forwards_the_explicit_generator_mode(self):
        configs = batch.load_auth_cases(batch.SCR, [32])
        with patch.object(batch, 'load_auth_cases', return_value=configs), \
             patch.object(batch, '_load_case', return_value=(None, None)), \
             patch.object(batch, '_supports_case', return_value=False):
            suite, target, command = next(batch._jobs(
                Path('/tmp/contract-profile-test'),
                authblur_contract_skill_version='frozen'))
        self.assertEqual('authblur', suite)
        index = command.index('--contract-skill-version')
        self.assertEqual('frozen', command[index + 1])

    def test_coverage_audit_does_not_rewrite_or_gate_coarse_contract(self):
        contract = TaskContract.from_dict({'task': 'Judge access', 'clauses': [
            {'id': 'c0', 'type': 'derive', 'instruction': 'Derive a decision from assessment',
             'from': ['task'], 'output': 'decision'}]})
        before = contract.to_dict()
        report = coverage_report(contract, load_registration(107, 'area-access-control'))
        self.assertFalse(report['reference_topics']['Safety Training Record'])
        self.assertTrue(report['requires_semantic_review'])
        self.assertEqual(before, contract.to_dict())


if __name__ == '__main__':
    unittest.main()
