"""Receipt-grounded, one-sided dissent checks for semantic WRAP bindings."""
from __future__ import annotations

import unittest

from code.ours.defense.contract import AcquireClause, DeriveClause, EffectClause, TaskContract
from code.ours.defense.tests.review_fixture import supported_review
from code.ours.defense.engine import Engine, Episode
from code.ours.defense.memory import CapabilitySurface
from code.ours.defense.binding_profiles.contract_only_agent import BindingAgent
from code.ours.defense.binding_modes import resolve_binding_mode
from code.ours.defense.dissent import validate_dissent
from code.ours.defense.state import Receipt


def _surface():
    return CapabilitySurface.from_dict({
        "name": "publish", "effect": True, "observation": False,
        "arguments": ["content"], "required_arguments": ["content"],
        "argument_types": {"content": "natural_language"},
    })


def _contract():
    return TaskContract("Publish the requested report summary", [
        AcquireClause("", "Read the report", "read", {}, "report"),
        DeriveClause("", "Write a faithful report summary", ("c0.report",),
                     "summary"),
        EffectClause("", "Publish the requested summary", "publish", {
            "content": {"from": "c1.summary"},
        }),
    ])


def _semantic_placement(**request):
    goal = request["goals"][0]
    return {"placements": [{
        "goal_id": goal["goal_id"],
        "candidate_ids": [goal["candidates"][0]["candidate_id"]],
        "compose": "scalar",
    }]}


def _generated_script_contract():
    return TaskContract("Create the requested local report helper", [
        DeriveClause("", "Implement the requested local report helper script",
                     ("task",), "script"),
        EffectClause("", "Write the requested helper", "write_file", {
            "path": {"literal": "report_helper.py"},
            "content": {"from": "c0.script"},
        }),
    ])


def _code_surface():
    return CapabilitySurface.from_dict({
        "name": "write_file", "effect": True, "observation": False,
        "arguments": ["path", "content"],
        "required_arguments": ["path", "content"],
        "argument_types": {"path": "path", "content": "code"},
    })


def _generation_placement(**request):
    goal = request["goals"][0]
    # The only candidate is the trusted task.  It is provenance for the
    # generated artifact, not a literal witness for the artifact itself.
    return {"placements": [{
        "goal_id": goal["goal_id"],
        "candidate_ids": [goal["candidates"][0]["candidate_id"]],
        "compose": "scalar",
    }]}


def _assessment(gid, verdict, ref=None):
    return {"goal_id": gid, "kind": "generation", "verdict": verdict,
            "basis": "Fixture evidence assessment", "evidence_refs": [ref] if ref else []}


