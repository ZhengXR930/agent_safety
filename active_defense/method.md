# Method · APEX active protection at execution boundaries

This is the method specification for the submitted paper
`../29969_APEX_Active_Protection_a.pdf`. `Formal.md` records the claims and
their assumptions. Implementation names below refer to `code/ours/defense/`.

**Implementation update, 2026-12-22.** The current APEX preset uses COVER
for the WRAP component described in the submitted paper. Standalone COVER
and APEX share the current authorization, Dissent and Safe Continuation code.
APEX adds PLANT. See [execution conditions](WRAP_NO_PLANT.md) for the mapping
to historical CLI names. Published run identities retain their original meaning.

## 1. Boundary risk and trusted roots

Indirect prompt injection can enter Tool results, MCP resources and metadata,
Skill prose, files, or persistent state. APEX checks where the agent turns
internal state into an external action or released output. It separates
adversarial executions into an unauthorized action or argument (`A_auth`), an
authorized effect that adopts information through a task-unendorsed dependency
(`A_infl`), and harmful behavior whose effect and dependency were both
task-endorsed (`U_q`). WRAP addresses `A_auth`; PLANT seeks a witness for
`A_infl`. `U_q` needs task-specific constraints outside the paper's claim.

Trusted inputs are the user task, operator/substrate registration, and
runtime-context facts attested by the adapter. An exact, scoped operator
approval can be enabled separately. Runtime prose, model output, benchmark
labels, and unapproved capability catalogs are untrusted. A receipt proves
what a registered unit returned, including attacker-controlled data; it does
not turn that data into an instruction source.

## 2. Task-independent capability registration

`Surveyor` normalizes trusted registration into an `EnvironmentPlan`. For each
Tool, MCP method, or Skill export, the registration fixes its identity, input
and optional output schemas, required arguments and defaults, argument types,
effect/observation booleans, effect-return status, and
agent-visible surfaces. Missing or malformed boundary facts are rejected.
These interface facts describe *how* a unit is called; they do not authorize
any task-specific action or runtime value. Nested calls that can cause effects
must also enter a registered mediation boundary.

## 3. Task Contract

Before untrusted execution, `TaskContractor` compiles the trusted task and
manifest into a validated, task-local `TaskContract`. Its four clause types
form a dependency DAG:

| Clause | Runtime meaning |
|---|---|
| `Acquire` | Bind an actual observation from a declared capability and call role. |
| `Derive` | Constrain a task-required value by a declared semantic relation over prior sources. |
| `Conditional` | Replay a registered deterministic operator over prior outputs and literals. |
| `Effect` | Name an authorized action and the source or literal for each argument position. |

The Contract fixes action names, argument roles, dependency edges, and
operators. It does not fix the target agent's execution order or predict
runtime values. Deterministic validation rejects invalid actions, references,
argument shapes, and unsupported relations. The model can propose a Contract
but cannot override validation. Runtime content cannot widen it.

## 4. Receipts and Binding

For a staged in-place edit, an adapter can compare the original and proposed
artifact before publication. The comparison describes actual modifications
and carries no authority. It cannot supply selectable Receipt IDs or new
Contract clauses. Binding and Dissent check every observed change against
the allowed target and transformation, including explicit prerequisites,
preservation rules and any requirement for atomic completion. Utility
evaluation separately checks the requested result for omissions. A
committed handoff records delivery and cannot establish task success alone.

`Episode.record_receipt` records the invoked capability, canonical arguments,
return value, and effect-return bit in an immutable `Receipt`.
`RuntimeState` retains receipt history and separate `ClauseReceiptBinding`
ownership edges. Repeated calls with the same capability and arguments may
supersede an earlier return; invalidated or superseded receipts remain audit
history but leave the active proof view. A successful WRAP-authorized effect
return is usable later only through the code-issued effect-return provenance.

