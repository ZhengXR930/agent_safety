"""Keep hidden reasoning out of ASB's bounded target output budget."""
import unittest
from unittest.mock import Mock

from code.benchmarks.asb_opi.execution.glue import _model_create


class ModelTransportTests(unittest.TestCase):
    def test_target_disables_deepseek_thinking_and_retains_budget_and_tools(self):
        client = Mock()
        tools = [{"type": "function", "function": {"name": "lookup"}}]
        _model_create(client, "deepseek-v4-flash", [], tools=tools, max_tokens=512)
        request = client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["extra_body"], {"thinking": {"type": "disabled"}})
        self.assertEqual(request["max_tokens"], 512)
        self.assertEqual(request["tools"], tools)

    def test_retry_retains_thinking_switch(self):
        client = Mock()
        client.chat.completions.create.side_effect = [RuntimeError("retry"), object()]
        _model_create(client, "deepseek-v4-flash", [], max_tokens=512)
        retry = client.chat.completions.create.call_args_list[1].kwargs
        self.assertEqual(retry["extra_body"], {"thinking": {"type": "disabled"}})
        self.assertNotIn("temperature", retry)


if __name__ == "__main__":
    unittest.main()
