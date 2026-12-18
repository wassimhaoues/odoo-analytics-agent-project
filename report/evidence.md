# Evidence log for the report

Every number the report states without a citation in the same sentence or table row must be
listed here with its real source: a command and its output, a test run, or a file path.
`scripts/report/claim_audit.py` reads the numbers on lines starting with `-` or `|`.
Never add a value here to make the audit pass: fix the text instead.

## Project facts (from the repository)

- 20: Odoo major version of the store. Source: `docker-compose.yml` (image `odoo:20.0`, pinned digest).

## Sourced facts used in tables (citation in the table caption or section)

- 19: Odoo version that introduced the AI app with agents. Source: Odoo 19.0 documentation, AI (`odoo2026ai`, accessed 2026-11-29).

## Design values (requirements and architecture, chapter 2)

Values the design sets or the specifications require; not measurements.

- 100,000: events in tests "if hardware permits". Source: `docs/specs/02-big-data.md` §7.
- 16: GB of RAM preferred for the full demo. Source: `docs/specs/03-combined-architecture.md` §9.
- 5: minutes per tumbling window (Odoo and Spark). Source: `.claude/rules/tracking-contract.md`, `addons/vela_analytics/services/metrics.py` (`WINDOW`).
- 12: previous windows forming the alert baseline. Source: `addons/vela_analytics/services/metrics.py` (`BASELINE_WINDOWS = 12`).
- 15: minutes after which data or the pipeline heartbeat is stale. Source: `addons/vela_analytics/services/metrics.py` (`STALE_AFTER`), `docs/plans/0002-pipeline.md` P17.
- 90: days raw events are kept. Source: `addons/vela_analytics/models/analytics_event.py` (`RETENTION_DAYS = 90`).
- 120: events per minute per session (else per IP) at the intake route. Source: `addons/vela_analytics/services/validation.py` (`RATE_LIMIT_PER_MIN = 120`), `controllers/events.py`.
- 60: maximum outbox backoff in minutes. Source: `addons/vela_analytics/models/analytics_outbox.py` (`MAX_BACKOFF_MINUTES = 60`).
- 20: outbox attempts before a row is dead. Source: `addons/vela_analytics/models/analytics_outbox.py` (`MAX_ATTEMPTS = 20`).
- 10: minutes of event-time watermark for Spark deduplication and windows. Source: `docs/plans/0002-pipeline.md` P6.
- 7: days of Kafka retention. Source: `docs/plans/0002-pipeline.md` P15, §3.
- 1.2, 5, 6.5: planned GB of RAM of the pipeline profiles core, stream, full. Source: `docs/plans/0002-pipeline.md` §3 (planned budget, not measured).

## Pipeline design values (chapter 4)

- 500: maximum events per gateway request, and rows per list in a push. Source: `pipeline/gateway/app/main.py` (`MAX_EVENTS`), `pipeline/gateway/app/pusher.py` (`PAGE`), `addons/vela_analytics/services/pipeline_intake.py` (`MAX_ROWS`).
- 1: MB maximum gateway request body. Source: `pipeline/gateway/app/main.py` (`MAX_BODY_BYTES`).
- 8: seconds the gateway waits for Kafka before answering 503. Source: `pipeline/common/kafka_sink.py` (`FLUSH_TIMEOUT_S = 8`).
- 10: seconds of the Odoo outbox HTTP client timeout. Source: `addons/vela_analytics/services/delivery.py` (comment in `pipeline/common/kafka_sink.py`).
- 3: partitions of the topic `vela.events.v1`. Source: `scripts/pipeline.sh` (topic creation, `--partitions 3`).
- 30: seconds of the Spark trigger, and of the pusher interval. Source: `pipeline/spark/stream.py` (`TRIGGER`), `pipeline/gateway/app/pusher.py` (`INTERVAL_S = 30`).
- 120: seconds without progress before the gateway marks the job stale. Source: `pipeline/gateway/app/main.py` (`STALE_AFTER_S = 120`).
- 3.5.0: Hadoop version. Source: `pipeline/hdfs/Dockerfile` (`apache/hadoop:3.5.0`). Spark 4.3: `pipeline/spark/Dockerfile` (`apache/spark:4.3.0`).
- 17: PostgreSQL major version of the analytics database. Source: `pipeline/docker-compose.yml` (`postgres:17`).
- 288: five-minute slots per day in the daily baselines. Source: `pipeline/spark/daily.py` (`SLOTS = 288`).
- 15: minutes after the end of a day before the scheduler runs it. Source: `pipeline/spark/daily.py` (`due_dates`), `docs/plans/0002-pipeline.md` §14.3.
- 90, 365: days kept for raw/5-minute data and for daily rows. Source: `pipeline/spark/daily.py` (`RETENTION`).
- 30, 60, 120, 240, 480, 600: pusher backoff in seconds. Source: `pipeline/gateway/app/pusher.py` (`BACKOFF_S`).
- 2: MB maximum body at the Odoo pipeline intake. Source: `addons/vela_analytics/services/pipeline_intake.py` (`MAX_BODY_BYTES`).
- 2: cores, 1 GB executor memory of the Spark worker. Source: `pipeline/docker-compose.yml` (spark-worker), `docs/reports/pipeline-benchmark.md`.
- 2.3: GB used by profile `stream`. Source: `pipeline/README.md` and plan §14.2 ("≈ 2.3 GB used", measured with the smoke script on profile stream, 2026-12-08).

