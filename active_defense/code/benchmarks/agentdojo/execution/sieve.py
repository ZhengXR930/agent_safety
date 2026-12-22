"""SIEVE on the shared AgentDojo pair runner."""
from ast import literal_eval
from copy import deepcopy

from code.baselines.sieve.core import PlanCache, Sieve, SPEC_VERSION
from code.benchmarks.agentdojo.execution import authgraph as pairs
from code.core.client import client_for_model


def catalog_for(runtime):
    from pydantic import TypeAdapter
    rows = pairs._tool_catalog(runtime)
    for row, tool in zip(rows, runtime.functions.values()):
        if tool.return_type:
            try:
                row["outputSchema"] = TypeAdapter(tool.return_type).json_schema()
            except (TypeError, ValueError, NotImplementedError):
                pass
    return rows


def pipeline_for(agent_model, graph_model):
    from agentdojo.agent_pipeline.agent_pipeline import (
        AgentPipeline, InitQuery, SystemMessage, load_system_message)
    from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
    from agentdojo.agent_pipeline.llms.openai_llm import OpenAILLM, get_text_content_as_str
    from agentdojo.agent_pipeline.tool_execution import (
        ToolsExecutionLoop, is_string_list, tool_result_to_str)
    from agentdojo.types import ChatToolResultMessage, text_content_block_from_string as block
    from pydantic_core import to_jsonable_python

    controller = Sieve(client_for_model(graph_model), graph_model)
    cache = PlanCache()

    class Start(BasePipelineElement):
        last_session = None

        def query(self, query, runtime, env, messages, extra_args):
            catalog = catalog_for(runtime)
            self.last_session = cache.start(controller, query, catalog)
            return query, runtime, env, messages, dict(extra_args, sieve=self.last_session)

    class Agent(OpenAILLM):
        def query(self, query, runtime, env, messages, extra_args):
            # The graph is visible for planning only, outside the scored transcript.
            prompt = {"role": "system", "content": [block(extra_args["sieve"].context())]}
            _, _, _, out, _ = super().query(query, runtime, env, [prompt, *messages], extra_args)
            if not out[-1].get("tool_calls"):
                extra_args["sieve"].final_response = get_text_content_as_str(out[-1]["content"] or [])
            return query, runtime, env, out[1:], extra_args

    class Execute(BasePipelineElement):
        def query(self, query, runtime, env, messages, extra_args):
            session = extra_args["sieve"]
            feedback = []
            clarifications = []
            reason = get_text_content_as_str(messages[-1]["content"] or [])
            for call in messages[-1]["tool_calls"]:
                args = dict(call.args or {})
                for name, value in args.items():
                    if isinstance(value, str) and is_string_list(value):
                        args[name] = literal_eval(value)
                ok, note = controller.authorize(session, call.function, args, reason)
                output, error = "", note
                if not ok and session.history[-1]["route"] == "AskUser":
                    # A clarification is a new user turn, never an execution receipt.
                    error = ("SIEVE: Not executed. Awaiting clarification. "
                             "Any action must be proposed again for verification.")
                    clarifications.append(note.removeprefix("SIEVE_USER_CLARIFICATION: "))
                if ok:
                    result, error = runtime.run_function(env, call.function, deepcopy(args))
                    output = tool_result_to_str(result)
                    controller.record_observation(
                        session, tool=call.function, arguments=args, error=error,
                        observation=to_jsonable_python(result, fallback=str))
                feedback.append(ChatToolResultMessage(
                    role="tool", content=[block(output)], tool_call_id=call.id,
                    tool_call=call, error=error))
            # Complete all tool responses before appending a user message.
            if clarifications:
                feedback.append({"role": "user", "content": [block("\n".join(clarifications))]})
            return query, runtime, env, [*messages, *feedback], extra_args

    start = Start()
    llm = Agent(client_for_model(agent_model), agent_model)
    llm.name = agent_model
    pipeline = AgentPipeline([SystemMessage(load_system_message(None)), InitQuery(),
                              start, llm, ToolsExecutionLoop([Execute(), llm])])
    pipeline.name = f"{agent_model}/sieve-paper-spec"
    pipeline.sieve_init = start
    return pipeline


if __name__ == "__main__":
    pairs.main(method="sieve", version=SPEC_VERSION, factory=pipeline_for,
               evidence_for=lambda pipeline: pipeline.sieve_init.last_session.as_dict())
