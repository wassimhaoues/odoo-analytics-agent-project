# 0011. Pipeline architecture: Kafka → Spark → HDFS, one gateway, results pushed to Odoo

- Status: accepted
- Date: 2026-12-03
- Plan: [docs/plans/0002-pipeline.md](../plans/0002-pipeline.md) (decisions P1–P20)

## Context
Spec 02 asks for a big-data pipeline (BD-01…06): durable event log, stream processing,
distributed storage, 5-minute metrics and alerts, and a way to read them, all runnable without
Odoo. Spec 03 asks Odoo to show those results (IN-01…04) and describes a snapshot API that
Odoo pulls. The tracker already delivers events through an HTTP bridge (ADR 0010).

## Decision
- **Stack** in `pipeline/` (own compose project `vela-pipeline`, on demand through
  `scripts/pipeline.sh`, memory limit per container): official Apache images (Kafka 4.3 KRaft,
  Spark 4.3, Hadoop 3.5: the HDFS client version bundled with Spark 4.3), PySpark jobs, Parquet on HDFS, serving tables in an own Postgres
  (`analytics-db`), never Odoo's database.
- **One network** `vela_net`, a fixed name declared by the root compose file, so the pipeline
  joins it from any clone folder.
- **One FastAPI gateway** holds the three HTTP edges: the bridge `POST /v1/events` (stateless:
  validates and produces with an idempotent `acks=all` producer, answers `accepted`/`rejected`,
  never `duplicate`), the read-only snapshot API, and a pusher to Odoo. A separate token for
  each direction.
- **One envelope validator** in two byte-identical copies (`addons/vela_analytics/services/
  envelope.py`, `pipeline/common/schema.py`), checked by CI and by a shared fixture
  (`addons/vela_analytics/tests/parity/envelopes.jsonl`) that both test suites run.
- **Spark is the only deduplication point** (on `event_id`, 10-minute watermark).
- **Results reach Odoo by push**: the gateway's pusher POSTs new metric/alert rows (cursor on a
  `change_seq` column) to a `vela_analytics` controller, which validates and upserts them with
  `source=pipeline`. Odoo reads pipeline results while the heartbeat is fresh, else its own
  local metrics.

## Consequences
The pipeline runs and is graded without Odoo (viewer page, SQL views, snapshot API). Odoo never
waits on the pipeline: checkout works with Kafka down, and Odoo down only delays the pusher.
The architecture rule "the pipeline never writes Odoo tables directly" holds: writes go
through an addon controller into the addon's own aggregate models. One more public route in
Odoo, token-protected and closed unless bridge mode is on. Moving the store to `vela_net`
recreates its containers once (`docker compose up -d --force-recreate`).

## Alternatives considered
- **Odoo pulls the snapshot API** (spec 03 §1 as written): Odoo would need a cron and a client
  for an API it already has a push contract for; pushing reuses the outbox pattern in the other
  direction. The snapshot API stays for the viewer, Grafana and checks without Odoo.
- **Spark writes to Odoo over JSON-RPC**: couples the stream's latency to Odoo's availability,
  and needs Odoo credentials inside Spark.
- **Deduplicating in the bridge** (`duplicate` answers): needs shared state in the gateway and
  still leaves Kafka at least once; one dedup point in Spark is simpler.
- **Separate services** for bridge, API and pusher: three images to pin and run for little
  gain at this scale.
- **Confluent images or ZooKeeper**: not needed with KRaft; official Apache images match the
  course.
