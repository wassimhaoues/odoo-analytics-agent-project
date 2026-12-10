# Plan 0002: the big-data pipeline (Kafka → Spark → HDFS)

- Status: rev. 5 (decisions agreed 2026-11-26; Wassim's review of 2026-11-29 addressed, §16;
  phase B as built, §14.1; phase C as built, §14.2; phase D as built, §14.3)
- Spec: [docs/specs/02-big-data.md](../specs/02-big-data.md) (BD-01…06),
  [03-combined-architecture.md](../specs/03-combined-architecture.md) (snapshot API, fallback, IN-01…04)
- Contracts: [.claude/rules/tracking-contract.md](../../.claude/rules/tracking-contract.md)
  (`vela.events.v1`, Odoo → bridge HTTP contract, metric/alert shape)
- Builds on: [plan 0001](0001-vela-analytics.md) (Odoo outbox, local metrics and alerts)
- Decisions to record: ADR 0011 (pipeline architecture), written in phase A

## 1. Goal and place in the project

Roadmap step 3. A standalone stack in `pipeline/` that receives `vela.events.v1` events (from
Odoo's outbox or from its own generator), keeps them in Kafka, processes them with Spark
Structured Streaming, stores history as Parquet on HDFS and serves 5-minute metrics and alerts
through a read-only API. It must run and be graded **without Odoo** (spec 03 §2), and plug into
Odoo for the combined defence.

```
Odoo outbox ──POST /v1/events──┐                       ┌─► HDFS  /vela/clean, /vela/quarantine (Parquet)
generator ──(--via-bridge)─────┤                       │        /vela/checkpoints/<query>
                               ▼                       │
                        gateway (FastAPI) ──► Kafka vela.events.v1 ──► Spark streaming ─┤
generator ──direct──────────────────────────►          ▲                                └─► analytics-db (Postgres)
                                                       │ replay                               metric, alert, daily_*
                        gateway ◄──── reads read-only views ──────────────────────────────────┘
                          │  ├─ GET /v1/snapshot/*, /v1/health, viewer page GET /     Grafana (optional) ┘
                          │  └─ pusher loop ──POST /vela/analytics/pipeline──► Odoo (source=pipeline)
```

## 2. Decisions (agreed 2026-11-26, revised 2026-11-29)

| # | Decision |
|---|---|
| P1 | Built here, phase by phase, one branch + PR to `main` per phase; Wassim reviews. |
| P2 | Official Apache images: `apache/kafka` (KRaft, no ZooKeeper), `apache/spark`, `apache/hadoop`. Versions §3. |
| P3 | Spark jobs in **PySpark**. |
| P4 | Results reach Odoo by **push** (changed 2026-11-26, was pull): a **pusher loop in the gateway** sends new/changed rows of the analytics Postgres to a **`vela_analytics` controller** `POST /vela/analytics/pipeline` (Bearer `VELA_PIPELINE_TOKEN`), which validates and upserts `vela.analytics.metric` / `.alert` with `source=pipeline`. Cursor (`change_seq`, §6) + backoff like Odoo's outbox: Odoo down never slows the Spark stream. The read-only **snapshot API stays** (viewer, spec 03, checks without Odoo); Odoo no longer calls it. This deviates from spec 03 §1 ("API snapshot pull"); ADR 0011 records why. |
| P5 | Invalid events → **quarantine Parquet** on HDFS with the raw JSON and a reason; never counted. Envelopes with `v` ≠ 1 → quarantine, reason `unsupported_version`. |
| P6 | **10-minute watermark** on event time: live windows and `event_id` dedup within it. **Late-data policy** (spec 02 §7): past the watermark, live 5-minute metrics and alerts don't change; the event is still stored in clean Parquet and the **daily aggregates are corrected** (dirty dates, §8). |
| P7 | **Stateless bridge**: validates and produces (idempotent producer, `acks=all`), answers `accepted` / `rejected`, never `duplicate`. Spark is the single dedup point. The contract keeps `duplicate` as allowed-but-unused (tracking-contract.md, updated in this PR). |
| P8 | Serving tables in an **own Postgres 17 container** (`analytics-db`), not Odoo's database. |
| P9 | Bridge, snapshot API and Odoo pusher in **one FastAPI service** (`gateway`), a separate token for each direction. |
| P10 | Viewer: a **static page served by the gateway** (`GET /`). **Grafana optional** (compose profile `grafana`), reading the same SQL views as the API through a read-only DB user, provisioning (datasource + dashboards) in git. |
| P11 | Generator: Python CLI producing **directly to Kafka**, `--via-bridge` to use the HTTP path like Odoo. Its SKU catalog is **generated** from `addons/vela_tech_catalog/data/catalog/*.json`, never hand-copied. |
| P12 | Stack runs **on demand** (`scripts/pipeline.sh up <profile>`, §3), memory limit on every container. Odoo stays in `local` mode by default. **What happens to Odoo's events meanwhile** is §9.1: in local mode they are *not* queued for the pipeline; a **requeue** action replays history once the pipeline is up. |
| P13 | Parity, two shared golden fixtures run by **both** the Odoo tests and pytest: **rules** (`fixtures/parity/events.jsonl` → `expected.json`: metrics and alerts) and **validation** (`fixtures/parity/envelopes.jsonl`: valid and invalid envelopes, each with its expected rejection reason). |
| P14 | CI: ruff + pytest with a local SparkSession on every PR, plus a **small smoke job** (Kafka + gateway + Spark + analytics-db, local files instead of HDFS, one event end to end). |
| P15 | Retention: Kafka **7 days**; clean + quarantine Parquet and 5-minute serving tables **90 days**; daily aggregates **1 year** (small, no personal data). Cleanup in the daily job. |
| P16 | Daily batch job: `scripts/pipeline.sh batch [date]` on demand + a small **scheduler** container while the stack is up. **Idempotent per date** (overwrites that date's partition/rows). The scheduler reruns every **dirty date** (dates that received events since their last run, incl. late ones) plus missed days. No Airflow. |
| P17 | Odoo reads **pipeline if fresh**, else local, and says "pipeline stale" (IN-04). Fresh = the pipeline's **heartbeat** (last Spark progress, sent with every push) ≤ 15 min old, so an idle store at night is not "stale". One helper `_snapshot` decides **for metrics and alerts together**, so a spike never shows as two alerts. The local cron always keeps running. |
| P18 | Odoo switch: `VELA_DELIVERY_MODE=bridge` turns on **both** directions (events out, results in; the controller answers 404 otherwise). Shared tokens are synced into **existing** `.env` files by `pipeline.sh up` (§10), not only on fresh setup. |
| P19 | Four phases (§14). |
| P20 | Contract gains a **`source:<source>` segment** on `events.<event>` (spec 02 §4: counts by device, source, event type, product), in Odoo local metrics and Spark alike (phase C). |

## 3. Stack, profiles and memory budget

`pipeline/docker-compose.yml`, project name `vela-pipeline`, joins the external network
**`vela_net`**. The root `docker-compose.yml` declares that network with a fixed `name: vela_net`
(phase A), because Compose otherwise names the default network after the clone folder
(`odoo-analytics-agent-project_default` here, `odoo-study_default` for Wassim). Applying it
recreates the Odoo containers once (`docker compose up -d`); volumes and data are kept. Odoo
reaches `http://gateway:8000`; `.env.example` `VELA_BRIDGE_URL` changes from
`http://bridge:8000` to `http://gateway:8000` (Odoo appends `/v1/events`). Images
pinned by version and digest (same rule as Odoo); our own images built from
`pipeline/<svc>/Dockerfile`.

| Service | Image | Mem limit | Host port (127.0.0.1 only) |
|---|---|---|---|
| `kafka` | `apache/kafka:4.3.2` (KRaft, 1 broker+controller, heap 512 MB) | 1 GB | none |
| `gateway` | our FastAPI image | 128 MB | 8090 |
| `analytics-db` | `postgres:17` (same pin as Odoo), own volume | 256 MB | none |
| `spark-master` | `apache/spark:4.3.0-java21-python3` | 512 MB | 8080 (Spark UI) |
| `spark-worker` | same; 1 worker, 2 cores, **1 GB executor + 384 MB overhead** + worker JVM | 2 GB | none |
| `stream` | our image FROM spark: driver of the streaming job, Kafka connector jars baked in | 1 GB | 4040 |
| `namenode` / `datanode` | `apache/hadoop:3.5.0` (= Spark 4.3's HDFS client), replication 1 | 768 MB each | 9870 (NameNode UI) |
| `scheduler` | same image as `stream`: daily batch loop (§8) | 1 GB while running | none |
| `grafana` (profile `grafana`) | `grafana/grafana:13.0.14` | 256 MB | 3000 |

**Profiles** (`pipeline.sh up <profile>`), so it runs on both laptops (spec 03 §9 prefers ≥ 16 GB):

| Profile | Services | ≈ RAM | Needed from |
|---|---|---|---|
| `core` | kafka, gateway | 1.2 GB | phase A |
| `stream` | core + analytics-db, spark-master, spark-worker, stream; storage on a local volume (`VELA_STORAGE=file`) | 5 GB | phase C (also CI smoke) |
| `full` | stream + namenode, datanode, scheduler; storage on HDFS (`VELA_STORAGE=hdfs`) | 6.5 GB | phase B (BD-03), D, demo |
| `+grafana` | adds Grafana to any profile | +0.25 GB | optional |

Storage base: `VELA_STORAGE=hdfs` → `hdfs://namenode:8020/vela`, `file` → `file:///data/vela`
(volume). Same job code, only the base URL changes.

**Kafka (single broker)**: topic `vela.events.v1`, 3 partitions, key = `session` (or `event_id`),
header `event_id`, `retention.ms` 7 days. Broker settings for one node:
`offsets.topic.replication.factor=1`, `transaction.state.log.replication.factor=1`,
`transaction.state.log.min.isr=1`, `min.insync.replicas=1` (otherwise `acks=all` + idempotent
producer fails). Topic created by an idempotent init step in `pipeline.sh up`.

**HDFS**: `fs.defaultFS=hdfs://namenode:8020` in the Spark image's `core-site.xml`;
`pipeline.sh up full` creates `/vela/{clean,quarantine,checkpoints}` owned by the Spark user
(`HADOOP_USER_NAME=spark` in `stream` and `scheduler`).

Kafka connector jars (`spark-sql-kafka-0-10_2.13:4.3.0` + deps) and the Postgres JDBC driver are
downloaded at image build with pinned versions and checksums, never at job start.

## 4. Gateway (FastAPI)

| Route | Auth | Purpose |
|---|---|---|
| `POST /v1/events` | `Bearer VELA_BRIDGE_TOKEN` | Bridge contract of tracking-contract.md, ≤ 500 events, body ≤ 1 MB. Validates each envelope with `pipeline/common/schema.py` (P13 parity); valid → Kafka, per-event `accepted` / `rejected` + reason. Kafka down → 503 (Odoo retries). |
| `GET /v1/snapshot/metrics` | `Bearer VELA_SNAPSHOT_TOKEN` | `?after=<change_seq>&dataset=&key=&limit=`; ordered by `change_seq` (§6), next cursor in the response. For the viewer and external checks; Odoo is fed by the pusher (§4.1). |
| `GET /v1/snapshot/alerts` | read token | same paging; alert rows with evidence. |
| `GET /v1/health` | none | heartbeat (last Spark progress), last window, last event `ts`, **lag** (below), quarantine count last hour, `odoo_push` status, `stale` flag. No data. |
| `GET /` | none (localhost) | viewer page (P10): latest windows, open alerts with evidence, freshness, quarantine count. Reads `/v1/snapshot/*` with a read token injected server-side; static HTML + small JS, no build step. |

**Lag**: Structured Streaming keeps offsets in its checkpoint, not in a Kafka consumer group, so
there is no group lag to read. Lag = topic end offsets (Kafka admin client, per partition) minus
the latest processed offsets that the stream records in `stream_health` (§5), summed over
partitions. `/v1/health` and the BD-06 report use this.

Tokens compared in constant time; unknown fields allowed only as listed in the contract.
Snapshot rows contain no raw events and no personal data (spec 03 §3).

### 4.1 Pusher to Odoo (background task in the gateway)

Every 30 s, when `ODOO_URL` and `VELA_PIPELINE_TOKEN` are set: read `metric` / `alert` rows with
`change_seq` > cursor (table `push_cursor`, one cursor per table), POST them in batches of ≤ 500
to `{ODOO_URL}/vela/analytics/pipeline` as `{"heartbeat": {...}, "metrics": [...], "alerts": [...]}`,
advance the cursor to the batch's highest `change_seq` only after a 200. The heartbeat (last
Spark progress time, last window) is sent even when there are no rows. Errors (Odoo down, 5xx,
timeout) → backoff 30 s, 1, 2, 4 … 10 min, logged and shown in `/v1/health` (`odoo_push`: last
success, rows behind, last error). 401 → error, no retry until restart. Rows are keyed, so a
resend after a crash is a harmless re-upsert.

## 5. Spark streaming job (`pipeline/spark/stream.py`)

One SparkSession, two queries on the same Kafka source (`startingOffsets` = earliest on first
run, then the checkpoint):

1. **ingest** (trigger 30 s, `foreachBatch`): parse JSON with the explicit `vela.events.v1` schema
   and `common/schema.py` →
   - valid → `<storage>/clean/date=<event date UTC>/` Parquet (snappy), all valid events
     including late and duplicate ones (history is raw truth; batch dedups);
   - invalid → `<storage>/quarantine/date=<ingest date>/` with `raw`, `reason`, Kafka
     partition/offset (P5);
   - upsert the distinct event dates of the batch into `dirty_date` (§8).
2. **windows** (update mode, trigger 30 s): valid events → `withWatermark("ts", "10 minutes")`
   → `dropDuplicatesWithinWatermark(["event_id"])` → 5-minute tumbling windows by the metric
   keys of the contract (counts by event × device / source, checkout error ratio, add-to-cart
   per SKU, zero-result searches, `dataset` from `is_synthetic`) → `foreachBatch`:
   upsert into `metric` (key, window_start, segment, dataset), then run the alert rules
   (`common/rules.py`) for the touched windows against the previous 12 windows read from
   `metric`, padding missing windows with zeros exactly like Odoo (P13), upsert into `alert`.

**Health and heartbeat**: a `StreamingQueryListener` in the driver writes a `stream_health` row
per query progress event and per idle event (time, batch id, input rows, rate, latest
processed offsets per partition). Idle events keep the heartbeat moving when there is no
traffic (P17); the offsets feed the lag (§4).

Checkpoints: `<storage>/checkpoints/ingest` and `/windows` (one per query). Upserts are keyed,
so replaying a micro-batch after a crash rewrites the same rows (BD-04, no double counting).

Unlike Odoo, the pipeline does not delete metric rows of a segment that vanished on recompute
(Odoo's `_upsert` does): Spark's update mode only emits changed groups. Harmless (the vanished
segment keeps its last count) and documented here.

## 6. Serving tables (`analytics-db`, schema in `pipeline/sql/*.sql`, applied by `pipeline.sh up`)

- `metric`, `alert`: same columns and keys as Odoo's `vela.analytics.metric` / `.alert`
  (tracking-contract.md §Metrics and alerts), `source` always `pipeline`, plus **`change_seq`
  bigint**, set from one sequence by a trigger on every insert **and** update. `change_seq` is
  the only cursor (pusher and snapshot API): unlike `computed_at`, it never ties and is assigned
  at write time, so no row is skipped by a 500-row page boundary or a late commit.
- `daily_funnel` (date, dataset): distinct sessions with page_view / product_view /
  add_to_cart / checkout_started / order_confirmed, session conversion, cart-to-order rate
  (spec 02 §5: the real session conversion, not event ratios).
- `daily_baseline` (date, metric_key, segment, dataset): daily mean/σ per 5-minute slot.
- `stream_health`, `batch_run` (date, status, rows, started/finished), `dirty_date` (date,
  touched_at), `push_cursor`.
- Views `v_metric`, `v_alert`, `v_daily_funnel`, `v_health`: the only objects the API and
  Grafana read. Roles: `spark_writer` (tables), `api_reader` (SELECT on views only).

## 7. Generator (`pipeline/generator/`)

`python -m generator <scenario> --minutes 120 --rate <events/s> --total N --seed S [--via-bridge]`
with scenarios `normal`, `checkout_error_spike`, `demand_spike [--sku]`, `zero_result_search`,
`benchmark` (≥ 100 000 events, spec 02 §7). Same funnel shape and spike rules as Odoo's demo
generator, `is_synthetic=true`, `origin=demo`. SKUs and product paths come from
`pipeline/generator/catalog.json`, **generated** by `pipeline/generator/build_catalog.py` from
`addons/vela_tech_catalog/data/catalog/*.json` (theme SKU rule of the contract), so SKUs match
real products for the IN tests and the agent's record links; CI checks it is up to date.
`--backfill` writes past timestamps for history. Runs as a one-off container:
`scripts/pipeline.sh gen <args>`.

## 8. Daily batch job (`pipeline/spark/daily.py`) and scheduler

For one UTC date: read clean Parquet `date=D`, dedup on `event_id`, compute `daily_funnel` and
`daily_baseline`, **overwrite** that date's rows (idempotent, P16); then retention cleanup
(P15). `scripts/pipeline.sh batch [date]` runs it once. The `scheduler` container loops: on
start and every hour, it runs each date in `dirty_date` whose `touched_at` is newer than its
last successful `batch_run`, plus any missed day; then waits. This picks up late events (an
Odoo outbox backlog after downtime, requeued history §9.1, `generator --backfill`) in dates
that were already processed. Today's date is only rerun after 00:15 UTC the next day.

## 9. Odoo integration (in `addons/vela_analytics`)

### 9.1 What Odoo does with events while the pipeline is off (today's code, and the fix)

Today (`models/analytics_outbox.py`):
- **local mode**: `_deliver_batch` marks due rows `sent` with `channel=local` at once
  (line 84). They are never queued for the pipeline: everything collected in local mode never
  reaches Kafka by itself.
- **bridge mode, pipeline down**: retries with backoff min(2ⁿ, 60) min; after 20 attempts
  (≈ 16 h) the row goes to `dead`.

Fix (phase D):
- Outbox action **"Requeue to bridge"** (manager): selected rows, or by date range in a small
  wizard, with `channel=local` or `state=dead` → `state=pending`, attempts 0,
  `next_retry_at=now`. Bridge mode then sends them; Spark dedups, the daily job corrects the
  touched dates. This gives the combined demo real history.
- `pipeline.sh up` prints how many Odoo outbox rows are `failed` / `dead` / `local`
  (read-only count through `docker compose exec db psql`), and the requeue hint.
- Demo events created without "send to the pipeline" have no outbox row and are not requeued.

### 9.2 Results from the pipeline (phase D)

- Controller `POST /vela/analytics/pipeline`, following the existing intake route
  (`controllers/events.py`): `type="http"`, `auth="public"`, `csrf=False`, `save_session=False`,
  `sitemap=False`, JSON body. `auth="none"` is not used (no `env` there with our dbfilter
  setup; confirmed against the v20 source in phase D). Order: **404 unless bridge mode** →
  **`Content-Length` ≤ 2 MB checked before reading the body** → Bearer `VELA_PIPELINE_TOKEN`
  in constant time (401) → parse → ≤ 500 rows per list → every row validated (known
  `metric_key` pattern, types, segment format, dataset, window alignment) → upsert under
  `sudo()` (trust boundary, commented). Upsert keys are the models' unique constraints with
  `source=pipeline`; alert status (acknowledged/resolved) set in Odoo is kept, like local.
  The heartbeat is stored in `ir.config_parameter` `vela_analytics.pipeline_heartbeat`.
  Response: counts of created/updated/rejected rows. Writes nothing else.
- `vela.analytics.metric._snapshot(dataset, since, until)`: the one helper, returning
  **metrics and alerts** from one source: `pipeline` if the heartbeat is ≤ 15 min old
  (P17), else `local`, with `source`, `stale` and `heartbeat` fields. `_freshness` (local,
  `computed_at`) stays as is. Views and the future `vela_ai_agent` use `_snapshot`.

## 10. Configuration and secrets

`pipeline/.env` (git-ignored, template `pipeline/.env.example`): `VELA_BRIDGE_TOKEN` (Odoo →
gateway), `VELA_PIPELINE_TOKEN` (gateway → Odoo), `VELA_SNAPSHOT_TOKEN` (readers of the GET
API), `ODOO_URL`, `VELA_STORAGE`, analytics-db passwords (`spark_writer`, `api_reader`), Grafana
admin password.

**Existing installs** (both of us already have a root `.env`; `setup.sh` only writes it when
missing). `pipeline.sh up` (and `setup.sh` on fresh clones, same helper) does:
1. create `pipeline/.env` from its template if missing, with random secrets;
2. shared tokens (`VELA_BRIDGE_TOKEN`, `VELA_PIPELINE_TOKEN`): the root `.env` value wins if
   set and not the placeholder; else generate one; write the missing side so both files
   match. Never printed;
3. if the root `.env` changed: print "run `docker compose up -d odoo`" (env is read at
   container creation).

No host port outside 127.0.0.1. Infra rule (`.claude/rules/infra.md`): never `down -v` on the
pipeline either; `pipeline.sh reset` is the explicit, confirmed way to wipe pipeline volumes.

## 11. Files

```
docker-compose.yml             + networks: vela_net (name: vela_net)            (phase A)
.env.example                   VELA_BRIDGE_URL=http://gateway:8000, VELA_PIPELINE_TOKEN
pipeline/
  docker-compose.yml  .env.example  README.md
  common/schema.py            envelope schema + validation (gateway and Spark)
  common/rules.py             alert rules + thresholds (copy of vela_analytics/services/metrics.py)
  gateway/  Dockerfile  app/{main,events,snapshot,viewer,pusher,health}.py  app/static/index.html
  spark/    Dockerfile  core-site.xml  stream.py  daily.py  sinks.py  listener.py
  generator/ Dockerfile  __main__.py  build_catalog.py  catalog.json (generated)
  sql/      001_tables.sql  002_change_seq.sql  003_views_roles.sql
  grafana/  provisioning/{datasources,dashboards}/  dashboards/vela.json
  tests/    test_schema.py test_rules.py test_windows.py test_gateway.py test_daily.py
            test_catalog.py
  fixtures/parity/{events.jsonl, expected.json}   rule parity (phase C)
addons/vela_analytics/tests/parity/envelopes.jsonl   validation parity, read by pytest and Odoo
                              (in the addon: the Odoo container mounts only addons/)
addons/vela_analytics/
  services/envelope.py        envelope_errors(envelope) → reason | None, byte-identical to
                              pipeline/common/schema.py (CI); re-exported by validation.py (phase A)
  tests/test_parity.py        runs both fixtures                              (phase A / C)
scripts/pipeline.sh            up <core|stream|full> | down | status | gen | batch | logs | reset
```

## 12. Tests

| Test | Proves |
|---|---|
| Unit (pytest, local SparkSession) | schema validation and quarantine reasons; dedup within watermark; window counts; rules; daily funnel; idempotent overwrite; dirty dates |
| Validation parity (P13) | `envelopes.jsonl`: `common/schema.py` and Odoo `validation.envelope_errors` give the same reason per envelope (incl. `unsupported_version`); every envelope Odoo's `_to_envelope` emits in the existing tests passes |
| Rule parity (P13) | `events.jsonl` → Spark job and Odoo `_compute_range` both produce `expected.json`. Fixture includes gaps (missing windows → zero padding), a window with `checkout_started = 0`, a late event inside the watermark, and a `source:` segment |
| Gateway | auth, 500-event limit, per-event results, Kafka down → 503 (fake producer); pusher `change_seq` cursor, no cursor move on failure, heartbeat-only push (fake Odoo); lag from end offsets − `stream_health` |
| Odoo controller (`vela_analytics` HttpCase) | local mode 404, oversize 413 before parsing, bad/missing token 401, invalid rows rejected, upsert idempotent, alert status kept, heartbeat stored, only metric/alert written |
| Odoo requeue | `channel=local` and `dead` rows → pending; sent once bridge mode is on (fake bridge) |
| `_snapshot` | heartbeat fresh → pipeline metrics **and** alerts; idle store with fresh heartbeat → not stale; stale heartbeat → local + `stale` |
| Smoke (CI) | one event via `POST /v1/events` → Kafka → Spark → `GET /v1/snapshot/metrics` shows it |
| BD-01 | generator publishes; a second consumer group replays from offset 0 |
| BD-02 | `checkout_error_spike` → alert on the spike windows with counts |
| BD-03 | Parquet listed with `hdfs dfs -ls`, queried by `spark.read.parquet` |
| BD-04 | kill `stream` mid-run, restart: serving counts equal a clean run |
| BD-05 | viewer page and `psql` on views without Odoo |
| BD-06 | report: volume, throughput, lag, two failure tests (Kafka down, Spark killed) |
| IN-01…04 | consented `add_to_cart` in Odoo → Kafka → window count pushed back to Odoo; Kafka down doesn't block checkout; Odoo down → pusher catches up after restart; freshness/stale in Odoo |

## 13. Acceptance

All rows of §12 green; `docs/reports/pipeline-benchmark.md` written (BD-06); `drift.sh` clean;
README, CLAUDE.md roadmap and repo map, infra/testing rules, `.env.example` updated.

## 14. Phases (one branch + PR to `main` each)

| Phase | Content | Proves |
|---|---|---|
| A | Root compose network `vela_net` (+ README/PR note: containers recreated once); `pipeline/docker-compose.yml` profile `core` (Kafka with single-broker settings, gateway bridge route); generator + `build_catalog.py`; `pipeline.sh` (profiles, `.env` sync §10, Kafka topic init); `common/schema.py` + Odoo `envelope_errors` + validation parity fixture; `.env.example` fixes; ADR 0011; CI unit job | BD-01, bridge contract with real Kafka |
| B | Spark image (`core-site.xml`, jars), profile `full`, HDFS dirs/permissions, ingest query, clean + quarantine Parquet, `dirty_date`, checkpoints, `StreamingQueryListener` | BD-03 |
| C | profile `stream`; windows query, `source:` segment (contract + Odoo local + Spark), rules + rule parity fixture, analytics-db tables/`change_seq`/views/roles, snapshot API, `/v1/health` + lag, viewer page, Grafana profile, CI smoke job | BD-02, BD-05 |
| D | Grafana profile (moved from C, §14.2); daily job + scheduler (dirty dates) + retention; gateway pusher + Odoo controller + heartbeat + `_snapshot`; outbox requeue + `pipeline.sh` outbox counts; replay/restart tests, benchmark report | BD-04, BD-06, IN-01…04 |

### 14.1 Phase B as built (2026-12-05), and what moved

- **Hadoop 3.5.0**, not 3.4.3: Spark 4.3 bundles the HDFS client 3.5.0; client and server match.
- **Two file-sink queries** (`ingest_clean`, `ingest_quarantine`) instead of one `foreachBatch`:
  Spark's Parquet file sink logs committed files (`_spark_metadata`), so a replayed batch never
  writes a record twice. Checked live: two `SIGKILL`s of `stream` during 30 000 events → clean +
  quarantine = Kafka total (39 123), each Kafka position once.
- **`dirty_date` and `stream_health` move to phase C** with `analytics-db` (their tables live
  there). Phase B logs the same progress records (`vela-progress` JSON lines, incl. idle ticks).
- **No `core-site.xml`** in the Spark image: every path is a full `hdfs://namenode:8020/…` URL;
  the writer sets `spark.hadoop.dfs.replication=1` (else 3 on one DataNode).
- **`hdfs-init`** one-off service creates `/vela/{clean,quarantine,checkpoints}` owned by `spark`
  (instead of `pipeline.sh`), so `stream` starts only after it.
- **Validator fix**: `_valid_ts` no longer uses `datetime.fromisoformat`, which on Python 3.10
  (Spark image) rejects 1, 2, 4 or 5 fraction digits that 3.12 (Odoo, gateway) accepts.
  Five cases added to `envelopes.jsonl`.
- **Spark tests run in the Spark image** (CI job "Spark tests"): PySpark 4.3 has no wheel on PyPI.

### 14.2 Phase C as built (2026-12-08), and what moved

- **Four queries** in `stream.py`: `ingest_clean`, `ingest_quarantine` (phase B), `windows`
  (update mode, `foreachBatch` → `spark/serving.py`) and `dates` (`dirty_date`). Watermark 10 min
  + `dropDuplicatesWithinWatermark(["event_id"])` before the windows: checked that a duplicate in
  a later micro-batch is dropped and that update mode emits only changed windows.
- **psycopg in the driver, not JDBC**: the rules are Python (`common/rules.py`), so `foreachBatch`
  collects the changed metric rows (small: aggregates) and upserts them with psycopg; no
  Postgres JDBC jar. Same for the listener.
- **Alerts re-detected** for the touched windows **and** the stored windows up to 12 after them
  (their baseline changed). Needed for parity: a late event in window *n* changes window *n+1*'s
  baseline, which Odoo sees because it recomputes from the events.
- **Rule parity**: fixture `events.jsonl` + `expected.json` in `addons/vela_analytics/tests/parity/`
  (Odoo mounts only `addons/`). Numbers checked by hand (e.g. checkout baseline 12/330), compared
  at 4 decimals (Odoo's float precision on alerts).
- **`stream_health` keeps the latest record per query** (upsert), not one row per progress event:
  heartbeat and lag only need the latest. Throughput and quarantine counts per hour go to
  `ingest_hourly`, from each ingest query's `observe()` metric (rows **written**; `numInputRows`
  counts every Kafka record read by each query).
- **`db-init`** one-off service (like `hdfs-init`) applies `pipeline/sql/*.sql` and sets the role
  passwords from `pipeline/.env` on every `up`, instead of `pipeline.sh`: CI and plain compose
  get the same schema.
- **Profile `stream`**: Parquet on the volume `vela-files`, mounted on `stream` **and**
  `spark-worker` (executors write the files). `VELA_STORAGE` is set by `pipeline.sh` (`file` for
  stream, `hdfs` for full).
- **Viewer** reads `/viewer/data` (aggregates only, no token) instead of a token injected into
  the HTML: the page would expose the token to anyone who can open it anyway, and the port is
  bound to 127.0.0.1. The snapshot API keeps its token.
- **Moved to phase D**: the Grafana profile (optional; the viewer and `pipeline.sh sql` already
  cover BD-05), and the `odoo_push` part of `/v1/health` (it comes with the pusher).
- **Checked live** (profile full, then stream): the windows query read the 39 123 events of the
  topic in one batch, lag back to 0; `gen checkout_error_spike` → `checkout_error_spike` alerts
  on the spike windows with their counts within one trigger (BD-02); viewer and SQL on the views
  without Odoo (BD-05); one bad Kafka record → 1 quarantined row; `scripts/ci/pipeline_smoke.sh`
  passes on profile stream (≈ 2.3 GB used).

### 14.3 Phase D as built (2026-12-09), and what changed

- **Daily job** `spark/daily.py`: per date, clean Parquet → `dropDuplicates(["event_id"])` →
  `daily_funnel` (distinct sessions per step, `conversion` = ordered sessions / sessions,
  `cart_to_order` = ordered / add-to-cart sessions) and `daily_baseline` (per metric of
  `spark/windows.py`: the day's 288 slots, mean, σ, max, total; `checkout_error_ratio` over
  the slots with checkout starts), both replaced in **one transaction** per date
  (`batch_run` records each run). Retention (P15) at the end of every run: Parquet partitions
  `date=` older than 90 days (Hadoop FS API, works on `file://` and HDFS), metric/alert/hourly
  rows 90 days, daily rows 1 year. Readers set `spark.sql.files.ignoreMissingFiles` (the file
  sink's `_spark_metadata` still lists deleted files).
- **Scheduler in Spark local mode**, not on the cluster: the worker's 1 GB of executor memory is
  taken by the streaming job, so a second application would wait forever. `spark/scheduler.py`
  checks due dates with psycopg alone every hour and only then starts `spark-submit --master
  local[2]` (≈ 1 GB while a date runs, 36 MiB idle). It runs in **`stream` and `full`** (plan:
  `full` only), so profile `stream` also gets daily aggregates. Due = dirty after its last good
  run, the day over since 00:15 UTC, within the 90-day raw retention; "missed days" need no
  extra rule: `dirty_date` keeps them until they run. `pipeline.sh batch [date…]` runs it now.
- **Pusher role**: the gateway reads analytics-db for the pusher as a third role,
  `gateway_pusher` (SELECT on `v_metric`, `v_alert`, `v_health`, `v_push_cursor`; UPDATE on
  `push_cursor` only), password `PUSHER_DB_PASSWORD`; `api_reader` stays read-only on views.
  `VELA_PUSH=0` (set by `pipeline.sh up core`) turns the pusher off where there is no
  analytics-db. `rows_behind` is refreshed on failures too, so `/v1/health` shows the backlog
  while Odoo is down.
- **Heartbeat stored in a one-row model** `vela.analytics.heartbeat`, not `ir.config_parameter`:
  in v20 every config-parameter write clears the registry's `stable` cache in all workers
  (`_clear_cache_name = 'stable'`), and the pusher writes every 30 s.
- **Odoo intake** `controllers/pipeline.py` + `services/pipeline_intake.py` (pure validation,
  reusing the envelope's event/device/SKU/slug patterns: a row a valid event stream could not
  produce is rejected per row, with a reason code). No `website=True` on the route (server to
  server). Demand-spike alerts get their product from the SKU: exact `default_code`, else the
  first variant `<sku>-…` (multi-variant templates). Odoo's **local** demand alerts don't find
  multi-variant products (exact match only, `_record`): pre-existing, left as is.
- **`_snapshot(dataset, since, until)`** returns metrics and alerts from one source with
  `source`, `stale`, `pipeline_stale`, `heartbeat`, `computed_at`. Settings shows it (block
  "Pipeline"); metric and alert lists got "Odoo (local)" / "Spark pipeline" filters.
- **Requeue**: Outbox button "Requeue to pipeline" (rows kept local or dead) and a wizard
  *Tracking ▸ Requeue to pipeline* by date range that also creates rows for real events whose
  sent outbox row was already deleted (7-day retention); demo events never. Both refuse
  unless bridge mode is on (the cron would mark them local again). `pipeline.sh up/status`
  print the outbox counts.
- **Grafana** `pipeline.sh up <stream|full> grafana`: datasource `analytics-db` as `api_reader`,
  dashboard "Vela pipeline" (events per window, checkout error ratio, alerts, daily funnel,
  streaming queries, daily runs), both provisioned from `pipeline/grafana/`. Memory limit
  384 MB (plan: 256; ≈ 200 MiB idle).
- **Benchmark and failure tests**: `scripts/pipeline_bench.sh`, results in
  [docs/reports/pipeline-benchmark.md](../reports/pipeline-benchmark.md) (BD-04, BD-06,
  IN-01…04). Found there: a generator run writes two hours of history ending now, so most of
  a second run is past the stream's watermark (P6, by design); benchmarks use one window.

## 15. Risks and open points

- **RAM**: profiles (§3) keep each phase within ~1.2 / 5 / 6.5 GB; limits per container.
- **HDFS in Docker** (single DataNode, replication 1): fine for the course, documented as such.
- **Spark 4.3 + Kafka connector**: jars baked into the image; verify the connector version
  matches Spark exactly in phase B.
- **Clock**: all event time in UTC; windows aligned like Odoo's (`floor_window`).
- **Rule fit**: push through a `vela_analytics` controller matches `.claude/rules/architecture.md`
  ("into its own `vela.analytics.*` aggregate models via a controller"). ADR 0011 (phase A)
  records: controller over JSON-RPC, a pusher over Spark pushing directly, and the deviation
  from spec 03 §1 (pull → push) with why the snapshot API stays.
- **Inbound route on Odoo**: a token-protected public route; it only answers in bridge mode and
  only writes aggregates (security rule: validate, cap size before parsing, `sudo()` after
  validation).
- **Network rename**: the one-time container recreation for `vela_net` is announced in the
  phase A PR body and README ("after pulling: `docker compose up -d`, then `update.sh`").
- **Bridge contract**: confirmed by Wassim (review 2026-11-29) with the `duplicate` edit (P7).
- **Benchmark** (phase D, measured): ≈ 137 000 events drained in 28–32 s, Spark ≈ 8 000 rows/s per micro-batch on 2 cores; target for later runs: lag back to 0 within two triggers (60 s) for one window of that size ([report](../reports/pipeline-benchmark.md)).

## 16. Review of 2026-11-29 (Wassim) → where addressed

| # | Point | Where |
|---|---|---|
| 1 | Outbox doesn't queue in local mode; dead after ~16 h | P12, §9.1 (requeue action, `pipeline.sh` counts), §8, §14 D |
| 2 | Network name depends on clone folder | §3 (`vela_net`), §11, §14 A, §15 |
| 3 | Contract `duplicate` vs P7 | P7; tracking-contract.md updated in this PR |
| 4 | Schema drift; `v` ≠ 1 policy | P5, P13, §11, §12 validation parity, §14 A |
| 5 | Tokens on existing installs | P18, §10 |
| 6 | Kafka lag under Structured Streaming | §4 (lag), §5 (listener offsets) |
| 7 | `computed_at` cursor loses rows | §6 `change_seq`, §4, §4.1 |
| 8 | Freshness when idle; `_snapshot` scope | P17, §4.1 heartbeat, §5 listener, §9.2 |
| 9 | Late data in the daily job | P6 policy, P16, §5 `dirty_date`, §8 |
| 10 | Rule parity details | §5 zero padding + vanished segments, §12 fixture contents |
| 11 | Counts by source | P20, §5, §14 C |
| 12 | Memory budget | §3 (1 GB executor, profiles) |
| minor | Kafka single-broker settings, HDFS defaultFS/permissions, generated catalog, controller route, ADR deviation | §3, §7, §9.2, §15 |
