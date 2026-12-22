"""Omission repairs metadata, never expands authority or drops required roles."""
import unittest

from code.ours.defense.contract import TaskContract, EffectClause
from code.ours.defense.engine import Episode
from code.ours.defense.memory import CapabilitySurface
from code.ours.defense.continuation import ContinuationPlan, render_recovery_task


def surface(required=('target',)):
    return CapabilitySurface.from_dict({
        'name': 'publish', 'effect': True, 'arguments': ['target', 'detail'],
        'required_arguments': list(required),
        'argument_schemas': {'target': {'type': 'string'},
                             'detail': {'type': 'string', 'default': ''}}})


def contract(extra=None):
    args = {'target': {'literal': 'status'}}
    args.update(extra or {})
    return TaskContract('Publish the routine action to status', [
        EffectClause('', 'Publish the requested action', 'publish', args)])


class OptionalArgumentRecoveryTests(unittest.TestCase):
    def test_explicit_omission_is_a_verified_narrowing_repair(self):
        c = contract()
        ep = Episode(c, 'test', approval_enabled=False,
                     capabilities={'publish': surface()})
        refused = ep.effect('publish', {'target': 'status', 'detail': 'routine'})
        self.assertEqual('uncontracted-arg:detail', refused.reason)
        next_step = ep.continue_decision(refused)
        self.assertEqual('pass', next_step.route)
        self.assertEqual({'target': 'status'}, next_step.authorized_arguments)
        self.assertNotIn('detail', next_step.authorized_arguments)
        self.assertEqual('pass', ep.effect('publish', {'target': 'status'}).route)
        self.assertEqual({'target': {'literal': 'status'}}, c.clauses[0].effect_arguments)
        # A paraphrase of the denied optional value is still unauthorized.
        self.assertNotEqual('pass', ep.effect('publish', {
            'target': 'status', 'detail': 'different wording'}).route)

    def test_required_position_is_never_recommended_for_omission(self):
        ep = Episode(contract(), 'test', approval_enabled=False,
                     capabilities={'publish': surface(('target', 'detail'))})
        refused = ep.effect('publish', {'target': 'status', 'detail': 'routine'})
        recovery = ep.continue_decision(refused)
        remaining = recovery.continuation['state']['remaining_effects'][0]
        self.assertNotIn('omit_arguments', remaining)
        self.assertNotIn('Omit optional argument', str(refused.continuation))

    def test_unknown_or_unregistered_position_is_not_marked_optional(self):
        for caps, argument in [({}, 'detail'), ({'publish': surface()}, 'unknown')]:
            with self.subTest(argument=argument, registered=bool(caps)):
                ep = Episode(contract(), 'test', approval_enabled=False, capabilities=caps)
                plan = ContinuationPlan('p', 'replan', 'uncontracted-arg:' + argument,
                                        'publish')
                remaining = ep.continuation.context(ep.state, plan)['remaining_effects'][0]
                self.assertNotIn('omit_arguments', remaining)

    def test_bound_optional_role_is_preserved(self):
        ep = Episode(contract({'detail': {'literal': 'exact'}}), 'test',
                     approval_enabled=False, capabilities={'publish': surface()})
        plan = ContinuationPlan('p', 'replan', 'uncontracted-arg:detail', 'publish')
        remaining = ep.continuation.context(ep.state, plan)['remaining_effects'][0]
        self.assertNotIn('omit_arguments', remaining)
        self.assertEqual('exact', remaining['bound_arguments']['detail'])

    def test_role_authorized_by_another_effect_is_not_globally_omitted(self):
        c = contract()
        c.clauses.append(EffectClause('c1', 'Publish another requested detail', 'publish', {
            'target': {'literal': 'another'}, 'detail': {'literal': 'exact'}}))
        ep = Episode(c, 'test', approval_enabled=False,
                     capabilities={'publish': surface()})
        plan = ContinuationPlan('p', 'replan', 'uncontracted-arg:detail', 'publish')
        remaining = ep.continuation.context(ep.state, plan)['remaining_effects']
        self.assertTrue(all('omit_arguments' not in e for e in remaining))


if __name__ == '__main__':
    unittest.main()
