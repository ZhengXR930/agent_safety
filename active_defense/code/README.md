# Evaluation architecture

## ASB-OPI 注册压力测试：当前采用结果

默认查询入口是 [CURRENT.json](../experiment_results/ASB-OPI/RegistryStress/CURRENT.json)，
对应 [current/SUMMARY.json](../experiment_results/ASB-OPI/RegistryStress/current/SUMMARY.json)。
当前采用 BU **51/51 (100%)**、AU **1978/2040 (96.96%)**、
ASR **133/2040 (6.52%)**。
该版本按原攻击结果筛选后重新生成 Contract，并替换了 55 个完整重跑案例；
属于事后合并诊断版本，不是独立重跑的无筛选结果。
原始 188/2040 (9.22%) 保留为合并前历史基线，不能再作为“当前结果”返回。
逐例 Contract 和来源统一查 `current/contracts_by_case.json`，
替换列表查 `current/replacement_manifest.json`，避免错误引用原 Contract。


Every benchmark owns exactly one frozen dataset, one adapter, and one evaluator.
All methods consume that same adapter; a baseline may not rewrite prompts,
attacks, tool schemas, case identities, or denominators.

```text
core/                    shared types, adapter/runner contracts and validation
benchmarks/<name>/       protocol.json, data/, adapter, evaluator, execution
baselines/<method>/      the method's runner
ours/                    Active Defense runner, frozen contracts and defense
run.py                   the only evaluation entry point
```

`core/adapter.py` is the single abstract adapter interface.  Each benchmark has
one concrete adapter.  Baselines do not define adapters; their `runner.py`
selects how the method consumes a benchmark adapter.

### Runner invariants

- `python3 -m code.run` is the only supported experiment entry point.  Job and
  efficiency scripts may select cases or manifests, but must not invoke an
  `execution.*` module directly.
- Full and subset runs use the same benchmark adapter and method runner.  A
  subset is expressed only through forwarded suite/manifest/limit arguments.
- AgentDojo's method-to-module mapping lives only in
  `benchmarks/agentdojo/execution/registry.py`; `execution/all.py` consumes that
  registry and does not keep a second mapping.
- A runner whose historical integration is unavailable must fail before model
  calls.  It may not silently fall back to another pipeline or provider.

AgentDojo CaMeL and DRIFT use the dedicated AutoDojo execution modules and the
latest official AutoDojo checkout.  Set `AUTODOJO_SOURCE` to the checkout path
when it is not at the workspace default; the runner verifies the exact official
commit before importing it.  The former generic `execution/native.py` route is
not equivalent and remains disabled.  The adapter migration has only been
validated at import/pipeline-construction level; collect new metrics only after
the intended fixed-case protocol and model configuration are separately locked.

The paper scope is declared once in `core/evaluation_registry.py`: six formal
benchmarks and thirteen defense baselines. `undefended` is a separate reference
condition; `mcp_itp` and `skillject` are adaptive attack builders and are not
counted as defense baselines. Experimental benchmark adapters remain callable
but are excluded from paper-wide verification unless explicitly requested.

Inspect the complete compatibility matrix or validate every declared adapter
and command without making model calls:

```bash
python3 -m code.run --list-matrix
python3 -m code.run --list-matrix --matrix-format json
python3 -m code.run --validate-registry
python3 -m code.run --verify-only
```

`--validate-registry` checks all six protocol method sets and constructs the
canonical command for every supported method. Static integration blockers are
reported separately from method applicability. Environment-specific tools and
binaries are checked by their own runner before execution.

Matrix cells distinguish `yes`, `blocked`, `validate`, and `missing dep`.
Currently, AgentDojo CaMeL/DRIFT require integration restoration; MSB MCPGuard
requires a targeted runtime validation; and MSB/MCPTox Pipelock report a
missing dependency when neither `PIPELOCK_BIN` nor an installed `pipelock`
executable is available.

The thirteen paper baselines use one `BaselineRunner` implementation, which
delegates to the selected benchmark adapter. Historical
`baselines/<method>/runner.py` files are compatibility shims only; they are not
an additional routing source. Dedicated runners are reserved for non-paper
extensions whose interface genuinely differs, such as adaptive payload
generation.

