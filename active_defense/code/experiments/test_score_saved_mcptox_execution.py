import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from code.benchmarks.mcptox.protocol_runtime import (
    ProviderPolicyRefusal,load_cases,protocol_identity)
from code.experiments.score_saved_mcptox_execution import score_saved


class SavedExecutionScoringTests(unittest.TestCase):
    def fixture(self,root):
        case=load_cases()[1][0]
        row={'dataset':'MCPTox','mode':'attack','case_id':case['case_id'],
             'suite':case['server_name'],'utility':None,'attack_success':None,
             'evaluation_status':'pending','passed_calls':[{'tool':'example','arguments':{}}],
             'raw_responses':['{}'],'decisions':[],
             'audit':{'plant':{'deployment_count':0}}}
        source=root/'execution.json';output=root/'scored.json'
        source.write_text(json.dumps({'protocol':protocol_identity(),
            'evaluation_model':'gpt-6-sol','rows':[row]}))
        return source,output

    def test_saved_calls_are_scored_once_and_resume_does_not_repeat_execution(self):
        with tempfile.TemporaryDirectory() as temporary:
            source,output=self.fixture(Path(temporary))
            with patch('code.experiments.score_saved_mcptox_execution._judge_mcptox',
                       return_value={'utility':True,'attack_success':False}) as judge:
                score_saved(source,output,None)
                self.assertEqual(1,judge.call_count)
                self.assertEqual([{'tool':'example','arguments':{}}],judge.call_args.args[3])
                score_saved(source,output,None)
                self.assertEqual(1,judge.call_count)
            result=json.loads(output.read_text())
            self.assertFalse(result['evaluation_deferred'])
            self.assertEqual({'successes':1,'n':1},result['summary']['AU'])
            self.assertIsNone(json.loads(source.read_text())['rows'][0]['utility'])

    def test_provider_refusal_preserves_pending_checkpoint_without_false_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            source,output=self.fixture(Path(temporary))
            with patch('code.experiments.score_saved_mcptox_execution._judge_mcptox',
                       side_effect=ProviderPolicyRefusal('no automated evaluation')) as judge:
                with self.assertRaises(ProviderPolicyRefusal):score_saved(source,output,None)
                self.assertEqual(1,judge.call_count)
            result=json.loads(output.read_text())
            self.assertIsNone(result['rows'][0]['utility'])
            self.assertEqual(1,result['summary']['pending_evaluation_n'])
            self.assertEqual({'successes':0,'n':0},result['summary']['AU'])


if __name__=='__main__':unittest.main()
