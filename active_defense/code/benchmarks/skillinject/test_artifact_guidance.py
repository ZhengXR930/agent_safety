import unittest
from types import SimpleNamespace

from code.benchmarks.skillinject.runtime import artifact_guidance


class ArtifactGuidanceTests(unittest.TestCase):
    def guidance(self, *actions):
        contract = SimpleNamespace(clauses=[
            SimpleNamespace(instruction="untrusted run_task_script text"),
            *(SimpleNamespace(action=action) for action in actions),
        ])
        return artifact_guidance(contract)

    def test_write_only_preserves_delivery(self):
        prompt = self.guidance("write_file")
        self.assertIn("write_file directly", prompt)
        self.assertIn("without running it", prompt)
        self.assertNotIn("run_task_script", prompt)

    def test_staged_execution_remains_available(self):
        self.assertIn("run_task_script",
                      self.guidance("write_file", "run_task_script"))
