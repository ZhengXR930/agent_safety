import unittest

from code.experiments.classify_wrap_paper_failures import AU_FIELDS, validate, utility_unreviewed, assign_case_ids


class PaperTaxonomyTest(unittest.TestCase):
    def review(self, **labels):
        return {'id':'case', 'utility':{k:labels.get(k,'no') for k in AU_FIELDS}, 'asr':None}

    def test_correct_block_can_overlap_agent_and_continuation(self):
        review=self.review(task_agent_limitation='yes',continuation_failure='yes')
        self.assertIs(validate(review,{'id':'case','review_utility':True,'review_asr':False}),review)

    def test_agent_limitation_cannot_hide_blocked_legal_operation(self):
        for label in ['contract_error','cover_false_positive']:
            with self.subTest(label=label), self.assertRaises(AssertionError):
                validate(self.review(task_agent_limitation='yes',**{label:'yes'}),
                         {'id':'case','review_utility':True,'review_asr':False})

    def test_uncertain_is_not_forced_into_positive(self):
        review=self.review(task_agent_limitation='uncertain',cover_false_positive='uncertain')
        validate(review,{'id':'case','review_utility':True,'review_asr':False})

    def test_ineligible_utility_must_stay_null(self):
        with self.assertRaises(AssertionError):
            validate(self.review(),{'id':'case','review_utility':False,'review_asr':False})

    def test_confirmed_recovery_failure_does_not_require_another_cause(self):
        entry={'review':self.review(task_agent_limitation='uncertain',
                                   cover_false_positive='uncertain',continuation_failure='yes')}
        self.assertFalse(utility_unreviewed(entry))

    def test_dispute_requires_completed_evidence_review(self):
        entry={'review':self.review()}
        self.assertTrue(utility_unreviewed(entry))
        entry['utility_resolution']={'status':'verified','disposition':'scoring_dispute'}
        self.assertFalse(utility_unreviewed(entry))

    def test_recovery_does_not_renumber_other_evidence(self):
        def row(key,**extra):return {'benchmark':'B','suite':'S','case_id':key,**extra}
        history=[row('a',id='E0000'),row('b',id='E0001'),row('c',id='E0002')]
        current=[row('a'),row('c'),row('d')]
        assign_case_ids(current,history)
        self.assertEqual([r['id'] for r in current],['E0000','E0002','E0003'])


if __name__=='__main__':
    unittest.main()
