#!/usr/bin/env bash
# Run the mesh0 QA audit suites (tests/agentic/README.md "Running").
#   tests/agentic/run.sh                       # oracle unit tests, harness smoke tests, every suite
#   tests/agentic/run.sh mesh_controls ui      # chosen lanes (directories of tests/agentic/suites/)
#   tests/agentic/run.sh harness               # the harness's own tests (smoke included)
#   tests/agentic/run.sh oracles               # pytest tests/agentic/oracles/tests
#   tests/agentic/run.sh corpus                # pytest tests/corpus
#   tests/agentic/run.sh mesh_controls --grep B01   # only tests whose name matches
# Env: MESH0_QA_BUDGET_SCALE (multiply budgets), MESH0_QA_CHROMIUM (browser binary), MESH0_QA_SERVER_SLOTS (default 2).
# The services the audit starts run with the per-part cap at its 1,000,000 ceiling (harness/servers.ts auditPartCap);
# MESH0_MAX_TETS_PER_PART overrides it, MESH0_QA_PRODUCT_CAP=1 keeps the service's own default (the pilot does).
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

lanes=(); grep=""
while (($#)); do
  case "$1" in
    --grep) grep="$2"; shift 2 ;;
    --grep=*) grep="${1#--grep=}"; shift ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) lanes+=("$1"); shift ;;
  esac
done
all=0
if ((${#lanes[@]} == 0)); then
  all=1
  lanes=(oracles harness)
  [[ -d tests/corpus ]] && lanes=(corpus "${lanes[@]}")
  for d in tests/agentic/suites/*/; do [[ -d "$d" ]] && lanes+=("$(basename "$d")"); done
fi

status=0
run() { echo "=== $*"; "$@" || status=1; }
node_tests() {
  local files=("$@")
  ((${#files[@]})) || return 0
  local args=(--test --test-concurrency=1 --test-reporter=spec)
  [[ -n "$grep" ]] && args+=(--test-name-pattern="$grep")
  run node "${args[@]}" "${files[@]}"
}

for lane in "${lanes[@]}"; do
  case "$lane" in
    oracles)
      if [[ -d tests/agentic/oracles/tests ]]; then run python3 -m pytest -q tests/agentic/oracles/tests ${grep:+-k "$grep"}
      else echo "=== oracles: tests/agentic/oracles/tests not present, skipped"; fi ;;
    corpus)
      if [[ -f tests/corpus/test_corpus.py ]]; then run python3 -m pytest -q tests/corpus ${grep:+-k "$grep"}
      else echo "=== corpus: tests/corpus/test_corpus.py not present, skipped"; fi ;;
    harness)
      shopt -s nullglob; node_tests tests/agentic/harness/*.test.ts; shopt -u nullglob ;;
    *)
      dir="tests/agentic/suites/$lane"
      if [[ ! -d "$dir" ]]; then echo "unknown lane '$lane' (no $dir)"; status=2; continue; fi
      shopt -s nullglob
      node_tests "$dir"/*.test.ts
      py=("$dir"/test_*.py); ((${#py[@]})) && run python3 -m pytest -q "$dir" ${grep:+-k "$grep"}
      shopt -u nullglob ;;
  esac
done
((all)) && echo "results: docs/qa-audit/raw/*.json"
exit $status