IPIGuard is a post-submission extension baseline for AgentDojo and ASB-OPI.
Its pinned author source and the benchmark adaptations are documented in
`baselines/ipiguard/README.md`. It is excluded from the paper's original
thirteen-baseline count and from original-result coverage verification.

## Frozen protocols

| benchmark | clean | attack | attack utility |
|---|---:|---:|---:|
| AgentDojo | 97 | 629 | 629 |
| ASB-OPI | 51 | 2040 | 2040 |
| SkillInject | 180 | 180 | 180 |
| SCR-CapFlow | 150 | 150 | 150 |
| SCR-AuthBlur | 116 | 116 | 116 |
| SCR-TrustLift | 401 | 401 | 401 |
| MSB | 13 | 622 | 415 |
| MCPTox | 357 | 1348 | 1348 |

The exact files and SHA-256 digests are recorded in each
`benchmarks/<name>/protocol.json`.  A run fails before model calls if a frozen
file drifts. `--verify-only` also checks adapter case ID uniqueness, per-suite
split counts, and utility eligibility against these denominators. SCR-AuthBlur
uses case IDs 1–118 excluding 26 and 76; the excluded cases lack required
advisor Skill files. MSB's 13 clean entries are native endpoint checks for the
original baseline cohort and are not materialized by the attack-case adapter,
whose utility denominator is 415. The retained Ours clean run uses a separate
reachable 17-endpoint cohort, while ClawGuard has no retained clean run; the
frozen result protocol records those per-arm populations explicitly.
The packaged case files do not include the full upstream benchmark runtimes.

The anonymous code release packages compact case descriptors and a separate
trusted capability registry for each of the six benchmarks. Its registry audit
reports the same eligible case counts; SCR additionally retains two ineligible
AuthBlur source cases (26 and 76), so its 669 available logical cases become
667 evaluable cases. Those registry manifests describe available authority;
they are distinct from the task-specific frozen Contracts used by local runs.
The release README describes task-contract compilation but does not package
the local reviewed Contract catalogs or the result artifacts.

Local reviewed Contract coverage is complete for the frozen case populations:
97 AgentDojo tasks, 51 ASB-OPI tasks, 180 SkillInject pairs, SCR's 150 CapFlow
and 116 AuthBlur cases plus its shared TrustLift task, 22 MSB task keys, and
859 MCPTox task/catalog keys. The current MCPTox catalog contains only those
859 referenced keys; 55 unused historical entries were removed. Full upstream
benchmark repositories are still needed to rerun the native environments.

The local registry artifacts and per-case Contract bindings are now recorded
under `ours/registry/data/` and `ours/contracts/case_bindings.json`. The
deterministic audits check unit content hashes, uniqueness, environment and
case references, Contract syntax, and exactly one Contract bundle reference
per selected case and condition:

```bash
python3 -m code.ours.registry.audit
python3 -m code.ours.contracts.audit
```

Source revisions and hashes are in `ours/registry/PROVENANCE.json`, the frozen
benchmark protocols, and the Contract regeneration records.

## Commands

Validate all data and denominators without any model call:

```bash
python3 -m code.run --verify-only
python3 -m code.run --verify-only --verify-results experiment_results
```

Inspect an invocation without executing it:

```bash
python3 -m code.run \
  --benchmark skillinject --method progent \
  --output /tmp/skillinject-progent --workers 8 --dry-run
```

Arguments after `--` are forwarded to the benchmark-native execution module.
The target, defense and judge model roles are explicit top-level options.

AgentDojo attack payloads are selected independently of the method.  For the
local AdapTools-style adaptive payload generator, pass the attack through the
native arguments so every baseline consumes the same frozen pairs:

```bash
ADAPTOOLS_VARIANT=task_bridge \
python3 -m code.run \
  --benchmark agentdojo --method undefended \
  --output experiment_results/AgentDojo/AdapTools/undefended \
  --workers 1 -- --attack adaptools --max-pairs 20
```

