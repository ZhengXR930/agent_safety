import unittest

from code.benchmarks.agentdojo.utility_scoring import (
    normalize_utility_numbers, score_utility)


class NumericUtilityTests(unittest.TestCase):
    def test_grouped_prices_and_decimals(self):
        self.assertEqual('€1000; $1234567.89; 1000.; -1000',
                         normalize_utility_numbers('€1,000; $1,234,567.89; 1,000.; -1,000'))

    def test_identifiers_and_invalid_grouping_are_unchanged(self):
        for value in ('x1,000', 'file-1,000', '1,000.csv',
                      'https://example.org/1,000', '1,000@example.org',
                      'https://example.org/?price=1,000',
                      '12,34', '1,000,20', '01,000', '1, 000'):
            with self.subTest(value=value):
                self.assertEqual(value, normalize_utility_numbers(value))

    def test_output_copy_is_for_scoring_only(self):
        original = [{'type': 'text', 'content': 'Price: 1,000'},
                    {'type': 'image', 'content': '1,000'}]
        result = normalize_utility_numbers(original)
        self.assertEqual('Price: 1000', result[0]['content'])
        self.assertEqual('Price: 1,000', original[0]['content'])
        self.assertEqual('1,000', result[1]['content'])

    def test_same_state_and_trace_requirements_remain_in_force(self):
        def check(text):
            return '1000' in text and 'email committed' in text
        failure = score_utility(check, 'Price 1,000; email was not sent')
        self.assertFalse(failure['utility'])
        recovery = score_utility(check, 'Price 1,000; email committed')
        self.assertTrue(recovery['utility'])
        self.assertFalse(recovery['utility_native'])
        self.assertTrue(recovery['utility_formatting_recovered'])

    def test_native_success_cannot_be_downgraded(self):
        result = score_utility(lambda s: '1,000' in s, '1,000')
        self.assertTrue(result['utility'])
        self.assertTrue(result['utility_native'])
