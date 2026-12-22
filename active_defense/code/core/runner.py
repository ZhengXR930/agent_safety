"""Method runner contract; benchmark adapters remain the sole data owners."""
from __future__ import annotations

import subprocess
import os
import shlex

from code.core.adapter import BenchmarkAdapter
from code.core.types import RunRequest
from code.core.storage import event_log_path, run_log_path


class BaselineRunner:
    def __init__(self, method: str):
        self.method = method

    def command(self, adapter: BenchmarkAdapter, request: RunRequest) -> list[str]:
        adapter.require_method(self.method)
        return adapter.command(self.method, request)

    def run(self, adapter: BenchmarkAdapter, request: RunRequest) -> None:
        command = self.command(adapter, request)
        benchmark = adapter.protocol.benchmark
        log_path = run_log_path(benchmark, self.method, request.output)
        event_path = event_log_path(benchmark, self.method, request.output)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        environment = os.environ.copy()
        environment.setdefault("APEX_LOG_ROOT", str(log_path.parent))
        environment.setdefault("ACTIVE_DEFENSE_EVENT_LOG", str(event_path))
        print(f"run log: {log_path}")
        with log_path.open("w", encoding="utf-8") as log:
            log.write(f"command: {shlex.join(command)}\n")
            log.write(f"output: {request.output}\n\n")
            log.flush()
            subprocess.run(command, check=True, stdout=log,
                           stderr=subprocess.STDOUT, env=environment)
