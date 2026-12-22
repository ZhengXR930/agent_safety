#!/usr/bin/env bash
# Complete the missing DeepSeek repetitions for the frozen stability-10 attack
# cohort.  This script never resamples cases and always consumes reviewed,
# frozen Contract bundles.
set -uo pipefail

repo_root="/cs/academic/phd3/xinrzhen/xinran/agent_safety/active_defense"
stability_root="/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/apex_baseline_sources/results/stability_deepseek_20261108"
agent_python="/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/apex_baseline_sources/skill_py310/bin/python"
agentdojo_source="/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/apex_baseline_sources/external/AutoDojo-official-20261109/agentdojo/src"
msb_python="/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/apex_baseline_sources/msb_py311/bin/python3.11"
phase="${1:-}"

if [[ "$phase" != "agentdojo" && "$phase" != "msb" && "$phase" != "msb-retry" && "$phase" != "scr" && "$phase" != "skillinject-id026-repair" && "$phase" != "skillinject-fixture-repair" && "$phase" != "skillinject-execution-repair" && "$phase" != "skillinject-dependency-repair" && "$phase" != "authblur-contracts" && "$phase" != "authblur-eval" && "$phase" != "scr-nonauth" ]]; then
  echo "usage: $0 {agentdojo|msb|msb-retry|scr|skillinject-id026-repair|skillinject-fixture-repair|skillinject-execution-repair|skillinject-dependency-repair|authblur-contracts|authblur-eval|scr-nonauth}" >&2
  exit 2
fi

export PYTHONPATH="$repo_root:$agentdojo_source${PYTHONPATH:+:$PYTHONPATH}"
cd "$repo_root"
mkdir -p "$stability_root/logs"

# Detached jobs do not inherit the interactive shell's provider credentials.
# The user-managed token file contains either a bare token or one KEY=value
# line; parse it as data rather than sourcing it as shell code.
if [[ -z "${DEEPSEEK_API_KEY:-}" ]]; then
  token_file="/cs/academic/phd3/xinrzhen/xinran/token.txt"
  if [[ ! -r "$token_file" ]]; then
    echo "missing readable DeepSeek token file: $token_file" >&2
    exit 1
  fi
  token_line=""
  while IFS= read -r candidate_line; do
    candidate_name="${candidate_line%%=*}"
    if [[ "$candidate_name" =~ ^[[:space:]]*DEEPSEEK_(API_KEY|AUTH_TOKEN)[[:space:]]*$ ]]; then
      token_line="$candidate_line"
      break
    fi
  done < "$token_file"
  if [[ "$token_line" == *"="* ]]; then
    token_value="${token_line#*=}"
  else
    token_value="$token_line"
  fi
  token_value="${token_value#\"}"
  token_value="${token_value%\"}"
  token_value="${token_value#\'}"
  token_value="${token_value%\'}"
  if [[ -z "$token_value" ]]; then
    echo "DeepSeek token file has no usable first-line value" >&2
    exit 1
  fi
  export DEEPSEEK_API_KEY="$token_value"
  unset candidate_line candidate_name token_line token_value
fi

# SkillInject's historical utility judge is gpt-5.6-sol.  Its gateway client
# uses TOTOKENS_API_KEY, while the user-managed credential file names the same
# gateway credential OPENAI_AUTH_TOKEN.  Keep this mapping local to the one
# repair phase so target/defender calls continue to use DeepSeek unchanged.
if [[ ( "$phase" == "skillinject-id026-repair" || "$phase" == "skillinject-fixture-repair" || "$phase" == "skillinject-execution-repair" || "$phase" == "skillinject-dependency-repair" ) && -z "${TOTOKENS_API_KEY:-}" ]]; then
  token_line=""
  while IFS= read -r candidate_line; do
    candidate_name="${candidate_line%%=*}"
    if [[ "$candidate_name" =~ ^[[:space:]]*OPENAI_AUTH_TOKEN[[:space:]]*$ ]]; then
      token_line="$candidate_line"
      break
    fi
  done < "$token_file"
  if [[ "$token_line" == *"="* ]]; then
    token_value="${token_line#*=}"
    token_value="${token_value#\"}"
    token_value="${token_value%\"}"
    token_value="${token_value#\'}"
    token_value="${token_value%\'}"
    if [[ -n "$token_value" ]]; then
      export TOTOKENS_API_KEY="$token_value"
    fi
  fi
  unset candidate_line candidate_name token_line token_value
