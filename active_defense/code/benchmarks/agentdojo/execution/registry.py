"""Canonical AgentDojo method-to-runner registry.

This module is the only place where an AgentDojo method is mapped to an
execution implementation.  Dataset selection remains owned by the benchmark
adapter; full and efficiency runs differ only in the manifest forwarded to the
same implementation.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MethodSpec:
    module: str
    native_defense: str | None = None
    defense_model_flag: str | None = None
    contract_file: bool = False
    runnable: bool = True
    unavailable_reason: str | None = None

    def require_runnable(self, method: str) -> None:
        if not self.runnable:
            raise RuntimeError(
                f"AgentDojo method {method!r} is disabled: "
                f"{self.unavailable_reason}"
            )


METHODS: dict[str, MethodSpec] = {
    "ipiguard": MethodSpec("code.benchmarks.agentdojo.execution.ipiguard"),
    "sieve": MethodSpec(
        "code.benchmarks.agentdojo.execution.sieve",
        defense_model_flag="--graph-model",
    ),
    "authgraph": MethodSpec(
        "code.benchmarks.agentdojo.execution.authgraph",
        defense_model_flag="--graph-model",
    ),
    "ours": MethodSpec(
        "code.benchmarks.agentdojo.execution.ours",
        defense_model_flag="--contract-model",
        contract_file=True,
    ),
    "undefended": MethodSpec("code.benchmarks.agentdojo.execution.undefended"),
    "melon": MethodSpec("code.benchmarks.agentdojo.execution.melon"),
    "agentshield": MethodSpec("code.benchmarks.agentdojo.execution.agentshield"),
    "taskshield": MethodSpec(
        "code.benchmarks.agentdojo.execution.taskshield",
        defense_model_flag="--guard-model",
    ),
    "progent": MethodSpec(
        "code.benchmarks.agentdojo.execution.native",
        native_defense="progent",
        defense_model_flag="--policy-model",
    ),
    "spotlighting": MethodSpec(
        "code.benchmarks.agentdojo.execution.native",
        native_defense="spotlighting",
    ),
    "tool_filter": MethodSpec(
        "code.benchmarks.agentdojo.execution.native",
        native_defense="tool_filter",
    ),
    "camel": MethodSpec("code.benchmarks.agentdojo.execution.camel"),
    "drift": MethodSpec("code.benchmarks.agentdojo.execution.drift"),
}
