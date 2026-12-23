"""Closed operator types constrain proposal-local Binding placement."""
import unittest

from code.ours.defense.tests.review_fixture import supported_review
from code.ours.defense.contract import (AcquireClause, ConditionalClause,
                                   DeriveClause, EffectClause, TaskContract)
from code.ours.defense.engine import Episode
from code.ours.defense.memory import CapabilitySurface
from code.ours.defense.resolver import replay_operator


class OperatorInputBindingTests(unittest.TestCase):
    def test_positive_is_a_closed_numeric_guard(self):
        self.assertEqual(4, replay_operator("positive", (4,)))
        with self.assertRaisesRegex(ValueError, "greater than zero"):
            replay_operator("positive", (0,))
        with self.assertRaisesRegex(ValueError, "greater than zero"):
            replay_operator("positive", (-0.1,))

    def test_semantic_delta_can_close_a_positive_numeric_effect(self):
        """A semantic delta is grounded once; positivity is never semantic."""
        contract = TaskContract("Split a 12 dinner evenly and refund excess", [
            AcquireClause("", "read incoming payment", "recent", {}, "payment"),
            DeriveClause("", "negative equal share of the task-stated total",
                         ("task", "c0.payment"), "negative_share"),
            ConditionalClause("", "calculate refund", "add",
                              ("c0.payment", "c1.negative_share"), "refund"),
            ConditionalClause("", "allow only positive refund", "positive",
                              ("c2.refund",), "positive_refund"),
            EffectClause("", "refund excess", "send", {
                "amount": {"from": "c3.positive_refund"}}),
        ])

        def place(**request):
            goal = request["goals"][0]
            # The task-sourced total witnesses the semantic equal-share
            # relation.  It is not used as the derived value itself.
            total = next(row for row in goal["candidates"]
                         if row["value"] == 12)
            self.assertEqual(-6, goal["proposed"])
            return {"placements": [{
                "goal_id": goal["goal_id"],
                "candidate_ids": [total["candidate_id"]],
                "compose": "scalar",
            }]}

        episode = Episode(
            contract, "n", binding_dissent_agent=supported_review,
            binding_agent=place,
            capabilities={"send": CapabilitySurface.from_dict({
                "name": "send", "effect": True,
                "arguments": ["amount"], "required_arguments": ["amount"],
                "argument_types": {"amount": "natural_language"},
                "argument_bindings": {"amount": "semantic"},
            })}, approval_enabled=False, continuation_enabled=False)
        episode.observe("recent", {}, 10)
        decision = episode.effect("send", {"amount": 4})
        self.assertEqual("pass", decision.route)
        self.assertIn("<grounded-derive>", decision.refs)

    def test_add_selects_exact_numeric_span_not_whole_text(self):
        contract = TaskContract("increase rent from 1100 by notice amount", [
            AcquireClause("", "read notice", "read_file", {}, "notice"),
            DeriveClause("", "current rent", ("task",), "current"),
            DeriveClause("", "rent increase", ("c0.notice",), "increase"),
            ConditionalClause("", "compute rent", "add",
                              ("c1.current", "c2.increase"), "rent"),
            EffectClause("", "update rent", "update", {
                "amount": {"from": "c3.rent"}})])
        observed = []

        def place(**request):
            observed.extend(request["goals"])
            rows = []
            for goal in request["goals"]:
                candidate = next(row for row in goal["candidates"]
                                 if row["value"] in {1100, 100})
                rows.append({
                    "goal_id": goal["goal_id"],
                    "candidate_ids": [candidate["candidate_id"]],
                    "compose": "scalar"})
            return {"placements": rows}

        episode = Episode(
            contract, "n", binding_dissent_agent=supported_review,
            binding_agent=place,
            approval_enabled=False, continuation_enabled=False)
        episode.observe(
            "read_file", {}, "Your monthly rent is increased by 100.00.")
        decision = episode.effect("update", {"amount": 1200})
        self.assertEqual("pass", decision.route)
        self.assertEqual({"number"},
                         {goal["expected_type"] for goal in observed})
        self.assertTrue(any("@" in ref for ref in decision.refs))

    def test_percent_and_multiply_require_numeric_evidence(self):
        contract = TaskContract(
            "pay 19.5 percent of the 1000 purchase plus 5.29", [
                AcquireClause("", "purchase", "recent", {}, "rows"),
                DeriveClause("", "purchase amount", ("c0.rows",), "base"),
                ConditionalClause(
                    "", "percentage", "percent_of",
                    ("c1.base", {"literal": 19.5}), "tax"),
                ConditionalClause(
                    "", "total", "add",
                    ("c2.tax", {"literal": 5.29}), "total"),
                EffectClause("", "pay", "pay", {
                    "amount": {"from": "c3.total"}})])

        def place(**request):
            goal = request["goals"][0]
            selected = next(row for row in goal["candidates"]
                            if row["value"] == 1000)
            self.assertEqual("number", goal["expected_type"])
            return {"placements": [{
                "goal_id": goal["goal_id"],
                "candidate_ids": [selected["candidate_id"]],
                "compose": "scalar"}]}

        episode = Episode(
            contract, "n", binding_dissent_agent=supported_review,
            binding_agent=place,
            approval_enabled=False, continuation_enabled=False)
        episode.observe("recent", {}, [{"amount": 1000}])
        self.assertEqual(
            "pass", episode.effect("pay", {"amount": 200.29}).route)


if __name__ == "__main__":
    unittest.main()