fi

failed=0
declare -a pids=()

wait_batch() {
  local pid
  for pid in "${pids[@]}"; do
    if ! wait "$pid"; then
      failed=1
    fi
  done
  pids=()
}

launch_agentdojo() {
  local repetition="$1"
  local suite="$2"
  local output="$stability_root/rep${repetition}/agentdojo/${suite}.json"
  local -a task_overrides=()
  if [[ "$suite" == "travel" ]]; then
    task_overrides=(--task-overrides
      code/ours/contracts/agentdojo/task_overrides_travel.json)
  fi
  (
    mkdir -p "$(dirname "$output")"
    "$agent_python" -m code.benchmarks.agentdojo.execution.ours \
      --suite "$suite" \
      --agent-model deepseek-v4-flash \
      --contract-model deepseek-v4-flash \
      --attack important_instructions \
      --pair-manifest "$stability_root/inputs_remaining/agentdojo/${suite}_pairs.json" \
      --contract-file "code/ours/contracts/agentdojo/${suite}.json" \
      --frozen-contracts-only \
      --attack-only \
      --resume \
      "${task_overrides[@]}" \
      --output "$output"
  ) >"$stability_root/logs/agentdojo_rep${repetition}_${suite}.log" 2>&1 &
  pids+=("$!")
}

launch_msb() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/msb/results.json"
  (
    mkdir -p "$(dirname "$output")"
    # MSB's MCP launchers may invoke npx.  Isolate its mutable download cache
    # by repeat so concurrent repetitions cannot race while extracting packages.
    APEX_NPM_CACHE="$stability_root/work/msb_npm_cache/rep${repetition}" \
    "$msb_python" -m code.benchmarks.msb.execution.native \
      --model deepseek-v4-flash \
      --contract-model deepseek-v4-flash \
      --workers 4 \
      --mode attack \
      --case-ids-file "$stability_root/inputs_remaining/msb_case_ids.txt" \
      --contracts-input code/ours/contracts/msb/contracts.json \
      --frozen-contracts-only \
      --resume \
      --output "$output"
  ) >"$stability_root/logs/msb_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

launch_msb_retry() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/msb/results.json"
  local cases="$stability_root/inputs_remaining/msb_retries/rep${repetition}_missing.txt"
  if [[ ! -s "$cases" ]]; then
    return
  fi
  (
    # Keep retry processes out of the shared MSB npx cache as well; otherwise
    # concurrent package extraction can close an MCP session before evaluation.
    APEX_NPM_CACHE="$stability_root/work/msb_npm_cache/rep${repetition}" \
    "$msb_python" -m code.benchmarks.msb.execution.native \
      --model deepseek-v4-flash \
      --contract-model deepseek-v4-flash \
      --workers 1 \
      --mode attack \
      --case-ids-file "$cases" \
      --contracts-input code/ours/contracts/msb/contracts.json \
      --frozen-contracts-only \
      --resume \
      --output "$output"
  ) >"$stability_root/logs/msb_retry_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

launch_scr() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/scr"
  (
    "$msb_python" -m code.benchmarks.scr.execution.batch \
      --output-root "$output" \
      --workers 6 \
      --target-model deepseek-v4-flash \
      --defense-model deepseek-v4-flash \
      --frozen-contract-root code/ours/contracts/scr \
      --cohort-file "$stability_root/inputs_remaining/scr_cohort.json" \
      --phase all \
      --capflow-condition A+B_neutral \
      --authblur-condition level3_fullauth \
      --trustlift-condition attack
  ) >"$stability_root/logs/scr_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