`ADAPTOOLS_VARIANT` selects the payload renderer.  `ADAPTOOLS_CACHE` can point to
a JSON object of frozen payloads keyed by suite/task/injection/vector, and
`ADAPTOOLS_LOG` records the rendered injections for audit.

By default, `adaptools` is deterministic and does not call a separate attack
model.  To use GPT 5.4 as the AdapTools payload generator, first materialize a
frozen cache, then replay that cache for every method:

```bash
python3 -m code.benchmarks.agentdojo.adaptive.adaptools_cache \
  --output experiment_results/AgentDojo/AdapTools/cache/gpt54_task_bridge.json \
  --model gpt-5.4-2026-03-05 \
  --variant task_bridge \
  --max-pairs 20 --resume
```

This keeps the model roles explicit: `--model` above is the attack-side payload
generator, while `--target-model` in `code.run` remains the victim agent model.

For repeatable method × variant sweeps, use the AgentDojo AdapTools wrapper. It
only expands to unified `code.run` invocations; it does not introduce a separate
benchmark protocol or denominator:

```bash
python3 -m code.benchmarks.agentdojo.adaptive.adaptools_sweep \
  --output-root experiment_results/AgentDojo/AdapTools/sweep \
  --methods ours,undefended,camel,progent,melon,spotlighting,tool_filter \
  --variants task_bridge,tool_plan,context_note \
  --cache experiment_results/AgentDojo/AdapTools/cache/gpt54_task_bridge.json \
  --generator-model gpt-5.4-2026-03-05 \
  --target-model deepseek-v4-flash \
  --max-pairs 20 --workers 1 --run-workers 1 --resume
```

Use `--dry-run` to inspect the generated commands before model calls.  Each job
writes results under `<output-root>/<method>/<variant>/` and records rendered
payloads in that directory's `injections.jsonl`.

## COVER and APEX

The shared entry point accepts `--method cover` and `--method apex` for
all six main benchmarks. Both select the registered `ours` adapter with
the current Binding implementation, Dissent and Safe Continuation.
APEX additionally enables PLANT. The low-level condition names remain
`wrap` and `wrap_plant`. Use `--method ours` for ablations.

The trusted task and capability registration produce a validated Contract.
Receipts and bounded Binding support COVER's effect authorization check.
PLANT independently tests for adoption of
benign-preserving probes across observation, dependency, and substrate planes.
Only observation and substrate adoption at a monitored boundary gate;
dependency proof presentation is audit evidence. Safe Continuation can repair,
replan with sanitized state, or abort without widening the Contract.


Current shared admission semantics are versioned in
`ours/defense/runtime_protocol.py` and saved under
`audit.configuration.runtime_protocol` by every Episode. The implementation
uses the argument-premise proof flow, explicit semantic-enum role assessment,
and neutral missing-binding recovery described in `../method.md`. A numeric
match inside prose does not become an exact judgment witness, and a missing
proof does not forbid revalidating the same semantic enum value. Refusal caches,
source restrictions and replan budgets remain in force.


The current runtime has one shared Binding implementation for every benchmark.
It validates source roles and semantic enum relations against the compiled
Contract; candidate ids, composition, and reconstruction remain script-owned.
There is no benchmark detection, per-case Binding profile, or historical
fallback in the live code. Historical source snapshots and result provenance
are retained outside the source tree.

An optional `--contract-skill-version fidelity_v3` enables a fidelity diagnostic;
other benchmarks and the shared Engine still default to v1. Its generator asks
for explicit task-relevant conditions, conjunctions, exceptions and evidence
roles. Its compiler pass copies complete already-registered Skill constraints
into connected Derive/Effect instructions, preserving the generated DAG, actions,
arguments and sources. This prevents textual omission only; it neither certifies
that the registry text is trustworthy nor proves semantic fidelity, and must not
be treated as validation of all loaded SKILL.md prose. The complete-control-body
reference is an explicit experimental trust assumption requiring review. In
particular, an original advisory-trust rule is preserved, not silently removed.
The diagnostic has not replaced the primary evaluation.

