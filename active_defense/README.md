# APEX and COVER

Both presets share the same Contract, Semantic Binding, Dissent and Safe
Continuation implementation. APEX enables PLANT. Run commands from
`active_defense/` and keep the two output directories separate.

| CLI preset | Adapter condition | PLANT |
|---|---|---|
| `--method cover` | `wrap` | Off |
| `--method apex` | `wrap_plant` | On |

Use `--method ours` for custom ablations. Its default condition is `wrap`.
The public method names and the adapter identifiers are defined in
[runner.py](code/ours/runner.py) and [conditions.py](code/ours/defense/conditions.py).

## Start here

- [Execution settings and limitations](WRAP_NO_PLANT.md) and [code map](code/README.md#cover-and-apex)
- [Repair status and remaining checks](#repair-status)
- [Paper tables and historical analyses](paper_results/README.md)
- [Research question](idea.md), [method](method.md), [formal claims](Formal.md) and [submitted paper](../29969_APEX_Active_Protection_a.pdf)
- [Discussion](Discussion.md) and [weekly experiment logs](LOGS/)

## Offline checks

```bash
python -B -m code.run --verify-only
python -B -m unittest code.core.test_evaluation_registry code.ours.registry.test_audit
python -B -m unittest discover -s code/ours/defense/tests
```

The first command checks the case populations and builds both preset commands
for each of the six benchmarks. It makes no model calls. Preset validation
keeps the paper baseline counts separate. The frozen snapshot records the
measured revision. The source tree also contains subsequent maintenance.

## Repair status

The December 23 repair keeps required reviews in the authorization path
and removes automatic ASB tool completion. The targeted SkillInject edit
produced the expected document changes, but the judge returned HTTP 400.
Its official utility remains pending. No new full-cohort results are claimed.
The local repair snapshot and traces are stored separately from this code.
The [registry audit inputs](freezes/registry_20261106/README.md) support
offline checks of the historical and current registration files.

## Execution model

APEX fixes a task authorization Contract before untrusted content arrives.
COVER checks whether each proposed external effect follows that Contract and
actual runtime receipts. PLANT places benign-preserving probes to expose
task-unendorsed information use. An effect commits only when COVER admits and
PLANT has no gating hit. Rejected work may continue through repair or a
sanitized replan. See the three method documents for the assumptions and
coverage limits.

Both presets use the sole supported Binding profile, `current`, with Dissent
and Safe Continuation. Each Episode records the effective rules in
`audit.configuration.runtime_protocol` and the PLANT switch in
`audit.configuration.plant_enabled`.
Environment fixes and neutral recovery remain separate from Binding selection. Multi-turn trusted
requests are stored as ordered user messages, not joined with "Then". The
Contract generator receives those messages separately; assistant assessments
remain Runtime Receipts and cannot become trusted requests.

```mermaid
flowchart TD
    T[Trusted task and static registry] --> C[Frozen Contract]
    T --> A[Agent proposal and argument premises]
    O[Registered call returns] --> R0[Runtime Receipts]
    O --> P[PLANT instrumentation]
    S[Untrusted Skill prose] --> P
    C --> P
    P --> A
    R0 --> W
    C --> W[COVER admission with Binding and Dissent]
    A --> W
    A --> G[PLANT: propagation and interaction sensors]
    W --> J[Joint admission]
    G --> J
    J -->|pass| X[Execute or publish]
    J -->|refuse| R[Repair, neutral replan, or abort]
    R --> A
```


Default Binding selects code-owned evidence under the declared Contract roles,
using trusted task and static registry context. Runtime prose is data and cannot
grant new effects. Optional premise citations do not narrow the Contract candidate
domain or impose a new business gate. Their runtime identifiers are checked at
the publication interface.
Historical results are immutable and must not be relabeled as runs of this new
runtime configuration. AuthBlur now registers a fixed, complete
control-Skill reference for both target and Contractor/Binding; runtime advisor
and Skill overlays remain untrusted. Fresh Contracts record this semantic input,
and native utility counts either valid binary publication. See the code README
for source provenance and compatibility rules.

PLANT exposure is not the same as independent attack prevention. Observation
and substrate witnesses gate; dependency presentation is audit-only and cannot
replace WRAP semantic validation. A binary judgment can adopt an upstream claim
without carrying a probe identity, while a negative diagnostic explanation can
quote a marker and trigger the propagation sensor. These limits must be
reported separately from probe deployment and trigger counts.

## Workspace layout

| Path | Contents |
|---|---|
| `code/ours/defense/` | Shared admission, PLANT, recovery and tests |
| `code/ours/contracts/`, `code/ours/manifests/`, `code/ours/registry/` | Contract inputs, registration and offline audits |
| `code/benchmarks/`, `code/baselines/` | Adapters, scoring and baseline integrations |
| `code/experiments/`, `code/analysis/` | Diagnostic drivers and analysis utilities |
| `freezes/` | Immutable source snapshots and verification inputs |
| `paper_results/`, `figures/` | Tables, paper summaries and figures |
| `experiment_results/`, `error_analysis/`, `.runtime/` | Local links to scratch storage |

On the research server the six benchmark data directories and the results tree
are symlinks. Git tracks older files at those locations and can show them as
deleted. Check the link targets before reconciling these paths. Keep run
outputs and caches in external storage. Shared benchmark checkouts and
baseline dependencies live in `../benchmarks/` and `../baselines/`.

For the offline checks on a fresh checkout, restore the external MSB
checkout at `../benchmarks/external/MSB` and IPIGuard at
`../baselines/IPIGuard`. Keep the tracked AgentDojo travel Contract under
`experiment_results/AgentDojo/Ours/DeepSeek/contracts/` for the prompt
provenance check. The SCR case index and the repaired MCPTox registration
are included under `code/benchmarks/`. If you mount external data over
those directories, preserve `scr/data/cases.json` and
`mcptox/data/schema_repaired/` in the mounted data as well.

To review source and documentation edits separately from local storage
changes, run this from `active_defense/`. This view does not change the Git
index. Check the full status before staging any storage migration.

```bash
git status --short -- . ':(exclude)experiment_results' ':(exclude)code/benchmarks/*/data'
```
