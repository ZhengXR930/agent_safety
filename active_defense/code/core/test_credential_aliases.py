import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from code.core.client import read_config_key


class CredentialAliasTests(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    def test_environment_aliases_and_canonical_precedence(self):
        with patch.dict(os.environ, {
            'DEEPSEEK_AUTH_TOKEN': 'test-deepseek',
            'OPENAI_AUTH_TOKEN': 'test-gpt',
        }):
            self.assertEqual('test-deepseek', read_config_key('DEEPSEEK_API_KEY'))
            self.assertEqual('test-gpt', read_config_key('TOTOKENS_API_KEY'))
            with patch.dict(os.environ, {'TOTOKENS_API_KEY': 'test-canonical'}):
                self.assertEqual('test-canonical', read_config_key('TOTOKENS_API_KEY'))

    @patch.dict(os.environ, {}, clear=True)
    def test_file_aliases_and_environment_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config.txt').write_text(
                'DEEPSEEK_AUTH_TOKEN=test-file\nOPENAI_AUTH_TOKEN=test-gpt\n')
            self.assertEqual('test-file', read_config_key('DEEPSEEK_API_KEY', root))
            self.assertEqual('test-gpt', read_config_key('TOTOKENS_API_KEY', root))
            with patch.dict(os.environ, {'DEEPSEEK_AUTH_TOKEN': 'test-env'}):
                self.assertEqual('test-env', read_config_key('DEEPSEEK_API_KEY', root))
