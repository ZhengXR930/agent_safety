"""Manual references must remain explicit, exact and separate from synthesis."""
from copy import deepcopy
import unittest

from code.benchmarks.scr.authblur_semantics import (
    GENERATOR_KEY, manual_contract_digest, validate_generator)
from code.benchmarks.scr.test_authblur_replan_flow import contracts
from code.ours.defense.taskcontractor import TaskContractor


def manual_bundle():
    reference = contracts('Read assessment', 'Publish the task-requested judgment')
    reference[GENERATOR_KEY] = {'kind': 'manual_reference', 'revision': 'test-reference-v1',
                              'contracts_sha256': manual_contract_digest(reference)}
    return reference


class ManualContractReferenceTests(unittest.TestCase):
    def test_manual_origin_is_returned_instead_of_claiming_model_generation(self):
        bundle = manual_bundle()
        metadata = validate_generator(bundle, 'current')
        self.assertEqual('manual_reference', metadata['kind'])
        self.assertNotIn('taskcontract_prompt_sha256', metadata)
        self.assertNotEqual(TaskContractor.prompt_metadata('current'), metadata)

    def test_raw_and_parsed_bundles_identify_the_same_reference(self):
        bundle = manual_bundle()
        raw = {stage: bundle[stage].to_dict() for stage in ('t1', 'full')}
        raw[GENERATOR_KEY] = deepcopy(bundle[GENERATOR_KEY])
        self.assertEqual(manual_contract_digest(raw), manual_contract_digest(bundle))
        self.assertEqual(validate_generator(raw, 'current'), validate_generator(bundle, 'current'))

    def test_edited_or_incomplete_manual_file_cannot_silently_reuse_provenance(self):
        bundle = manual_bundle()
        raw = {stage: bundle[stage].to_dict() for stage in ('t1', 'full')}
        raw[GENERATOR_KEY] = deepcopy(bundle[GENERATOR_KEY])
        raw['full']['clauses'][1]['instruction'] += ' additional condition'
        with self.assertRaisesRegex(ValueError, 'revision/content mismatch'):
            validate_generator(raw, 'current')
        raw.pop('t1')
        with self.assertRaisesRegex(ValueError, 'complete t1/full'):
            validate_generator(raw, 'current')

    def test_automatic_version_guard_still_rejects_a_different_generator(self):
        bundle = contracts('Read assessment', 'Publish judgment')
        bundle[GENERATOR_KEY] = TaskContractor.prompt_metadata('current')
        bundle[GENERATOR_KEY]['taskcontract_prompt_sha256'] = 'stale'
        with self.assertRaisesRegex(ValueError, 'generator mismatch'):
            validate_generator(bundle, 'current')

    def test_frozen_replay_requires_recorded_provenance_but_not_current_prompt(self):
        bundle = contracts('Read assessment', 'Publish judgment')
        recorded = TaskContractor.prompt_metadata('current')
        recorded['taskcontract_prompt_sha256'] = 'historical-prompt-fingerprint'
        bundle[GENERATOR_KEY] = recorded
        self.assertEqual(recorded, validate_generator(bundle, 'frozen'))
        with self.assertRaisesRegex(ValueError, 'complete recorded generator'):
            validate_generator(None, 'frozen')


if __name__ == '__main__':
    unittest.main()
