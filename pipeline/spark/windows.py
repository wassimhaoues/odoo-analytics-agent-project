"""5-minute metrics from clean events (plan 0002 §5, tracking-contract.md "Metrics and alerts").

Each event contributes (metric_key, segment, numerator, denominator) rows, summed per UTC
5-minute window and dataset; the same keys as Odoo's vela.analytics.metric._compute_window:

  events.<event>        all, device:<device>, source:<source>   count
  checkout_error_ratio  all, device:<device>                   checkout_error / checkout_started
  add_to_cart           product:<sku>                          count
  product_view          product:<sku>                          count
  order_confirmed       product:<sku>                          count (simulated orders only)
  search_zero_results   all                                    searches with 0 results

`aggregate` works on a batch or a streaming DataFrame (the stream adds the watermark and the
event_id deduplication before it).
"""
from pyspark.sql import functions as F

WINDOW = "5 minutes"


def _row(key, segment, num=1.0, den=0.0):
    return F.struct(key.alias("metric_key"), segment.alias("segment"),
                    F.lit(num).alias("numerator"), F.lit(den).alias("denominator"))


def contributions(events):
    """One row per (event, metric it counts in): ts, dataset, metric_key, segment, num, den."""
    event, device, source = F.col("event"), F.col("device"), F.col("source")
    lit = F.lit
    by_device = [lit("all"), F.when(device.isNotNull(), F.concat(lit("device:"), device))]
    count_key = F.concat(lit("events."), event)
    items = [_row(count_key, lit("all")),
             F.when(device.isNotNull(), _row(count_key, by_device[1])),
             F.when(source.isNotNull(), _row(count_key, F.concat(lit("source:"), source)))]
    for segment in by_device:
        items.append(F.when((event == "checkout_started") & segment.isNotNull(),
                            _row(lit("checkout_error_ratio"), segment, 0.0, 1.0)))
        items.append(F.when((event == "checkout_error") & segment.isNotNull(),
                            _row(lit("checkout_error_ratio"), segment, 1.0, 0.0)))
    for key in ("add_to_cart", "product_view", "order_confirmed"):
        items.append(F.when((event == key) & F.col("product").isNotNull(),
                            _row(lit(key), F.concat(lit("product:"), F.col("product")))))
    items.append(F.when((event == "search") & (F.col("search_results_count") == 0),
                        _row(lit("search_zero_results"), lit("all"))))
    return (events
            .select("ts", F.when(F.col("is_synthetic"), "demo").otherwise("real").alias("dataset"),
                    F.explode(F.array(*items)).alias("m"))
            .where(F.col("m").isNotNull())
            .select("ts", "dataset", "m.*"))


def aggregate(events):
    """Metric rows per window: window_start, window_end, dataset, metric_key, segment,
    numerator, denominator, value (ratio for checkout_error_ratio, else the count)."""
    rows = (contributions(events)
            .groupBy(F.window("ts", WINDOW), "dataset", "metric_key", "segment")
            .agg(F.sum("numerator").alias("numerator"), F.sum("denominator").alias("denominator")))
    ratio = F.when(F.col("denominator") > 0, F.col("numerator") / F.col("denominator")).otherwise(0.0)
    return rows.select(
        F.col("window.start").alias("window_start"), F.col("window.end").alias("window_end"),
        "dataset", "metric_key", "segment", "numerator", "denominator",
        F.when(F.col("metric_key") == "checkout_error_ratio", ratio)
        .otherwise(F.col("numerator")).alias("value"))
