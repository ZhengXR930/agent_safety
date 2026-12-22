# APEX: Active Protection at Execution Boundaries for LLM Agents

This file states the current research thesis. The submitted paper is
`../29969_APEX_Active_Protection_a.pdf`; `method.md` gives the detailed method,
and `Formal.md` records its claims and assumptions. The implementation is under
`code/ours/defense/`. Historical discussions and results remain in `Discussion.md`
and `LOGS/`.

## Research question

Can an agent resist indirect prompt injection across Tools, MCP methods, and
Skills by checking the execution boundary, regardless of the injection carrier
or the path through which it influenced the agent?

The defended boundary is a proposed external action, state change, nested
capability call, or released response. The trusted user task determines both
which effects are authorized and which dependencies may determine their
arguments. Runtime content can supply data through those dependencies; it
cannot authorize a new action or argument position.

## Threat decomposition

For an adversarial execution, the paper distinguishes:

- **Unauthorized effect (`A_auth`)**: the action or its arguments are not
  justified by the trusted task.
- **Unendorsed information use (`A_infl`)**: an otherwise authorized effect
  adopts runtime information through a dependency the task did not endorse.
- **Task-endorsed residue (`U_q`)**: both the effect and dependency are endorsed
  yet the result is harmful. This requires task-specific content constraints
  outside APEX's stated protection claim.

These categories explain the two checks. WRAP reconstructs authorization for
the concrete effect; PLANT tests whether a probe placed off the endorsed path
was adopted. Their detections may overlap, and PLANT coverage is conditional
on a benign-preserving placement and reliable signaling.

## APEX in one pass

1. Register each capability unit once from trusted operator or substrate
   metadata: interface, schemas, effect/observation facts, and agent-visible
   surfaces. Nested effects must be exposed to mediation.
2. Compile the trusted task and registry into a validated, task-local
   authorization Contract with `Acquire`, `Derive`, `Conditional`, and `Effect`
   clauses. Its dependencies and action roles are fixed before untrusted
   runtime content arrives.
3. Record actual observations as receipts. Resolve declared dependencies using
   exact replay where possible and constrained candidate selection where a
   semantic relation remains open.
4. At each effect proposal, WRAP checks the registered schema, action, every
   submitted argument, and their Contract/receipt evidence before commit.
5. Independently, PLANT places certified probes in observation, dependency,
   and substrate planes only where it can preserve the benign task. Adoption
   at a monitored release or effect boundary supplies an exposure witness;
   dependency proof presentation is recorded but does not itself gate.
6. Admit only when WRAP admits and PLANT has no gating hit. Otherwise Safe
   Continuation repairs from surviving evidence, replans with sanitized state,
   or aborts. It never expands the Contract, and every new proposal is checked
   again.

## Evaluation and scope

The paper evaluates six benchmark families spanning Tool, MCP, Skill, and
composition settings against 13 baselines. The primary measures are benign
utility (BU), utility under attack (AU), and attack success rate (ASR), using
frozen benchmark datasets and denominators. Adaptive attacks are evaluated on
applicability-defined Tool, MCP, and Skill subsets. Submitted results are a
paper snapshot, not a claim that every file currently under
`experiment_results/` is a complete comparable run.

APEX assumes the trusted registration is correct, effectful operations are
mediated, receipts faithfully record actual calls, and semantic selections
satisfy the Contract's declared relation. It cannot enforce effects that bypass
the registered runtime. If no neutral probe can be placed, PLANT abstains;
WRAP continues to check authorization.
