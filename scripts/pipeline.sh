#!/usr/bin/env bash
# =============================================================================
# The big-data pipeline (plan docs/plans/0002-pipeline.md), on demand.
#
#   ./scripts/pipeline.sh up core        kafka + gateway (≈ 1.2 GB RAM)
#   ./scripts/pipeline.sh up stream      + analytics-db, Spark, streaming job; files on a volume (≈ 5 GB)
#   ./scripts/pipeline.sh up full        stream + HDFS: files on HDFS (≈ 6.5 GB RAM limits)
#   ./scripts/pipeline.sh up <p> grafana + Grafana on http://127.0.0.1:3000 (admin, password in pipeline/.env)
#   ./scripts/pipeline.sh down           stop and remove the containers, keep the data
#   ./scripts/pipeline.sh status         containers, gateway health, topic offsets, HDFS sizes
#   ./scripts/pipeline.sh gen <args>     synthetic traffic, e.g. gen checkout_error_spike --seed 1
#   ./scripts/pipeline.sh demo [args]    live simulated visitors, one by one (f = orders fail, q = quit)
#   ./scripts/pipeline.sh watch          events arriving in Kafka, live (Ctrl+C to stop)
#   ./scripts/pipeline.sh logs [svc]     follow logs
#   ./scripts/pipeline.sh sql [args]     psql on analytics-db (read-only role), e.g. sql -c 'table v_alert'
#   ./scripts/pipeline.sh batch [date…]  daily job now: these UTC dates (YYYY-MM-DD) or the due ones
#   ./scripts/pipeline.sh reset          delete the pipeline volumes (asks first)
#
# `up` also keeps the secrets in sync (plan §10): creates pipeline/.env with random tokens,
# fills the pipeline-only secrets (snapshot token, analytics-db passwords) when missing,
# and makes VELA_BRIDGE_TOKEN / VELA_PIPELINE_TOKEN equal in .env and pipeline/.env.
# Values are never printed.
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1

ROOT_ENV=.env
PIPE_ENV=pipeline/.env
TOPIC=vela.events.v1
SHARED_KEYS="VELA_BRIDGE_TOKEN VELA_PIPELINE_TOKEN"
LOCAL_KEYS="VELA_SNAPSHOT_TOKEN ANALYTICS_DB_PASSWORD SPARK_WRITER_PASSWORD API_READER_PASSWORD PUSHER_DB_PASSWORD GRAFANA_ADMIN_PASSWORD"
PROFILES=(--profile core --profile stream --profile full --profile grafana)

dc() { docker compose --project-directory pipeline -f pipeline/docker-compose.yml "$@"; }
say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { echo "pipeline.sh: $*" >&2; exit 1; }

get_key() { grep -E "^$2=" "$1" 2>/dev/null | tail -n1 | cut -d= -f2- || true; }
usable() { [ -n "$1" ] && [ "$1" != "change-me" ]; }
set_key() {  # file key value: replace the line, or append it
  local file=$1 key=$2 value=$3 tmp
  tmp="$(mktemp)"
  if grep -qE "^$key=" "$file"; then
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k{$0=k"="v} {print}' "$file" > "$tmp"
  else
    cat "$file" > "$tmp"; printf '%s=%s\n' "$key" "$value" >> "$tmp"
  fi
  cat "$tmp" > "$file"; rm -f "$tmp"
}