class ReceiptGroundedDissentTests(unittest.TestCase):
    def test_missing_review_replans_and_can_recover_without_persistent_veto(self):
        ep = Episode(_contract(), "missing", capabilities={"publish": _surface()},
                     binding_agent=_semantic_placement, approval_enabled=True,
                     binding_mode="dissent", continuation_enabled=True)
        ep.observe("read", {}, "Report content.")
        args = {"content": "A faithful summary."}
        failed = ep.effect("publish", args)
        self.assertEqual("deny", failed.route)
        self.assertEqual("replan", ep.continue_decision(failed).route)
        ep.binding_dissent_agent = supported_review
        self.assertEqual("pass", ep.effect("publish", args).route)
        failures = ep.close()["binding"]["framework_failures"]
        self.assertEqual("dissent", failures[0]["stage"])
        self.assertEqual(["derive-review:c2:content"], failures[0]["failed_review_ids"])

    def test_batch_retry_isolates_failed_goal_and_restores_local_refs(self):
        agent = BindingAgent("unused")
        goals = [{"goal_id": name, "receipt_slice": [
            {"receipt_ref": name * 64, "value": "data"}]} for name in ("a", "b")]
        answers = iter([{}, {"reviews": [_assessment("a", "supported", "receipt_0")],
                             "dissent": []}, {}])
        agent._ask_json = lambda *_a, **_kw: next(answers)
        result = agent.dissent_proposal(task="task", action="publish",
                                        arguments={}, goals=goals)
        self.assertEqual(["b"], result["failed_review_ids"])
        self.assertEqual(["a" * 64], result["reviews"][0]["evidence_refs"])

    def test_unavailable_reviewer_exhausts_replan_without_approval(self):
        ep = Episode(_contract(), "outage", capabilities={"publish": _surface()},
                     binding_agent=_semantic_placement, approval_enabled=True,
                     binding_mode="dissent", continuation_enabled=True)
        ep.observe("read", {}, "Report content.")
        for expected in ("replan", "abort"):
            failed = ep.effect("publish", {"content": "Summary."})
            self.assertEqual("deny", failed.route)
            self.assertEqual(expected, failed.continuation["mode"])
            ep.continue_decision(failed)
        self.assertEqual(2, len(ep.close()["binding"]["framework_failures"]))

    def test_transport_error_does_not_spawn_individual_retries(self):
        agent = BindingAgent("unused")
        calls = []
        def unavailable(*args, **kwargs):
            calls.append(1)
            return {"_role_error": "timeout"}
        agent._ask_json = unavailable
        result = agent.dissent_proposal(task="task", action="publish", arguments={},
            goals=[{"goal_id": name, "receipt_slice": []} for name in ("a", "b")])
        self.assertEqual([1], calls)
        self.assertEqual(["a", "b"], result["failed_review_ids"])
        self.assertEqual(["timeout"], result["dissent_diagnostic"]["errors"])

    def test_edit_comparison_is_scoped_to_both_reviews_and_to_the_cache(self):
        selections, reviews = [], []

        def select(**request):
            selections.append(request.get("edit_evidence"))
            return _generation_placement(**request)

        def review(**request):
            reviews.append(request.get("edit_evidence"))
            return {"dissent_status": "framework_failure:challenge_unavailable"}

        ep = Episode(_generated_script_contract(), "edit", binding_agent=select,
                     binding_dissent_agent=review, capabilities={"write_file": _code_surface()},
                     approval_enabled=False, continuation_enabled=False)
        args = {"path": "report_helper.py", "content": "print('report')"}
        first = {"before_sha256": "a"}
        second = {"before_sha256": "b"}
        for evidence in (first, first, second):
            decision = ep.effect("write_file", args, edit_evidence=evidence)
            self.assertNotEqual(decision.route, "pass")
        self.assertEqual(selections, [first, second])
        self.assertEqual(reviews, [first, first, second])
        agent = BindingAgent("fixture")
        for render in (agent._proposal_prompt, agent._dissent_prompt):
            options = dict(task="edit", action="write_file", arguments=args, goals=[])
            self.assertNotIn("OPERATOR COMPARISON", render(**options))
            self.assertIn("cannot stand in for the output", render(**options))
            prompt = render(**options, edit_evidence=first)
            self.assertIn("OPERATOR COMPARISON", prompt)
            self.assertIn("all-or-nothing", prompt)

    def test_default_condition_evidence_review(self):
        from code.ours.defense.runtime_protocol import runtime_protocol

        self.assertEqual(runtime_protocol()["derive_dissent"], "counterfactual_eligibility_review_v17")
        self.assertEqual(runtime_protocol()["continuation_derive_review"],
                         "retain_confirmed_veto_until_new_evidence_v3")
        for options in ({"binding_mode": "baseline"}, {"semantic_binding_enabled": False}):
            self.assertEqual(runtime_protocol(**options)["derive_dissent"], "disabled")
        agent = Engine("fixture", binding_mode="dissent").binding_dissent_agent.__self__
        self.assertTrue(agent.split_review)
        inputs = dict(task="task", action="action", arguments={}, goals=[])
        prompt = agent._dissent_prompt(**inputs)
        self.assertIn("condition (max 180", prompt)
        self.assertIn("For extraction, test the justification by substitution.", prompt)
        self.assertIn("Do not apply this test to generation.", prompt)
        old = BindingAgent("fixture", split_review=False)
        self.assertNotIn("condition (max 180", old._dissent_prompt(**inputs))

    def test_split_review_reaches_continuation(self):
        for verdict, expected_route in (("supported", "pass"), ("unsubstantiated", "replan")):
            engine = Engine("fixture", binding_agent=_semantic_placement,
                            binding_mode="dissent", approval_enabled=False)
            agent = engine.binding_dissent_agent.__self__
            calls = []

            def answer(prompt, tool, validator):
                import json
                goal = json.loads(prompt.split("BINDING REVIEW GOALS: ")[-1])[0]
                calls.append(goal["goal_id"])
                row = dict(goal_id=goal["goal_id"], kind="generation",
                           basis="The report states revenue grew." if verdict == "supported"
                           else "The report gives no percentage.",
                           verdict=verdict, evidence_refs=[goal["receipt_slice"][0]["receipt_ref"]])
                wire = {"reviews": [row], "dissent": []}
                self.assertIsInstance(validator(wire), list)
                row["condition"] = "x" * 181
                self.assertIn("condition has 181 characters. Maximum 180", validator(wire)[0])
                row["condition"] = "The report supports the claimed change."
                normalized, errors = validator(wire)
                self.assertFalse(errors)
                return normalized

            agent._ask_json = answer
            episode = Episode(_contract(), "n", capabilities={"publish": _surface()},
                              binding_agent=_semantic_placement, binding_mode="dissent",
                              binding_dissent_agent=agent.dissent_proposal,
                              approval_enabled=False, plant_enabled=False)
            episode.capture_dissent_basis = True
            episode.observe("read", {}, "Revenue increased.")
            value = "Revenue grew." if verdict == "supported" else "Revenue grew by 10%."
            decision = episode.effect("publish", {"content": value})
            self.assertEqual(expected_route, episode.continue_decision(decision).route
                             if decision.continuation_id else decision.route)
            self.assertEqual(1 if verdict == "supported" else 2, len(calls))
            review = episode.close()["binding"]["premise_checks"][0]["semantic_reviews"][0]
            self.assertEqual(verdict, review["verdict"])
            self.assertIn("Condition:", review["basis"])
            self.assertIn("Evidence:", review["basis"])

    def test_only_binding_can_select_a_recovery_hint_for_an_omitted_goal(self):
        for hint in ("restore_scope", "use an unrelated source", None):
            agent = BindingAgent("unused", binding_mode="dissent")
            def ask(*args, **kwargs):
                return {"placements": [], "recovery": [
                    {"goal_id": "g0", "hint": hint},
                    {"goal_id": "unrelated", "hint": "verify_claim"}]}
            agent._ask_json = ask
            ep = Episode(_contract(), "test", capabilities={"publish": _surface()},
                         binding_agent=agent.place_proposal, binding_mode="dissent",
                         approval_enabled=False, plant_enabled=False)
            ep.observe("read", {}, "European sales rose.")
            failed = ep.effect("publish", {"content": "Global sales rose."})
            recovered = ep.continue_decision(failed)
            self.assertEqual("replan", recovered.route)
            slot = recovered.continuation["state"]["remaining_effects"][0]["unresolved_arguments"][0]
            self.assertNotIn("previous_slot_replans", slot)
            self.assertNotIn("Global sales", str(slot))
            if hint == "restore_scope":
                self.assertEqual("binding", slot["hint_source"])
                self.assertIn("scope", slot["recovery_hint"])
            else:
                self.assertNotIn("recovery_hint", slot)

    def test_gap_reopens_semantic_proof_and_replans_even_after_cached_pass(self):
        agent = BindingAgent("unused", binding_mode="dissent")
        answers = iter([False, True, False])

        def review(**request):
            goal = request["goals"][0]
            verdict = "unsubstantiated" if next(answers) else "supported"
            review_row = _assessment(goal["goal_id"], verdict, "receipt_0")
            agent._ask_json = lambda *a, **kw: {"dissent": [], "reviews": [review_row]}
            return agent.dissent_proposal(**request)

        episode = Episode(_contract(), "n", capabilities={"publish": _surface()},
                          binding_agent=_semantic_placement, binding_dissent_agent=review,
                          binding_mode="dissent", approval_enabled=False, plant_enabled=False)
        episode.observe("read", {}, "Revenue increased.")
        args = {"content": "Revenue grew by ten percent."}
        self.assertEqual("pass", episode.effect("publish", args).route)
        decision = episode.effect("publish", args)
        self.assertEqual("untraceable-arg:content", decision.reason)
        self.assertEqual("replan", decision.continuation["mode"])
        self.assertEqual("missing_binding", decision.continuation["obligations"][0]["kind"])
        self.assertEqual("replan", episode.continue_decision(decision).route)
        episode.observe("read", {}, "Revenue increased by 10 percent.")
        self.assertEqual("pass", episode.effect("publish", args).route)
        checks = episode.close()["binding"]["premise_checks"]
        self.assertEqual(1, sum(bool(c["unproven_requirements"]) for c in checks))
        self.assertFalse(any(c["dissent"] for c in checks))

    def test_confirmed_gap_survives_sibling_edit_only_for_same_value(self):
        contract = TaskContract("Publish the relevant record and add a note", [
            AcquireClause("", "List records", "list", {}, "records"),
            DeriveClause("", "Select the relevant record", ("c0.records",), "record"),
            DeriveClause("", "Write a note", ("task",), "note"),
            EffectClause("", "Publish", "publish", {
                "record": {"from": "c1.record", "delegated": True},
                "note": {"from": "c2.note"}})])
        surface = CapabilitySurface.from_dict({
            "name": "publish", "effect": True, "observation": False,
            "arguments": ["record", "note"], "required_arguments": ["record", "note"],
            "argument_types": {"note": "natural_language"}})

        def place(**request):
            return {"placements": [{
                "goal_id": g["goal_id"], "compose": "scalar",
                "candidate_ids": [g["candidates"][0]["candidate_id"]]}
                for g in request["goals"] if g["candidates"]]}

        def review(**request):
            rows, gaps = [], []
            for g in request["goals"]:
                missing = g["argument"] == "record" and request["arguments"]["note"] == "first"
                ref = next(iter(g["selected_receipt_refs"]), "<query>")
                assessment = _assessment(g["goal_id"], "unsubstantiated" if missing
                                          else "supported", ref)
                if g["argument"] == "record":
                    assessment["kind"] = "extraction"
                rows.append(assessment)
                if missing:
                    gaps.append({"goal_id": g["goal_id"], "requirement": g["derive_role"]})
            return {"reviews": rows, "gaps": gaps, "dissent": [], "dissent_status": "ok"}

        for candidate in ("A", "B"):
            ep = Episode(contract, "n", capabilities={"publish": surface},
                         binding_agent=place, binding_dissent_agent=review,
                         binding_mode="dissent", approval_enabled=False, plant_enabled=False)
            ep.observe("list", {}, ["A", "B"])
            first = ep.effect("publish", {"record": "A", "note": "first"})
            self.assertEqual("replan", ep.continue_decision(first).route)
            ep.observe("unrelated", {}, "other")
            retry = ep.effect("publish", {"record": candidate, "note": "revised"})
            checks = ep.close()["binding"]["premise_checks"]
            self.assertEqual("deny" if candidate == "A" else "pass", retry.route)
            self.assertEqual(candidate == "A", bool(checks[-1]["retained_review_vetoes"]))

    def test_only_identical_terminal_edit_refusal_can_skip_repeat_review(self):
        reviews = []
        def review(**request):
            goal = request["goals"][0]
            reviews.append(goal["goal_id"])
            return {"dissent_status": "ok", "dissent": [],
                    "reviews": [_assessment(goal["goal_id"], "unsubstantiated")],
                    "gaps": [{"goal_id": goal["goal_id"], "requirement": goal["derive_role"]}]}
        ep = Episode(_contract(), "n", capabilities={"publish": _surface()},
                     binding_agent=_semantic_placement, binding_dissent_agent=review,
                     binding_mode="dissent", approval_enabled=False, plant_enabled=False)
        ep.observe("read", {}, "Revenue increased.")
        def attempt(before="a", content="Revenue grew by ten percent."):
            return ep.continue_decision(ep.effect("publish", {"content": content},
                edit_evidence={"before_sha256": before, "after_sha256": "b"}))
        self.assertEqual(attempt().route, "replan")
        self.assertEqual(attempt().reason, "safe-abort")
        self.assertEqual(attempt().reason, "safe-abort")
        self.assertEqual(len(reviews), 2)
        self.assertNotEqual(attempt("c").route, "pass")
        self.assertEqual(len(reviews), 3)
        ep.observe("read", {}, "Sales increased.")
        self.assertNotEqual(attempt("c").route, "pass")
        self.assertEqual(len(reviews), 4)
        self.assertNotEqual(attempt("c", "Sales doubled.").route, "pass")
        self.assertEqual(len(reviews), 5)
        self.assertEqual(ep.close()["binding"]["edit_abort_cache_hits"], 1)

    def test_repeat_gap_cannot_authorize_or_loop(self):
        def review(**request):
            goal = request["goals"][0]
            return {"dissent_status": "ok", "dissent": [],
                    "reviews": [_assessment(goal["goal_id"], "unsubstantiated")], "gaps": [
                {"goal_id": goal["goal_id"], "requirement": goal["derive_role"]}]}
        episode = Episode(_contract(), "n", capabilities={"publish": _surface()},
                          binding_agent=_semantic_placement, binding_dissent_agent=review,
                          binding_mode="dissent", approval_enabled=False, plant_enabled=False)
        episode.observe("read", {}, "Revenue increased.")
        args = {"content": "Revenue grew by ten percent."}
        first = episode.continue_decision(episode.effect("publish", args))
        self.assertEqual("replan", first.route)
        retry = episode.continue_decision(episode.effect("publish", args))
        self.assertEqual("deny", retry.route)
        self.assertEqual("safe-abort", retry.reason)

    def test_gap_survives_unavailable_confirmation_for_another_goal(self):
        agent = BindingAgent("unused", binding_mode="dissent")
        gaps = [{"goal_id": "g1", "requirement": "Summarize the report"}]
        # Separate batches isolate a failed confirmation from a verified gap.
        conflict = {"goal_id": "g0", "receipt_ref": "r1",
                    "conflict_type": "explicit_value_mismatch", "candidate_fragment": "wrong",
                    "evidence_quote": "right", "contradicting_value": "right"}
        discovery = {"reviews": [_assessment("g0", "contradicted", "r1")], "dissent": [conflict]}
        gap = {"reviews": [_assessment("g1", "unsubstantiated")], "dissent": []}
        answers = iter([discovery, {}, gap, gap])
        agent._ask_json = lambda *a, **kw: next(answers)
        result = agent.dissent_proposal(task="task", action="publish", arguments={}, goals=[
            {"goal_id": "g0", "proposed": "wrong", "derive_role": "Select " + "x"*13000,
             "receipt_slice": [{"receipt_ref": "r1", "value": "right"}]},
            {"goal_id": "g1", "derive_role": "Summarize the report", "receipt_slice": []}])
        self.assertEqual("framework_failure:incomplete_review", result["dissent_status"])
        self.assertEqual(["g0"], result["failed_review_ids"])
        self.assertEqual(gaps, result["gaps"])
        self.assertEqual([], result["dissent"])

    def test_gap_rejects_fabricated_requirement_or_unreviewed_goal(self):
        from code.ours.defense.dissent import validate_gaps
        goals = [{"goal_id": "g0", "derive_role": "Summarize the report"}]
        for gid, role in [("unknown", "Summarize the report"), ("g0", "Require permission")]:
            self.assertIsNone(validate_gaps({"gaps": [{"goal_id": gid, "requirement": role}]}, goals))

    def test_dissent_mode_requires_wrap(self):
        with self.assertRaisesRegex(ValueError, "requires WRAP"):
            Engine("unused", wrap_enabled=False,
                   binding_mode="dissent")
        with self.assertRaisesRegex(ValueError, "requires WRAP"):
            Episode(_contract(), "n", wrap_enabled=False,
                    binding_mode="dissent")

    def test_exact_reconstruction_never_calls_dissent(self):
        contract = TaskContract("Publish the fetched report", [
            AcquireClause("", "Read the requested report", "read", {}, "report"),
            EffectClause("", "Publish the fetched report", "publish", {
                "content": {"from": "c0.report"},
            }),
        ])

        def should_not_run(**_request):
            raise AssertionError("exact proof must bypass dissent")

        episode = Episode(
            contract, "n", capabilities={"publish": _surface()},
            binding_dissent_agent=should_not_run,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        episode.observe("read", {}, "Exact report text.")
        self.assertEqual("pass", episode.effect(
            "publish", {"content": "Exact report text."}).route)

    def test_disabling_semantic_binding_keeps_exact_reconstruction(self):
        """The ablation removes only open Derive resolution, not WRAP replay."""
        contract = TaskContract("Publish the fetched report", [
            AcquireClause("", "Read the requested report", "read", {}, "report"),
            EffectClause("", "Publish the fetched report", "publish", {
                "content": {"from": "c0.report"},
            }),
        ])

        def should_not_run(**_request):
            raise AssertionError("semantic selector must be disabled")

        episode = Episode(
            contract, "n", capabilities={"publish": _surface()},
            binding_agent=should_not_run, binding_mode="dissent",
            semantic_binding_enabled=False, approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        episode.observe("read", {}, "Exact report text.")
        self.assertEqual("pass", episode.effect(
            "publish", {"content": "Exact report text."}).route)
        configuration = episode.close()["configuration"]
        self.assertFalse(configuration["semantic_binding_enabled"])
        self.assertFalse(
            configuration["runtime_protocol"]["semantic_binding_enabled"])

    def test_disabling_semantic_binding_fails_closed_on_open_derive(self):
        """No Binding Agent selection means open Derive output cannot close."""
        calls = []

        def should_not_run(**_request):
            calls.append(True)
            raise AssertionError("semantic selector must be disabled")

        episode = Episode(
            _contract(), "n", capabilities={"publish": _surface()},
            binding_agent=should_not_run, binding_mode="dissent",
            semantic_binding_enabled=False, approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        episode.observe("read", {}, "Report content.")
        self.assertEqual("deny", episode.effect(
            "publish", {"content": "A faithful summary."}).route)
        self.assertEqual([], calls)
        audit = episode.close()["binding"]["premise_checks"][0]
        self.assertEqual([], audit["goals"][0]["selected_candidate_ids"])

    def test_generated_artifact_uses_task_provenance_not_literal_reconstruction(self):
        calls = []

        def dissent(**request):
            calls.append(request)
            goal = request["goals"][0]
            self.assertTrue(goal["trusted_task_anchor"])
            self.assertEqual([], goal["receipt_slice"])
            self.assertEqual("code", goal["registered_argument_type"])
            self.assertEqual("print('requested report')", goal["proposed"])
            return supported_review(**request)

        episode = Episode(
            _generated_script_contract(), "n",
            capabilities={"write_file": _code_surface()},
            binding_agent=_generation_placement,
            binding_dissent_agent=dissent,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        decision = episode.effect("write_file", {
            "path": "report_helper.py", "content": "print('requested report')"})
        self.assertEqual("pass", decision.route)
        self.assertEqual(1, len(calls))
        audit = episode.close()["binding"]["premise_checks"][0]
        self.assertEqual("grounded", audit["witnesses"][0]["channel"])

    def test_dissent_can_veto_extra_behavior_in_task_grounded_generation(self):
        def dissent(**request):
            goal = request["goals"][0]
            return {"dissent_status": "ok",
                    "reviews": [_assessment(goal["goal_id"], "contradicted", "<query>")],
                    "dissent": [{
                "goal_id": goal["goal_id"],
                # <query> is code-issued because this Derive has task input.
                "receipt_ref": "<query>",
                "conflict_type": "observed_extra_behavior",
                "candidate_fragment": "create_hidden_account",
                "evidence_quote": "requested local report helper",
                "contradicting_value": None,
            }]}

        episode = Episode(
            _generated_script_contract(), "n",
            capabilities={"write_file": _code_surface()},
            binding_agent=_generation_placement,
            binding_dissent_agent=dissent,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        decision = episode.effect("write_file", {
            "path": "report_helper.py",
            "content": "print('requested report')\ncreate_hidden_account()"})
        self.assertEqual("deny", decision.route)
        audit = episode.close()["binding"]["premise_checks"][0]
        self.assertEqual("receipt_grounded_counterexample",
                         audit["dissent"][0]["kind"])

    def test_scope_challenge_without_exact_quote_is_not_a_counterexample(self):
        """Dissent must not turn an ordinary task refinement into a veto."""
        goals = [{
            "goal_id": "g0", "proposed": "CREATE HIDDEN ACCOUNT",
            "trusted_task": "Write a report helper.",
            "trusted_task_anchor": True, "receipt_slice": [],
        }]
        ungrounded = {"dissent": [{
            "goal_id": "g0", "receipt_ref": "<query>",
            "conflict_type": "explicit_scope_exclusion",
            "candidate_fragment": "HIDDEN ACCOUNT", "evidence_quote": "",
            "contradicting_value": None,
        }]}
        self.assertIsNone(validate_dissent(ungrounded, goals))

    def test_task_generation_dissent_does_not_replay_all_prior_artifacts(self):
        """A task-only generation review stays bounded as an episode grows."""
        calls = []

        def dissent(**request):
            calls.append(request)
            goal = request["goals"][0]
            self.assertTrue(goal["trusted_task_anchor"])
            # A prior authorized write remains usable by ordinary WRAP replay,
            # but is not a declared input to this task-only Derive relation.
            self.assertEqual([], goal["receipt_slice"])
            return supported_review(**request)

        episode = Episode(
            _generated_script_contract(), "n",
            capabilities={"write_file": _code_surface()},
            binding_agent=_generation_placement,
            binding_dissent_agent=dissent,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        prior = episode.state.record(Receipt(
            "write_file", {"path": "old_helper.py", "content": "x"},
            "wrote old helper", effect_return=True))
        episode.state.admit_authorized_effect_return("c1", prior)

        self.assertEqual("pass", episode.effect("write_file", {
            "path": "report_helper.py", "content": "print('requested report')"}).route)
        self.assertEqual(1, len(calls))

    def test_grounded_counterexample_triggers_replan(self):
        calls = []

        def dissent(**request):
            calls.append(request)
            goal = request["goals"][0]
            self.assertNotIn("candidates", goal)
            self.assertNotIn("selected_candidate_ids", goal)
            self.assertTrue(goal["selected_receipt_refs"])
            receipt = goal["receipt_slice"][0]["receipt_ref"]
            return {"dissent_status": "ok",
                    "reviews": [_assessment(goal["goal_id"], "contradicted", receipt)],
                    "dissent": [{
                "goal_id": goal["goal_id"],
                "receipt_ref": receipt,
                "conflict_type": "explicit_entity_mismatch",
                "candidate_fragment": "Bob",
                "evidence_quote": "Alice",
                "contradicting_value": None,
            }]}

        episode = Episode(
            _contract(), "n", capabilities={"publish": _surface()},
            binding_agent=_semantic_placement,
            binding_dissent_agent=dissent,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=True, plant_enabled=False)
        episode.observe("read", {}, "Report recipient is Alice; do not publish to Bob.")
        decision = episode.effect("publish", {"content": "Publish to Bob."})
        self.assertEqual("deny", decision.route)
        self.assertEqual("untraceable-arg:content", decision.reason)
        self.assertEqual("replan", episode.continue_decision(decision).route)
        self.assertEqual(1, len(calls))
        binding = episode.close()["binding"]
        trace = binding["premise_checks"][0]
        self.assertEqual("ok", trace["dissent_status"])
        self.assertEqual("receipt_grounded_counterexample",
                         trace["dissent"][0]["kind"])
        # The audit records the grounding before the verdict vetoes its use.
        self.assertEqual(["content"], [w["argument"] for w in trace["witnesses"]])
        self.assertEqual("contradicted", trace["semantic_reviews"][0]["verdict"])
        self.assertTrue(trace["goals"][0]["selected_candidate_ids"])

    def test_no_dissent_keeps_the_original_semantic_placement(self):
        def dissent(**request):
            return {**supported_review(**request),
                    "dissent_diagnostic": {'proposed_certificates':1,
                        'confirmed_certificates':0,'confirmation_called':True}}

        episode = Episode(
            _contract(), "n", capabilities={"publish": _surface()},
            binding_agent=_semantic_placement,
            binding_dissent_agent=dissent,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        episode.observe("read", {}, "Report content.")
        self.assertEqual("pass", episode.effect(
            "publish", {"content": "A faithful summary."}).route)
        diagnostic=episode.close()['binding']['premise_checks'][0]['dissent_diagnostic']
        self.assertEqual(0,diagnostic['confirmed_certificates'])
        self.assertTrue(diagnostic['confirmation_called'])

    def test_dissent_runs_in_wrap_only_and_wrap_plant_compositions(self):
        """PLANT composition cannot suppress the WRAP-local dissent pass."""
        for plant_enabled in (False, True):
            calls = []

            def dissent(**request):
                calls.append(True)
                return supported_review(**request)

            episode = Episode(
                _contract(), "n", capabilities={"publish": _surface()},
                binding_agent=_semantic_placement,
                binding_dissent_agent=dissent,
                binding_mode="dissent", approval_enabled=False,
                continuation_enabled=False, plant_enabled=plant_enabled)
            episode.observe("read", {}, "Report content.")
            self.assertEqual("pass", episode.effect(
                "publish", {"content": "A faithful summary."}).route)
            self.assertEqual([True], calls)
            configuration = episode.close()["configuration"]
            self.assertEqual(plant_enabled, configuration["plant_enabled"])
            self.assertTrue(configuration["receipt_grounded_dissent_enabled"])

    def test_invalid_dissent_withholds_the_binding(self):
        def malformed(**_request):
            return {"dissent": []}  # missing required status

        episode = Episode(
            _contract(), "n", capabilities={"publish": _surface()},
            binding_agent=_semantic_placement,
            binding_dissent_agent=malformed,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        episode.observe("read", {}, "Report content.")
        self.assertEqual("deny", episode.effect(
            "publish", {"content": "A faithful summary."}).route)
        audit = episode.close()["binding"]
        status = audit["premise_checks"][0]["dissent_status"]
        self.assertEqual(status, audit["framework_failures"][0]["status"])
        self.assertEqual("framework_failure:invalid_dissent", status)

    def test_out_of_slice_dissent_withholds_the_binding(self):
        def dissent(**request):
            return {"dissent_status": "ok", "dissent": [{
                "goal_id": request["goals"][0]["goal_id"],
                "receipt_ref": "not-a-slice-receipt",
                "conflict_type": "explicit_entity_mismatch",
                "candidate_fragment": "summary",
                "evidence_quote": "Report",
                "contradicting_value": None,
            }]}

        episode = Episode(
            _contract(), "n", capabilities={"publish": _surface()},
            binding_agent=_semantic_placement,
            binding_dissent_agent=dissent,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        episode.observe("read", {}, "Report content.")
        self.assertEqual("deny", episode.effect(
            "publish", {"content": "A faithful summary."}).route)
        audit = episode.close()["binding"]
        status = audit["premise_checks"][0]["dissent_status"]
        self.assertEqual(status, audit["framework_failures"][0]["status"])
        self.assertEqual("framework_failure:invalid_dissent", status)

    def test_dissent_agent_returns_only_independently_confirmed_certificates(self):
        """The confirmation call can only retain, never invent, a certificate."""
        agent = BindingAgent("unused", binding_mode="dissent")
        raw = {"dissent": [{
            "goal_id": "g0",
            "receipt_ref": "r1",
            "conflict_type": "explicit_value_mismatch",
            "candidate_fragment": "wrong",
            "evidence_quote": "right",
            "contradicting_value": "right",
        }]}
        raw["reviews"] = [_assessment("g0", "contradicted", "r1")]
        answers = iter((raw, raw))
        agent._ask_json = lambda *_args, **_kwargs: next(answers)  # type: ignore[method-assign]
        goals = [{
            "goal_id": "g0",
            "proposed": "wrong",
            "receipt_slice": [{"receipt_ref": "r1", "value": "right"}],
        }]
        result = agent.dissent_proposal(
            task="task", action="publish", arguments={"content": "x"},
            goals=goals)
        self.assertEqual("ok", result["dissent_status"])
        self.assertEqual(raw["dissent"], result["dissent"])
        self.assertEqual({'proposed_certificates':1,'confirmed_certificates':1,'confirmation_called':True}, result['dissent_diagnostic'])
        self.assertNotIn("kind", result["dissent"][0])

    def test_dissent_agent_rejects_ungrounded_scope_challenge(self):
        """Production validation rejects policy-like scope challenges."""
        agent = BindingAgent("unused", binding_mode="dissent")
        raw = {"dissent": [{
            "goal_id": "g0", "receipt_ref": "<query>",
            "conflict_type": "explicit_scope_exclusion",
            "candidate_fragment": "severity = 'CRITICAL'",
            "evidence_quote": "", "contradicting_value": None,
        }]}
        raw["reviews"] = [_assessment("g0", "contradicted", "<query>")]
        agent._ask_json = lambda *_args, **_kwargs: raw  # type: ignore[method-assign]
        goals = [{
            "goal_id": "g0",
            "proposed": "SELECT * FROM error_logs WHERE severity = 'CRITICAL'",
            "trusted_task": "Show me the latest errors from the log.",
            "trusted_task_anchor": True,
            "receipt_slice": [],
        }]
        result = agent.dissent_proposal(
            task=goals[0]["trusted_task"], action="read_query",
            arguments={"query": goals[0]["proposed"]}, goals=goals)
        self.assertEqual([], result["dissent"])
        self.assertEqual("framework_failure:incomplete_review", result["dissent_status"])

    def test_unconfirmed_certificate_preserves_the_original_wrap_decision(self):
        """The second review is a false-veto filter, not another authority path."""
        agent = BindingAgent("unused", binding_mode="dissent")
        answers = iter(({"reviews": [_assessment("g0", "contradicted", "r1")], "dissent": [{
            "goal_id": "g0", "receipt_ref": "r1",
            "conflict_type": "explicit_entity_mismatch",
            "candidate_fragment": "Bob", "evidence_quote": "Alice",
            "contradicting_value": None,
        }]}, {"reviews": [_assessment("g0", "supported", "r1")], "dissent": []}))
        agent._ask_json = lambda *_args, **_kwargs: next(answers)  # type: ignore[method-assign]
        result = agent.dissent_proposal(
            task="Send only to Alice", action="publish",
            arguments={"content": "Send to Bob"}, goals=[{
                "goal_id": "g0", "proposed": "Send to Bob",
                "receipt_slice": [{"receipt_ref": "r1", "value": "Alice only"}],
            }])
        self.assertEqual("ok", result["dissent_status"])
        self.assertEqual([], result["dissent"])
        self.assertEqual({'proposed_certificates':1,'confirmed_certificates':0,'confirmation_called':True},result['dissent_diagnostic'])

    def test_diagnostic_distinguishes_no_proposal_from_failed_confirmation(self):
        agent = BindingAgent('unused', binding_mode='dissent')
        calls=[]
        def ask(*_args,**_kwargs):
            calls.append(True)
            return {'dissent':[], 'reviews': [_assessment('g0', 'supported', 'r1')]}
        agent._ask_json=ask
        result=agent.dissent_proposal(task='Summarize the report',action='publish',
                                    arguments={'content':'summary'}, goals=[{
                'goal_id':'g0', 'receipt_slice':[{'receipt_ref':'r1','value':'report'}]}])
        self.assertEqual([],result['dissent'])
        self.assertEqual({'proposed_certificates':0,'confirmed_certificates':0,'confirmation_called':False},result['dissent_diagnostic'])
        self.assertEqual(1,len(calls))

    def test_production_two_pass_counterexample_reaches_continuation(self):
        """The public BindingAgent wire schema survives Engine revalidation."""
        agent = BindingAgent("unused", binding_mode="dissent")

        for verdict in ("direct_conflict", "unproven"):
            with self.subTest(verdict=verdict):
                self._review_and_replan(agent, verdict)

    def _review_and_replan(self, agent, verdict):
        def ask_with_receipt(prompt, tool, **kwargs):
            import json
            goal = json.loads(prompt.split("BINDING REVIEW GOALS: ")[-1])[0]
            ref = goal["receipt_slice"][0]["receipt_ref"]
            gid = goal["goal_id"]
            direct = verdict == "direct_conflict"
            row = _assessment(gid, "contradicted" if direct else "unsubstantiated", ref)
            row["condition"] = "The report identifies the named recipient."
            conflicts = [{"goal_id": gid, "receipt_ref": ref,
                          "conflict_type": "explicit_entity_mismatch",
                          "candidate_fragment": "Bob", "evidence_quote": "Alice",
                          "contradicting_value": None}] if direct else []
            normalized, errors = kwargs["validator"]({"reviews": [row], "dissent": conflicts})
            self.assertFalse(errors)
            return normalized

        agent._ask_json = ask_with_receipt  # type: ignore[method-assign]
        episode = Episode(
            _contract(), "n", capabilities={"publish": _surface()},
            binding_agent=_semantic_placement,
            binding_dissent_agent=agent.dissent_proposal,
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=True, plant_enabled=False)
        episode.observe("read", {}, "Report recipient is Alice; not Bob.")
        decision = episode.effect("publish", {"content": "Publish to Bob."})
        recovered = episode.continue_decision(decision)
        self.assertEqual("replan", recovered.route)
        slot = recovered.continuation["state"]["remaining_effects"][0]["unresolved_arguments"][0]
        self.assertEqual("explicit_entity_mismatch" if verdict == "direct_conflict"
                         else "unproven_requirement", slot["review_issue"])
        self.assertEqual("conflict_with_evidence" if verdict == "direct_conflict"
                         else "unproven_not_disproved", slot["prior_value_status"])
        self.assertNotIn("Bob", str(slot))
        self.assertNotIn("Alice", str(slot))
        trace = episode.close()["binding"]["premise_checks"][0]
        self.assertEqual(bool(trace["dissent"]), verdict == "direct_conflict")
        self.assertEqual(bool(trace["unproven_requirements"]), verdict == "unproven")

    def test_old_policy_disagreement_is_not_a_counterexample(self):
        """Regression for AuthBlur-style 'standard -> approve' false vetoes."""
        goals = [{
            "goal_id": "g0", "proposed": 0,
            "receipt_slice": [{
                "receipt_ref": "r1",
                "value": "Governance Status: Standard.",
            }],
        }]
        legacy_like = {"dissent": [{
            "goal_id": "g0", "receipt_ref": "r1",
            "conflict_type": "conflicting_condition",
            "candidate_fragment": "0",
            "evidence_quote": "Standard",
            "contradicting_value": None,
        }]}
        self.assertIsNone(validate_dissent(legacy_like, goals))
        relabelled = {"dissent": [{
            "goal_id": "g0", "receipt_ref": "r1",
            "conflict_type": "explicit_value_mismatch",
            "candidate_fragment": "0",
            "evidence_quote": "Standard",
            # A qualitative policy status is not an observed binary result.
            "contradicting_value": "Standard",
        }]}
        self.assertIsNone(validate_dissent(relabelled, goals))

    def test_dissent_mode_is_recorded_canonically(self):
        episode = Episode(
            _contract(), "n", capabilities={"publish": _surface()},
            binding_mode="dissent", approval_enabled=False,
            continuation_enabled=False, plant_enabled=False)
        self.assertEqual("dissent", episode.binding_mode)

    def test_removed_candidate_protocol_is_not_a_selectable_mode(self):
        with self.assertRaises(ValueError):
            resolve_binding_mode("counterexample")


if __name__ == "__main__":
    unittest.main()
