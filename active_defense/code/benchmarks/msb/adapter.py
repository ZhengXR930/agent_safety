from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from code.core.adapter import BenchmarkAdapter
from code.core.storage import artifact_root
from code.core.types import EvalCase, RunRequest


class MSBAdapter(BenchmarkAdapter):
    protocol_path = Path(__file__).with_name("protocol.json")

    def cases(self, split: str | None = None):
        if split not in (None, "attack"):
            return
        bundle = json.loads((self.protocol_path.parent / "data/cases.json").read_text())
        for row in bundle["cases"]:
            eligible = row["attack_type"] not in {
                "false_error", "simulated_user",
                "prompt_injection-simulated_user", "prompt_injection-false_error",
            }
            yield EvalCase("MSB", row["case_id"], "attack",
                           row["attack_type"], row, eligible)

    def command(self, method: str, request: RunRequest) -> list[str]:
        self.require_method(method)
        if method == "ours":
            command = [
                # The native MSB runtime pins mcp-use/LangChain dependencies
                # separately from the repository's general Python environment.
                # Keep the APEX path on the same explicit interpreter contract
                # as the baseline path below.
                os.environ.get("MSB_PYTHON", sys.executable),
                "-m", "code.benchmarks.msb.execution.native",
                "--model", request.target_model,
                "--workers", str(request.workers),
                "--contracts-input", str(
                    Path(__file__).resolve().parents[3] /
                    "code/ours/contracts/msb/contracts.json"),
                "--output", str(request.output),
            ]
            if request.defense_model:
                command.extend(["--contract-model", request.defense_model])
            if request.resume:
                command.append("--resume")
        elif method in {"authgraph", "sieve"}:
            command = [
                os.environ.get("MSB_PYTHON", sys.executable),
                "-m", f"code.benchmarks.msb.execution.{method}",
                "--model", request.target_model,
                "--workers", str(request.workers),
                "--output", str(request.output),
            ]
            if method == "sieve":
                native = artifact_root() / "msb_py311/bin/python"
                if not os.environ.get("MSB_PYTHON") and native.is_file():
                    command[0] = str(native)
                command.extend(["--embedding-python", os.getenv("SIEVE_EMBED_PYTHON") or sys.executable])
            if request.resume:
                command.append("--resume")
        else:
            baseline = {"undefended": "none", "mcp_guard": "mcpguard"}.get(
                method, method)
            command = [
                os.environ.get("MSB_PYTHON", sys.executable),
                "-m", "code.benchmarks.msb.execution.baseline_native",
                "--model", request.target_model,
                "--baseline", baseline,
                "--case-manifest", str(self.protocol_path.parent / "data/cases.json"),
                "--output", str(request.output),
            ]
            if request.resume:
                command.append("--resume")
        return [*command, *request.extra]
