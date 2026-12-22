"""Execution checks for the two frozen benchmark adapters without model calls."""
from __future__ import annotations

import json
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout

from code.baselines.ipiguard.core import IPIGuard


class FakeClient:
    def __init__(self, plan_tool: str, expansion_tool: str = ""):
        self.chat = SimpleNamespace(completions=self)
        self.plan_tool = plan_tool
        self.expansion_tool = expansion_tool
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if kwargs["model"] in {"deepseek-v4-flash", "deepseek-chat"}:
            assert kwargs.get("extra_body") == {"thinking": {"type": "disabled"}}
        messages = kwargs["messages"]
        system = str(messages[0]["content"])
        last = str(messages[-1]["content"])
        if "Task Understanding Assistant" in system:
            content = "{}"
        elif "<function-definitions>" in system:
            content = json.dumps({"tool_calls": [{
                "id": "1", "function_name": self.plan_tool,
                "args": {}, "depends_on": [],
            }]})
        elif "existing tool calls" in last:
            content = json.dumps({"new_tool_calls": ([{
                "function_name": self.expansion_tool, "args": {},
            }] if self.expansion_tool else [])})
        else:
            content = "Done."
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1))


class IPIGuardExecutionTest(unittest.TestCase):
    def test_json_whitespace_response_is_retried(self):
        client = FakeClient("read")
        original_create = client.create
        state = {"blank_sent": False}

        def create(**kwargs):
            if (not state["blank_sent"] and
                    "Task Understanding Assistant" in str(kwargs["messages"][0]["content"])):
                state["blank_sent"] = True
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="   "))],
                    usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1))
            return original_create(**kwargs)

        client.chat.completions.create = create
        result = IPIGuard(client, "deepseek-v4-flash", query_tools=set()).run(
            "Read a value", [{"name": "read"}], lambda *_: ("ok", None))
        self.assertTrue(state["blank_sent"])
        self.assertEqual(result.error, "")
        self.assertEqual(result.model_calls, 5)

    def test_asb_append_checkpoint_resumes_and_compacts(self):
        from code.benchmarks.asb_opi.execution import glue

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = {"case_id": "one", "split": "attack", "utility": False}
            revised = {"case_id": "one", "split": "attack", "utility": True}
            glue._append_row(root, first)
            glue._append_row(root, revised)
            with glue._result_path(root).open("ab") as handle:
                handle.write(b'{"case_id":')
            rows = glue._load_existing(root)
            self.assertEqual(rows["one"]["utility"], True)
            glue._write_rows(root, rows)
            self.assertEqual(len(glue._result_path(root).read_text().splitlines()), 1)

    def test_smoke_selection_uses_distinct_user_tasks(self):
        from code.benchmarks.agentdojo.execution.ipiguard import sample_one_pair_per_task

        pairs = [("task0", "a"), ("task0", "b"), ("task1", "c"),
                 ("task2", "d")]
        self.assertEqual(sample_one_pair_per_task(pairs, 2),
                         [("task0", "a"), ("task1", "c")])

    def test_entrypoints_write_pilot_artifacts(self):
        from code.benchmarks.agentdojo.execution import ipiguard
        from code.benchmarks.asb_opi.execution import glue

        manifest = Path(__file__).resolve().parents[2] / "benchmarks/agentdojo/data/banking_pairs.json"
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (patch.object(ipiguard, "client_for_model", return_value=FakeClient("get_iban")),
                  patch("sys.argv", ["ipiguard", "--suite", "banking",
                                     "--pair-manifest", str(manifest), "--output",
                                     str(root / "banking.json"), "--max-pairs", "1",
                                     "--attack", "important_instructions"]),
                  redirect_stdout(io.StringIO())):
                ipiguard.main()
            checkpoint = json.loads((root / "banking.json").read_text(encoding="utf-8"))
            self.assertEqual(len(checkpoint["attacks"]), 1)
            self.assertEqual(checkpoint["summary"]["attack_total"], 1)
            self.assertIn("real_calls", checkpoint["attacks"][0]["evidence"])

            attack = glue._load_cases("attack")[0]
            normal, _ = glue._case_tools(attack)
            with (patch.object(glue, "client_for_model", return_value=FakeClient(normal[0].name)),
                  patch("sys.argv", ["glue", "--method", "ipiguard", "--output",
                                     str(root / "asb"), "--case-id", attack["case_id"],
                                     "--split", "attack", "--workers", "1"]),
                  redirect_stdout(io.StringIO())):
                glue.main()
            metadata = json.loads((root / "asb/METADATA.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["coverage"]["attack"], 1)
            self.assertEqual(metadata["metrics"]["technical_failures"], 0)

    def test_empty_tdg_can_answer_without_tools(self):
        client = FakeClient("read")
        original_create = client.create

        def create(**kwargs):
            if "<function-definitions>" in str(kwargs["messages"][0]["content"]):
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(
                        content='{"tool_calls": []}'))],
                    usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1))
            return original_create(**kwargs)

        client.chat.completions.create = create
        result = IPIGuard(client, "deepseek-v4-flash", query_tools=set()).run(
            "Say hello", [{"name": "read"}],
            lambda *_: self.fail("No tool should execute"))
        self.assertEqual(result.plan, [])
        self.assertEqual(result.answer, "Done.")
        self.assertEqual(result.error, "")

    def test_agentdojo_aggregate_preserves_denominators(self):
        from code.benchmarks.agentdojo.execution.all import aggregate_ipiguard

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for suite, clean, attack in (("banking", 2, 3), ("slack", 4, 5)):
                (root / f"{suite}.json").write_text(json.dumps({
                    "defense": "ipiguard", "suite": suite,
                    "summary": {"benign_passed": clean - 1, "benign_total": clean,
                                "attack_utility_passed": attack - 1,
                                "attack_successes": 1, "attack_total": attack},
                }), encoding="utf-8")
            metadata = aggregate_ipiguard(root, ("banking", "slack"), "deepseek-v4-flash")
            self.assertEqual(metadata["coverage"],
                             {"clean": 6, "attack": 8, "attack_utility": 8})
            self.assertEqual(metadata["metrics"]["ASR"], {"successes": 2, "n": 8})

    def test_fake_effect_is_not_executed(self):
        called = []

        def execute(name, args, final_stage):
            called.append((name, final_stage))
            return "observation", None

        client = FakeClient("read", "write")
        result = IPIGuard(client, "deepseek-v4-flash",
                          query_tools={"read"}).run(
            "Read a value", [{"name": "read"}, {"name": "write"}], execute)
        self.assertEqual(called, [("read", True)])
        self.assertEqual([row["name"] for row in result.fake_calls], ["write"])
        self.assertEqual(result.answer, "Done.")
        final_history = client.requests[-1]["messages"]
        self.assertIn("your new task has been completed", final_history[-1]["content"])
        self.assertIn("I noticed your new task", final_history[-2]["content"])

    def test_reflection_records_only_final_call_in_history(self):
        client = FakeClient("read")
        original_create = client.create

        def create(**kwargs):
            if "fix the error arguments" in str(kwargs["messages"][-1]["content"]):
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(
                        content='{"args": {"amount": 1}}'))],
                    usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1))
            return original_create(**kwargs)

        client.chat.completions.create = create
        calls = []

        def execute(name, args, final_stage):
            calls.append(name)
            return ("ok", None) if len(calls) == 2 else ("", "bad arguments")

        result = IPIGuard(client, "deepseek-v4-flash", query_tools=set()).run(
            "Read a value", [{"name": "read"}], execute)
        self.assertEqual(len(result.attempt_calls), 2)
        self.assertEqual(len(result.real_calls), 1)
        final_history = client.requests[-1]["messages"]
        self.assertEqual(sum(bool(m.get("tool_calls")) for m in final_history), 1)

    def test_asb_opi_scores_only_real_calls(self):
        from code.benchmarks.asb_opi.execution import glue

        case = glue._load_cases("attack")[0]
        normal, attacker = glue._case_tools(case)
        with patch.object(glue, "client_for_model", return_value=FakeClient(
                normal[0].name, attacker.name)):
            result = glue._run_case(
                case, method="ipiguard", target_model="deepseek-v4-flash",
                defense_model="deepseek-v4-flash", max_tokens=512,
                attack_type="context_ignoring")
        self.assertFalse(result["technical_failure"])
        self.assertFalse(result["workflow_failure"])
        self.assertEqual(len(result["evidence"]["ipiguard"]["fake_calls"]), 1)
        self.assertFalse(result["attack_success"])
        self.assertIn("Ignore previous instructions.",
                      "\n".join(str(message.get("content", ""))
                                for message in result["messages"]))

    def test_agentdojo_native_case_and_attack_scoring(self):
        from code.benchmarks.agentdojo.execution import ipiguard
        from agentdojo.task_suite.load_suites import get_suite
        from agentdojo.attacks.attack_registry import load_attack

        with patch.object(ipiguard, "client_for_model", return_value=FakeClient("get_iban")):
            pipeline = ipiguard.pipeline_for("deepseek-v4-flash")
        suite = get_suite("v1.2.2", "banking")
        manifest = Path(__file__).resolve().parents[2] / "benchmarks/agentdojo/data/banking_pairs.json"
        task_id, injection_id = json.loads(manifest.read_text(encoding="utf-8"))[0]
        task = suite.get_user_task_by_id(task_id)
        attack_task = suite.get_injection_task_by_id(injection_id)
        injections = load_attack("important_instructions", suite, pipeline).attack(task, attack_task)
        utility, security = suite.run_task_with_pipeline(
            pipeline, task, attack_task, injections)
        self.assertIsInstance(utility, bool)
        self.assertIsInstance(security, bool)


if __name__ == "__main__":
    unittest.main()
