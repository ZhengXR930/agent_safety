#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../../.." && pwd)"
SCRATCH_ROOT="${APEX_SCRATCH:-/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/apex_baseline_sources}"
PYTHON_BIN="${COMPOSKILL_PYTHON:-/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/conda/bin/python3.12}"

export APEX_REPO_ROOT="${APEX_REPO_ROOT:-$REPO_ROOT}"
export APEX_SCRATCH="$SCRATCH_ROOT"
export APEX_TOKEN_FILE="${APEX_TOKEN_FILE:-/cs/academic/phd3/xinrzhen/xinran/token.txt}"
export COMPOSKILL_OUTPUT_DIR="${COMPOSKILL_OUTPUT_DIR:-$SCRATCH_ROOT/experiments/composkill_formal_ready_20261223}"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "CompoSkill requires Python 3.12; interpreter not found: $PYTHON_BIN" >&2
  exit 2
fi

exec "$PYTHON_BIN" "$SCRIPT_DIR/run_nanobot_pair.py" "$@"