sync_env() {
  [ -f "$ROOT_ENV" ] || die "no .env: run ./scripts/setup.sh first"
  if [ ! -f "$PIPE_ENV" ]; then
    say "Creating $PIPE_ENV (random tokens)"
    cp pipeline/.env.example "$PIPE_ENV"
    chmod 600 "$PIPE_ENV"
  fi
  local root_changed=0 key rv pv want
  for key in $LOCAL_KEYS; do  # hex only: safe inside the postgresql:// URLs of the compose file
    usable "$(get_key "$PIPE_ENV" "$key")" || set_key "$PIPE_ENV" "$key" "$(openssl rand -hex 24)"
  done
  for key in $SHARED_KEYS; do
    rv="$(get_key "$ROOT_ENV" "$key")"; pv="$(get_key "$PIPE_ENV" "$key")"
    if usable "$rv"; then want=$rv
    elif usable "$pv"; then want=$pv
    else want="$(openssl rand -hex 24)"; fi
    if [ "$rv" != "$want" ]; then set_key "$ROOT_ENV" "$key" "$want"; root_changed=1; fi
    [ "$pv" = "$want" ] || set_key "$PIPE_ENV" "$key" "$want"
  done
  if [ "$root_changed" = 1 ]; then
    say "Tokens written to .env: run 'docker compose up -d odoo' so Odoo reads them"
  fi
}

need_network() {
  docker network inspect vela_net >/dev/null 2>&1 \
    || die "network vela_net missing: run 'docker compose up -d' in the repo root first"
}

outbox_counts() {  # read-only: Odoo outbox rows that never reached Kafka (plan §9.1)
  [[ -n "$(docker compose ps -q db 2>/dev/null)" ]] || return 0
  local user counts
  user="$(get_key "$ROOT_ENV" POSTGRES_USER)"
  counts="$(docker compose exec -T db psql -U "${user:-odoo}" -d CommercePulse -Atc \
    "SELECT count(*) FILTER (WHERE state = 'failed'), count(*) FILTER (WHERE state = 'dead'),
            count(*) FILTER (WHERE state = 'sent' AND channel = 'local')
     FROM vela_analytics_outbox" 2>/dev/null)" || return 0
  IFS='|' read -r failed dead local_only <<< "$counts"
  echo "Odoo outbox (CommercePulse): ${failed:-?} failed, ${dead:-?} dead, ${local_only:-?} kept local (last 7 days)"
  if [[ "${dead:-0}" != 0 || "${local_only:-0}" != 0 ]]; then
    echo "  to send them: VELA_DELIVERY_MODE=bridge in .env, 'docker compose up -d odoo', then"
    echo "  CommercePulse > Tracking > Requeue to pipeline (or select rows in Outbox > Requeue)"
  fi
}

topic_offsets() {
  dc exec -T kafka /opt/kafka/bin/kafka-get-offsets.sh --bootstrap-server localhost:9092 \
    --topic "$TOPIC" 2>/dev/null || echo "(kafka not running)"
}

