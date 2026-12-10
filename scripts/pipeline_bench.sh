#!/usr/bin/env bash
# =============================================================================
# Pipeline benchmark and restart test (plan 0002 §12: BD-04, BD-06). Needs a running
# profile stream or full (./scripts/pipeline.sh up stream). Re-runnable; synthetic data only.
#
#   scripts/pipeline_bench.sh [--visits N] [--kill-stream SECONDS]
#
# 1. latency: one probe event POSTed to the gateway, time until /v1/snapshot/metrics shows it
# 2. load: ONE 5-minute window of synthetic traffic (generator `benchmark`, --minutes 5,
#    default 20 000 visits ≈ 100 000 events), produced straight to Kafka. One window ending
#    now: every event is inside the stream's 10-minute watermark, so all of them must be
#    counted (a longer history would be partly late: plan P6). No --seed: a fixed seed repeats
#    the event_ids of the previous run, which the stream rightly drops as duplicates.
# 3. drain: time until the windows query has processed every Kafka offset (lag 0)
# 4. exactness: what Σ events.<event> (segment all, dataset demo) over the benchmark windows
#    grew by must equal the number of events sent: nothing lost, nothing counted twice.
# --kill-stream S: `docker kill` the Spark driver S seconds into the drain, restart it;
#    step 4 then proves the checkpoint replay double-counts nothing (BD-04).
#
# Prints a summary block for docs/reports/pipeline-benchmark.md. Run it twice in a row only
# after the next 5-minute boundary (each run owns one window).
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1

visits=20000; kill_after=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --visits) visits=$2; shift 2 ;;
    --kill-stream) kill_after=$2; shift 2 ;;
    *) sed -n '3,22p' "$0"; exit 1 ;;
  esac
done

dc() { docker compose --project-directory pipeline -f pipeline/docker-compose.yml "$@"; }
key() {
  local name=$1
  grep -E "^${name}=" pipeline/.env | tail -n1 | cut -d= -f2-
  return 0
}
sql() { ./scripts/pipeline.sh sql -Atc "$1" </dev/null; }
health() { curl -fsS "$base/v1/health"; }
field() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

port=$(key GATEWAY_PORT); base="http://127.0.0.1:${port:-8090}"
health >/dev/null || { echo "gateway not answering: ./scripts/pipeline.sh up stream"; exit 1; }

# ---- 1. latency probe --------------------------------------------------------------------
probe_source="bench_$(date -u +%H%M%S)"
probe=$(printf '{"events":[{"v":1,"event_id":"%s","event":"page_view","ts":"%s","session":"%s","website_id":1,"page":"/bench","device":"desktop","source":"%s","is_synthetic":true,"origin":"demo"}]}' \
  "$(python3 -c 'import uuid; print(uuid.uuid4())')" "$(date -u +%Y-%m-%dT%H:%M:%S.000Z)" \
  "$(python3 -c 'import uuid; print(uuid.uuid4())')" "$probe_source")
t0=$(date +%s.%N)
curl -fsS -H "Authorization: Bearer $(key VELA_BRIDGE_TOKEN)" -H 'Content-Type: application/json' \
  --data "$probe" "$base/v1/events" >/dev/null
until [[ "$(sql "SELECT count(*) FROM v_metric WHERE segment = 'source:$probe_source'")" != 0 ]]; do
  sleep 0.5
done
latency=$(python3 -c "print(f'{$(date +%s.%N) - $t0:.1f}')")
echo "latency: probe visible in the snapshot after ${latency} s"

# ---- 2. load -----------------------------------------------------------------------------
window=$(python3 -c "from datetime import datetime, UTC, timedelta
n = datetime.now(UTC).replace(second=0, microsecond=0); n -= timedelta(minutes=n.minute % 5)
print((n - timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M:%S'))")
window_sum() {
  sql "SELECT coalesce(sum(numerator), 0)::bigint FROM v_metric WHERE dataset = 'demo'
    AND segment = 'all' AND metric_key LIKE 'events.%' AND window_start >= '$window'
    AND window_start < timestamp '$window' + interval '10 minutes'"
}
before=$(window_sum)  # other demo data (and the probe) already in these windows
gen_log=$(mktemp)
./scripts/pipeline.sh gen benchmark --minutes 5 --volume "$visits" 2> "$gen_log" >/dev/null \
  || { cat "$gen_log"; exit 1; }
sent=$(grep -oE '^[0-9]+ events sent' "$gen_log" | cut -d' ' -f1)
gen_rate=$(grep -oE '\(([0-9]+)/s\)' "$gen_log" | tr -dc '0-9')
t_sent=$(date +%s.%N)
echo "load: $sent events for window $window UTC produced at ${gen_rate}/s"

# ---- 3. drain (optionally killing the Spark driver) ----------------------------------------
killed=""
max_lag=0
while true; do
  lag=$(health | field '["lag"]' 2>/dev/null || echo None)
  [[ "$lag" =~ ^[0-9]+$ ]] && (( lag > max_lag )) && max_lag=$lag
  elapsed=$(python3 -c "print(int($(date +%s.%N) - $t_sent))")
  if [[ -n "$kill_after" && -z "$killed" && $elapsed -ge $kill_after ]]; then
    echo "kill: docker kill the stream driver at ${elapsed} s (lag $lag), then start it again"
    sid=$(dc ps -q stream); docker kill "$sid" >/dev/null; docker start "$sid" >/dev/null
    killed=$elapsed
  fi
  [[ "$lag" == 0 && $elapsed -gt 5 ]] && break
  (( elapsed > 900 )) && { echo "drain: still lag $lag after 15 min"; exit 1; }
  sleep 2
done
drain=$(python3 -c "print(f'{$(date +%s.%N) - $t_sent:.0f}')")
echo "drain: lag 0 after ${drain} s (max lag seen ${max_lag})"

# ---- 4. exactness ------------------------------------------------------------------------
sleep 35  # one more trigger: the last batch's upserts are committed
counted=$(( $(window_sum) - before ))
rate=$(python3 -c "print(round($sent / max($drain, 1)))")
killed_text="no"; [[ -n "$killed" ]] && killed_text="yes, at ${killed} s"
verdict=$([[ "$counted" == "$sent" ]] && echo "EQUAL" || echo "DIFFERENT")
cat <<EOF

| measure | value |
|---|---|
| events produced (one window) | $sent |
| generator → Kafka | ${gen_rate} events/s |
| Kafka → metrics drain | ${drain} s (≈ ${rate} events/s end to end) |
| max lag seen | ${max_lag} records |
| probe latency gateway → snapshot | ${latency} s |
| stream killed and restarted | ${killed_text} |
| events added to the windows' counts | $counted ($verdict to produced) |
EOF
[[ "$verdict" == EQUAL ]]
