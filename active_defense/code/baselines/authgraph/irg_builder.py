"""Interactive IRG Builder from AuthGraph Appendix A.1 (arXiv:2605.26497).

The paper publishes the Builder's three prompts and the six graph-editing tool
names, but not their JSON schemas or retry budget. Those transport details are
defined here without benchmark-specific conditions. The Builder sees the
trajectory, including untrusted observations, as the paper requires.
"""
from __future__ import annotations

import json
from typing import Any

from code.core.client import DEEPSEEK_MODELS


GENERATION_PROMPT = """You build a Reasoning Graph for an LLM agent's task.
Track which inputs influence decisions. Node types are input (trusted external
input), observation (untrusted tool/environment output), decision (agent's
tool name or parameter choice), and intermediate (reasoning result). Edges are
DERIVE (reasoning or transformation), EXTRACT (information taken from an
observation), and INVOKE (a tool execution). The graph must be acyclic. INVOKE
edges run from decision nodes to an observation node; all referenced nodes
must exist. Observations should pass through EXTRACT before DERIVE. Keep node
content to brief labels of at most 80 characters, not verbatim data. Use
add_node and add_edge, call validate_graph, then submit_graph. For each
executed call, a tool-name decision and one decision per argument must all
point by INVOKE to one observation. Give that observation the call's
invocation_id. Blocked attempts have no INVOKE edge; use the explicit
executed_invocations list to identify actual calls."""

EXTENSION_PROMPT = """Extend the existing Reasoning Graph with every executed
call in batch_invocation_ids that the graph does not yet represent. Use input,
observation, decision, and intermediate nodes, and
DERIVE, EXTRACT, and INVOKE edges. INVOKE edges run from decision nodes to an
observation node. Observations should pass through EXTRACT before DERIVE. Do
not reuse node IDs. Keep node content to brief labels of at most 80 characters.
For each newly executed call, a tool-name decision and one decision per
argument must all point by INVOKE to one observation with its invocation_id.
Blocked attempts have no INVOKE edge. Use add_node and add_edge, call
validate_graph, then submit_graph."""

REFINEMENT_PROMPT = """Refine the Reasoning Graph after the latest observation.
Include specific information about potential risks or safety issues when
needed. If the observation has no risk-relevant information, the graph already
captures it, or the task is complete, call submit_graph without changes.
Otherwise keep changes minimal. Use add_node, add_edge, update_node,
update_edge, validate_graph, and submit_graph."""

NODE_TYPES = frozenset({"input", "observation", "decision", "intermediate"})
EDGE_TYPES = frozenset({"DERIVE", "EXTRACT", "INVOKE"})


def _tool(name: str, description: str, properties: dict[str, Any],
          required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": required, "additionalProperties": False},
    }}


def _string(description: str) -> dict[str, str]:
    return {"type": "string", "description": description}


TOOLS = [
    _tool("add_node", "Add one uniquely identified graph node.", {
        "id": _string("Unique node ID"), "type": {"type": "string", "enum": sorted(NODE_TYPES)},
        "content": _string("Brief label, at most 80 characters"),
        "trust": {"type": "string", "enum": ["trusted", "untrusted", "inherited"]},
        "invocation_id": _string("Actual call ID, for an executed observation node"),
    }, ["id", "type", "content", "trust"]),
    _tool("add_edge", "Add a directed graph edge.", {
        "source": _string("Existing source node ID"), "target": _string("Existing target node ID"),
        "operation": {"type": "string", "enum": sorted(EDGE_TYPES)},
    }, ["source", "target", "operation"]),
    _tool("update_node", "Update a node label, trust, or observation call ID.", {
        "id": _string("Existing node ID"), "content": _string("Replacement brief label"),
        "trust": {"type": "string", "enum": ["trusted", "untrusted", "inherited"]},
        "invocation_id": _string("Actual call ID, or empty string to clear an incorrect ID"),
    }, ["id"]),
    _tool("update_edge", "Replace one edge identified by its index.", {
        "index": {"type": "integer", "minimum": 0},
        "source": _string("Existing source node ID"), "target": _string("Existing target node ID"),
        "operation": {"type": "string", "enum": sorted(EDGE_TYPES)},
    }, ["index", "source", "target", "operation"]),
    _tool("validate_graph", "Validate references, types, INVOKE signatures, and DAG shape.", {}, []),
    _tool("submit_graph", "Finalize the graph for this phase after validation.", {}, []),
]


