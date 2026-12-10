# Infra & commands

All commands run from the repo root.

| Task | Command |
|---|---|
| Start / stop | `docker compose up -d` / `docker compose stop` |
| Logs | `docker compose logs -f --tail=100 odoo` |
| Restart after Python change | `docker compose restart odoo` |
| Install/upgrade addon (real DB) | `docker compose stop odoo && docker compose run --rm --no-deps odoo odoo -d CommercePulse -u <addon> --stop-after-init && docker compose start odoo` |
| Same on test DB (server can keep running) | `docker compose run --rm --no-deps odoo odoo -d vela_test -u <addon> --stop-after-init` |
| Odoo shell | `docker compose run --rm --no-deps -T odoo odoo shell -d <db> --no-http < script.py` |
| SQL | `docker compose exec -T db psql -U odoo -d <db>` |
| Read Odoo source | `docker compose exec -T odoo grep -rn "<x>" /usr/lib/python3/dist-packages/odoo/addons/<mod>` |
| Backup / restore | `./scripts/backup.sh <db>` / `./scripts/restore.sh backups/<dir> [newdb]` |
| Reset test DB | `docker compose exec -T db dropdb -U odoo --force vela_test` then `./scripts/setup.sh vela_test` |

## Facts

- Odoo listens on `127.0.0.1:8069` only, and `dbfilter = ^CommercePulse$` pins HTTP to the real DB. `vela_test` is CLI-only (a second DB without the filter makes every page redirect to the DB selector). Postgres has **no host port** (5432 belongs to
  another project on this machine). Other local containers (redis, mongo, seaweedfs) belong
  to other projects. Don't touch them.
- Volumes `odoo-db-data`, `odoo-web-data` hold all real data. Never `docker compose down -v`.
- `vela_analytics` → Kafka: `VELA_DELIVERY_MODE` (`local` default | `bridge`), `VELA_BRIDGE_URL`,
  `VELA_BRIDGE_TOKEN` in `.env`, passed to the Odoo container by docker-compose. After changing
  them: `docker compose up -d odoo` (recreates the container; restart alone keeps old env).
- Step 3 services (Kafka, Spark, HDFS) go in `pipeline/docker-compose.yml` (project
  `vela-pipeline`) with their own `pipeline/.env`, joined to the Odoo network **`vela_net`**
  (fixed name in the root compose file). Run them with `./scripts/pipeline.sh up core|stream|full [grafana]`, `down|status|gen|logs|sql|batch`;
  `up` syncs `VELA_BRIDGE_TOKEN` / `VELA_PIPELINE_TOKEN` between both `.env` files and fills the
  pipeline-only secrets (`VELA_SNAPSHOT_TOKEN`, analytics-db passwords). Mind RAM:
  start only the profile a task needs. Never `down -v` there either: `pipeline.sh reset` asks first.
- Odoo reaches the gateway at `http://gateway:8000`; the host at `127.0.0.1:8090`. Kafka has
  no host port (`docker compose --project-directory pipeline -f pipeline/docker-compose.yml exec kafka …`).
- Profile `full` (phase B): HDFS NameNode/DataNode (`apache/hadoop:3.5.0`, volumes `hdfs-name`,
  `hdfs-data`), Spark master/worker and the `stream` job (our image `pipeline/spark/`). UIs on
  127.0.0.1: NameNode 9870, Spark master 8080, job 4040. HDFS shell:
  `docker compose --project-directory pipeline -f pipeline/docker-compose.yml exec namenode hdfs dfs -ls /vela`.
  Replication is 1 (one DataNode); Spark sets it as the writer (`spark.hadoop.dfs.replication`).
- Profile `stream` (phase C): `analytics-db` (postgres:17, same pin as Odoo's, volume
  `analytics-db`, **no host port**) + `db-init` (applies `pipeline/sql/*.sql` on every `up`),
  Spark and `stream` with Parquet on the volume `vela-files` (`VELA_STORAGE=file`, mounted on
  `stream` and `spark-worker`). `full` = the same + HDFS (`VELA_STORAGE=hdfs`, set by pipeline.sh).
  SQL: `./scripts/pipeline.sh sql` (read-only `api_reader`, views `v_*` only). Viewer:
  http://127.0.0.1:8090/. Switching between `stream` and `full` changes the storage: each has
  its own checkpoints, so the new one replays Kafka from the start (upserts: same rows).
- Phase D: a `scheduler` service (Spark image, profiles `stream` and `full`) runs the daily job
  hourly for dirty dates in **Spark local mode** (not the cluster: the worker's memory belongs
  to the stream); `./scripts/pipeline.sh batch [YYYY-MM-DD…]` runs it now. The gateway's pusher
  sends results to Odoo (`ODOO_URL`, `VELA_PIPELINE_TOKEN`, role `gateway_pusher` with
  `PUSHER_DB_PASSWORD`); `up core` turns it off (`VELA_PUSH=0`). Odoo's side answers only in
  bridge mode. Grafana: `./scripts/pipeline.sh up stream|full grafana` → 127.0.0.1:3000, user
  `admin`, `GRAFANA_ADMIN_PASSWORD` in `pipeline/.env` (volume `grafana-data`). Benchmark and
  failure tests: `scripts/pipeline_bench.sh [--kill-stream 8]` (synthetic data, one window).
- Network change: `docker compose up -d` alone does not move running containers to a new
  network; use `docker compose up -d --force-recreate` (volumes are kept).
