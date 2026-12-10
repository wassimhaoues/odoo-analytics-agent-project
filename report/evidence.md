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

## Measured results

(none yet: test counts, event volumes, throughput, lag and alert results go here with the
command that produced them, e.g. the vela_analytics test run and docs/reports/pipeline-benchmark.md)
