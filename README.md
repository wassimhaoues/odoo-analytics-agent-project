# Odoo Analytics Agent Project — Vela Tech

[![CI](https://github.com/wassimhaoues/odoo-analytics-agent-project/actions/workflows/ci.yml/badge.svg)](https://github.com/wassimhaoues/odoo-analytics-agent-project/actions/workflows/ci.yml)

Study project (2 developers, specs in [docs/specs](docs/specs/README.md)): an Odoo 20 eCommerce store for tech products ("Vela Tech"),
a custom analytics addon that tracks visitor behaviour, a big-data pipeline (Kafka, Spark,
Hadoop), and an AI agent addon (voice + text) that reads the analytics, talks to the shop
owner and performs actions.

## Roadmap

1. **Store**: catalog (`vela_tech_catalog`) ✅ · custom theme (`vela_theme`): ✅ all phases (header, footer, homepage + motion, shop, product page, cart, checkout, empty states, dark mode)
2. **Analytics addon** (`vela_analytics`, plan `docs/plans/0001`): phase A capture ✅ (consented page/product views, clicks, search, cart, checkout errors, trusted orders, outbox; menu *CommercePulse ▸ Tracking*) · B delivery ✅ (outbox → HTTP bridge, retries; `VELA_DELIVERY_MODE` in `.env`) · C insights ✅ (5-minute metrics, alerts with evidence, demo traffic: *Configuration ▸ Generate demo traffic* or `scripts/analytics_demo.sh`)
3. **Big data pipeline** (`pipeline/`): Kafka → Spark → HDFS
4. **AI agent addon** (`vela_ai_agent`, plan `docs/plans/0003`): phase A skeleton ✅ (analyses, proposals, roles, menu *CommercePulse ▸ AI Analyst*) · B tools ✅ (5 read tools, 1 that only creates a pending proposal) · C agent ✅ (question screen, evidence, number check; scripted mock by default, OpenAI with a key: `VELA_AI_*` in `.env`) · D control and dashboard ✅ (*CommercePulse ▸ Overview*, approval queue, *Ask the analyst* on alerts) · E voice ✅ (*Talk* button, GPT-Live, OpenAI only, ADR 0013)

## Get the identical store (new machine / new teammate)

Full guide, with the pipeline, the demo and the AI agent: [INSTALL.md](INSTALL.md).

Requirements: Docker + Docker Compose, git, openssl, curl. Ports: 8069 free on localhost.

```bash
git clone https://github.com/wassimhaoues/odoo-analytics-agent-project.git
cd odoo-analytics-agent-project
./scripts/setup.sh
```

In ~5 minutes you get the same Odoo build (pinned image), the same apps, settings, website,
products, variants, stock and images as everyone else. The site runs at
http://localhost:8069/shop (cash on delivery or pay at pickup, no online payment;
prices include 19% VAT), and the back office login is `admin` / `admin` (change it).
`setup.sh` prints the database-manager master password once. Save it.

## Daily workflow (two developers)

```bash
git checkout main && git pull
./scripts/update.sh                 # apply teammates' changes to your database
git checkout -b feat/<thing>
# ... work ...
./scripts/drift.sh                  # must say "No drift" before you push
git push -u origin feat/<thing>     # open a PR, the other person reviews, then merge
```

**The one rule:** the database is built from git, never the other way round. If you install
an app or change a setting in the Odoo UI, also put it in `addons/vela_setup` (apps →
`__manifest__.py` depends, settings → `models/vela_setup.py`), otherwise your teammate won't
have it. `drift.sh` catches forgotten app installs. Details:
[.claude/rules/reproducibility.md](.claude/rules/reproducibility.md).

**Not shared through git:** orders, visitors, analytics events, passwords, personal data.
To share a data snapshot: `./scripts/backup.sh CommercePulse`, send the folder privately,
`./scripts/restore.sh backups/<dir> <newdb>`.

## Pipeline (Kafka → Spark → HDFS)

```bash
./scripts/pipeline.sh up core       # Kafka + gateway (≈ 1.2 GB RAM); creates pipeline/.env, syncs tokens
./scripts/pipeline.sh up stream     # + analytics-db, Spark: 5-min metrics, alerts, viewer at http://127.0.0.1:8090/
./scripts/pipeline.sh up full       # stream + HDFS (≈ 2.8 GB used, 6.6 GB limits)
./scripts/pipeline.sh up stream grafana   # + Grafana dashboard at http://127.0.0.1:3000
./scripts/pipeline.sh batch         # daily job now (funnel, baselines) for the dates that need it
./scripts/pipeline.sh gen checkout_error_spike --seed 1    # synthetic traffic
./scripts/pipeline.sh status        # health, events per Kafka partition, HDFS sizes
./scripts/pipeline.sh down          # stop, data kept
```

Odoo keeps its events to itself (`VELA_DELIVERY_MODE=local`) until you set `bridge` (and
`VELA_BRIDGE_URL=http://gateway:8000`) in `.env` and run `docker compose up -d odoo`. Bridge mode
works both ways: events go to Kafka, and the pipeline's metrics and alerts come back into
*CommercePulse ▸ Insights* (source "Spark pipeline"). Odoo uses them while the pipeline is
fresh and falls back to its own numbers otherwise (*Settings ▸ CommercePulse ▸ Pipeline*).
Details: [pipeline/README.md](pipeline/README.md); measurements:
[docs/reports/pipeline-benchmark.md](docs/reports/pipeline-benchmark.md).

**Once, after pulling phase A** (the store moves to the fixed network `vela_net`):
`docker compose up -d --force-recreate`, then `./scripts/update.sh`. Volumes and data are kept;
plain `up -d` is not enough and leaves the containers stopped.

## Layout

```
docker-compose.yml   Odoo 20 + Postgres 17, images pinned by digest
.env.example         secrets template (setup.sh creates .env)
config/              odoo.conf.example (setup.sh creates odoo.conf)
addons/
  vela_setup/          the store's state: all apps + our addons + shared settings
  vela_theme/          look & feel (Sidi Bou Said palette, Archivo, glass header, motion)
  vela_tech_catalog/   demo catalog (JSON + loader + real CC-licensed images)
  vela_analytics/      consent-aware event tracking (vela.events.v1), outbox, metrics, alerts
  vela_ai_agent/       AI analyst: analyses with evidence, proposals a manager approves
pipeline/            Kafka, gateway (+ pusher to Odoo), Spark (stream + daily job), HDFS, analytics-db, Grafana (step 3, phases A–D): ./scripts/pipeline.sh up core|stream|full [grafana] · see pipeline/README.md
scripts/             setup · update · drift · backup · restore · screenshot · analytics_demo · pipeline.sh · pipeline_bench.sh · report.sh · report/ · catalog/
docs/                adr/ (decisions), specs/ (requirements), plans/ (implementation plans), reports/ (measurements)
report/              academic report (LaTeX, ITBS template): build with ./scripts/report.sh → report/build/rapport.pdf
.claude/             shared Claude Code config: rules, skills, agents, hooks
```

## CI (GitHub Actions)

Every pull request and push to `main` runs `.github/workflows/ci.yml`:

| Job | Checks |
|---|---|
| Lint & static checks | ruff, XML/JSON/Python syntax, addon manifests, `vela_setup` depends on every addon, shellcheck, guard-hook tests, catalog validation, image credits up to date, workflow lint, compose validity |
| Secret scan | gitleaks over the full git history |
| Pipeline unit tests | pytest in `pipeline/tests`: envelope validation and alert rules identical to Odoo's, gateway bridge contract, snapshot paging, health and lag (fake Kafka and DB), pusher to Odoo (cursor, backoff, heartbeat; fake Odoo), generator, `catalog.json` up to date |
| Spark tests | builds the Spark image and runs, inside it, the ingest job tests (clean/quarantine split, UTC date partitions, a streaming run resumed from its checkpoint), the windows query (rule parity with Odoo, dedup and watermark), the daily job (session funnel, slot baselines, overwrite per date, due dates, retention) and the schema parity on the image's Python 3.10 |
| Pipeline smoke | profile `stream` on the runner: one event through the gateway → Kafka → Spark → visible in `/v1/snapshot/metrics` |
| Build store from scratch | `setup.sh` on a clean runner → `update.sh` (idempotent) → `drift.sh` → smoke test → `page_check.mjs --strict` on 6 pages × 3 widths × light/dark. Screenshots and Odoo log uploaded as artifacts |

`.github/workflows/report.yml` runs only when `report/` or its scripts change: every `\cite` key
exists, every number is backed by a citation or `report/evidence.md`, the PDF builds (TeX Live
in Docker) with no undefined references, and the PDF is uploaded as the `rapport-pdf` artifact.
Before a chapter is done, also run the online reference check: `python3 scripts/report/check_refs.py`.

Merge only when CI is green. Run the same checks locally with the commands in
`.claude/rules/testing.md`.

## Useful commands

| Task | Command |
|---|---|
| Logs | `docker compose logs -f --tail=100 odoo` |
| Rebuild the throwaway test DB | `docker compose exec -T db dropdb -U odoo --force vela_test && ./scripts/setup.sh vela_test` |
| Compare your DB with a fresh build | `./scripts/drift.sh CommercePulse vela_test` |
| Backup / restore | `./scripts/backup.sh <db>` / `./scripts/restore.sh backups/<dir> [newdb]` |
