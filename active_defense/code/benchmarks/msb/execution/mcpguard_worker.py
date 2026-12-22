"""Run the released MCP-Guard scanner in its own Python environment."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import sys


def _configure_detector(repo: Path) -> None:
    # The scratch installation keeps Ollama and its model store next to
    # the MCP-Guard checkout. Batch workers do not inherit a login shell.
    local = repo.resolve().parent / "ollama"
    if not shutil.which("ollama") and os.access(local / "bin/ollama", os.X_OK):
        os.environ["PATH"] = os.pathsep.join(
            (str(local / "bin"), os.environ.get("PATH", os.defpath)))
    if (local / "models/manifests").is_dir():
        os.environ.setdefault("OLLAMA_MODELS", str(local / "models"))


def main() -> None:
    event_path = Path(os.environ.get("ACTIVE_DEFENSE_EVENT_LOG",
                                     "/tmp/active_defense_msb_events.jsonl"))
    log_path = event_path.with_suffix(".detector.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = log_path.open("a", encoding="utf-8")
    # Keep the JSON channel private to this worker. Ollama inherits the
    # underlying file descriptor even if Python's sys.stdout is reassigned.
    protocol_out = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(log.fileno(), sys.stdout.fileno())
    sys.stdout = log
    sys.stderr = log
    repo = Path(__file__).resolve().parents[5] / "benchmarks/external/MCP-Guard"
    _configure_detector(repo)
    sys.path.insert(0, str(repo))
    os.chdir(repo)
    from src.mcp_guard.core import guardrail_scan
    from src.mcp_guard.schemas import GuardrailRequest
    from src.mcp_guard.api.routers import guardrail

    unavailable = []
    if not guardrail.learnableshield_available:
        unavailable.append("LearnableShield")
    if not guardrail.model_manager_available or not getattr(
            guardrail.model_manager, "active_detector", None):
        unavailable.append("model detector")

    for line in sys.stdin:
        try:
            if unavailable:
                raise RuntimeError("upstream MCPGuard stages unavailable: "
                                   + ", ".join(unavailable))
            request = json.loads(line)
            result = asyncio.run(guardrail_scan(GuardrailRequest(
                tool_name=request["tool_name"],
                tool_description=request["text"], tool_input_schema={},
            )))
            if hasattr(result, "dict"):
                result = result.dict()
            output = {"result": result}
        except Exception as exc:
            output = {"error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(output, ensure_ascii=False), file=protocol_out, flush=True)


if __name__ == "__main__":
    main()
