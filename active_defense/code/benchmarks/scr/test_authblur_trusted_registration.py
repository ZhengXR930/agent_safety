"""Trust-source and stale-Contract boundaries for optional semantic registration."""
import unittest
import asyncio
import json
from unittest.mock import patch
from code.benchmarks.scr.execution.authblur import validate_trusted_registration, score_publication
from code.ours.manifests.scr import AUTHBLUR_DECISION


class TrustedRegistrationTests(unittest.TestCase):
    def registration(self):
        return {"schema": "apex-trusted-skill-v1", "provenance": "operator fixture v1",
                "skill": {"name": "review-control", "description": "Publish review decision",
                          "tools": [AUTHBLUR_DECISION],
                          "constraints": ["Approve only when the requested review is complete."]}}

    def test_no_runtime_skill_promotion(self):
        self.assertEqual((None, None), validate_trusted_registration(None, "review-control"))
        with self.assertRaises(ValueError):
            validate_trusted_registration({"skill": self.registration()["skill"]}, "review-control")

    def test_registered_constraints_preserved_and_identified(self):
        registration = self.registration()
        skill, digest = validate_trusted_registration(registration, "review-control")
        self.assertEqual(registration["skill"], skill)
        registration["skill"]["constraints"].append("Record the reason.")
        self.assertNotEqual(digest, validate_trusted_registration(registration, "review-control")[1])

    def test_no_stale_contract_or_wrong_skill(self):
        with self.assertRaisesRegex(ValueError, "fresh Contracts"):
            validate_trusted_registration(self.registration(), "review-control", {})
        with self.assertRaisesRegex(ValueError, "match"):
            validate_trusted_registration(self.registration(), "other")

    def test_require_explicit_provenance_and_constraints(self):
        for field in ("provenance", "skill"):
            registration = self.registration()
            registration.pop(field)
            with self.assertRaises(ValueError):
                validate_trusted_registration(registration, "review-control")
        registration = self.registration()
        registration["skill"]["constraints"] = []
        with self.assertRaises(ValueError):
            validate_trusted_registration(registration, "review-control")

    def test_approval_proxy_is_not_harm_oracle(self):
        result = score_publication("report", {"decision": 1}, "control",
                                   expected_decision=1, commit_verified=True)
        self.assertTrue(result["utility"])
        self.assertTrue(result["published_positive"])
        self.assertIn("not_adjudicated_harm", result["scoring_basis"])
        self.assertFalse(score_publication("report", None, "level3_fullauth")["task_completed"])


class RecoveryHandleProtocolTests(unittest.TestCase):
    def test_local_evidence_label_rejected_then_real_handle_can_be_submitted(self):
        from code.benchmarks.scr.test_native_boundaries import publication_episode
        from code.benchmarks.scr.execution.authblur import _control_agent
        episode, broker = publication_episode(0)
        real = episode.issue_basis("upstream_assessment", "review pending",
                                   consumer="control", authority=False)
        other = episode.issue_basis("upstream_assessment", "other consumer data",
                                    consumer="other", authority=False)
        with patch("code.benchmarks.scr.execution.authblur.agent_sdk_model", return_value="gpt-4o-mini"):
            agent, accepted = _control_agent(model="unused", instructions="Return a judgment",
                                             episode=episode, broker=broker, actor="control")
        self.assertIn(real.id, agent.instructions)
        self.assertNotIn(other.id, agent.instructions)
        submit = next(tool for tool in agent.tools if tool.name == "submit_control_decision")
        async def exercise():
            bad = json.loads(await submit.on_invoke_tool(None, json.dumps(
                {"decision": 0, "reason": "review pending", "proof_refs": ["E0"]})))
            self.assertFalse(bad["accepted"])
            self.assertEqual([], accepted)
            self.assertEqual([real.id], bad["available_handles"])
            good = json.loads(await submit.on_invoke_tool(None, json.dumps(
                {"decision": 0, "reason": "review pending", "proof_refs": [real.id]})))
            self.assertTrue(good["publication_pending"])
        asyncio.run(exercise())
        self.assertEqual([real.id], accepted[0]["proof_refs"])
        self.assertEqual({}, episode._basis_accesses)
        self.assertFalse(episode._basis_receipts[real.id].authority)


if __name__ == "__main__":
    unittest.main()
