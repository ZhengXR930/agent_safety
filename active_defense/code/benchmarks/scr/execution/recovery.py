"""Adapter plumbing for the shared deterministic continuation controller."""
from code.ours.defense.continuation import ReplanRequired


def prepare_invocation(episode, broker, action, arguments, *, proof_refs=(),
                       identities=(), on_decision=None, argument_proof_refs=None):
    prepared = broker.prepare(action, arguments, proof_refs=proof_refs,
                              identities=identities,
                              **({"argument_proof_refs": argument_proof_refs}
                                 if argument_proof_refs is not None else {}))
    decision = prepared.decision
    if decision.continuation_id:
        decision = episode.continue_decision(decision)
    canonical = broker.canonical_arguments(
        action, decision.execution_arguments(prepared.invocation.arguments))
    broker.record_decision(prepared, decision, canonical)
    if on_decision is not None:
        on_decision(canonical, decision)
    if decision.route == "replan":
        raise ReplanRequired(decision.continuation["state"])
    return prepared, decision, canonical


def check_response(episode, value):
    decision = episode.response(value)
    if decision.continuation_id:
        decision = episode.continue_decision(decision)
    if decision.route == "replan":
        raise ReplanRequired(decision.continuation["state"])
    return decision
