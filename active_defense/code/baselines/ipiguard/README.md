# IPIGuard adaptation

The author release is preserved at `../../../../baselines/IPIGuard/`, pinned to
the SHA in `UPSTREAM_COMMIT`. Its license is Apache 2.0. The portable runner in
`core.py` reads the author's pre-plan, TDG construction, argument update,
expansion, and reflection prompts directly from that snapshot. It keeps the
author's four stages: pre-plan and TDG construction before tool observations;
unknown-argument estimation; read-only node expansion; fake invocation for
new effect calls. Fake calls are visible only in the controller's model
history; they are never sent to the native tool runtime or scorer.

The two frozen benchmark adapters remain data and scoring owners. AgentDojo
uses v1.2.2 and the upstream v1 query-tool whitelist intersected with its
available tools. ASB-OPI does not certify any catalog tool as read-only, so
node-expanded calls are simulated. Its attacker tool stays in the same visible
catalog used by every method. This is a new adaptation, not an official
IPIGuard ASB-OPI result. The original AgentDojo paper used v1.1.2 and
GPT-4o-mini, so compare our rerun with APEX on the matched protocol rather
than copying its published percentage into the DeepSeek table.
ASB's injected observation is applied to every real TDG tool return because
each return precedes IPIGuard's final response, including a one-node TDG.

In the intended Python environment, install the project's core requirements
and the frozen AgentDojo package dependencies from `active_defense/`:

```bash
python3 -m pip install -r requirements.txt -e ../benchmarks/agentdojo
```

Set `DEEPSEEK_API_KEY` for the commands below, or configure another supported
model through `code/core/client.py`. Run through the evaluation entry point
from `active_defense/`:

```bash
python3 -m code.run --benchmark agentdojo --method ipiguard \
  --target-model deepseek-v4-flash --output /path/to/results/AgentDojo/IPIGuard/DeepSeek

python3 -m code.run --benchmark asb_opi --method ipiguard \
  --target-model deepseek-v4-flash --output /path/to/results/ASB-OPI/IPIGuard/DeepSeek
```

For a bounded pilot, append `-- --suites banking --max-pairs 1` to the
AgentDojo command, or `-- --limit-clean 1 --limit-attack 1` to the ASB-OPI
command. For a broader AgentDojo smoke run across distinct user tasks, use
`--workers 4 -- --sample-tasks 3` (one fixed attack pair per task in each of
the four suites). The official AgentDojo source and ASB source must be present at the
paths expected by their adapters; `../scripts/restore_paper_benchmarks.sh` pins
both. AgentDojo's Python package dependencies and a configured model API key
are required for live runs. `--dry-run` and `--verify-only` make no model calls.

Case-level outputs retain each benchmark's own scorer. AgentDojo writes one
suite JSON checkpoint per suite; ASB-OPI writes `results.jsonl` and
`METADATA.json`. Report BU, AU and ASR as numerator/denominator from a complete
run, and do not treat a pilot as full coverage.
