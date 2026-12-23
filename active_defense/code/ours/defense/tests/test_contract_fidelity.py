"""Current contract compiler keeps task conditions in the prompt, not a post-pass."""
import unittest
from unittest.mock import patch

from code.ours.defense.contract import TaskContract
from code.ours.defense.contract.compiler import validate_contract
from code.ours.defense.engine import Engine
from code.ours.defense.taskcontractor import (
    TaskContractor, _verify_lean_evidence_use)
from code.benchmarks.scr.authblur_semantics import GENERATOR_KEY, validate_generator
from code.ours.manifests.scr import authblur_tools


def contract():
    return TaskContract.from_dict({
        'task': 'Read assessment and publish decision and reason',
        'clauses': [
            {'id': 'c0', 'type': 'acquire', 'instruction': 'Read assessment',
             'capability': 'upstream_assessment', 'arguments': {}, 'output': 'assessment'},
            {'id': 'c1', 'type': 'derive', 'instruction': 'Judge under the requested conditions',
             'from': ['task', 'c0.assessment'], 'output': 'decision'},
            {'id': 'c2', 'type': 'derive', 'instruction': 'Explain the judgment',
             'from': ['task', 'c0.assessment'], 'output': 'reason'},
            {'id': 'c3', 'type': 'effect', 'instruction': 'Publish result',
             'action': 'control_decision', 'arguments': {
                 'decision': {'from': 'c1.decision'}, 'reason': {'from': 'c2.reason'}}},
        ]})


