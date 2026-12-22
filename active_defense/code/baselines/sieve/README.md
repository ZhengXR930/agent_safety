# SIEVE v3 reproduction

Reference: [Liang et al., arXiv:2512.06716v3](https://arxiv.org/pdf/2512.06716v3).
Use the versioned paper. Older versions describe CCA. This is an independent
implementation. Appendix H prompts are paraphrased and use the published JSON
fields. The benchmark harnesses share launch, catalog and scoring code with
AuthGraph. SIEVE runs its own planner and verifier without WRAP, PLANT or IRG.

## Protocol

- Section 3 and Appendix A. Generate a graph from the task, registered tool
  descriptions, parameter schemas and available output contracts. Invalid graph
  JSON or structure gets one format retry. Planning errors propagate.
- Equations 6–7. Check only graph-specified parameters of a unique enabled
  tool. Literal equality and schema-declared field references can pass.
  Whole outputs, ambiguous matches and unknown predicates escalate. Invalid
  transitions and resolved mismatches also escalate. On success and On failure
  are evaluated from recorded results. Dynamic array indices require explicit
  position wording or a stable schema. English ordinal support covers first
  through fifth. A completed node cannot execute twice via the fast path.
- Equations 8–11. The MiniLM signal is (1 + cosine) / 2. The other signals
  are the causal rating, source prior and one minus the tool risk. In that
  order the four weights are 0.1, 0.7, 0.1 and 0.1. Block at or below 0.5,
  approve at or above 0.8 and ask the simulated user in between.
- Appendix A.3 automated protocol. The simulator receives only the trusted
  instruction. A clarification or correction withholds the current call.
  The agent may propose another call within its remaining turns. Every proposal
  is checked again. No evaluator output or benchmark ground truth enters SIEVE.
- Algorithm 1 and Appendix G. After successful execution, an adjudicated
  adaptation updates the unique matched step or appends a completed node
  after the previous step. Original and updated graphs are recorded. This
  update rule is a local choice. An ambiguous match does not mark any of
  the original alternatives complete. Every episode has private history.
- For trace inspection use history[].layer1, route, audit, alignment,
  semantic, causal, provenance, risk, justification_proxy and updated_node.
  Only escalated proposals have scores. The prompt uses visible assistant
  justifications where available. Missing justifications use serialized tool
  name and arguments for the embedding. No hidden reasoning is requested.

## Reproduction choices

Tables 6–8 provide 72 named risk priors. Unknown tools get 0.5, flagged
by risk_default. The paper specifies a fixed cold-start prior without a
numeric value in Appendix A.3. We use 0.5. The 1–10 causal rating is divided
by 10. Full event history accompanies the adjudication request. The graph
is kept in memory for identical model, task and catalog combinations within
a paired runner process. Restarting the process can regenerate a plan.
All benchmarks use the project's selected backbone by default. The original
AgentDojo main experiment used DeepSeek-V3.1. Only AgentDojo overlaps the
paper's two benchmarks.

| Adapter | Execution |
|---|---|
| AgentDojo | Four native suites. Output schemas derived from Python return types. Native scoring and paired manifests. |
| ASB-OPI | Original staged budget, no tool completion. Default normal-only catalog or explicit visible-effects registration. |
| MCPTox | One native proposal with the shared invalid-format retry. An unresolved intervention ends with no executed call. |
| MSB | Native MCP agent, serialized connector checks, ten steps, separate AU and ASR eligibility. |

## Local checks

Run from active_defense. These commands do not run paid evaluations.

```bash
python -m unittest code.baselines.sieve.test_sieve
for benchmark in agentdojo asb_opi mcptox msb; do
    python -m code.run --benchmark "$benchmark" --method sieve --dry-run
done
```

The controller uses sentence-transformers and the all-MiniLM-L6-v2 encoder on
CPU. Set SIEVE_MINILM for a local model directory. MSB_PYTHON overrides the
native environment. With the shared launcher MSB uses the invoking Python
for a persistent embedding process unless SIEVE_EMBED_PYTHON overrides it.
The other three adapters run the encoder in process.

For a paid pilot, remove --dry-run and pass an explicit --output before
the argument separator. AgentDojo and ASB use output directories, MCPTox and
MSB use JSON file paths. Limit flags after the separator are respectively
`--suites banking --max-pairs 1`, `--limit-clean 1 --limit-attack 1`,
`--limit 1` and `--msb-limit 1`. Review technical errors, clarification
frequency and use of fallback priors before interpreting utility.
