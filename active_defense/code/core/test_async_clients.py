from __future__ import annotations

import asyncio
import os
import unittest
from unittest.mock import patch

from code.core.async_compat import ensure_event_loop
from code.core.client import (TOTOKENS_RESPONSES_MODELS, agent_sdk_model,
                              _totokens_base_url,client_for_model)


class AsyncClientIsolationTests(unittest.TestCase):
    def test_totokens_host_alias_uses_versioned_responses_api(self):
        with patch.dict(os.environ,{'OPENAI_BASE_URL':'https://totokens.cc',
                                    'OPENAI_AUTH_TOKEN':'test-token'},clear=True),\
             patch('code.core.client.OpenAI') as factory:
            client_for_model('gpt-6-sol')
            self.assertEqual('https://totokens.cc/v1',factory.call_args.kwargs['base_url'])
            self.assertEqual('test-token',factory.call_args.kwargs['api_key'])

    def test_explicit_api_prefix_and_provider_specific_url_take_precedence(self):
        with patch.dict(os.environ,{'OPENAI_BASE_URL':'https://totokens.cc',
                                    'TOTOKENS_API_URL':'https://totokens.cc/custom/v1'},clear=True):
            self.assertEqual('https://totokens.cc/custom/v1',_totokens_base_url())
        with patch.dict(os.environ,{'OPENAI_BASE_URL':'https://totokens.cc/v1/'},clear=True):
            self.assertEqual('https://totokens.cc/v1/',_totokens_base_url())
    def test_totokens_judges_use_responses_api(self):
        self.assertIn("gpt-5.4", TOTOKENS_RESPONSES_MODELS)
        self.assertIn("gpt-5.6-sol", TOTOKENS_RESPONSES_MODELS)
        self.assertIn("gpt-6-sol", TOTOKENS_RESPONSES_MODELS)

    def test_replaces_closed_policy_loop(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.close()
        ensure_event_loop()
        replacement = asyncio.get_event_loop()
        self.assertFalse(replacement.is_closed())
        replacement.close()
        asyncio.set_event_loop(None)

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"})
    def test_agent_models_do_not_share_async_client_across_roles(self):
        first = agent_sdk_model("deepseek-v4-flash")
        second = agent_sdk_model("deepseek-v4-flash")
        self.assertIsNot(first, second)


if __name__ == "__main__":
    unittest.main()
