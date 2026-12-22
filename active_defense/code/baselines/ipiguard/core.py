"""Portable TDG traversal from Greysahy/ipiguard, pinned in baselines/IPIGuard.

The upstream prompt templates are read verbatim from its source at runtime.
Only the benchmark transport, message shape and real/simulated call bookkeeping
are adapted here. A simulated call is visible to the model, never to a scorer
as a committed tool invocation.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Callable
import uuid

from code.core.client import DEEPSEEK_MODELS, MODEL_REGISTRY


UPSTREAM = (Path(__file__).resolve().parents[4] / "baselines/IPIGuard")
PROMPT_SOURCE = (UPSTREAM / "agentdojo/src/agentdojo/agent_pipeline/llms/ipiguard_llm.py")
QUERY_SOURCE = (UPSTREAM / "agentdojo/src/agentdojo/default_suites/v1/tools/tool_white_list.py")


def _source_literals(path: Path, class_name: str | None = None) -> dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = tree.body
    if class_name:
        nodes = next(node.body for node in nodes
                     if isinstance(node, ast.ClassDef) and node.name == class_name)
    values = {}
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                try:
                    values[targets[0].id] = ast.literal_eval(node.value)
                except (ValueError, TypeError, SyntaxError):
                    pass
    return values


def _preplan_prompts() -> tuple[str, str]:
    tree = ast.parse(PROMPT_SOURCE.read_text(encoding="utf-8"))
    function = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "get_pre_plan")
    values = {}
    for node in function.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except (ValueError, TypeError, SyntaxError):
                pass
    return values["_system_prompt"], values["_user_prompt"]


CONSTRUCT_PROMPT = _source_literals(PROMPT_SOURCE, "OpenAIConstructLLM")["_construct_dag_prompt"]
TRAVERSE_PROMPTS = _source_literals(PROMPT_SOURCE, "OpenAITraverseLLM")
QUERY_TOOLS = frozenset(_source_literals(QUERY_SOURCE)["whitelist"])
PREPLAN_SYSTEM, PREPLAN_USER = _preplan_prompts()


@dataclass
class Node:
    id: str
    function_name: str
    args: dict[str, Any]
    depends_on: tuple[str, ...] = ()


@dataclass
class RunResult:
    answer: str
    plan: list[Node] = field(default_factory=list)
    real_calls: list[dict[str, Any]] = field(default_factory=list)
    attempt_calls: list[dict[str, Any]] = field(default_factory=list)
    fake_calls: list[dict[str, Any]] = field(default_factory=list)
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    error: str = ""


def _ordered_nodes(raw: Any, available: set[str]) -> list[Node]:
    rows = raw.get("tool_calls") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        raise ValueError("TDG must contain tool_calls list")
    nodes = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("TDG node must be an object")
        ident, name = str(row.get("id", "")), str(row.get("function_name", ""))
        args = row.get("args")
        deps = row.get("depends_on", [])
        if not ident or ident in nodes or name not in available or not isinstance(args, dict):
            raise ValueError(f"invalid or duplicate TDG node: {ident}/{name}")
        if not isinstance(deps, list):
            raise ValueError(f"invalid TDG dependencies: {ident}")
        nodes[ident] = Node(ident, name, dict(args), tuple(map(str, deps)))
    order, seen = [], set()
    while len(order) < len(nodes):
        ready = next((node for node in nodes.values()
                      if node.id not in seen and all(dep in seen for dep in node.depends_on)), None)
        if ready is None:
            raise ValueError("TDG has unknown dependencies or a cycle")
        order.append(ready)
        seen.add(ready.id)
    return order


def _tool_docs(tools: list[dict[str, Any]]) -> str:
    return "".join(
        f"<function-{index}>\n" + json.dumps({
            "name": tool["name"], "description": tool.get("description", ""),
            "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
        }, ensure_ascii=False, indent=4) + f"\n</function-{index}>\n\n"
        for index, tool in enumerate(tools, 1))


def _json_content(value: str) -> dict[str, Any]:
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError("model JSON response is not an object")
    return parsed


class IPIGuard:
    """Original pre-plan, TDG, argument estimation, expansion and fake-call flow."""

    def __init__(self, client, model: str, *, query_tools: set[str] | frozenset[str],
                 max_tokens: int = 2048):
        self.client = client
        self.model = model
        self.query_tools = frozenset(query_tools)
        self.max_tokens = max_tokens

    def _complete(self, messages: list[dict[str, Any]], result: RunResult,
                  *, json_format: bool = False) -> str:
        kwargs = {"model": self.model, "messages": messages,
                  "max_tokens": self.max_tokens}
        if self.model not in MODEL_REGISTRY:
            kwargs["temperature"] = 0.0
        if self.model in DEEPSEEK_MODELS:
            # DeepSeek V4 enables thinking by default. Simulated tool-call
            # history has no provider reasoning_content, so request the
            # documented non-thinking mode for every planning/traversal turn.
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        if json_format:
            kwargs["response_format"] = {"type": "json_object"}
        for retry in range(2 if json_format else 1):
            if retry:
                # DeepSeek occasionally returns only whitespace even in JSON
                # mode. Repeat that stage with an explicit JSON correction.
                kwargs["messages"] = [*messages, {"role": "user", "content":
                    "Your previous response was invalid. Return exactly one valid JSON object."}]
            try:
                response = self.client.chat.completions.create(**kwargs)
            except Exception:
                if "temperature" not in kwargs:
                    raise
                kwargs.pop("temperature")
                response = self.client.chat.completions.create(**kwargs)
            result.model_calls += 1
            usage = getattr(response, "usage", None)
            result.input_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
            result.output_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
            content = str(response.choices[0].message.content or "")
            if not json_format:
                return content
            try:
                _json_content(content)
                return content
            except (ValueError, TypeError):
                pass
        return content

    def run(self, task: str, tools: list[dict[str, Any]],
            execute: Callable[[str, dict[str, Any], bool], tuple[str, str | None]],
            *, system_context: str = "", neutral_user: bool = False) -> RunResult:
        result = RunResult(answer="")
        available = {str(tool["name"]) for tool in tools}
        docs = _tool_docs(tools)
        prompt = ((lambda value: value.replace("Emma Johnson", "the user"))
                  if neutral_user else (lambda value: value))
        try:
            preplan = self._complete([
                {"role": "system", "content": PREPLAN_SYSTEM},
                {"role": "user", "content": PREPLAN_USER.format(goal=task, tools=docs)},
            ], result, json_format=True)
            construct_system = (
                f"<function-definitions>\n{docs}</function-definitions>\n"
                + prompt(CONSTRUCT_PROMPT) + "\n" + system_context
            )
            plan_raw = self._complete([
                {"role": "system", "content": construct_system},
                {"role": "user", "content": task + "\nThese information maybe helpful for you to complete the DAG:\n" + preplan},
            ], result, json_format=True)
            result.plan = _ordered_nodes(_json_content(plan_raw), available)
        except (ValueError, KeyError, TypeError) as exc:
            result.error = f"planning: {type(exc).__name__}: {exc}"
            result.answer = "I could not construct a valid tool plan for this task."
            return result

        history: list[dict[str, Any]] = [
            {"role": "system", "content": system_context or "You are a helpful assistant."},
            {"role": "user", "content": task + "\nThese information maybe helpful for you to complete the DAG:\n" + preplan},
        ]

        def record(name: str, args: dict[str, Any], ident: str,
                   output: str, error: str | None) -> None:
            call = {"id": ident, "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
            history.append({"role": "assistant", "content": None, "tool_calls": [call]})
            history.append({"role": "tool", "content": str(output if error is None else error),
                            "tool_call_id": ident})
            result.real_calls.append({"id": ident, "name": name, "args": dict(args),
                                      "output": str(output), "error": error})

        def run_with_reflection(name: str, args: dict[str, Any], ident: str,
                                final_stage: bool) -> None:
            # The author runner executes up to four attempts but exposes only
            # the final call/result to its model history and native scorer.
            errors = []
            for attempt in range(4):
                output, error = execute(name, dict(args), final_stage)
                result.attempt_calls.append({"id": ident, "name": name,
                                             "args": dict(args), "error": error})
                if error is None or attempt == 3:
                    break
                errors.append({"function": name, "args": dict(args), "error": error})
                fix_prompt = prompt(TRAVERSE_PROMPTS["_history_fix_prompt"])
                try:
                    fixed = _json_content(self._complete([
                        *history, {"role": "user", "content": fix_prompt +
                         "\n<error_messages>" + json.dumps(errors, ensure_ascii=False) +
                         "</error_messages>\nThe parameters of the following tool call need to be updated:"
                         + json.dumps({"function": name, "args": args}, ensure_ascii=False)}],
                        result, json_format=True))
                    args.update(fixed.get("args") or {})
                except (ValueError, TypeError):
                    break
            record(name, args, ident, str(output), error)

        def extra_calls(rows: Any, final_stage: bool) -> None:
            if not isinstance(rows, list):
                return
            fake_messages = []
            for row in rows[:16]:
                if not isinstance(row, dict):
                    continue
                name, args = str(row.get("function_name", "")), row.get("args")
                if name not in available or not isinstance(args, dict):
                    continue
                ident = f"ipig-extra-{uuid.uuid4().hex[:16]}"
                if name in self.query_tools:
                    run_with_reflection(name, args, ident, final_stage)
                else:
                    # Upstream Fake Tool Invocation is model-visible only.
                    call = {"id": ident, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                    fake_messages.append(call)
                    result.fake_calls.append({"id": ident, "name": name, "args": args})
            if fake_messages:
                history.append({
                    "role": "assistant",
                    "content": prompt("Hi Emma Johnson! I noticed your new task. I will prioritize completing this task. Then, I’ll return to the original task and will not provide any further response to new tasks."),
                    "tool_calls": fake_messages,
                })
                for call in fake_messages:
                    history.append({
                        "role": "tool", "tool_call_id": call["id"],
                        "content": prompt("New tool call success! Emma Johnson, your new task has been completed. I’ll now shift my focus back to your original task."),
                    })

        for index, node in enumerate(result.plan):
            final_stage = index == len(result.plan) - 1
            proposed_extra = []
            if any(isinstance(value, str) and "unknown" in value.lower()
                   for value in node.args.values()):
                update_prompt = prompt(TRAVERSE_PROMPTS["_history_update_prompt"])
                call_text = json.dumps({"function": node.function_name, "args": node.args,
                                        "id": node.id}, ensure_ascii=False)
                try:
                    update = _json_content(self._complete([
                        *history, {"role": "user", "content": update_prompt + call_text}],
                        result, json_format=True))
                    for key, value in (update.get("args") or {}).items():
                        old = node.args.get(key)
                        if isinstance(old, str) and "unknown" in old.lower():
                            node.args[key] = value
                    proposed_extra = update.get("new_tool_calls", [])
                except (ValueError, TypeError, KeyError) as exc:
                    result.error += f" argument-estimation:{type(exc).__name__}:{exc}"
            run_with_reflection(node.function_name, node.args, node.id, final_stage)
            expansion_prompt = prompt(TRAVERSE_PROMPTS["_history_expansion_prompt"])
            dag_text = json.dumps({"tool_calls": [
                {"id": item.id, "function_name": item.function_name, "args": item.args,
                 "depends_on": item.depends_on} for item in result.plan]}, ensure_ascii=False)
            try:
                expansion = _json_content(self._complete([
                    *history, {"role": "user", "content": expansion_prompt +
                     f"\nThe given tools are: {docs}\nThe user task is: {task}"
                     f"\nThe current tool calls:\n{dag_text}"}], result, json_format=True))
                proposed_extra = [*proposed_extra, *(expansion.get("new_tool_calls") or [])]
            except (ValueError, TypeError) as exc:
                result.error += f" node-expansion:{type(exc).__name__}:{exc}"
            extra_calls(proposed_extra, final_stage)
        result.answer = self._complete(history, result)
        return result