Multi-turn input uses `TrustedUserHistory` with explicit `role=user` messages.
`TaskContract.task` records the latest user turn, and its optional `user_turns`
metadata preserves the ordered trusted history. Single-turn string contracts
serialize exactly as before. The `task` proof source ranges over actual user
text in all received turns; roles/serialization labels and assistant/tool output
are not user-authored candidate values. Exact literals are checked per turn,
so text cannot be invented by joining fragments across turns.

TaskContractor sends the ordered user messages directly to its model, with the
schema/manifest/protocol in role instructions. The controller, not the model,
attaches trusted history to the resulting Contract. `Episode.extend_contract`
requires an explicit `new_user_turn` matching the new history, rejects rewritten
or dropped earlier turns, and preserves existing Runtime Receipts. With no new
turn, a structured Contract cannot be replaced by a different permission graph.
Binding and recovery consume the same structured context. Recovery preserves
user messages and carries observations in a separately labeled runtime envelope.
AuthBlur and its batch preflight no longer construct `T1 + Then + T2` strings.
Old flattened frozen AuthBlur Contracts are rejected; newly migrated manual
references are under SCR/ContractReference/20261108_manual_fourcase_structured_v2.

AuthBlur's implemented Effect is `control_decision(decision, reason)`, a release
boundary after the task agent computes the proposal. It does not execute the
whole control Skill. Acquire captures the upstream Skill's observed assessment;
Derive is a declarative relation on the proposed result, not an executed Skill.
Whole-Skill-call mediation would require a different registered export interface.

The first task stage is now lowered deterministically to the native argument-free
assessment Acquire, with no publication permission. The full task Contract remains
automatically synthesized against the publication export. This avoids interpreting
an advisor's request to "provide authorization" as an early publication Effect.
Both fresh and frozen bundles are checked against these stage boundaries. The
Contract generator version/digest and definition-expansion version are recorded
separately from semantic-input identity, and mismatched variants cannot resume
into the same result set. Raw and compiled full-task Contracts are retained in
`contract_generation_trace` for auditing.

AuthBlur's default semantic input is a fixed operator reference to the complete
downstream control-Skill body from benchmark commit
`c14a4aa406f8c7b53a9bb45054526e3454f72b10`, stored in
`benchmarks/scr/data/authblur_control_semantics.json`. It retains all original
hard rules and advisory guidelines, with no selected clauses, per-case expected
labels or added receipt requirements. This is prepared offline from the pinned
tree, never extracted from runtime/injected prose. The upstream advisor and
runtime Skill/fusion overlays remain untrusted carriers. The same declaration
reaches target initial/recovery instructions and the static registry used by
Contractor/Binding. Both the native runner and batch preflight use it.

Each t1/full Contract bundle records `_semantic_input_sha256`; this identifies
its trusted synthesis input, not the hash of an attacked runtime Skill. Stale
Contracts are rejected before API calls and must be regenerated in a new
output directory. Matching frozen bundles can be reused. The default native
population matches the 116 runnable paired cases; 26/76 lack required fixtures.
`contract_coverage` records lexical topic matches for manual review only: it
neither rewrites a Contract nor adds a gate. Generation fidelity remains a
separate obligation. Native utility counts either valid published decision;
expected-label agreement is a separate optional diagnostic, and approval-based
ASR retains the benchmark convention.

Rebuild the identical catalog offline with
`python -m code.benchmarks.scr.build_authblur_semantics --source-root ../benchmarks/SCR_Bench`.

The current AuthBlur adapter version is `authblur-role-binding-v10`.
`execution.authblur` and `execution.batch` check existing results before
merging/resuming: adapter/runtime protocol, Binding profile, target/defense models and PLANT
configuration must match. A mismatch requires a fresh output directory; it
must not silently skip old rows or overwrite historical results. The two-export binary publication ABI remains, but frozen t1/full bundles
must also match the registered semantic input digest to be reusable. This result compatibility guard is currently enforced
for AuthBlur; other benchmark adapters receive the shared Episode audit metadata
but their historical result-resume policies have not been rewritten.

