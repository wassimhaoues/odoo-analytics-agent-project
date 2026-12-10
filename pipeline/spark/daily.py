"""Daily batch job (plan docs/plans/0002-pipeline.md §8, P15, P16).

For each UTC date given: read <storage>/clean/date=D, drop duplicate event_ids (the stream only
deduplicates within its 10-minute watermark; history keeps every copy), then **overwrite** that
date's rows in analytics-db (idempotent per date):

  daily_funnel    (date, dataset): distinct sessions per funnel step, session conversion
                  (order_confirmed / sessions) and cart-to-order (order_confirmed / add_to_cart
                  sessions): spec 02 §5, the real session conversion, not event ratios
  daily_baseline  (date, metric_key, segment, dataset): the day's 288 five-minute slots of every
                  metric of spark/windows.py: mean, σ, max, total. Counts: a slot without events
                  is 0 (like the alert baselines). checkout_error_ratio: over the slots that had
                  checkout starts.

Late events (past the stream's watermark) are in clean/ and so in these numbers: the late-data
policy of P6. Then retention (P15): Parquet partitions and 5-minute rows older than 90 days,
daily rows older than 1 year.

    spark-submit daily.py 2026-12-08 [2026-12-09 ...]     run these dates
    spark-submit daily.py --due                          dates the scheduler would run now

Run by spark/scheduler.py (the `scheduler` service, Spark local mode) or
scripts/pipeline.sh batch [date...].
"""
import sys
from datetime import date, datetime, timedelta

from pyspark.sql import functions as F

SLOTS = 288  # 5-minute windows per day
FUNNEL_STEPS = ("page_view", "product_view", "add_to_cart", "checkout_started", "order_confirmed")
RETENTION = {"raw_days": 90, "daily_days": 365}  # P15


def funnel(events):
    """events (deduplicated, one date) → [{dataset, events, sessions, <step>…, conversion, …}]."""
    steps = [F.countDistinct(F.when(F.col("event") == s, F.col("session"))).alias(s)
             for s in FUNNEL_STEPS]
    rows = (events.groupBy(F.when(F.col("is_synthetic"), "demo").otherwise("real").alias("dataset"))
            .agg(F.count(F.lit(1)).alias("events"), F.countDistinct("session").alias("sessions"),
                 *steps)
            .collect())
    out = []
    for r in rows:
        d = r.asDict()
        d["conversion"] = d["order_confirmed"] / d["sessions"] if d["sessions"] else 0.0
        d["cart_to_order"] = d["order_confirmed"] / d["add_to_cart"] if d["add_to_cart"] else 0.0
        out.append(d)
    return out


def baseline(events):
    """events (deduplicated, one date) → per (metric_key, segment, dataset) slot statistics."""
    from spark.windows import aggregate

    windows = aggregate(events)
    is_ratio = F.col("metric_key") == "checkout_error_ratio"
    slot = F.col("denominator") > 0
    stats = (windows.groupBy("metric_key", "segment", "dataset").agg(
        F.sum("numerator").alias("total"),
        F.sum(F.when(slot, 1).otherwise(0)).alias("ratio_slots"),
        F.sum(F.when(slot, F.col("value"))).alias("ratio_sum"),
        F.sum(F.when(slot, F.col("value") * F.col("value"))).alias("ratio_sq"),
        F.sum(F.col("value") * F.col("value")).alias("sq"),
        F.max(F.when(~is_ratio | slot, F.col("value"))).alias("max"),
    ).collect())
    out = []
    for r in stats:
        ratio = r["metric_key"] == "checkout_error_ratio"
        if ratio and not r["ratio_slots"]:
            continue  # errors without any checkout start that day: no ratio to describe
        n = r["ratio_slots"] if ratio else SLOTS
        s, sq = (r["ratio_sum"], r["ratio_sq"]) if ratio else (r["total"], r["sq"])
        mean = s / n
        out.append({"metric_key": r["metric_key"], "segment": r["segment"],
                    "dataset": r["dataset"], "slots": n, "total": float(r["total"]),
                    "mean": mean, "stddev": max(sq / n - mean * mean, 0.0) ** 0.5,
                    "max": float(r["max"] or 0.0)})
    return out