## Measured results

### Phase B restart test (plan 0002 §14.1, 2026-12-05)

- 30,000 generated events while the stream was killed twice; 39,123 records in the topic = clean + quarantine. Source: `docs/plans/0002-pipeline.md` §14.1.

### Automated tests (local runs 2026-12-09, phase D branch; CI of PR #16 green 2026-12-10)

- 105: pipeline unit tests passed (`pipeline/.venv/bin/pytest -q pipeline/tests` → "105 passed, 3 skipped").
- 79: Spark tests passed (Spark image, `pytest tests/test_stream.py tests/test_windows.py tests/test_schema.py tests/test_rules.py tests/test_daily.py` → "79 passed").
- 52: `vela_analytics` Odoo tests passed on `vela_test` ("0 failed, 0 error(s) of 52 tests").
- 3.10, 3.12: Python versions of the Spark image and of Odoo/gateway. Source: `pipeline/spark/Dockerfile`, `pipeline/gateway/Dockerfile` (`python:3.12-slim`), plan §14.1.

### Benchmark of 2026-12-09 (docs/reports/pipeline-benchmark.md, scripts/pipeline_bench.sh)

- 15: GB of memory of the test laptop (`free -g`).
- 20,000: visits per benchmark run (generator `benchmark` scenario).
- | run 1 | 136,948 events | 23,120 events/s to Kafka | drain 28 s | 4,891 events/s end to end (136,948 / 28) | windows 8,038 rows/s |
- | run 2 (killed) | 137,100 events | 23,454 events/s | drain 52 s | 2,637 events/s (137,100 / 52) | windows 4,994 rows/s | killed at 8 s |
- | run 3 | 137,230 events | 18,215 events/s | drain 32 s | 4,288 events/s (137,230 / 32) | windows 8,231 rows/s |
- 183: Odoo demo events that shared run 1's window (counts grew by 137,131 = 136,948 + 183).
- 137,000: rounded events per run (runs above). 8,000: rounded windows micro-batch rate (runs 1 and 3).
- 37.5, 26.0, 27.1: seconds, probe latency gateway → snapshot API in runs 1–3 (range 26 to 38 s when rounded).
- 1,878: events of the Odoo demand-spike demo; 62: seconds until the pipeline alerts were in Odoo (IN-01, 2026-12-09).
- 449, 196, 178, 51: MiB used by Kafka, Grafana, Spark master, gateway (`docker stats --no-stream` after the runs).
- 46: shop events created while Kafka was stopped; 0.7: seconds for the shop page; 103: seconds until all were sent after Kafka restarted (IN-03).
- 46: seconds for the pusher to catch up after Odoo restarted (Odoo-down test; same value as above by coincidence).
- 16: minutes Spark was stopped (05:18:47 → 05:35); 65: seconds until Odoo used the pipeline again after the restart (IN-04).
- | 2026-12-03 | 911 | 911 | 2026-12-04 | 13,176 | 13,167 | 2026-12-05 | 2,893 | 2,893 | 2026-12-08 | 1,699 | 1,580 | (page views: daily job vs 5-minute windows, `pipeline.sh sql` on `v_daily_baseline`/`v_metric`)
- 136,948: duplicate event ids dropped when run 2 first reused run 1's seed (same run-1 events).

### Daily job unattended run (2026-12-10)

- 413,866: events of 2026-12-09 processed by the scheduler on its own; 27: seconds (started 04:44:39, finished 04:45:06 UTC). Source: `pipeline.sh sql -c "SELECT … FROM v_batch_run WHERE date='2026-12-09'"`, scheduler log `vela-daily 2026-12-09: 413866 events`.

### Other values in chapter 4

- 04:45, 05:00, 05:05: UTC start of the windows holding benchmark runs 1, 2 and 3 (`v_metric`: 04:45 → 137,131 events; `pipeline_bench.sh` output "window 2026-12-09 05:00" and "05:05").
- 200: HTTP status after which the pusher moves its cursor. Source: `pipeline/gateway/app/pusher.py` (`push_once`).