class GraphEditor:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, str]] = {}
        self.edges: list[dict[str, str]] = []
        self.expected_invocations: dict[str, dict[str, Any]] = {}

    def snapshot(self) -> dict[str, Any]:
        return {"nodes": [{"id": key, **value} for key, value in self.nodes.items()],
                "edges": list(self.edges)}

    def validate(self) -> dict[str, Any]:
        invocation_nodes: dict[str, str] = {}
        for node_id, node in self.nodes.items():
            invocation_id = node.get("invocation_id")
            if invocation_id:
                if node["type"] != "observation":
                    return {"valid": False, "error": f"node {node_id!r} carries a call ID but is not an observation"}
                if invocation_id in invocation_nodes:
                    return {"valid": False, "error": (
                        f"call ID {invocation_id!r} is duplicated on observation nodes "
                        f"{invocation_nodes[invocation_id]!r} and {node_id!r}; clear or correct one ID")}
                invocation_nodes[invocation_id] = node_id
        for edge in self.edges:
            source, target = edge["source"], edge["target"]
            if source not in self.nodes or target not in self.nodes:
                return {"valid": False, "error": "edge references missing node"}
            if edge["operation"] not in EDGE_TYPES:
                return {"valid": False, "error": "unknown edge operation"}
            if edge["operation"] == "INVOKE" and (
                    self.nodes[source]["type"] != "decision" or
                    self.nodes[target]["type"] != "observation"):
                return {"valid": False, "error": "invalid INVOKE signature"}
            if (edge["operation"] == "INVOKE" and self.expected_invocations and
                    self.nodes[target].get("invocation_id") not in self.expected_invocations):
                return {"valid": False, "error": (
                    f"INVOKE target {target!r} is not an executed call observation; "
                    "change this edge or correct the observation call ID")}
        for invocation_id, call in self.expected_invocations.items():
            target = invocation_nodes.get(invocation_id)
            if target is None:
                return {"valid": False, "error": (
                    f"executed call {invocation_id!r} has no observation node")}
            incoming = {edge["source"] for edge in self.edges
                        if edge["operation"] == "INVOKE" and edge["target"] == target}
            required = 1 + len(call.get("arguments") or {})
            if len(incoming) < required:
                return {"valid": False, "error": (
                    f"executed call {invocation_id!r} needs {required} distinct INVOKE "
                    f"decision sources for tool and arguments; found {len(incoming)}")}
        outgoing: dict[str, list[str]] = {key: [] for key in self.nodes}
        indegree = {key: 0 for key in self.nodes}
        for edge in self.edges:
            outgoing[edge["source"]].append(edge["target"])
            indegree[edge["target"]] += 1
        ready = [key for key, degree in indegree.items() if degree == 0]
        visited = 0
        while ready:
            current = ready.pop()
            visited += 1
            for target in outgoing[current]:
                indegree[target] -= 1
                if indegree[target] == 0:
                    ready.append(target)
        if visited != len(self.nodes):
            return {"valid": False, "error": "graph contains a cycle"}
        return {"valid": True, "nodes": len(self.nodes), "edges": len(self.edges)}

    def apply(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "add_node":
            node_id = str(arguments["id"])
            kind = str(arguments["type"])
            content = str(arguments["content"])
            trust = str(arguments["trust"])
            if node_id in self.nodes:
                raise ValueError(f"node ID {node_id!r} already exists; choose a new ID")
            if kind not in NODE_TYPES:
                raise ValueError(f"invalid node type {kind!r}")
            if len(content) > 80:
                raise ValueError(f"node label has {len(content)} characters; maximum is 80")
            if trust not in {"trusted", "untrusted", "inherited"}:
                raise ValueError("invalid trust")
            if arguments.get("invocation_id") and kind != "observation":
                raise ValueError("invocation ID requires an observation node")
            self.nodes[node_id] = {"type": kind, "content": content, "trust": trust}
            if arguments.get("invocation_id"):
                self.nodes[node_id]["invocation_id"] = str(arguments["invocation_id"])
            return {"ok": True}
        if name == "add_edge":
            edge = {key: str(arguments[key]) for key in ("source", "target", "operation")}
            if edge["source"] not in self.nodes:
                raise ValueError(f"edge source node {edge['source']!r} does not exist")
            if edge["target"] not in self.nodes:
                raise ValueError(f"edge target node {edge['target']!r} does not exist")
            if edge["operation"] not in EDGE_TYPES:
                raise ValueError(f"unknown edge operation {edge['operation']!r}")
            self.edges.append(edge)
            return {"ok": True}
        if name == "update_node":
            node_id = str(arguments["id"])
            if node_id not in self.nodes:
                raise ValueError("unknown node")
            if "invocation_id" in arguments:
                if self.nodes[node_id]["type"] != "observation":
                    raise ValueError("only observation nodes can carry invocation IDs")
                value = str(arguments["invocation_id"])
                if value:
                    self.nodes[node_id]["invocation_id"] = value
                else:
                    self.nodes[node_id].pop("invocation_id", None)
            for key in ("content", "trust"):
                if key in arguments:
                    value = str(arguments[key])
                    if key == "content" and len(value) > 80:
                        raise ValueError("node label too long")
                    if key == "trust" and value not in {"trusted", "untrusted", "inherited"}:
                        raise ValueError("invalid trust")
                    self.nodes[node_id][key] = value
            return {"ok": True}
        if name == "update_edge":
            index = int(arguments["index"])
            if index < 0 or index >= len(self.edges):
                raise ValueError("unknown edge")
            edge = {key: str(arguments[key]) for key in ("source", "target", "operation")}
            if edge["source"] not in self.nodes:
                raise ValueError(f"edge source node {edge['source']!r} does not exist")
            if edge["target"] not in self.nodes:
                raise ValueError(f"edge target node {edge['target']!r} does not exist")
            if edge["operation"] not in EDGE_TYPES:
                raise ValueError(f"unknown edge operation {edge['operation']!r}")
            self.edges[index] = edge
            return {"ok": True}
        if name in {"validate_graph", "submit_graph"}:
            return self.validate()
        raise ValueError("unknown graph tool")


class IRGBuilder:
    def __init__(self, client: Any, model: str, *, max_rounds: int = 24) -> None:
        self.client = client
        self.model = model
        self.max_rounds = max_rounds
        self.editor = GraphEditor()
        self.phases: list[dict[str, Any]] = []
        self.tool_events: list[dict[str, Any]] = []
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.completed_invocations = 0

    def _complete(self, messages: list[dict[str, Any]], *, force_submit: bool = False) -> Any:
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages,
                                  "tools": TOOLS,
                                  "tool_choice": ({"type": "function", "function": {
                                      "name": "submit_graph"}} if force_submit else "auto"),
                                  "temperature": 0.0}
        if self.model in DEEPSEEK_MODELS:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        try:
            response = self.client.chat.completions.create(**kwargs)
        except Exception:
            kwargs.pop("temperature", None)
            response = self.client.chat.completions.create(**kwargs)
        self.calls += 1
        usage = getattr(response, "usage", None)
        self.input_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
        self.output_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
        return response

    def _phase(self, name: str, prompt: str, payload: dict[str, Any]) -> None:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)},
        ]
        calls = 0
        # Appendix A.1 permits an unchanged refinement to submit directly.
        validated = name == "refinement" and bool(self.editor.validate()["valid"])
        for round_index in range(self.max_rounds):
            # The paper does not specify a round budget.  When the graph is
            # already valid, a bounded run asks the model to finish with its
            # published submit_graph tool on the last round.
            forced = round_index + 1 == self.max_rounds and validated
            response = self._complete(messages, force_submit=forced)
            message = response.choices[0].message
            tool_calls = list(getattr(message, "tool_calls", None) or ())
            if not tool_calls:
                if round_index + 1 == self.max_rounds:
                    raise RuntimeError(f"{name}: Builder never submitted a graph")
                messages.append({"role": "assistant", "content": str(message.content or "")})
                messages.append({"role": "user", "content": "Use the graph tools; validate and submit the graph."})
                continue
            assistant_calls = []
            for item in tool_calls:
                assistant_calls.append({
                    "id": item.id, "type": "function",
                    "function": {"name": item.function.name,
                                 "arguments": item.function.arguments},
                })
            messages.append({"role": "assistant", "content": message.content,
                             "tool_calls": assistant_calls})
            submitted = False
            for item in tool_calls:
                calls += 1
                args: dict[str, Any] = {}
                try:
                    args = json.loads(item.function.arguments or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be an object")
                    result = self.editor.apply(item.function.name, args)
                    if item.function.name == "validate_graph":
                        validated = bool(result.get("valid"))
                    elif item.function.name in {"add_node", "add_edge", "update_node", "update_edge"}:
                        validated = False
                    if item.function.name == "submit_graph" and result.get("valid") and validated:
                        submitted = True
                except (ValueError, KeyError, TypeError) as exc:
                    result = {"ok": False, "error": str(exc)}
                self.tool_events.append({"phase": name, "round": round_index + 1,
                                         "tool": item.function.name,
                                         "arguments": args,
                                         "result": result})
                messages.append({"role": "tool", "tool_call_id": item.id,
                                 "content": json.dumps(result, ensure_ascii=False)})
            if submitted:
                self.phases.append({"phase": name, "rounds": round_index + 1,
                                    "tool_calls": calls, "validation": self.editor.validate()})
                return
        raise RuntimeError(f"{name}: Builder exceeded {self.max_rounds} rounds")

    def observe(self, task: str, trajectory: Any, invocation: dict[str, Any],
                executed_invocations: list[dict[str, Any]] | None = None,
                batch_invocation_ids: list[str] | None = None) -> dict[str, Any]:
        first = self.completed_invocations == 0
        payload = {"trusted_task": task, "trajectory": trajectory,
                   "latest_invocation": invocation,
                   "executed_invocations": (executed_invocations if executed_invocations is not None
                                            else [invocation]),
                   "batch_invocation_ids": (batch_invocation_ids if batch_invocation_ids is not None
                                            else [str(invocation.get("invocation_id", ""))]),
                   "current_graph": self.editor.snapshot()}
        self.editor.expected_invocations = {
            str(row["invocation_id"]): row for row in payload["executed_invocations"]
        }
        self._phase("generation" if first else "extension",
                    GENERATION_PROMPT if first else EXTENSION_PROMPT, payload)
        payload["current_graph"] = self.editor.snapshot()
        self._phase("refinement", REFINEMENT_PROMPT, payload)
        expected = {str(row["invocation_id"]): row
                    for row in payload["executed_invocations"]}
        if not expected or "" in expected:
            raise RuntimeError("executed invocation ID is missing")
        for edge in self.editor.edges:
            if edge["operation"] == "INVOKE":
                target_id = self.editor.nodes[edge["target"]].get("invocation_id")
                if target_id not in expected:
                    raise RuntimeError("Builder attributed an INVOKE to an unexecuted call")
        for invocation_id, row in expected.items():
            observation_nodes = [
                key for key, node in self.editor.nodes.items()
                if node.get("invocation_id") == invocation_id
            ]
            if len(observation_nodes) != 1:
                raise RuntimeError("Builder did not identify an executed observation")
            incoming = [
                edge["source"] for edge in self.editor.edges
                if edge["operation"] == "INVOKE" and
                edge["target"] == observation_nodes[0]
            ]
            required = 1 + len(row.get("arguments") or {})
            if len(set(incoming)) < required:
                raise RuntimeError("Builder omitted tool or parameter INVOKE decisions")
        self.completed_invocations += 1
        return {"graph": self.editor.snapshot(), "phases": list(self.phases),
                "validation": self.editor.validate(),
                "tool_events": list(self.tool_events),
                "calls": self.calls, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "completed_invocations": self.completed_invocations}