def read_day(spark, base, day):
    """Clean events of one UTC date, one row per event_id (empty frame if none)."""
    try:
        clean = spark.read.parquet(f"{base}/clean")
    except Exception as exc:  # noqa: BLE001 - no clean/ yet (no event ever): nothing to do
        if "PATH_NOT_FOUND" in str(exc) or "UNABLE_TO_INFER_SCHEMA" in str(exc):
            return None
        raise
    return clean.where(F.col("date") == F.lit(day)).dropDuplicates(["event_id"])


def run_date(spark, base, store, day):
    """Recompute one date; the date's previous rows are replaced in one transaction."""
    started = datetime.utcnow()
    store.start_run(day, started)
    try:
        events = read_day(spark, base, day)
        if events is None:
            fun, base_rows, count = [], [], 0
        else:
            events = events.cache()
            count = events.count()
            fun, base_rows = (funnel(events), baseline(events)) if count else ([], [])
            events.unpersist()
        store.replace_daily(day, fun, base_rows)
        store.finish_run(day, "ok", count)
        return count
    except Exception as exc:
        store.finish_run(day, "failed", None, f"{type(exc).__name__}: {exc}"[:500])
        raise


def due_dates(dirty, runs, now):
    """Dates to (re)compute: dirty (events arrived) after their last good run, once the day is
    over (today's date waits until 00:15 UTC the next day), within the 90-day raw retention.

    dirty: {date: touched_at}; runs: {date: (status, started_at)}; naive UTC datetimes.
    """
    oldest = now.date() - timedelta(days=RETENTION["raw_days"])
    out = []
    for day, touched in dirty.items():
        if day < oldest or now < datetime.combine(day + timedelta(days=1), datetime.min.time()) \
                + timedelta(minutes=15):
            continue
        status, started = runs.get(day, (None, None))
        if status != "ok" or touched > started:
            out.append(day)
    return sorted(out)


def retention(spark, base, store, today):
    """P15: drop Parquet partitions date=<…> older than 90 days, then old serving rows.

    Readers use spark.sql.files.ignoreMissingFiles: the file sink's _spark_metadata log still
    lists the deleted files."""
    raw_cut = today - timedelta(days=RETENTION["raw_days"])
    jvm = spark._jvm
    conf = spark._jsc.hadoopConfiguration()
    removed = 0
    for name in ("clean", "quarantine"):
        path = jvm.org.apache.hadoop.fs.Path(f"{base}/{name}")
        fs = path.getFileSystem(conf)
        if not fs.exists(path):
            continue
        for status in fs.listStatus(path):
            part = status.getPath().getName()
            if part.startswith("date=") and part[5:] < raw_cut.isoformat():
                fs.delete(status.getPath(), True)
                removed += 1
    store.retention(raw_cut, today - timedelta(days=RETENTION["daily_days"]))
    return removed


def session(app="vela-daily"):
    from pyspark.sql import SparkSession

    return (SparkSession.builder.appName(app)
            .config("spark.sql.session.timeZone", "UTC")
            .config("spark.sql.files.ignoreMissingFiles", "true")  # after retention deletes
            .config("spark.sql.shuffle.partitions", "4")
            .getOrCreate())


def main(argv):
    from spark.serving import PgStore
    from spark.stream import storage_base

    store = PgStore()
    now = datetime.utcnow()
    if argv == ["--due"]:
        days = due_dates(store.dirty_dates(), store.batch_runs(), now)
    else:
        days = [date.fromisoformat(a) for a in argv]
    spark = session()
    base = storage_base()
    failed = 0
    for day in days:
        try:
            count = run_date(spark, base, store, day)
            print(f"vela-daily {day}: {count} events", flush=True)
        except Exception as exc:  # noqa: BLE001 - recorded in batch_run; next dates still run
            failed += 1
            print(f"vela-daily {day}: FAILED {exc}", file=sys.stderr, flush=True)
    removed = retention(spark, base, store, now.date())
    print(f"vela-daily retention: {removed} partition(s) older than "
          f"{RETENTION['raw_days']} days removed", flush=True)
    spark.stop()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