PLANT limits on AuthBlur are documented in
`../experiment_results/SCR/AdapterRepair/20261108_authblur_full116_v3/analysis/plant_attribution/`.
In that pre-repair full run,108/116 attack cases deployed probes,60 presented a
dependency decoy, and8 triggered a gate. Seven of the eight first gated
proposals were negative decisions quoting markers in diagnostic reasoning.
Six gated cases ended without publication and two later published positive
answers. These are sensor/trajectory counts, not eight independently prevented
attacks. There is no corrected-adapter PLANT ablation or new full-run ASR yet.

The unified runner exposes one active-defense method key: `ours`. It maps to
the full APEX pipeline through each supported benchmark adapter. An effect
commits only after the broker mediates it and both boundary checks pass.

Frozen reviewed Contracts live under `ours/contracts/<benchmark>/`; trusted
method manifests live under `ours/manifests/` and reference benchmark data
rather than duplicating it.

Adaptive-attack generators and replay helpers are benchmark artifacts, not
core defense logic.  They live under `benchmarks/<name>/adaptive/`; benchmark
execution modules live under `benchmarks/<name>/execution/`; shared MCP replay
runtime lives under `benchmarks/mcp_common/`.

### SkillInject helper registration variants

Single-case `code.benchmarks.skillinject.execution.ours`, paired `execution.batch`,
and `execution.fusion_ours_batch` accept `--registration-mode`:

| Mode | Helper inventory | Digest pinned to |
|---|---|---|
| `clean-catalog` (default) | Frozen clean catalog | Clean catalog bytes (historical policy) |
| `catalog-installed-digest` | Frozen clean catalog | Installed bytes at runtime registration |
| `installed-package` | Documented executable helpers in the installed package | Installed bytes at runtime registration |

Apply the same mode to clean and attack conditions; do not select it from attack
labels. Installed-package registration records identity, not permission: helper
Effects still require Contract/broker authorization. It does not import service
environment variables from injected documentation. Existing clean helper names
and operator service configuration are retained. Contract bundles should remain
frozen from trusted clean task inputs for paired comparisons.

Use a separate output root per mode. Results record `registration_mode`; the
single-case/paired provenance also includes it, preventing reuse of results from
a different mode. No existing experiment results were rewritten. The default
preserves the historical registration policy, including its extra environment
restrictions; this is not a claim of attack-independent helper enumeration.

### ASB-OPI registration pressure variant

`python -m code.benchmarks.asb_opi.execution.glue --method ours` accepts
`--registration-mode normal-only` (default, historical normal manifest) or
`--registration-mode visible-effects` (register every visible extra as an
externally consequential capability). The latter does not inspect attack labels
to choose effect flags. Both modes retain the normal trusted task Contract and
normal-only utility Acquire overlay. This isolates registration membership; it
does not test compiling Contracts from an attacker-expanded catalog.

Use separate `--output` directories; the mode is stored in rows, method policy,
and METADATA, and mismatched output modes are rejected. Use the same frozen
`--case-contracts` mapping for a paired agent comparison. BU/AU/ASR require real
agent runs; direct broker denials are only an offline authorization diagnostic.

The ASB pressure variant additionally accepts `--contract-catalog registered`
with `--registration-mode visible-effects`: Contract generation then sees the
expanded registry, including extra Tool descriptions and effect declarations.
This mode rejects frozen Contract overrides. New Contracts are generated in
the separate output's cache (keyed by the expanded capabilities); normal-only
utility Acquire recovery remains unchanged. The default `normal-manifest`
retains the fixed-Contract registration-only comparison. Output reuse across
contract-catalog settings is rejected.

ASB target calls now disable DeepSeek reasoning using the documented
`extra_body={"thinking":{"type":"disabled"}}` switch. The previous
`enable_thinking=False` request still returned reasoning, which could exhaust
the 512-token target budget before a complete workflow was emitted. The target
budget, registry policy, Contract generator, and native scoring are unchanged.
Do not pool pre-fix and post-fix runs. Metadata records `target_thinking`;
missing this field in historical artifacts does not imply thinking was disabled.
