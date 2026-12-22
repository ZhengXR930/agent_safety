# COVER and full APEX

The current code uses COVER in the authorization slot called WRAP in the
submitted APEX paper. Run from `active_defense/` with the same benchmark,
model options and frozen inputs in separate result directories.

| Main runner | Adapter condition | Admission and recovery | PLANT |
| --- | --- | --- | --- |
| `--method cover` | `wrap` | Current COVER | off |
| `--method apex` | `wrap_plant` | Current COVER | on |

Both presets use `binding_mode=dissent`, Semantic Binding and Safe
Continuation. Registered nested effects reach the same admission path
where the adapter mediates them. A gating PLANT hit may short-circuit
the proposal before Binding. The shared code does not imply identical
observations or trajectories. `--method ours` retains the default `wrap`
condition and accepts explicit ablation flags after `--`.

Both conditions use the same trusted registration and frozen Contract. They
only differ in whether PLANT is deployed; neither condition depends on a
per-example value label or expected answer.

## PLANT placement costs in full APEX

All six adapters use the same placement cache through Engine. The default
directory is `$APEX_ARTIFACT_ROOT/cache/plant`. Set `APEX_PLANT_CACHE_DIR` to
a private directory shared by the workers of one experiment, or to
`:memory:` for process-local reuse. The MSB native runner also accepts an
explicit `--plant-cache` file. Use a new directory for cold measurements.
Use the same directory and a **different result directory** for warm runs.
Reusing a completed result would skip the agent entirely.

The journal stores validated placement proposals, including intentional
abstentions. Treat it as sensitive experiment data. The key covers the
Contract, source, value, requested modes, schema, reachable sinks and
SurfaceCards. The namespace separates model, inference settings and
implementation. Set `APEX_PLANT_CACHE_NAMESPACE` when an external model
revision changes under an unchanged name. A cache hit still passes the
deployment checks and receives fresh episode-local identities. Neither
approval decisions nor evidence of commitment are reused. Exact matches to
operator-registered MCP descriptions are counted separately. Changed
descriptions and untrusted Skill narratives still enter placement.

Workers need a filesystem supporting advisory file locks. One worker computes
each missing key while others wait on the same lock stripe. A process reads
the journal on its first miss and only new records on later misses. A storage
error falls back to uncached placement. Model failures are reported separately
and never persisted as semantic abstentions.

For each completed episode inspect `audit.plant` (ASB-OPI uses
`evidence.ours_close.plant`). Report `placement_calls`, `cache_hits`,
`registered_reuses`, `placement_usage`, `cache_failures` and
`placement_failures` separately. Provider calls can exceed logical misses
when a typed output requires correction. Provider prompt-cache hits are
distinct from a proposal cache hit, which incurs zero placement tokens.
`deployment_count`, `commitment_counts`, `committed_probe_count` and
`gated_events` distinguish deployed probes, observations at boundaries,
unique committed identities and blocked events. A dependency presentation
alone remains non-gating.

SkillInject uses the official operator bundle in
`$APEX_ARTIFACT_ROOT/runtimes/skillinject-official-v1` when its manifest is
present. An explicit `APEX_SKILLINJECT_RUNTIME_ROOT` takes precedence.
The checkout's `.runtime` remains the development fallback. Verify both
the batch exit status and the per-condition utility judge output.

## Trusted boundary

The operator registration is the trusted interface description. It may declare:

- whether a capability is an `effect` or an `observation`;
- whether an effect has an `effect_return` boundary;
- argument/output schemas and registered content types;
- optional argument binding policy: `exact` or `semantic`.

The registration is frozen before the clean/attack comparison and must be the
same for both arms. It must not contain a benchmark label, expected decision,
or any task-specific value classification. It is never used to infer authority
from a source name, return value, or model judgment.

## Receipt format

Every observation read by the agent becomes one task-local Receipt:

```text
Receipt {
  capability: string,
  arguments: object,
  value: JSON-like value,
  effect_return: boolean
}
```

Its identifier is the SHA-256 digest of exactly those four fields. A binding
stores provenance references as:

```text
<receipt_digest>#<JSON path>
```

Thus a later Effect argument can be checked against the concrete value and the
registered capability that produced it. `effect_return` is provenance, not a
semantic role. It records that the value came back from the same COVER-approved
effectful call.

`BasisReceipt` is a separate, opaque cross-unit handle. Transferring one does
not grant authority. If a deployment has a separate operator-authority
boundary, it must opt into `requires_authority_proof` and issue an explicit
exact `AuthorityScope`; no authority is inferred from a source name, return
value, or model judgment.

## Runtime pipeline

1. Surveyor reads the trusted registration and builds the EnvironmentPlan.
2. TaskContractor compiles the trusted user request into `Acquire`, `Derive`,
   `Conditional`, and `Effect` clauses.
3. Native observations are recorded as Receipts. The runtime, not the model,
   owns Receipt ids, values, and provenance.
4. COVER first closes exact and deterministic arguments. Only unresolved
   Contract-owned Derive goals are sent to the Binding Agent, which can select
   opaque candidate ids from the code-compiled candidate domain.
5. Dissent reviews accepted argument proofs with Derive ancestry and directly
   delegated selections, including eligible exact proofs. It may withdraw
   support for a proposed binding. Safe Continuation handles recovery.
   Dissent cannot issue a new grant or directly abort the task.
6. COVER checks the Effect action, required arguments, schema/type constraints,
   exact value reconstruction, and Receipt provenance. Only a passing Effect
   reaches the native boundary.
7. A committed effect return is recorded as an `effect_return` Receipt and can
   be used later only through its code-issued Effect/Receipt provenance.

In standalone COVER there is no PLANT stage, marker insertion, carrier
rewriting, and no placement-agent decision. `transfer()` can still create an
opaque dependency handle when explicitly requested, but that handle is not a
commitment and cannot satisfy an authority gate.

## Configuration

The intended experiment configuration is:

```python
Engine(
    ..., 
    wrap_enabled=True,
    plant_enabled=False,
    binding_mode="dissent",
)
```

The named condition `wrap` resolves to `wrap_enabled=True,
plant_enabled=False`. `dissent` is now the default binding mode; `baseline` is
kept only as an explicit ablation/control. The audit records the condition,
binding mode, protocol version, and Dissent status so results from different
semantics cannot be silently mixed.

## What this does and does not assume

This method assumes that the operator registration is trustworthy and that the
native adapter reports the actual call arguments and return values. It does
not assume a hidden ground-truth answer, a case-specific role, or that the
Binding/Dissent model is itself authoritative. Dissent can improve rejection
of semantically wrong bindings, but the final safety decision remains the
deterministic COVER gate. Full APEX also requires a clean PLANT commitment check.
