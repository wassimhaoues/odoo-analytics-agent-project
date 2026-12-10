"""Scheduler of the daily job (plan 0002 §8, P16): the `scheduler` service. No Airflow.

    python3 scheduler.py loop           on start, then every hour: run spark/daily.py for the
                                        due dates (daily.due_dates) and, once a day, retention
    python3 scheduler.py run [DATE...]  once, now: these dates, or the due ones (pipeline.sh batch)

Due dates come from analytics-db (dirty_date vs batch_run) with psycopg alone: Spark (a JVM in
local mode, ≈ 1 GB) only starts when there is work. Local mode, not the cluster: the worker's
executor memory belongs to the streaming job.
"""
import subprocess
import sys
import time
from datetime import datetime

PERIOD_S = 3600
SUBMIT = ["/opt/spark/bin/spark-submit", "--master", "local[2]", "--driver-memory", "640m",
          "--conf", "spark.ui.enabled=false", "--conf", "spark.hadoop.dfs.replication=1",
          "--conf", "spark.log.level=WARN",
          "/opt/vela/spark/daily.py"]


def log(message):
    print(f"vela-scheduler {datetime.utcnow():%Y-%m-%dT%H:%M:%SZ} {message}", flush=True)


def submit(args):
    """spark-submit daily.py with these arguments; returns the exit code."""
    return subprocess.call(SUBMIT + list(args))  # PYTHONPATH: set by the image


def tick(store, last_retention, now=None):
    """One scheduler pass. Returns (dates run, retention day done)."""
    from spark.daily import due_dates

    now = now or datetime.utcnow()
    days = due_dates(store.dirty_dates(), store.batch_runs(), now)
    if not days and last_retention == now.date():
        return [], last_retention
    log(f"daily job for {[d.isoformat() for d in days] or 'retention only'}")
    code = submit([d.isoformat() for d in days])
    if code:
        log(f"daily job exited with {code} (failed dates are retried next hour)")
    return days, now.date()


def main(argv):
    from spark.serving import PgStore

    store = PgStore()
    if argv[:1] == ["run"]:
        return submit(argv[1:] or ["--due"])
    if argv[:1] != ["loop"]:
        print(__doc__)
        return 2
    last_retention = None
    while True:
        try:
            _days, last_retention = tick(store, last_retention)
        except Exception as exc:  # noqa: BLE001 - analytics-db restarting: try again next hour
            log(f"pass failed: {type(exc).__name__}: {exc}")
        time.sleep(PERIOD_S)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
