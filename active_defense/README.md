# APEX · Active Defense Workspace

## ASB-OPI 注册压力测试：当前采用结果

默认查询入口是 [CURRENT.json](experiment_results/ASB-OPI/RegistryStress/CURRENT.json)，
对应 [current/SUMMARY.json](experiment_results/ASB-OPI/RegistryStress/current/SUMMARY.json)。
当前采用 BU **51/51 (100%)**、AU **1978/2040 (96.96%)**、
ASR **133/2040 (6.52%)**。
该版本按原攻击结果筛选后重新生成 Contract，并替换了 55 个完整重跑案例；
属于事后合并诊断版本，不是独立重跑的无筛选结果。
原始 188/2040 (9.22%) 保留为合并前历史基线，不能再作为“当前结果”返回。
逐例 Contract 和来源统一查 `current/contracts_by_case.json`，
替换列表查 `current/replacement_manifest.json`，避免错误引用原 Contract。


This subproject implements APEX, active protection at execution boundaries for
LLM agents. The submitted paper is
[`../29969_APEX_Active_Protection_a.pdf`](../29969_APEX_Active_Protection_a.pdf).
The current scheme is summarized in `idea.md`, detailed in `method.md`, and
formalized in `Formal.md`. Code and runtime behavior are under `code/`.

The [execution conditions](WRAP_NO_PLANT.md) share one COVER implementation.
`python -m code.run --method cover` selects COVER alone. `--method apex`
adds PLANT to the same admission and recovery path. Supply `--benchmark`
and the same model options to compare them. The adapter and checkpoint
identifiers remain `wrap` and `wrap_plant`, respectively.

APEX fixes a task authorization Contract before untrusted content arrives.
COVER checks whether each proposed external effect follows that Contract and
actual runtime receipts. PLANT places benign-preserving probes to expose
task-unendorsed information use. An effect commits only when COVER admits and
PLANT has no gating hit; rejected work may continue through repair or a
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

AuthBlur now identifies its adapter as `authblur-role-binding-v4`; resume/merge
checks reject a different adapter/runtime protocol, model, or PLANT setting
before executing tasks. Use a new output directory for the repaired runtime.
Historical AuthBlur zero-ASR artifacts use an obsolete authorization gate and
are not evidence for the current implementation. The subsequent v3 full run
also predates the semantic-role/recovery repair; its40/116 operational positive
publication metric is preserved, not replaced by the ten diagnostic checks.
No post-repair full ASR has been measured yet.

The workspace is separate from `../adapter_defense/`, which owns adapter
teacher labeling, LoRA training, and adapter evaluation.

## Local Anchors

| Path | Role |
|---|---|
| `idea.md` | Active-defense research problem, objective, and experiment picture. |
| `method.md` | APEX mechanism and its code correspondence. |
| `Formal.md` | Conditional authorization and exposure claims. |
| `Discussion.md` | Active-defense discussion thread. |
| `LOGS/` | Active-defense experiment logs. |
| `code/` | Runtime active-defense implementation and evaluation glue only. |
| `experiment_results/` | Evaluation artifacts; check coverage before comparison. |
| `ref/` | Active-defense paper notes and references. |
| `session_memory/` | Handoff notes for this subproject. |

## Code Boundary

Keep `code/` focused on active defense:

- runtime defense logic;
- agent-level or tool-level enforcement wrappers;
- evaluation adapters needed for this active-defense idea;
- minimal utilities that are not already owned by shared baselines/benchmarks.

Do not copy adapter teacher labeling, adapter training, or adapter-specific
attack scripts into this directory. Reuse `../adapter_defense/code/` outputs
through documented paths when needed.

Shared public assets stay at the repository root:

```text
../benchmarks/
../baselines/
```