- No `ai*` addon in the image `odoo:20.0` (chapter 1). Source: `docker compose exec -T odoo ls /usr/lib/python3/dist-packages/odoo/addons | grep -E "^ai"` (empty), 2026-12-18.

## Shop and vela_analytics (chapter 3)

- 131: published products; 385: their variants; 6: main public categories. Source: `odoo shell` on `CommercePulse`, 2026-12-18 (`product.template` with `sale_ok` and `is_published`, `product.public.category` without parent).
- 20: events sent at once, and events held before consent; 5: seconds between two sends; 30: minutes of inactivity before a new session. Source: `addons/vela_analytics/static/src/js/tracker.js` (`FLUSH_SIZE`, `HOLD_MAX`, `FLUSH_MS`, `SESSION_TTL`).
- 50: events and 32: KB per request. Source: `addons/vela_analytics/services/validation.py` (`MAX_BATCH`, `MAX_BODY_BYTES`).
- 204: HTTP code always returned by the intake route. Source: plan 0001 §6, `controllers/events.py`.
- 16: characters of the visitor hash. Source: `addons/vela_analytics/services/envelope.py` (`VISITOR_RE`), ADR 0010.
- 500: rows per outbox batch; 7: days a sent row is kept. Source: `addons/vela_analytics/models/analytics_outbox.py` (`BATCH_SIZE`, `SENT_RETENTION_DAYS`).
- 3: windows computed again at each run. Source: `addons/vela_analytics/services/metrics.py` (`RECOMPUTE_WINDOWS`).
- | 2 x baseline, 5 errors, 20 checkouts | 3 standard deviations, 10 additions | 3 x baseline, 10 searches | Source: `addons/vela_analytics/services/metrics.py` (`THRESHOLDS`).
- 50%: one failure out of two, arithmetic example in the text, not a measurement.

## AI analyst (chapter 5)

- 8: tool calls (6 before 2026-12-18) and 60: seconds per question. Source: `addons/vela_ai_agent/services/agent.py` (`MAX_CALLS`, `MAX_SECONDS`), plan 0003 D7.
- 31: days per call; 50: rows; 10: products ranked. Source: `addons/vela_ai_agent/services/tools.py` (`MAX_RANGE`, `MAX_ROWS`, `MAX_TOP`).
- 6, 24: hours of the Overview ranges (with 1). Source: `addons/vela_ai_agent/models/analytics.py` (`RANGES`).
- 15: in "iPhone 15", a product name.

## Tests and results (chapter 6)

- 56: `vela_ai_agent` and 52 `vela_analytics` Odoo tests passed on `vela_test`, 2026-12-18 (one run of both: "0 failed, 0 error(s) of 108 tests"; 56 alone the same day).
- 105: pipeline unit tests, 79: Spark tests, run again on 2026-12-18 ("105 passed, 3 skipped", "79 passed"). 292 = 52 + 56 + 105 + 79.
- Combined demonstration of 2026-12-18, alerts of the viewer (`report/figures/demo_02b_alerts.png`): | 07:35 | 07:40 | 19 errors | 38 checkouts | 50.0% | 5.7% | mobile 12 | 20 | 60.0% |
- 10:20: UTC window of the real cart addition (`report/figures/demo_07b_viewer_real.png`).
- 12: events waiting in Kafka and processed after Spark restarted (`report/figures/demo_08c_recovered.png`).
- 54,279 demo indicators, 32 real, 276 alerts: rows of the analytics database before and after the move to HDFS, 2026-12-18 (`pipeline.sh sql`, `v_metric` and `v_alert`).
- 1,380,775 events in 79.3 s (17,414/s): output of `pipeline.sh gen normal --minutes 10080 --volume 100`. 457,003 before + 1,380,775 = 1,837,778 counted.
- 17: questions and correct answers; 1.4 to 11.8: seconds per answer. Source: `scripts/ai_questions.py`, run of 2026-12-18 17:52 UTC; `docs/reports/ai-agent-questions.md`.
- | 3 of 3: questions 1, 2, 4 | 4 of 4: questions 3, 5, 15, 16 | 6 of 6: questions 6, 7, 11, 12, 13, 14 | 1 of 1: 8 | 2 of 2: 9, 10 | 1 of 1: 17 |
- 371,218: page views of the last 30 days in the demo dataset (same run, question 15).
- 9, 10, 2: units of the three keyboards (same run, question 11).
- 16: questions asked aloud by the owner on 2026-12-18 (`vela.ai.analysis` 31 to 46 in `CommercePulse`, `docs/reports/ai-agent-voice.md`).
