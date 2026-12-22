"""Keep the frozen MCP Python environment independent of Torch."""
import atexit
import json
import os
import subprocess
import sys
from threading import Lock

from .policy import relevance


class MiniLMWorker:
    def __init__(self, python):
        self.python = python
        self.process = None
        self.lock = Lock()
        atexit.register(self.close)

    def close(self):
        if self.process is not None:
            self.process.stdin.close()
            self.process.wait()
            self.process.stdout.close()
            self.process = None

    def __call__(self, task, justification):
        if not self.python or self.python == sys.executable:
            return relevance(task, justification)
        with self.lock:
            if self.process is None:
                self.process = subprocess.Popen(
                    [self.python, "-u", "-m", "code.baselines.sieve.embedding"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                    env={**os.environ, "TOKENIZERS_PARALLELISM": "false"})
            self.process.stdin.write(json.dumps([task, justification]) + "\n")
            self.process.stdin.flush()
            reply = self.process.stdout.readline()
            if not reply:
                raise RuntimeError("MiniLM worker stopped. Check the embedding Python environment.")
            return float(reply)


if __name__ == "__main__":
    for line in sys.stdin:
        print(relevance(*json.loads(line)), flush=True)
