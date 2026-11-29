# Evidence log for the report

Every number the report states without a citation in the same sentence or table row must be
listed here with its real source: a command and its output, a test run, or a file path.
`scripts/report/claim_audit.py` reads the numbers on lines starting with `-` or `|`.
Never add a value here to make the audit pass: fix the text instead.

## Project facts (from the repository)

- 20: Odoo major version of the store. Source: `docker-compose.yml` (image `odoo:20.0`, pinned digest).

## Sourced facts used in tables (citation in the table caption or section)

- 19: Odoo version that introduced the AI app with agents. Source: Odoo 19.0 documentation, AI (`odoo2026ai`, accessed 2026-11-29).

## Measured results

(none yet: test counts, event volumes, throughput, lag and alert results go here with the
command that produced them, e.g. the vela_analytics test run and docs/reports/pipeline-benchmark.md)