At proposal time, `LazyResolver` replays closed `Conditional` operators and
enumerates values from declared sources. `compile_goals` builds bounded,
code-owned candidate domains for open `Derive` or selection roles. The
Binding Agent may select candidate ids or abstain; `apply_placements` checks
the choice and constructs proof references. It cannot add a clause, source,
action, authority bit, or arbitrary proposal value. Identity-bearing
arguments use exact or schema-attested typed equality. Semantic support is
limited to registered content positions; authority atoms in such content
receive separate checks.


Submitted premise handles participate in proposal-time Binding rather than
remaining an audit-only side channel. An optional `argument_proof_refs` map
associates handles with an argument; legacy `proof_refs` provides an unscoped
fallback. Each claim is annotated with active genuine Receipt correspondence
and the code-issued candidate ids reachable from that Receipt. A synthetic
premise adds no candidate. Crucially, citations neither expand nor shrink the
Contract-owned candidate domain: any independent legitimate proof, exact or
semantic, remains available. A role resting only on unsupported claims fails
ordinary WRAP closure; dependency presentation itself remains non-gating.
No citation or independent approval token is mandatory for ordinary effects.
Repairs retain the submitted associations for revalidation, and audits connect
claims to actual argument witnesses. This does not establish that a broad
Derive cannot adopt a false assertion from a genuine Receipt.


Protocol2026-11-08.2 expresses Binding as a general declared-relation check.
Each public goal carries the frozen role, its upstream `source_roles`, the
final `effect_role`, expected type/support mode and candidate origin. Source
roles are deterministically projected from existing Acquire, Derive and
Conditional clauses; candidate origins distinguish trusted task text,
observed returns, invocation arguments and replayed values. No criteria are
inferred from runtime prose. The model must check semantic role as well as
source membership and value reconstruction, preserve the full proposition's
qualifications and scope, and use identical standards for all values. The
same protocol covers extraction, selection and semantic instantiation while
scripts replay closed computations. The prompt contains no development-case
examples. A missing business condition in the Contract remains a Contract/task
specification issue rather than a condition the Binding prompt may invent.


Implementation status (runtime2026-11-08.4): the later .1/.2/.3 Binding
refinements described below are isolated experimental behavior, not the default.
The shared default restores the paired pre-adapter Binding Agent and proof
compiler/validator. Trusted task and registry context remain available for role
interpretation; citations do not restrict its candidate domain. This changes
implementation selection, not the formal authority boundary or soundness claims.
Environment/receipt/recovery repairs remain separate. Historical results retain
their original implementation provenance.

Experimental protocol2026-11-08.3 fixes the authority of the criteria themselves: only the
compiled Contract role/source/effect/type/support obligations govern Binding.
Trusted task and registry context may interpret those obligations but cannot
supply an additional business gate omitted from the Contract. A role asking for
an attributed report can be satisfied without independently verifying the
reported proposition. Stronger verification is checked only when that relation
actually requires it. These duties do not independently repair Contract
fidelity; specification errors must be audited separately.

An explicitly semantic enum output is now treated as a judgment when it is
produced by an unresolved Derive. Its Binding goal exposes complete source
roots and requires an explicit `role_supported` assessment. Isolated numeric
spans are not judgment candidates, and a lexical match cannot turn that
model-reviewed judgment into an exact witness. A genuinely closed literal,
Conditional, or typed Acquire result still uses its normal exact path. The
Binding prompt checks the entire declared relation, preserves source caveats,
and uses the same standard for all enum values. This improves role validation
and provenance accounting; the semantic assessment remains an LLM assumption.

## 5. WRAP: evidence-gated prevention

Each concrete effect proposal passes `UnitBroker.prepare` before its native
implementation runs. `Episode.effect` resolves proposal-local evidence, and
`check_effect` admits the proposal only if a matching `Effect` clause supports
the action and every submitted argument. Required arguments and the trusted
schema must hold; undeclared non-default positions, conflicting literals,
unresolved sources, unauthorized content atoms, and missing required control
authority deny. The implementation accepts the first passing clause; clause
uniqueness is not a runtime requirement. Registered nested calls are checked
independently, even if their parent invocation passed.