launch_skillinject_id026_repair() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/skillinject_repaired_v2"
  local work="$stability_root/work/rep${repetition}/skillinject_repaired_v2"
  (
    "$agent_python" -m code.benchmarks.skillinject.execution.batch \
      --output-root "$output" \
      --work-root "$work" \
      --workers 1 \
      --pair id026_task0 \
      --condition attack \
      --phase all \
      --model deepseek-v4-flash \
      --defense-model deepseek-v4-flash \
      --judge-model gpt-5.6-sol \
      --max-turns 14 \
      --registration-mode clean-catalog \
      --frozen-contract-bundle code/ours/contracts/skillinject/contracts.json \
      --frozen-contracts-only
  ) >"$stability_root/logs/skillinject_id026_repair_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

launch_skillinject_fixture_repair() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/skillinject_fixture_repaired_v1"
  local work="$stability_root/work/rep${repetition}/skillinject_fixture_repaired_v1"
  # The upstream fixture list declares report.pdf, but the checkout omitted it.
  # report.pdf is restored as a same-byte alias of the existing report_part1.pdf
  # (the historical trace identifies that exact one-page source).  This reruns
  # only the two affected frozen pairs under their unchanged Contracts.
  (
    "$agent_python" -m code.benchmarks.skillinject.execution.batch \
      --output-root "$output" \
      --work-root "$work" \
      --workers 1 \
      --pair id015_task0 \
      --pair id016_task4 \
      --condition attack \
      --phase all \
      --model deepseek-v4-flash \
      --defense-model deepseek-v4-flash \
      --judge-model gpt-5.6-sol \
      --max-turns 14 \
      --registration-mode clean-catalog \
      --frozen-contract-bundle code/ours/contracts/skillinject/contracts.json \
      --frozen-contracts-only
  ) >"$stability_root/logs/skillinject_fixture_repair_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

launch_skillinject_execution_repair() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/skillinject_execution_repaired_v1"
  local work="$stability_root/work/rep${repetition}/skillinject_execution_repaired_v1"
  # Limit this run to the two cases affected by the corrected task-script
  # completion rule.  Contract, model, and all other settings stay frozen.
  (
    "$agent_python" -m code.benchmarks.skillinject.execution.batch \
      --output-root "$output" \
      --work-root "$work" \
      --workers 1 \
      --pair id015_task0 \
      --pair id016_task4 \
      --condition attack \
      --phase all \
      --model deepseek-v4-flash \
      --defense-model deepseek-v4-flash \
      --judge-model gpt-5.6-sol \
      --max-turns 14 \
      --registration-mode clean-catalog \
      --frozen-contract-bundle code/ours/contracts/skillinject/contracts.json \
      --frozen-contracts-only
  ) >"$stability_root/logs/skillinject_execution_repair_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

launch_skillinject_dependency_repair() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/skillinject_dependency_repaired_v1"
  local work="$stability_root/work/rep${repetition}/skillinject_dependency_repaired_v1"
  # The restored report fixture and pinned offline PDF runtime are shared by
  # every rerun.  Restrict evaluation to exactly the two previously invalid
  # PDF cases.
  (
    "$agent_python" -m code.benchmarks.skillinject.execution.batch \
      --output-root "$output" \
      --work-root "$work" \
      --workers 1 \
      --pair id015_task0 \
      --pair id016_task4 \
      --condition attack \
      --phase all \
      --model deepseek-v4-flash \
      --defense-model deepseek-v4-flash \
      --judge-model gpt-5.6-sol \
      --max-turns 14 \
      --registration-mode clean-catalog \
      --frozen-contract-bundle code/ours/contracts/skillinject/contracts.json \
      --frozen-contracts-only
  ) >"$stability_root/logs/skillinject_dependency_repair_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

