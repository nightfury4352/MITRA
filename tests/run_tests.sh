#!/usr/bin/env bash
# Run every test against throwaway databases (Claude and Zoho simulated, nothing billed). macOS / Linux.
cd "$(dirname "$0")/.."
PY="${TALENTFLOW_VENV:-.venv}/bin/python"
[ -x "$PY" ] || { echo "Run ./run.sh once first (it sets up Python)."; exit 1; }
TMP="$(mktemp -d)"; failed=0
for t in tests/test_*.py; do
  db="$TMP/$(basename "$t" .py).db"
  if out=$(TALENTFLOW_DB="$db" "$PY" "$t" 2>&1); then echo "PASS  $(basename "$t")"
  else echo "FAIL  $(basename "$t")"; echo "$out"; failed=$((failed+1)); fi
done
rm -rf "$TMP"
[ "$failed" -eq 0 ] && echo "All tests passed" || { echo "$failed test file(s) failed"; exit 1; }