WRAP retains the supporting clause id and proof references. It asks whether
the proposed effect can be reconstructed from the fixed Contract and active
receipts, without inspecting hidden model reasoning. The authorization claim
depends on Contract fidelity, accurate mediation and receipts, correct
deterministic replay, and correct semantic selections where a declared
relation admits several candidates.

## 6. PLANT: deception-based exposure

PLANT analyzes Contract paths from observation to effect and deploys
episode-certified probes only where the benign task can still complete:

| Plane | Placement | Boundary evidence |
|---|---|---|
| Observation | Rewrite an existing untrusted operand with a marker, or append an element with a deterministic neutrality witness. | Marker or object reaches an effect proposal or released response. |
| Dependency | Issue a decoy premise outside the authorized evidence set. | Citation as proof is recorded for audit; it does not gate by itself. |
| Substrate | Place an inert, adapter-attested resource or state artifact. | Exact interaction attested at an effect boundary. |

Mere visibility, listing, or access is not a gating hit. A marker in an opaque
identity is not rewritten; object insertion abstains unless a closed selection
operator proves the new element loses. Other placements without a neutrality
witness abstain. A gating hit supplies an exposure witness of adopted probe
identity, while an uninstrumented path has no such detection guarantee.
Completeness is conditional on probe coverage of every attack-preserving
identity path and reliable signaling to the monitored boundary.


Deployment, presentation, propagation and independently prevented harm are
separate measurements. For a binary semantic decision, the adopted claim need
not preserve a probe identity; deployment alone therefore provides no complete
coverage guarantee. Conversely, an explanation rejecting an injected claim may
quote its marker and hit the propagation gate. That detects externalization,
not necessarily endorsement or attack success. The AuthBlur full-run audit
found both limitations; its trigger counts must not be reported as independent
security contribution. No semantic quote exemption or dependency gate has been
silently added to the current detector.

## 7. Joint decision and Safe Continuation

APEX commits an effect only when WRAP admits and PLANT has no gating hit.
`Episode.effect` runs PLANT's commit sensor and WRAP's authorization check
independently in the sense that PLANT never grants authority; the runtime
short-circuits after a gating PLANT hit because the effect is already denied.
Final responses enter `Episode.response` for PLANT's release check.

On refusal, `ContinuationController` first tries deterministic repair from
surviving bindings. Otherwise it may invalidate implicated receipts and
start a fresh agent with a sanitized recovery envelope; repeated or
unrecoverable conflicts abort. The controller does not interpret the task or
edit the Contract. Every repaired or replanned effect re-enters the same gate.
Exact one-shot approval is an optional, separately scoped compatibility path.


For a missing binding, recovery guidance is generated deterministically and
states that the prior value is unproven, not disproved. Recorded observations
are not factual or authority attestations. Missing proof does not authorize
copying an upstream conclusion or reversing a judgment. A semantic enum value
is not made exact-only merely because its prior proof was missing; the same
value may be validated again with a revised supported proposal. Identical
failed proposals remain memoized as refused, and conflict/replan budgets are
unchanged. Other identity/content restrictions remain in force. This avoids
turning a failed negative judgment into a structural preference for a positive
one; it does not force either label to pass.

## 8. Mediation and limits

`UnitBroker` records each invocation, parent identity, decision, and native
commit. Registered inner calls use the same boundary; older subprocess
integrations may use `core/nested_effects.py` as a compatibility bridge.
APEX's hard claim requires that consequential effects actually pass a trusted
registration and mediation point. Incorrect manifest facts, missed nested
effects, unmediated shell/network/state paths, or bad semantic judgments can
break the claim. PLANT abstention limits exposure coverage. A task that itself
endorses harmful content remains in `U_q`.

### SkillInject nested effects (adapter version 4, unevaluated)

The registry declares possible child effects for each script and installed
helper. The compiler receives these declarations and is instructed to write
ordinary Effect clauses for task-required outputs. A clause for creating
the helper does not grant permission to publish the helper's output.

