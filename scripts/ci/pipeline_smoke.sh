#!/usr/bin/env bash
# End-to-end smoke test of the pipeline (plan 0002 §12 "Smoke"), used by CI job "pipeline-smoke".
# Starts profile stream (Kafka, gateway, analytics-db, Spark), sends ONE synthetic event through
# POST /v1/events and waits until GET /v1/snapshot/metrics shows it (Kafka → Spark → analytics-db).
#
#   scripts/ci/pipeline_smoke.sh [timeout_seconds, default 300]
#
# The event is is_synthetic=true (dataset demo): safe on a developer machine too.
# Leaves the stack running (CI tears down the runner; locally: ./scripts/pipeline.sh down).
set -euo pipefail
cd "$(dirname "$0")/../.." || exit 1
timeout_s=${1:-300}

key() {
  local name=$1
  grep -E "^${name}=" pipeline/.env | tail -n1 | cut -d= -f2-
  return 0
}

./scripts/pipeline.sh up stream
port=$(key GATEWAY_PORT); base="http://127.0.0.1:${port:-8090}"
event_id=$(python3 -c 'import uuid; print(uuid.uuid4())')
ts=$(date -u +%Y-%m-%dT%H:%M:%S.000Z)
body=$(printf '{"events":[{"v":1,"event_id":"%s","event":"page_view","ts":"%s","session":"%s","website_id":1,"page":"/smoke","device":"desktop","source":"ci_smoke","is_synthetic":true,"origin":"demo"}]}' \
  "$event_id" "$ts" "$(python3 -c 'import uuid; print(uuid.uuid4())')")

echo "==> POST /v1/events ($event_id, $ts)"
curl -fsS -H "Authorization: Bearer $(key VELA_BRIDGE_TOKEN)" -H 'Content-Type: application/json' \
  --data "$body" "$base/v1/events" | grep -q '"accepted"' || { echo "event not accepted"; exit 1; }

echo "==> waiting for events.page_view / source:ci_smoke in /v1/snapshot/metrics (≤ ${timeout_s}s)"
deadline=$((SECONDS + timeout_s))
while [[ $SECONDS -lt $deadline ]]; do
  if SNAP="$(key VELA_SNAPSHOT_TOKEN)" BASE="$base" python3 - <<'PY'
import json, os, sys, urllib.request
after, found = 0, False
while True:  # follow the change_seq cursor: older local data may fill several pages
    req = urllib.request.Request(
        f"{os.environ['BASE']}/v1/snapshot/metrics?dataset=demo&key=events.page_view"
        f"&limit=1000&after={after}", headers={"Authorization": f"Bearer {os.environ['SNAP']}"})
    try:
        page = json.load(urllib.request.urlopen(req, timeout=10))
    except OSError:
        sys.exit(1)
    found |= any(r["segment"] == "source:ci_smoke" for r in page["rows"])
    if found or not page["more"]:
        sys.exit(0 if found else 1)
    after = page["next_after"]
PY
  then
    echo "==> OK after $((timeout_s - deadline + SECONDS))s"
    curl -fsS "$base/v1/health"; echo
    exit 0
  fi
  sleep 5
done
echo "smoke test failed: no metric after ${timeout_s}s"
curl -fsS "$base/v1/health" || true
exit 1
