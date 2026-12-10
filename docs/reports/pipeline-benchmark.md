# Pipeline benchmark and failure tests (BD-06)

- Date: 2026-12-09 (UTC). Plan: [0002](../plans/0002-pipeline.md) §12, §14.3.
- Machine: one developer laptop, 15 GB RAM, everything in Docker. Profile `stream`
  (Kafka, gateway, analytics-db, Spark master + 1 worker with 2 cores / 1 GB executor, the
  streaming job, the scheduler) + Grafana, next to the running Odoo store.
- Data: synthetic only (`is_synthetic`, dataset `demo`). Reproduce with
  [`scripts/pipeline_bench.sh`](../../scripts/pipeline_bench.sh) on a running profile `stream`.

## Volume, throughput, latency

Each run sends **one 5-minute window** of generated shop traffic (≈ 137 000 events, the
generator's `benchmark` scenario with 20 000 visits) straight to Kafka, then waits until the
windows query has processed every offset (lag 0). One window ending *now* keeps every event
inside the stream's 10-minute watermark, so all of them must be counted.

| measure | run 1 | run 2 (Spark killed) | run 3 |
|---|---|---|---|
| events produced | 136 948 | 137 100 | 137 230 |
| generator → Kafka | 23 120 /s | 23 454 /s | 18 215 /s |
| Kafka → metrics in analytics-db (drain, lag 0) | 28 s | 52 s | 32 s |
| end to end throughput (events / drain) | ≈ 4 900 /s | ≈ 2 600 /s | ≈ 4 300 /s |
| `windows` query, one micro-batch (Spark's rate) | 8 038 rows/s | 4 994 rows/s (cold JVM) | 8 231 rows/s |
| `ingest_clean` (Parquet), same batch | 10 110 rows/s | 7 869 rows/s | 11 038 rows/s |
| max Kafka lag | 136 948 | 137 100 | 137 230 |
| events added to the 5-minute counts | 137 131 − 183 = 136 948 ¹ | **137 100** | **137 230** |

¹ Run 1 shared its window with 183 Odoo demo events sent just before; the script now compares
the counts' growth, which is exact in runs 2 and 3.

**Latency** (one probe event, `POST /v1/events` → visible in `GET /v1/snapshot/metrics`):
37.5 s, 26.0 s, 27.1 s. The 30-second trigger dominates: an event waits for the next
micro-batch. **To Odoo**: an Odoo demo spike (1 878 events through the outbox) produced the
pipeline's `demand_spike` alerts inside Odoo **62 s** after it was created (outbox cron 1 min,
trigger 30 s, pusher 30 s).

**Daily job** (scheduler, Spark local mode): 4 dirty dates, 43 137 events after deduplication,
in 39 s including the JVM start (04:47:58 → 04:48:37); each date is replaced in one transaction.

**Memory** (`docker stats`, idle after the runs): Kafka 449 MiB, Grafana 196 MiB, Spark master
178 MiB, gateway 51 MiB, scheduler 36 MiB (Spark only while a date runs), analytics-db 32 MiB;
the streaming job and worker stay under their 1 GB / 2 GB limits.

## Failure tests

| test | what happened | result |
|---|---|---|
| **Spark killed mid-run** (BD-04) | `docker kill` of the driver 8 s after 137 100 events were produced (lag 137 100), then `docker start` | resumed from the checkpoints; the 5-minute counts grew by exactly **137 100**: nothing lost, nothing counted twice |
| **Kafka down** (IN-03) | Kafka stopped; Odoo created 46 events for the pipeline | gateway `POST /v1/events` → **503**; Odoo outbox rows `failed`, attempt 1, retry scheduled; the shop answered **200 in 0.7 s**; Kafka back → all 46 rows `sent` 103 s later (Odoo's 2-minute backoff). The streaming job crashed while Kafka was away, Docker restarted it and it resumed from its checkpoint with lag 0 |
| **Odoo down** | Odoo stopped; 656 events through the pipeline | pusher `retrying` with backoff, Spark unaffected; Odoo back → pusher caught up **46 s** later (its next retry) |
| **Spark stopped 16 min** (IN-04) | stream container stopped at 05:18:47, Odoo checked at 05:35 | `_snapshot` → `source: local`, `pipeline_stale: true` (512 local metrics, 2 alerts); Settings: "Odoo local metrics: pipeline stale, no heartbeat for 15 min"; gateway `/v1/health` `stale: true`. Stream started again → Odoo back on `source: pipeline` within **65 s** |
| **Duplicate event ids** | run 2's first attempt used the same generator seed as run 1 | the stream dropped all 136 948 repeated `event_id`s within its watermark (correct dedup); the script now never fixes the seed |

## Late events: stream vs daily job (P6)

The generator's normal runs write **two hours of history ending now**. Events older than the
stream's watermark (newest event seen − 10 min) go to clean Parquet but not into the live
5-minute metrics; the daily job counts them. Measured on the same days:

| date | `events.page_view` daily job | 5-minute windows |
|---|---|---|
| 2026-12-03 | 911 | 911 |
| 2026-12-04 | 13 176 | 13 167 |
| 2026-12-05 | 2 893 | 2 893 |
| 2026-12-08 | 1 699 | 1 580 |

Odoo vs pipeline on an Odoo demo spike (12 windows, 03:50–04:45): every metric row equal from
04:05 on; 03:50–04:00 only in Odoo, because those events were already past the stream's
watermark when they arrived. Odoo's local metrics and the daily job are the complete record;
the stream is the fast one.

## Limits of this measurement

- One laptop, one Kafka broker, one Spark worker with 2 cores shared by four queries; numbers
  are for comparison between runs, not a capacity claim.
- Generated traffic only; no real visitors were sent through the pipeline.
- The drain time includes up to one 30-second trigger interval.