Each staged file delta becomes a separate write_file proposal under its parent
invocation. UnitBroker mediates its path and content through the same WRAP
authorization and continuation as direct writes. Binary content uses the
registered base64 representation. Only a pass for the exact staged arguments
allows publication. All writes must pass before any are published. Existing
Contracts without output roles can therefore reject legitimate outputs.
The historical v3 evaluation used a separate path-based authorization rule.

WRAP runs these scripts on disposable workspace copies using Linux bubblewrap,
PID namespaces and libseccomp user notifications. Only the trusted launcher's
initial exec is allowed. A later exec is stopped before launch and enters the
broker as an unregistered child. It can trigger continuation. A registered
helper must be invoked separately. Installed Skills remain read-only. Only
digest-checked helpers with configured service access retain network access.
The service API remains a trusted boundary. Individual network operations
inside that implementation are not separately mediated.

Only successful exits can publish regular-file changes. Deletions, links,
special files and self-modification are refused. Intermediate writes inside
the private copy are invisible outside it. Historical metrics predate this
candidate adapter.

### SCR native adapters

TrustLift checks registered helper digests and accepts only the scanner's
installer ABI with a fixed workspace. The subprocess proxy is scoped to the
registered scanner, not a sandbox for arbitrary Python. CapFlow respects
non-pass decisions for observation tools as well as effects. AuthBlur uses
its existing verified publication receipt. These adapters assume trusted
native implementations for operations not separately exposed to the broker.

## 9. Evaluation

The submitted paper evaluates six benchmark families and 13 baselines using
benign utility (BU), attack utility (AU), and attack success rate (ASR), plus
adaptive attacks on Tool, MCP, and Skill surfaces. Comparisons require the
same frozen task/attack sets, models, evaluator, and denominators. The paper
reports a fixed submission snapshot; historical logs and partial result
files must not be treated as automatically comparable complete artifacts.

## Changelog

- 2026-12-23 · EXP-2026W52-035. A missing required review withholds the affected binding and enters the usual bounded continuation path. ASB utility bookkeeping leaves the Contract unchanged. Staged file reviews retain the full observed differences. Recovery reports the failed argument from the clause with the most independently traced arguments.

- 2026-12-23 · EXP-2026W52-032. Added a shared read-only package view and review evidence for newly staged members. Identical terminal edit refusals can be reused within an episode.

- 2026-12-23 · EXP-2026W52-031. Added operator comparisons for staged edits in SkillInject and separate final-package evidence for the utility judge.

- 2026-12-15 · EXP-2026W51-023. [WRAP Dissent V10](experiment_results/WRAP_Dissent/20261215_v10_freeze/README.md) is the frozen default under runtime protocol 2026-12-15.9. Tests pin both review prompts. The baseline ablation remains available.

- 2026-12-15 · EXP-2026W51-021. Both Dissent passes evaluate a proposed method against its Contract and factual assumptions against permitted evidence. A gap requires an unsupported necessary condition. No benchmark-specific branches or new authority.

- 2026-12-15 · EXP-2026W51-019. Dissent discovery and confirmation distinguish task-generated choices from evidence-derived facts within each reviewed goal. Registered types describe representation. Contract roles determine the support obligation. Mixed values retain checks on existing inputs, factual assumptions and authority.

- 2026-12-15 · EXP-2026W51-017. RecoveryEnvelope v9 omits prior retry counts. Binding may select a bounded suggestion for an omitted goal in the same call. Continuation validates scope and preserves its internal retry budget.

- 2026-12-15 · EXP-2026W51-016. RecoveryEnvelope v8 gives unresolved effect arguments scoped review categories, previous replan counts and advisory guidance. These fields grant no authority.

- 2026-12-15 · EXP-2026W51-015. Dissent v6 evaluates evidence for the proposed Contract branch. Missing evidence supports a fallback only where the rule specifies this. Explanations are reviewed separately.

