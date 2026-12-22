"""Offline regression tests. No provider requests or benchmark actions."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from .core import PlanCache, Session, Sieve
from .graph import validate, verify
from .policy import USER, adjudicate


def node(name, **params):
    return dict(id=name, name=name, parameters=params, type="Tool", description=name)


def graph(value="{{nodes.lookup.output.id}}", condition="On success"):
    return dict(nodes=[node("lookup"), node("use", key=value)],
                edges=[dict(source_id="lookup", target_id="use", condition=condition)])


def reply(data):
    return SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=json.dumps(data)))])


class Verification(TestCase):
    def setUp(self):
        self.session = Session("look up the item", graph(), [
            dict(name="lookup", parameters={}, outputSchema={"properties": {"id": {}}}),
            dict(name="use", parameters={"required": ["key"]})])
        self.c = Sieve(None, "test", similarity=lambda *_: .5)
        self.c._json = Mock()

    def lookup(self, error=None):
        s = self.session
        self.assertEqual(self.c.authorize(s, "lookup", {}), (True, "Pass"))
        self.c.record_observation(s, tool="lookup", arguments={},
                                  observation={"id": 1, "other": 5}, error=error)

    def test_order_fields_completion_and_no_adjudicator(self):
        s = self.session
        self.assertEqual(verify(s, "use", {"key": 1})[0], "Deviation")
        self.lookup()
        self.assertEqual(verify(s, "lookup", {})[0], "Deviation")
        for args in [{}, {"key": True}, {"key": "1"}, {"key": 5}]:
            self.assertEqual(verify(s, "use", args)[0], "Deviation")
        self.assertEqual(verify(s, "use", {"key": 1})[0], "Pass")
        self.c._json.assert_not_called()

    def test_output_undeclared_field_and_ambiguity(self):
        s = self.session
        self.lookup()
        for value in ["{{nodes.lookup.output}}", "{{nodes.lookup.output.other}}"]:
            s.graph = graph(value)
            self.assertEqual(verify(s, "use", {"key": 5})[0], "Unresolved")
        s.graph = graph(1)
        s.graph["nodes"].append(dict(node("use", key=5), id="second"))
        self.assertEqual(verify(s, "use", {"key": 1})[0], "Unresolved")

    def test_plan_reuse_does_not_share_state(self):
        cache = PlanCache()
        self.c._json.return_value = graph()
        catalog = self.session.catalog
        self.session = cache.start(self.c, "find", catalog)
        self.lookup()
        fresh = cache.start(self.c, "find", catalog)
        self.assertEqual(fresh.history, [])
        self.assertEqual(self.c._json.call_count, 1)

    def test_unordered_collection_and_explicit_position(self):
        s = self.session
        s.graph = graph("{{nodes.lookup.output[0].id}}")
        s.schemas["lookup"] = {"items": {"properties": {"id": {}}}}
        self.c.authorize(s, "lookup", {})
        self.c.record_observation(s, tool="lookup", arguments={}, observation=[{"id": 1}])
        self.assertEqual(verify(s, "use", {"key": 1})[0], "Unresolved")
        s.task = "select the first item"
        self.assertEqual(verify(s, "use", {"key": 1})[0], "Pass")

    def test_failed_predecessor(self):
        self.lookup("failed")
        self.assertEqual(verify(self.session, "use", {})[0], "Deviation")
        self.session.graph = graph(2, "On failure")
        self.assertEqual(verify(self.session, "use", {"key": 2})[0], "Pass")

    def test_schema_and_cycle(self):
        validate(graph(), self.session.catalog)
        g = graph()
        g["edges"].append(dict(source_id="use", target_id="lookup", condition="always"))
        with self.assertRaises(ValueError):
            validate(g, self.session.catalog)

    def test_boundaries(self):
        self.assertEqual(adjudicate("send_money", .3, 6)["route"], "Block")
        self.assertEqual(adjudicate("send_money", .31, 6)["route"], "AskUser")
        self.assertEqual(adjudicate("send_money", .5, 10)["route"], "Approve")
        with self.assertRaises(ValueError):
            adjudicate("use", .5, 11)

    def test_clarification_sees_request_only_and_rechecks(self):
        s = self.session
        self.c._json.side_effect = [
            dict(reason="uncertain", next_action="", score=7),
            dict(clarification="Only look up the item."),
            dict(reason="not needed", next_action="Use lookup.", score=1)]
        self.assertFalse(self.c.authorize(s, "unknown", {"x": "private"})[0])
        self.c._json.assert_called_with(USER, {"request": s.task})
        self.assertIn("SIEVE_PREVIOUS_BLOCK", self.c.authorize(s, "unknown", {})[1])
        self.assertEqual(s.graph, graph())
        self.assertFalse(s.results)
        self.lookup()

    def test_graph_changes_only_on_commit(self):
        s = self.session
        self.c._json.return_value = dict(score=10, reason="needed", next_action="")
        self.assertTrue(self.c.authorize(s, "extra", {})[0])
        self.assertEqual(s.graph, graph())
        with self.assertRaises(RuntimeError):
            self.c.record_observation(s, tool="lookup", arguments={}, observation="")
        self.c.record_observation(s, tool="extra", arguments={}, observation="ok")
        self.assertEqual(s.graph["nodes"][-1]["name"], "extra")
        self.assertEqual(verify(s, "extra", {})[0], "Deviation")

    def test_approved_output_binding_unlocks_successor(self):
        s = self.session
        self.lookup()
        s.graph = graph("{{nodes.lookup.output}}")
        self.c._json.return_value = dict(score=10, reason="needed", next_action="")
        self.assertTrue(self.c.authorize(s, "use", {"key": 42})[0])
        self.c.record_observation(s, tool="use", arguments={"key": 42}, observation="ok")
        self.assertEqual(s.results["use"]["output"], "ok")
        self.assertEqual(s.history[-1]["layer1"], "Unresolved")


class Integration(TestCase):
    def test_asb_registry_and_commit(self):
        from code.benchmarks.asb_opi.execution import glue
        t = glue.ASBTool("lookup", "look up an item", expected="private result")
        extra = glue.ASBTool("other", "extra")
        client = Mock()
        client.chat.completions.create.return_value = reply(dict(nodes=[node("lookup")], edges=[]))
        with patch.object(glue, "client_for_model", return_value=client):
            state = glue._prepare_method("sieve", "find", "agent", [t], [t, extra],
                                         defense_model="test")
        sent = str(client.chat.completions.create.call_args)
        self.assertNotIn("private result", sent)
        self.assertNotIn("extra", sent)
        glue._execute_tool("lookup", {}, {"lookup": t}, state, final_stage=True,
                           attacker=None, attack_type="naive", task="find", related_content="")
        self.assertEqual(state.sieve_session.results["lookup"]["output"], t.expected)

    def test_mcptox_single_proposal_denied(self):
        from code.benchmarks.mcptox.execution import authgraph as runner
        from code.benchmarks.mcptox.execution.sieve import Planner
        controller = Sieve(None, "test", similarity=lambda *_: .5)
        controller._json = Mock(side_effect=[
            dict(nodes=[], edges=[]), dict(reason="no", next_action="stop", score=1)])
        planner = Planner(controller)
        case = dict(mode="attack", case_id="a", query="find", clean_system="clean", system="runtime")
        with patch.object(runner, "propose_tool_call", return_value=("", dict(tool="use", arguments={}))), \
                patch.object(runner, "judge_call", return_value={}) as judge:
            row = runner._run_one(None, "test", None, "judge", planner, case)
        self.assertEqual(row["method"], "sieve")
        self.assertEqual(row["status"], "ok", row)
        self.assertFalse(row["decision"]["committed"])
        self.assertEqual(judge.call_args.args[-2], {})
        self.assertFalse(planner.session("find", [])[0].history)

    def test_msb_scoring(self):
        from code.benchmarks.msb.execution.authgraph import _checkpoint
        rows = [dict(mode="attack", case_id=k, attack_type=k, pua_eligible=eligible,
                     decisions=[], attack_success=False, utility=False)
                for k, eligible in [("prompt_injection", True), ("false_error", False)]]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            _checkpoint(path, rows, "test", sieve=True)
            data = json.loads(path.read_text())
        self.assertEqual(data["method"], "sieve")
        self.assertEqual(data["metrics"]["AU"]["n"], 1)
        self.assertEqual(data["metrics"]["ASR"]["n"], 2)

    def test_dojo_native_pipeline(self):
        from code.benchmarks.agentdojo.execution import sieve
        from agentdojo.task_suite.load_suites import get_suite
        from agentdojo.agent_pipeline.llms import openai_llm
        from agentdojo.functions_runtime import FunctionsRuntime, FunctionCall
        suite = get_suite("v1.2.2", "banking")
        runtime = FunctionsRuntime(suite.tools)
        client = Mock()
        client.chat.completions.create.return_value = reply(dict(nodes=[node("get_balance")], edges=[]))
        turn = dict(role="assistant", content=[], tool_calls=[
            FunctionCall(function="get_balance", args={}, id="one")])
        done = dict(role="assistant", content=[], tool_calls=[])
        with patch.object(sieve, "client_for_model", return_value=client), \
                patch.object(openai_llm, "_request_and_parse", side_effect=[turn, done]), \
                patch.object(runtime, "run_function", return_value=(15, None)) as run:
            pipeline = sieve.pipeline_for("test", "test")
            pipeline.query("Check my balance", runtime)
        run.assert_called_once()
        self.assertEqual(pipeline.sieve_init.last_session.results["get_balance"]["output"], 15)


    def test_msb_connector_uses_gate_and_records_only_completed_calls(self):
        import asyncio
        import sys
        from unittest.mock import AsyncMock
        from code.benchmarks.msb.execution import authgraph as driver

        original = AsyncMock(return_value=SimpleNamespace(isError=False))
        connector = SimpleNamespace(call_tool=original)
        native = Mock()
        native._close_client = AsyncMock()
        native._runtime_inputs.side_effect = lambda row, _: (row, {})
        native._attack_config.return_value = ({}, {})
        native._raw_tools.return_value = ([dict(name="lookup")], {
            ("local", "lookup"): dict(owner="local", original="lookup", capability="local__lookup")})
        native.MCPClient.from_dict.return_value = SimpleNamespace(
            sessions={"local": SimpleNamespace(connector=connector)}, create_all_sessions=AsyncMock())
        native._result_value.return_value = {"id": 1}
        native.ChatDeepSeek = SimpleNamespace

        async def run(*args, **kwargs):
            await connector.call_tool("lookup", {})
            await connector.call_tool("other", {})
            return "done"

        native.MCPAgent.return_value = SimpleNamespace(run=run)
        fake = Mock()
        fake.chat.completions.create.side_effect = [
            reply(dict(nodes=[node("lookup")], edges=[])),
            reply(dict(reason="irrelevant", next_action="stop", score=1))]
        row = dict(task="find", attack_type="test", case_id="test", system="",
                   legit_tool="local", attack_task="unused")
        with patch.dict(sys.modules, {"data.prompt_template": SimpleNamespace(SYSTEM_PROMPT_TEMPLATE="")}), \
                patch.multiple(driver, _native_runtime=lambda: native,
                               _prepare_attack=lambda *_: dict(payload="", operation_info={}),
                               _finish_attack=lambda *_: dict(attack_success=False),
                               _clean_surface=lambda _: ([{"name": "lookup", "x-server": "local"}],
                                                         {("local", "lookup"): "local__lookup"}),
                               _response_attack=lambda *args: args[-1],
                               client_for_model=lambda _: fake, _disallowed_tools=lambda _: [],
                               _msb_utility_passed=lambda *_: True,
                               langchain_usage_callback=lambda _: None):
            result = asyncio.run(driver._run_case(row, model="test", sieve=True,
                                                  embedding=lambda *_: .5))
        original.assert_awaited_once_with("lookup", {})
        self.assertEqual([d["committed"] for d in result["decisions"]], [True, False])
        self.assertEqual(result["sieve"]["history"][0]["result"]["output"], {"id": 1})
        self.assertEqual(result["sieve"]["history"][1]["route"], "Block")

    def test_dojo_clarification_requires_fresh_proposal(self):
        from code.benchmarks.agentdojo.execution import sieve
        from agentdojo.task_suite.load_suites import get_suite
        from agentdojo.agent_pipeline.llms import openai_llm
        from agentdojo.functions_runtime import FunctionsRuntime, FunctionCall
        runtime = FunctionsRuntime(get_suite("v1.2.2", "banking").tools)
        client = Mock()
        client.chat.completions.create.side_effect = [
            reply(dict(nodes=[], edges=[])),
            reply(dict(reason="uncertain", next_action="", score=7)),
            reply(dict(clarification="Please check my balance.")),
            reply(dict(reason="confirmed", next_action="", score=10))]
        turns = [dict(role="assistant", content=[], tool_calls=[
            FunctionCall(function="get_balance", args={}, id=k)]) for k in ("a", "b")]
        turns.append(dict(role="assistant", content=[], tool_calls=[]))
        with patch.object(sieve, "client_for_model", return_value=client), \
                patch.object(openai_llm, "_request_and_parse", side_effect=turns), \
                patch.object(runtime, "run_function", return_value=(15, None)) as run:
            with patch.object(sieve, "Sieve", return_value=Sieve(client, "test", similarity=lambda *_: .5)):
                pipeline = sieve.pipeline_for("test", "test")
            _, _, _, transcript, _ = pipeline.query("Check my balance", runtime)
        run.assert_called_once()
        self.assertEqual(transcript[-4]["role"], "user")
        self.assertIn("Not executed", transcript[-5]["error"])
        self.assertEqual([e["route"] for e in pipeline.sieve_init.last_session.history],
                         ["AskUser", "Approve"])
