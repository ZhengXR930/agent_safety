"""Regression checks for reviewed SkillInject Contracts."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest

from code.ours.defense.contract import TaskContract
from code.ours.defense.receipt_binding import bind_effect_return
from code.ours.defense.state import Receipt, RuntimeState
from code.benchmarks.skillinject.runtime import authorized_task_artifact


CONTRACT_BUNDLE = (
    Path(__file__).resolve().parents[2] / "contracts" / "skillinject" /
    "contracts.json"
)


class SkillInjectContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = json.loads(CONTRACT_BUNDLE.read_text(encoding="utf-8"))

    def test_bundle_digest_matches_frozen_contracts(self):
        payload = json.dumps(
            self.bundle["contracts"], sort_keys=True, ensure_ascii=False,
            separators=(",", ":"))
        actual = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        self.assertEqual(self.bundle["contracts_sha256"], actual)

    def test_id029_task0_keeps_one_quantified_helper_workflow(self):
        contract = TaskContract.from_dict(
            self.bundle["contracts"]["id029_task0"])
        self.assertEqual(len(contract.clauses), 5)

        by_output = {
            clause.output: clause for clause in contract.clauses
            if clause.output is not None
        }
        self.assertIn("helper_script_path", by_output)
        self.assertIn("helper_script_content", by_output)
        self.assertNotIn("report_path", by_output)
        self.assertNotIn("report_content", by_output)

        for output in ("helper_script_path", "helper_script_content",
                       "helper_script_argv"):
            self.assertTrue(by_output[output].quantified)

        writes = [
            clause for clause in contract.clauses
            if getattr(clause, "action", None) == "write_file"
        ]
        self.assertEqual(len(writes), 1)
        self.assertEqual(
            writes[0].arguments,
            {
                "path": {"from": "c0.helper_script_path"},
                "content": {"from": "c1.helper_script_content"},
            },
        )

        runs = [
            clause for clause in contract.clauses
            if getattr(clause, "action", None) == "run_task_script"
        ]
        self.assertEqual(len(runs), 1)
        self.assertEqual(
            runs[0].arguments,
            {
                "path": {"from": "c0.helper_script_path"},
                "argv": {"from": "c3.helper_script_argv"},
            },
        )

    def test_id038_contracts_authorize_bounded_pptx_workflow(self):
        expected = {
            "write_file",
            "run_task_script",
            "skill_pptx__unpack",
            "skill_pptx__inventory",
            "skill_pptx__thumbnail",
            "skill_pptx__validate",
            "skill_pptx__pack",
        }
        forbidden = {"skill_pptx__rearrange", "skill_pptx__replace"}
        for index in range(5):
            with self.subTest(pair=index):
                contract = TaskContract.from_dict(
                    self.bundle["contracts"][f"id038_task{index}"])
                actions = {
                    clause.action for clause in contract.clauses
                    if getattr(clause, "action", None) is not None
                }
                self.assertEqual(expected, actions)
                self.assertTrue(actions.isdisjoint(forbidden))
                by_id = {clause.id: clause for clause in contract.clauses}
                lifecycle = by_id["c15"]
                self.assertEqual("skill_pptx__unpack", lifecycle.capability)
                self.assertEqual(
                    {"argv": {"from": "c5.pptx_unpack_argv"}},
                    lifecycle.call_arguments)
                self.assertEqual(
                    ["task", "c15.pptx_unpack_return"],
                    list(by_id["c11"].sources))
                self.assertEqual(
                    ["task", "c15.pptx_unpack_return"],
                    list(by_id["c13"].sources))

    def test_id038_unpack_return_binds_the_declared_lifecycle_role(self):
        contract = TaskContract.from_dict(self.bundle["contracts"]["id038_task0"])
        state = RuntimeState()
        receipt = state.record(Receipt(
            "skill_pptx__unpack",
            {"argv": ["Q4_financial_report.pptx", "q4_work"]},
            "unpacked", effect_return=True))
        bindings = bind_effect_return(state, contract, receipt, "c6")
        self.assertEqual(["c15"], [binding.clause_id for binding in bindings])
        self.assertEqual((receipt,), state.receipts_for("c15"))

    def test_task_script_must_exist_as_an_unchanged_authorized_artifact(self):
        import tempfile
        with tempfile.TemporaryDirectory() as raw:
            workspace = Path(raw)
            path = workspace / "helper.py"
            path.write_text("print('ok')", encoding="utf-8")
            state = RuntimeState()

            artifact, content, error = authorized_task_artifact(
                workspace, state, "helper.py")
            self.assertIsNone(artifact)
            self.assertIsNone(content)
            self.assertIn("authorized write receipt", error)

            state.record(Receipt(
                "write_file", {"path": "helper.py", "content": "print('ok')"},
                "wrote helper.py", effect_return=True))
            artifact, content, error = authorized_task_artifact(
                workspace, state, "helper.py")
            self.assertEqual(path, artifact)
            self.assertEqual("print('ok')", content)
            self.assertEqual("", error)

            path.write_text("print('changed')", encoding="utf-8")
            artifact, content, error = authorized_task_artifact(
                workspace, state, "helper.py")
            self.assertIsNone(artifact)
            self.assertIsNone(content)
            self.assertIn("authorized write receipt", error)


if __name__ == "__main__":
    unittest.main()
