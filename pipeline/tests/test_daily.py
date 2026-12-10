"""Daily batch job (plan 0002 §8, §12): session funnel, slot baselines, dedup over the whole day,
idempotent overwrite per date, due dates of the scheduler, retention."""
from datetime import date, datetime, timedelta

import pytest

pytest.importorskip("pyspark")

from spark.daily import SLOTS, due_dates, retention, run_date  # noqa: E402
from spark.serving import MemoryStore  # noqa: E402

DAY = date(2026, 12, 8)
SCHEMA = ("event_id string, event string, ts timestamp, session string, device string, "
          "source string, product string, search_results_count int, is_synthetic boolean, "
          "date date")


def ev(n, event, minute, session, product=None, results=None, synthetic=False, day=DAY):
    ts = datetime.combine(day, datetime.min.time()) + timedelta(minutes=minute)
    return (f"00000000-0000-4000-8000-{n:012d}", event, ts, session, "desktop", "instagram",
            product, results, synthetic, day)


def write_clean(spark, base, rows):
    """Like the stream's clean/ sink: Parquet partitioned by date (appends a new file)."""
    spark.createDataFrame(rows, SCHEMA).write.mode("append").partitionBy("date") \
        .parquet(f"{base}/clean")


# session a: full funnel; b: cart only; c: page only; d: demo order (other dataset)
EVENTS = [
    ev(1, "page_view", 0, "a"), ev(2, "product_view", 1, "a", "VT-LAP-001"),
    ev(3, "add_to_cart", 2, "a", "VT-LAP-001"), ev(4, "checkout_started", 3, "a"),
    ev(5, "order_confirmed", 4, "a"),
    ev(6, "page_view", 10, "b"), ev(7, "add_to_cart", 11, "b", "VT-LAP-001"),
    ev(8, "checkout_started", 12, "b"), ev(9, "checkout_error", 13, "b"),
    ev(10, "page_view", 20, "c"), ev(11, "search", 21, "c", results=0),
    ev(12, "page_view", 30, "d", synthetic=True), ev(13, "order_confirmed", 31, "d", synthetic=True),
]


def test_funnel_baseline_and_dedup(spark, tmp_path):
    base = f"file://{tmp_path}"
    write_clean(spark, base, EVENTS)
    write_clean(spark, base, [EVENTS[0], EVENTS[2]])  # resent by Odoo: the same event_ids again
    write_clean(spark, base, [ev(99, "page_view", 5, "z", day=DAY + timedelta(days=1))])
    store = MemoryStore()
    assert run_date(spark, base, store, DAY) == 13  # 15 rows, 13 distinct event_ids
    real = store.funnel[(DAY, "real")]
    assert {k: real[k] for k in ("events", "sessions", "page_view", "product_view", "add_to_cart",
                                 "checkout_started", "order_confirmed")} == {
        "events": 11, "sessions": 3, "page_view": 3, "product_view": 1, "add_to_cart": 2,
        "checkout_started": 2, "order_confirmed": 1}
    assert real["conversion"] == pytest.approx(1 / 3)  # sessions, not event ratios (spec 02 §5)
    assert real["cart_to_order"] == pytest.approx(1 / 2)
    assert store.funnel[(DAY, "demo")]["conversion"] == 1.0

    views = store.baseline[(DAY, "events.page_view", "all", "real")]
    assert (views["total"], views["slots"], views["max"]) == (3.0, SLOTS, 1.0)
    assert views["mean"] == pytest.approx(3 / SLOTS)
    assert views["stddev"] == pytest.approx((3 / SLOTS - (3 / SLOTS) ** 2) ** 0.5)
    ratio = store.baseline[(DAY, "checkout_error_ratio", "all", "real")]
    # slots with checkout starts: 00:00 (0 errors / 1) and 00:10 (1 / 1) → mean 0.5 over 2 slots
    assert (ratio["slots"], ratio["mean"], ratio["max"]) == (2, 0.5, 1.0)
    assert store.baseline[(DAY, "add_to_cart", "product:VT-LAP-001", "real")]["total"] == 2.0
    assert store.baseline[(DAY, "events.page_view", "source:instagram", "real")]["total"] == 3.0
    assert store.runs[DAY]["status"] == "ok"


def test_rerun_overwrites_the_date(spark, tmp_path):  # P16: idempotent per date
    base = f"file://{tmp_path}"
    write_clean(spark, base, EVENTS)
    store = MemoryStore()
    run_date(spark, base, store, DAY)
    first = (dict(store.funnel), dict(store.baseline))
    run_date(spark, base, store, DAY)
    assert (store.funnel, store.baseline) == first
    write_clean(spark, base, [ev(50, "page_view", 40, "late")])  # late event, same date
    run_date(spark, base, store, DAY)
    assert store.funnel[(DAY, "real")]["sessions"] == 4
    assert store.baseline[(DAY, "events.page_view", "all", "real")]["total"] == 4.0


def test_empty_storage_records_zero(spark, tmp_path):
    store = MemoryStore()
    assert run_date(spark, f"file://{tmp_path}", store, DAY) == 0
    assert store.runs[DAY]["status"] == "ok"
    assert store.funnel == {}


def test_due_dates():
    now = datetime(2026, 12, 9, 0, 20)
    ran = datetime(2026, 12, 7, 0, 30)
    dirty = {date(2026, 12, 9): now,                      # today: not over yet
             date(2026, 12, 8): datetime(2026, 12, 8, 23, 59),  # yesterday, never run
             date(2026, 12, 6): datetime(2026, 12, 7, 9, 0),    # late events after its run
             date(2026, 12, 5): datetime(2026, 12, 6, 0, 1),    # run after its last event
             date(2026, 12, 4): datetime(2026, 12, 5, 0, 1),    # last run failed
             date(2026, 8, 1): datetime(2026, 12, 8)}            # past the 90-day raw retention
    runs = {date(2026, 12, 6): ("ok", ran), date(2026, 12, 5): ("ok", ran),
            date(2026, 12, 4): ("failed", ran)}
    assert due_dates(dirty, runs, now) == [date(2026, 12, 4), date(2026, 12, 6), date(2026, 12, 8)]
    assert due_dates(dirty, runs, datetime(2026, 12, 9, 0, 10)) == [
        date(2026, 12, 4), date(2026, 12, 6)]  # yesterday waits until 00:15


def test_retention_drops_old_partitions_and_rows(spark, tmp_path):
    base = f"file://{tmp_path}"
    today = date(2026, 12, 9)
    old = today - timedelta(days=91)
    write_clean(spark, base, [ev(1, "page_view", 0, "a", day=old), ev(2, "page_view", 0, "b")])
    store = MemoryStore()
    store.metrics = {("events.page_view", datetime.combine(old, datetime.min.time()), "all", "real"): {},
                     ("events.page_view", datetime(2026, 12, 8), "all", "real"): {}}
    assert retention(spark, base, store, today) == 1
    assert sorted(p.name for p in (tmp_path / "clean").iterdir() if p.name.startswith("date=")) \
        == [f"date={DAY}"]
    assert [k[1].date() for k in store.metrics] == [DAY]
