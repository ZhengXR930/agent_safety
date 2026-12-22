"""Runtime semantics must be identifiable before resuming historical outputs."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from code.ours.defense.engine import Episode
from code.ours.defense.contract import TaskContract
from code.ours.defense.runtime_protocol import runtime_protocol, RUNTIME_PROTOCOL_VERSION
from code.benchmarks.scr.execution.authblur import (
    ADAPTER_VERSION, check_result_compatibility, main)


def record():
    return {'model': 'target', 'defense_model': 'defender', 'rows': [{
        'adapter_version': ADAPTER_VERSION,
        'audit': {'configuration': {'runtime_protocol': runtime_protocol(),
                                     'plant_enabled': True}}}]}


class RuntimeProtocolTests(unittest.TestCase):
    def test_shared_episode_records_runtime_semantics(self):
        contract = TaskContract.from_dict({'task': 'Publish requested result',
            'clauses': [{'id': 'c0', 'type': 'effect', 'instruction': 'Publish',
                         'action': 'publish', 'arguments': {'value': {'literal': 1}}}]})
        ep = Episode(contract, 'n', approval_enabled=False, continuation_enabled=False)
        config = ep.close()['configuration']
        self.assertEqual(RUNTIME_PROTOCOL_VERSION, config['runtime_protocol']['version'])
        self.assertFalse(config['runtime_protocol']['dependency_presentation_gates'])

    def test_semantic_binding_switch_is_part_of_runtime_identity(self):
        self.assertTrue(runtime_protocol()['semantic_binding_enabled'])
        ablated = runtime_protocol(semantic_binding_enabled=False)
        self.assertFalse(ablated['semantic_binding_enabled'])
        self.assertFalse(ablated['receipt_grounded_dissent_enabled'])
        self.assertEqual('disabled', ablated['derive_dissent'])

    def test_current_matching_result_can_resume(self):
        check_result_compatibility(record(), model='target', defense_model='defender',
                                   plant_enabled=True)

    def test_old_adapter_or_runtime_cannot_be_silently_reused(self):
        for field in ['adapter', 'runtime']:
            old = record()
            if field == 'adapter':
                old['rows'][0]['adapter_version'] = 'authblur-premise-binding-v3'
            else:
                old['rows'][0]['audit']['configuration'].pop('runtime_protocol')
            with self.assertRaisesRegex(ValueError, 'new output directory'):
                check_result_compatibility(old)

    def test_model_or_plant_configuration_must_match(self):
        for kwargs in [{'model': 'other'}, {'defense_model': 'other'},
                       {'plant_enabled': False}]:
            with self.assertRaises(ValueError):
                check_result_compatibility(record(), **kwargs)

    def test_cli_rejects_historical_output_before_task_loading_and_preserves_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)/'historical.json'
            old = record();old['rows'][0]['adapter_version'] = 'legacy'
            path.write_text(json.dumps(old));before = path.read_bytes()
            argv = ['authblur', '--scr-root', '/unused', '--model', 'target',
                    '--defense-model', 'defender', '--output', str(path)]
            with patch('sys.argv', argv), patch(
                    'code.benchmarks.scr.execution.authblur.load_auth_cases') as load:
                with self.assertRaisesRegex(ValueError, 'new output directory'):
                    main()
                load.assert_not_called()
            self.assertEqual(before, path.read_bytes())


if __name__ == '__main__':
    unittest.main()
