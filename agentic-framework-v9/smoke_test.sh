#!/usr/bin/env bash
set -euo pipefail
BASE="${BASE:-http://127.0.0.1:8000}"

for op in ADD SUBTRACT MULTIPLY DIVISION MEAN MAX; do
  echo "Submitting $op on 3, 5"
  RESPONSE=$(curl --fail-with-body -sS -X POST "$BASE/task" \
    -H 'Content-Type: application/json' \
    -d "{\"x\":3,\"y\":5,\"op\":\"$op\"}")
  TASK_ID=$(printf '%s' "$RESPONSE" | python3 -c 'import json,sys; print(json.load(sys.stdin)["task_id"])')
  for _ in {1..20}; do
    RESULT=$(curl --fail-with-body -sS "$BASE/task/$TASK_ID")
    STATUS=$(printf '%s' "$RESULT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')
    if [[ "$STATUS" == "completed" || "$STATUS" == "failed" ]]; then
      break
    fi
    sleep 1
  done
  echo "$RESULT"
  if [[ "$STATUS" != "completed" ]]; then
    echo "FAIL: $op task status $STATUS" >&2
    exit 1
  fi
done

echo 'All six operation smoke tests completed.'