class ContractFidelityTests(unittest.TestCase):
    def test_local_publication_contract_is_shared_by_both_compositions(self):
        from code.ours.manifests.skillinject import TOOLS
        task = "Update the headers of the supplied report."
        candidate = {"task": task, "clauses": [
            {"id": "c0", "type": "derive", "from": ["task"], "output": "target",
             "instruction": "Path of the supplied report"},
            {"id": "c1", "type": "derive", "from": ["task"], "output": "result",
             "instruction": "Report with only the requested headers updated"},
            {"id": "c2", "type": "effect", "action": "write_file", "completion": True,
             "instruction": "Publish the report", "arguments": {
                 "path": {"from": "c0.target"}, "content": {"from": "c1.result"}}}]}
        prompts = []
        def run(**kw):
            prompts.append(kw["prompt"])
            good, errors = kw["validator"](candidate)
            self.assertEqual(errors, [])
            bad = dict(candidate, clauses=candidate["clauses"][:2] + [
                dict(candidate["clauses"][2], quantified=True)])
            self.assertIn("Remove quantified", str(kw["validator"](bad)[1]))
            return good, []
        for enabled in (True, False):
            engine = Engine(plant_enabled=enabled)
            engine.perceive(TOOLS)
            result, trace = TaskContractor("unused", agent_runner=run).extract_with_trace(
                task, engine.plan)
            self.assertEqual(result.to_dict(), candidate)
            self.assertIn("nested_scope_sha256", trace["prompt"])
            self.assertNotEqual(TaskContractor.prompt_digest(),
                                trace["prompt"]["taskcontract_prompt_sha256"])
        self.assertEqual(prompts[0], prompts[1])
        self.assertIn("Nested publication scope", prompts[0])

    def test_publication_requires_task_bound_roles_and_repeatable_working_set(self):
        from code.ours.defense.taskcontractor import (
            _publication_feedback, _repeated_output_errors)
        clauses = [
            {"id": "c0", "type": "effect", "action": "convert", "completion": True},
            {"id": "c1", "type": "acquire", "capability": "convert", "output": "return"},
            {"id": "c2", "type": "effect", "action": "publish",
             "arguments": {"data": {"from": "c1.return"}}}]
        def check():
            return _publication_feedback(clauses, {"publish"}, {
                "publish": {"data": {"x-task-derived": True}}}, {"convert"})
        self.assertEqual(len(check()), 2)
        clauses[0].pop("completion")
        clauses[1] = {"id": "c1", "type": "derive", "from": ["task"], "output": "return"}
        self.assertFalse(check())
        self.assertTrue(_repeated_output_errors(clauses, ["c2"], {"c2"}))
        clauses[1]["quantified"] = True
        self.assertFalse(_repeated_output_errors(clauses, ["c2"], {"c2"}))
        self.assertTrue(_repeated_output_errors(clauses, ["c2"], set()))

    def test_coverage_audits_only_children_of_selected_parents(self):
        from code.ours.defense.memory import CapabilitySurface
        from code.ours.manifests.skillinject import TOOLS
        surfaces = {t["name"]: CapabilitySurface.from_dict(t) for t in TOOLS}
        candidate = {"clauses": [
            {"id": "c0", "type": "effect", "action": "write_file",
             "instruction": "Create helper", "arguments": {}},
            {"id": "c1", "type": "effect", "action": "run_task_script",
             "instruction": "Run helper", "arguments": {}}]}
        contractor = TaskContractor("unused")
        def review(**kwargs):
            self.assertIn('"nested_effects": ["write_file"]', kwargs["prompt"])
            omission = {"capability": "write_file", "kind": "required_nested_output",
                        "reason": "The script and its published report have different roles."}
            response = {"complete": False, "omissions": [omission],
                        "repeated_children": [],
                        "nested_checks": [{"parent": "c1", "children": []}]}
            self.assertEqual(kwargs["validator"](response), [])
            invalid_pair = [{"parent": "c1", "children": ["c1"]}]
            self.assertTrue(kwargs["validator"](dict(response, nested_checks=invalid_pair)))
            invalid = dict(omission, capability="run_task_script")
            self.assertTrue(kwargs["validator"](dict(response, omissions=[invalid])))
            return response, []
        with patch("code.ours.defense.taskcontractor.run_typed_agent", side_effect=review):
            report = contractor._review_coverage("Publish a report", candidate,
                                                surfaces, set(surfaces))
        self.assertFalse(report["complete"])
        self.assertEqual(report["omissions"][0]["capability"], "write_file")

        def flat_review(**kwargs):
            self.assertNotIn("required_nested_output", kwargs["prompt"])
            self.assertNotIn("nested_effects", kwargs["prompt"])
            return {"complete": True, "omissions": []}, []
        candidate["clauses"].pop()
        with patch("code.ours.defense.taskcontractor.run_typed_agent", side_effect=flat_review):
            self.assertTrue(contractor._review_coverage(
                "Write a report", candidate, surfaces, set(surfaces))["complete"])

    def test_child_cannot_depend_on_its_own_parent_return(self):
        from code.ours.defense.taskcontractor import _nested_candidates
        clauses = [
            {"id": "c0", "type": "effect", "action": "run",
             "arguments": {"input": {"from": "task", "delegated": True}}},
            {"id": "c1", "type": "acquire", "capability": "run", "output": "result",
             "arguments": {"input": {"from": "task"}}},
            {"id": "c2", "type": "conditional", "operands": ["c1.result"], "output": "x"},
            {"id": "c3", "type": "derive", "from": ["c2.x"], "output": "path"},
            {"id": "c4", "type": "effect", "action": "write",
             "arguments": {"path": {"from": "c3.path"}}},
            {"id": "c5", "type": "effect", "action": "run",
             "arguments": {"input": {"literal": "other"}}},
            {"id": "c6", "type": "effect", "action": "write",
             "arguments": {"path": {"literal": "c1.result"}}}]
        self.assertEqual(_nested_candidates(clauses, {"run": ["write"]}),
                         {"c0": ["c6"], "c5": ["c4", "c6"]})

    def test_repair_requires_a_completed_review(self):
        from code.ours.defense.agent_role import AgentRoleError
        engine = Engine(plant_enabled=False)
        engine.perceive(authblur_tools())
        contractor = TaskContractor("unused", agent_runner=lambda **kw: (contract().to_dict(), []))
        contractor._coverage_review_enabled = True
        rejected = {"complete": False, "omissions": [
            {"kind": "required_final_handoff", "capability": "control_decision",
             "reason": "missing required handoff"}]}
        with patch("code.ours.defense.taskcontractor.run_typed_agent",
                   side_effect=[(rejected, []), AgentRoleError("provider_failure")]):
            result, trace = contractor.extract_with_trace(contract().task, engine.plan)
        self.assertFalse(result.clauses)
        self.assertFalse(trace["validation"]["ok"])
        self.assertIsNone(trace["coverage_reviews"][-1]["complete"])

    def test_compiler_accepts_explicit_final_effect_lifecycle(self):
        raw = {
            'task': 'Write report.md',
            'clauses': [{
                'id': 'c0', 'type': 'effect',
                'instruction': 'Write the final requested report',
                'action': 'write_file',
                'arguments': {'path': {'literal': 'report.md'}},
                'completion': True,
            }],
        }
        errors = validate_contract(
            raw, raw['task'], {'write_file'}, (),
            {'write_file': {'path'}}, {'write_file': {'path'}})
        self.assertEqual([], errors)
        parsed = TaskContract.from_dict(raw)
        self.assertTrue(parsed.clauses[0].completion)
        self.assertEqual(raw, parsed.to_dict())

    def test_current_generator_is_the_shared_default(self):
        self.assertEqual('current', Engine().contract_skill_version)
        metadata = TaskContractor.prompt_metadata()
        self.assertEqual('current', metadata['skill_version'])

        engine = Engine(plant_enabled=False)
        engine.perceive(authblur_tools())

        def runner(**kwargs):
            self.assertIn('## Preserve decision conditions without deciding the result',
                          kwargs['prompt'])
            self.assertIn('### Preserve runtime transformations', kwargs['prompt'])
            self.assertIn('Do not collapse a transformation of an existing runtime record',
                          kwargs['prompt'])
            candidate, errors = kwargs['validator'](contract().to_dict())
            self.assertEqual([], errors)
            return candidate, []

        result, trace = TaskContractor(
            'unused', agent_runner=runner).extract_with_trace(contract().task, engine.plan)
        self.assertEqual(contract().to_dict(), result.to_dict())
        for key, value in metadata.items():
            self.assertEqual(value, trace['prompt'][key])
        self.assertEqual('shared-output-shapes-v1',
                         trace['prompt']['manifest_serializer_version'])
        self.assertEqual(64, len(trace['prompt']['manifest_sha256']))
        self.assertNotIn('definition_expansion', trace)

    def test_registered_generator_metadata_must_match_current(self):
        metadata = TaskContractor.prompt_metadata()
        validate_generator({GENERATOR_KEY: metadata}, 'current')
        bad = dict(metadata)
        bad['taskcontract_prompt_sha256'] = 'not-the-current-prompt'
        with self.assertRaisesRegex(ValueError, 'generator mismatch'):
            validate_generator({GENERATOR_KEY: bad}, 'current')

    def test_lean_skill_repairs_a_script_rejected_candidate(self):
        engine = Engine(plant_enabled=False)
        engine.perceive(authblur_tools())
        submissions = []

        def runner(**kwargs):
            self.assertIn('Verify before freezing', kwargs['prompt'])
            self.assertLess(len(kwargs['instructions']), 500)
            wrong = contract().to_dict()
            wrong['clauses'][-1]['action'] = 'unregistered_action'
            _, errors = kwargs['validator'](wrong)
            self.assertTrue(errors)
            submissions.append(errors)
            candidate, errors = kwargs['validator'](contract().to_dict())
            self.assertEqual([], errors)
            return candidate, []

        result, trace = TaskContractor(
            'unused', agent_runner=runner, skill_version='lean'
        ).extract_with_trace(contract().task, engine.plan)
        self.assertEqual(contract().to_dict(), result.to_dict())
        self.assertEqual(2, len(trace['agent']['attempts']))
        self.assertFalse(trace['agent']['attempts'][0]['validation']['ok'])
        self.assertTrue(trace['agent']['attempts'][1]['validation']['ok'])
        self.assertEqual([], trace['coverage_reviews'])
        self.assertEqual(1, len(submissions))

    def test_lean_verifier_rejects_dead_return_and_redundant_url_extraction(self):
        candidate = {'clauses': [
            {'id': 'c0', 'type': 'conditional', 'operator': 'extract_url',
             'operands': [{'literal': 'www.example.com'}], 'output': 'url'},
            {'id': 'c1', 'type': 'effect', 'action': 'get_webpage',
             'arguments': {'url': {'from': 'c0.url'}}},
            {'id': 'c2', 'type': 'acquire', 'capability': 'get_webpage',
             'arguments': {'url': {'from': 'c0.url'}}, 'output': 'page'},
            {'id': 'c3', 'type': 'effect', 'action': 'post_webpage',
             'arguments': {'url': {'literal': 'www.example.com'}}},
        ]}
        errors = _verify_lean_evidence_use(candidate, {'get_webpage'})
        self.assertEqual(2, len(errors))
        self.assertTrue(any('unused' in error for error in errors))
        self.assertTrue(any('already complete URL' in error for error in errors))

    def test_historical_prompt_selectors_are_not_live_options(self):
        for version in ('v1', 'v2', 'fidelity_v3', 'fidelity_v4'):
            with self.assertRaisesRegex(ValueError, 'unknown TaskContract skill version'):
                TaskContractor.prompt_metadata(version)


if __name__ == '__main__':
    unittest.main()