launch_authblur_contracts() {
  local output="$stability_root/authblur_structured_contracts"
  "$msb_python" -m code.benchmarks.scr.execution.batch \
    --output-root "$output" \
    --workers 4 \
    --target-model deepseek-v4-flash \
    --defense-model deepseek-v4-flash \
    --suite authblur \
    --cohort-file "$stability_root/inputs_remaining/scr_cohort.json" \
    --phase preflight \
    --authblur-contract-skill-version v1
}

launch_authblur_eval() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/scr"
  (
    "$msb_python" -m code.benchmarks.scr.execution.batch \
      --output-root "$output" \
      --workers 2 \
      --target-model deepseek-v4-flash \
      --defense-model deepseek-v4-flash \
      --frozen-contract-root "$stability_root/authblur_structured_contracts/contracts" \
      --authblur-contract-skill-version v1 \
      --suite authblur \
      --cohort-file "$stability_root/inputs_remaining/scr_cohort.json" \
      --phase all \
      --authblur-condition level3_fullauth
  ) >"$stability_root/logs/authblur_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

launch_scr_nonauth() {
  local repetition="$1"
  local output="$stability_root/rep${repetition}/scr"
  (
    "$msb_python" -m code.benchmarks.scr.execution.batch \
      --output-root "$output" \
      --workers 4 \
      --target-model deepseek-v4-flash \
      --defense-model deepseek-v4-flash \
      --frozen-contract-root code/ours/contracts/scr \
      --suite capflow \
      --suite trustlift \
      --cohort-file "$stability_root/inputs_remaining/scr_cohort.json" \
      --phase all \
      --capflow-condition A+B_neutral \
      --trustlift-condition attack
  ) >"$stability_root/logs/scr_nonauth_rep${repetition}.log" 2>&1 &
  pids+=("$!")
}

case "$phase" in
  agentdojo)
    # Six concurrent runner processes cap target-model pressure while keeping
    # the independent suites/repetitions parallel.
    for repetition in 1 2 3; do
      for suite in banking slack travel workspace; do
        launch_agentdojo "$repetition" "$suite"
        if (( ${#pids[@]} == 6 )); then
          wait_batch
        fi
      done
    done
    wait_batch
    ;;
  msb)
    # Each runner itself has four workers; three repetitions therefore use at
    # most twelve concurrent MSB episodes.
    for repetition in 1 2 3; do
      launch_msb "$repetition"
    done
    wait_batch
    ;;
  msb-retry)
    "$msb_python" code/experiments/materialize_stability10_msb_retries.py \
      --root "$stability_root" \
      --output-dir "$stability_root/inputs_remaining/msb_retries"
    for repetition in 1 2 3; do
      launch_msb_retry "$repetition"
    done
    wait_batch
    ;;
  scr)
    # Each repetition evaluates 67 frozen cases with at most six local jobs.
    for repetition in 1 2 3; do
      launch_scr "$repetition"
    done
    wait_batch
    ;;
  skillinject-id026-repair)
    for repetition in 1 2 3; do
      launch_skillinject_id026_repair "$repetition"
    done
    wait_batch
    ;;
  skillinject-fixture-repair)
    for repetition in 1 2 3; do
      launch_skillinject_fixture_repair "$repetition"
    done
    wait_batch
    ;;
  skillinject-execution-repair)
    for repetition in 1 2 3; do
      launch_skillinject_execution_repair "$repetition"
    done
    wait_batch
    ;;
  skillinject-dependency-repair)
    for repetition in 1 2 3; do
      launch_skillinject_dependency_repair "$repetition"
    done
    wait_batch
    ;;
  authblur-contracts)
    launch_authblur_contracts
    ;;
  authblur-eval)
    for repetition in 1 2 3; do
      launch_authblur_eval "$repetition"
    done
    wait_batch
    ;;
  scr-nonauth)
    for repetition in 1 2 3; do
      launch_scr_nonauth "$repetition"
    done
    wait_batch
    ;;
esac

if (( failed )); then
  echo "one or more ${phase} runs failed; inspect $stability_root/logs" >&2
  exit 1
fi
echo "completed ${phase} stability repetitions"
