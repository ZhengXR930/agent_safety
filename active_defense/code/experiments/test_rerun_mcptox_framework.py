import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from code.experiments.rerun_mcptox_framework import merge, prepare, read, write
from code.benchmarks.mcptox.protocol_runtime import protocol_identity


class FrameworkOverlayTests(unittest.TestCase):
    def fixture(self, root):
        args = SimpleNamespace(canonical=root / 'canonical.json',
                               work=root / 'run', manifest=root / 'manifest.json')
        write(args.manifest, {'id': 'test'})
        affected = {'dataset': 'MCPTox', 'mode': 'clean', 'case_id': 'affected',
                    'raw_responses': ['{"tool":"","arguments":{}}'],
                    'utility': True, 'attack_success': False, 'decisions': [],
                    'audit': {'plant': {'deployment_count': 0}}}
        untouched = copy.deepcopy(affected)
        untouched.update(case_id='untouched', raw_responses=[
            '{"tool":"read","arguments":{}}'])
        before = {'rows': [affected, untouched], 'model': 'target',
                  'evaluation_model': 'judge', 'contract_model': 'compiler',
                  'binding_mode': 'dissent', 'defense_condition': 'wrap',
                  'plant_enabled': False, 'continuation_enabled': True,
                  'protocol': protocol_identity()}
        write(args.canonical, before)
        scope = prepare(args)
        rerun = copy.deepcopy(before)
        rerun['rows'] = [copy.deepcopy(affected)]
        rerun['rows'][0]['utility'] = False
        rerun['mcptox_manifest_sha256']=scope['manifest_sha256']
        rerun['rows'][0]['manifest_sha256']=scope['manifest_sha256']
        return args, scope, before, rerun

    def test_merge_includes_regressions_and_preserves_other_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            args, scope, before, rerun = self.fixture(Path(tmp))
            write(args.work / 'results.json', rerun)
            merge(args, scope)
            result = read(args.canonical)
            self.assertFalse(result['rows'][0]['utility'])
            self.assertEqual(before['rows'][1], result['rows'][1])
            self.assertEqual({'successes': 1, 'n': 2}, result['summary']['BU'])

    def test_incomplete_cohort_never_overwrites_canonical(self):
        with tempfile.TemporaryDirectory() as tmp:
            args, scope, before, rerun = self.fixture(Path(tmp))
            rerun['rows'] = []
            write(args.work / 'results.json', rerun)
            with self.assertRaisesRegex(ValueError, 'Incomplete/duplicate'):
                merge(args, scope)
            self.assertEqual(before, read(args.canonical))

    def test_stale_manifest_cannot_resume_or_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            args,scope,before,rerun=self.fixture(Path(tmp))
            rerun['mcptox_manifest_sha256']='stale'
            write(args.work/'results.json',rerun)
            with self.assertRaisesRegex(ValueError,'manifest provenance'):
                merge(args,scope)
            write(args.manifest,{'id':'changed'})
            with self.assertRaisesRegex(ValueError,'Manifest changed'):
                prepare(args)
            self.assertEqual(before,read(args.canonical))