cmd="${1:-}"; shift || true
case "$cmd" in
  up)
    profile="${1:-core}"; extra=()
    case "$profile" in
      core) export VELA_STORAGE=file VELA_PUSH=0 ;;  # no analytics-db: nothing to push
      stream) export VELA_STORAGE=file ;;
      full) export VELA_STORAGE=hdfs ;;
      *) die "unknown profile '$profile' (core, stream, full)" ;;
    esac
    case "${2:-}" in
      "") ;;
      grafana) [[ "$profile" != core ]] || die "grafana reads analytics-db: use stream or full"
               extra=(--profile grafana) ;;
      *) die "unknown option '$2' (grafana)" ;;
    esac
    sync_env
    need_network
    say "Starting profile $profile ${2:-}"
    dc --profile "$profile" "${extra[@]}" up -d --build --wait
    say "Topic $TOPIC (3 partitions, 7 days)"
    dc exec -T kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 \
      --create --if-not-exists --topic "$TOPIC" --partitions 3 --replication-factor 1 \
      --config retention.ms=604800000 >/dev/null
    say "Ready. Gateway: http://127.0.0.1:$(get_key "$PIPE_ENV" GATEWAY_PORT)/v1/health"
    if [[ "$profile" != core ]]; then
      echo "Viewer: http://127.0.0.1:$(get_key "$PIPE_ENV" GATEWAY_PORT)/ · Spark master: http://127.0.0.1:8080 · job: http://127.0.0.1:4040"
    fi
    if [[ "$profile" = full ]]; then echo "HDFS: http://127.0.0.1:9870"; fi
    if [[ ${#extra[@]} -gt 0 ]]; then echo "Grafana: http://127.0.0.1:3000 (user admin, GRAFANA_ADMIN_PASSWORD in $PIPE_ENV)"; fi
    outbox_counts
    if [[ "$(get_key "$ROOT_ENV" VELA_DELIVERY_MODE)" != bridge ]]; then
      echo "Odoo sends events here only in bridge mode: VELA_DELIVERY_MODE=bridge in .env,"
      echo "then 'docker compose up -d odoo'. Default local mode keeps events in Odoo."
    fi
    ;;
  down)
    dc "${PROFILES[@]}" --profile tools down
    ;;
  status)
    dc "${PROFILES[@]}" ps -a
    port="$(get_key "$PIPE_ENV" GATEWAY_PORT)"
    printf 'gateway health: '; curl -fsS "http://127.0.0.1:${port:-8090}/v1/health" || echo "down"
    echo; echo "topic offsets ($TOPIC partition:end):"; topic_offsets
    if [ -n "$(dc --profile full ps -q namenode 2>/dev/null)" ]; then
      echo "HDFS /vela (size, with replication):"; dc exec -T namenode hdfs dfs -du -h /vela
    fi
    if [[ -n "$(dc --profile stream ps -q analytics-db 2>/dev/null)" ]]; then
      echo "streaming queries (analytics-db v_health):"
      dc exec -T -e PGPASSWORD="$(get_key "$PIPE_ENV" API_READER_PASSWORD)" analytics-db \
        psql -h localhost -U api_reader -d analytics -c \
        "SELECT query, kind, batch, input_rows, date_trunc('second', age) AS age FROM v_health ORDER BY query" \
        -c "SELECT date, status, rows, finished_at, dirty FROM v_batch_run ORDER BY date DESC LIMIT 7"
    fi
    outbox_counts
    ;;
  gen)
    [ -f "$PIPE_ENV" ] || die "run '$0 up core' first"
    dc --profile tools run --rm --build generator "$@"
    ;;
  demo)
    [ -f "$PIPE_ENV" ] || die "run '$0 up full' first"
    dc --profile tools build -q generator
    dc --profile tools run --rm --entrypoint python generator -m generator.live "$@"
    ;;
  watch)
    tty=(); [[ -t 0 ]] || tty=(-T)
    dc exec "${tty[@]}" kafka /opt/kafka/bin/kafka-console-consumer.sh \
      --bootstrap-server localhost:9092 --topic "$TOPIC"
    ;;
  logs)
    dc "${PROFILES[@]}" logs -f --tail=100 "$@"
    ;;
  sql)
    [[ -n "$(dc --profile stream ps -q analytics-db 2>/dev/null)" ]] || die "analytics-db not running: '$0 up stream'"
    tty=(); [[ -t 0 ]] || tty=(-T)
    dc exec "${tty[@]}" -e PGPASSWORD="$(get_key "$PIPE_ENV" API_READER_PASSWORD)" analytics-db \
      psql -h localhost -U api_reader -d analytics "$@"
    ;;
  batch)
    [[ -n "$(dc --profile stream ps -q analytics-db 2>/dev/null)" ]] || die "analytics-db not running: '$0 up stream'"
    for d in "$@"; do
      [[ "$d" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && date -u -d "$d" +%F >/dev/null 2>&1 || die "not a date: '$d' (YYYY-MM-DD)"
    done
    if [[ -n "$(dc --profile full ps -q namenode 2>/dev/null)" ]]; then export VELA_STORAGE=hdfs
    else export VELA_STORAGE=file; fi
    dc --profile stream run --rm --no-deps scheduler python3 /opt/vela/spark/scheduler.py run "$@"
    ;;
  reset)
    read -r -p "Delete ALL pipeline data (Kafka topic, HDFS, Parquet volume, analytics-db)? Type 'reset': " ok
    [ "$ok" = "reset" ] || die "cancelled"
    dc "${PROFILES[@]}" --profile tools down --volumes
    ;;
  *)
    sed -n '3,20p' "$0"; exit 1 ;;
esac