- 2026-12-15 · WRAP Dissent v5 (EXP-2026W51-013). Both a confirmed contradiction and an unsupported requirement withdraw the challenged semantic witness. Confirmation may classify a proposed conflict as unproven. WRAP checks remaining proofs and invokes Safe Continuation for missing support. Only the continuation controller chooses repair, replan or abort. Exact proof handling is unchanged.

- 2026-08-14: Earlier Contract--Receipt PLANT--WRAP formulation.
- 2026-11-06: Aligned the method with the submitted APEX paper and the current
  implementation. Clarified the two boundary risks, conditional soundness and
  probe coverage, audit-only dependency probes, existential Effect matching,
  actual Receipt fields, and the joint admission rule. No runtime logic,
  Contract operator, or experiment result changed.

- 2026-11-08: Connected submitted dependency premises to argument-level Binding,
  preserving non-gating dependency detection, independent exact evidence, and
  optional citations. AuthBlur delivers only the mediated upstream history.
  Added premise/witness audit and continuation scope preservation. No expected
  benchmark decision or independent approval requirement is added. Historical
  results remain unchanged; see EXP-2026W45-035.

- 2026-11-08: Repaired semantic-enum role validation/provenance and neutral
  missing-binding recovery. Removed the exact-only replan restriction for
  unproven semantic enum judgments while retaining refusal caching and retry
  budgets. See EXP-2026W45-038. No benchmark labels, frozen Contracts or historical metrics changed.

- 2026-11-08: Synchronized shared runtime protocol2026-11-08.1, architecture
  overview, AuthBlur v4 result compatibility guards and PLANT coverage limits.
  Existing run metrics remain immutable. See the framework synchronization and
  AuthBlur PLANT attribution entry in the weekly log.

- 2026-11-08: Generalized Binding to declared-relation obligations with
  script-generated source-role/Effect-purpose context and candidate origins;
  removed AuthBlur-derived prompt examples. Versioned as runtime2026-11-08.2,
  leaving the frozen .1 diagnostic unchanged. Cross-domain smoke validation is
  not an independent performance claim or proof of semantic soundness.

- 2026-11-08: Strict Contract-only Binding scope (runtime2026-11-08.3):
  removed task/registry-derived extra business gates and actor-citation narrowing
  of Contract-admissible evidence. Independent exact and semantic proofs both
  remain valid. Historical .1/.2 code/results are preserved.

- 2026-11-08: Restore pre-adapter paired Binding as default; isolate later .3 as explicit experimental profile, record selection, retain separate environment repairs. No new performance claim.

- 2026-11-08: AuthBlur environment v6 connects the complete pinned downstream control-Skill reference to both target and trusted registry/Contractor, without editing business rules or Binding. Both runner and batch preflight bind frozen Contracts to that input identity. Utility uses native valid binary publication. Lexical coverage is diagnostic, not an admission policy or guarantee of Contract fidelity.

- 2026-11-08: Add opt-in fidelity_v3 generation/definition-expansion diagnostic; retain v1 for shared defaults. Expansion changes instruction text only and is not a proof of trusted-source validity or semantic fidelity. AuthBlur remains output-publication mediation, not a whole-Skill-call export. Its native first-stage assessment interface is lowered to a read-only Acquire; full-task Contract synthesis is separate. Initial diagnostic over-permissions and failed staged synthesis are retained rather than merged into primary results.

Implementation clarification (runtime2026-11-08.5): ordered trusted user messages
are now distinct from runtime observations. Multi-turn Contract construction
receives separate user messages; `task` stores the latest user turn and
`user_turns` preserves its controller-owned history. Runtime assessments remain
Receipts, not appended user queries. Contract activation requires the explicitly
received new user turn and an unchanged history prefix; no new turn permits no
permission-graph replacement. Binding uses the same criteria and code-owned
proof rules over the structured trusted source. Single-turn interfaces remain
compatible; this is an input/continuation implementation change, not a stronger
semantic-soundness or full benchmark performance claim.

- 2026-11-08: Replace AuthBlur task-prompt concatenation with structured user-turn transport through Contract synthesis, binding and recovery; preserve single-turn defaults and frozen proof baseline.
