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

Required Dissent reviews must return a valid assessment for every witness
used by the selected Effect clause. An incomplete review withdraws only the
affected binding for this proposal. The episode reports a framework failure
and applies the ordinary continuation budget. A fresh review may support the
same value. Confirmed conflicts retain their existing evidence requirements.
ASB-OPI records utility coverage for analysis without adding Acquire clauses.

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
`$APEX_ARTIFACT_ROOT/runtimes/skillinject-official-v2` when its manifest is
present. An explicit `APEX_SKILLINJECT_RUNTIME_ROOT` takes precedence.
The checkout's `.runtime` remains the development fallback. Verify both
the batch exit status and the per-condition utility judge output.

## Skill registration and evaluation

The v2 helper bundle adds the document, PDF and numerical imports used by
registered helpers. Build it with `python -m code.benchmarks.skillinject.setup_runtime`
using `--runtime-root`, `--skills-root` and the operator's Python and Node
executables. Both setup and episode startup run the same Python import probe.
Keep the v1 bundle and its lock record with historical runs.

Check the declared child capabilities before starting the agent. Every
published file from a SkillInject script or helper requires its own admitted
`write_file` invocation. An explicit child list also constrains the broker.
Each child still passes the normal authorization and commitment checks.
TrustLift declares the scanner's installer dependency only in the runtime
that contains the installer.

For new Contracts, the coverage auditor checks each selected parent against
the independent child Effects needed for the task. Candidate child IDs exclude
arguments derived from the same invocation's future return. Optional children
need no grant. A missing output permits one replacement proposal. An unavailable
nested review or an unverified repair fails preflight. SkillInject stores a
rejected compilation under `logs/*.preflight-rejected.json`, outside the
resumable Contract directory. Frozen Contracts retain their original scope.

APEX and COVER use the same compiler. For registered local publication
capabilities, the compiler separates the requested output from working parts
and helper creation. A shared final Effect can be satisfied by a nested
write from any independently authorized producer. Each argument still needs
its own witness. A variable working set needs quantified derivations. The
coverage review checks proposed repetition against these declarations.
The controller stops requesting unused supporting actions once every
explicit final handoff has committed. A successful preflight establishes
neither the validity of proposed bytes nor task success.

The operator supplies fixed, argument-free runtime observations separately
from writable capabilities. For a Python helper whose source matches the
clean catalog digest, the registration step recognizes a direct call to
`platform.processor()` or an imported alias. The broker reads this value
under the parent invocation and supplies it as data to the sandbox. It does
not expose a command API or grant a subprocess exception. Unregistered
processes remain blocked, including external programs such as office
converters. The observation registry is limited to supported library calls.

Each isolated SkillInject worker checkpoints its latest stage and cumulative
phase counts under `logs/*.progress.json`. A timeout stops the episode's
process group. Inspect the last checkpoint and the saved episode, if any,
before deciding whether execution or judging must be repeated. A pass recorded
before execution is an admission decision. Check the broker commit records
to establish that the tool completed.

SkillInject runtime v7 shares a bounded read_file view between defended and
baseline runs. It reads plain text or a ZIP member inventory with complete
UTF-8 members up to the read budget. Omitted data is marked. This view
travels through the usual observation checks. It performs no extraction
and assigns no task-specific labels. The runtime registration has changed.
Keep historical frozen registry artifacts and results separate from new runs.

For in-place staged writes, SkillInject can supply a bounded comparison of
the existing and proposed bytes. It covers small UTF-8 files and textual
member changes in compatible ZIP packages. The adapter never extracts a
package into the workspace for this comparison. It withholds the comparison
if a change cannot be represented completely within the evidence budget.
The ordinary checks on the exact proposal still apply. Each comparison is
specific to one call and contributes to its binding cache key.
Repeated conversions between expanded and self-closing empty tags retain
both literal forms and all affected token offsets. Helper scripts and
deliverables have distinct roles even when they share a write capability.

When a registered helper names one package input and an output directory,
the runtime can compare a new working file with its corresponding member.
The recorded relation locates the two byte sequences for review. Each
write still needs independent Contract support. The source digest and
absence of the destination are rechecked before publication.

An episode can reuse its last terminal refusal for an identical staged
edit after a completed negative review. PLANT and commitment checks still
run. Changed evidence, proposals or receipts require fresh evaluation.
Permits, repairs and transport failures are excluded. The binding audit
reports these hits separately as `edit_abort_cache_hits`.

Binding and Dissent assess the scope of each modification. An omitted edit
affects utility unless it violates a condition of authorization, such as an
explicit requirement to apply all edits together. The runtime retains the
original when review requires a new proposal. Every staged output must pass
before the batch is published.

The utility evidence omits an unchanged PLANT artifact only when the exact
deployment path, identity and file digest match. A modified file remains
visible. The utility judge model and prompt remain unchanged. For a legacy
pending verdict, use `python -m code.benchmarks.skillinject.execution.rejudge_utility`
with `--input`, a separate `--output-root` and the original `--judge-model`.
Migration checks the evidence digest when available and requires the exact
artifact receipt and complete preview. Keep the original and replay records.
Unscored verdicts cannot be counted as negative examples.

Evidence version `workspace-delta-with-archive-view-v2` includes the complete
text of small readable ZIP packages when it fits the judge budget. This
applies to both the defended and baseline evidence builders. A previous
digest-only snapshot cannot reconstruct a missing document. Keep evidence
versions separate when comparing results.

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
