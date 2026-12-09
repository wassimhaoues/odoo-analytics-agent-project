"""Read side of analytics-db for the gateway (plan 0002 §4, §6): role api_reader, views only.

PgReader backs GET /v1/snapshot/*, /v1/health and the viewer. Tests use a fake with the same
methods. Rows hold aggregates only: no raw events, no personal data (spec 03 §3).
"""
from datetime import UTC, datetime

METRIC_COLS = ("metric_key", "window_start", "window_end", "segment", "dataset", "source",
               "numerator", "denominator", "value", "computed_at", "change_seq")
ALERT_COLS = ("alert_type", "segment", "window_start", "window_end", "dataset", "source",
              "severity", "measured", "baseline", "threshold", "sample_size", "detection_rule",
              "evidence", "computed_at", "change_seq")
VIEWER_KEYS = ("events.page_view", "events.product_view", "events.search", "events.add_to_cart",
               "events.checkout_started", "events.checkout_error", "events.order_confirmed",
               "checkout_error_ratio", "search_zero_results")


def iso(value):
    """UTC timestamp text with Z, like the event envelope; other values unchanged."""
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return value


class Unavailable(Exception):
    """analytics-db not configured or not reachable."""


class PgReader:
    def __init__(self, url):
        self.url = url

    def _query(self, sql, params=()):
        import psycopg

        try:
            with psycopg.connect(self.url, connect_timeout=3,
                                 options="-c TimeZone=UTC -c statement_timeout=5000") as conn:
                cur = conn.execute(sql, params)
                cols = [c.name for c in cur.description]
                return [{k: iso(v) for k, v in zip(cols, row, strict=True)} for row in cur]
        except psycopg.Error as exc:
            raise Unavailable(type(exc).__name__) from exc

    def page(self, view, cols, after, limit, dataset=None, key=None):
        """Rows with change_seq > after, oldest change first (cursor paging, plan §6)."""
        key_col = "metric_key" if view == "v_metric" else "alert_type"
        sql = (f"SELECT {', '.join(cols)} FROM {view} WHERE change_seq > %s"  # noqa: S608 - fixed names
               " AND (%s::text IS NULL OR dataset = %s)"
               f" AND (%s::text IS NULL OR {key_col} = %s) ORDER BY change_seq LIMIT %s")
        return self._query(sql, (after, dataset, dataset, key, key, limit))

    def health(self):
        queries = self._query("SELECT query, kind, at, batch, input_rows, rows_per_s, offsets, "
                              "error, extract(epoch FROM age)::int AS age_s FROM v_health")
        windows = self._query("SELECT dataset, max(window_start) AS last_window FROM v_metric "
                              "GROUP BY dataset")
        quarantine = self._query(
            "SELECT coalesce(sum(rows), 0)::bigint AS rows, date_trunc('hour', now()) "
            "- interval '1 hour' AS since FROM v_ingest_hourly WHERE query = 'ingest_quarantine' "
            "AND hour >= date_trunc('hour', now()) - interval '1 hour'")
        return {"queries": {q.pop("query"): q for q in queries},
                "last_window": {w["dataset"]: w["last_window"] for w in windows},
                "quarantine": quarantine[0]}

    def viewer(self, dataset):
        """Last 12 windows of the main counters, open alerts of the last day, top products."""
        metrics = self._query(
            "SELECT window_start, metric_key, numerator, denominator, value FROM v_metric "
            "WHERE dataset = %s AND segment = 'all' AND metric_key = ANY(%s) AND window_start >="
            " (SELECT max(window_start) FROM v_metric WHERE dataset = %s) - interval '55 minutes'"
            " ORDER BY window_start", (dataset, list(VIEWER_KEYS), dataset))
        products = self._query(
            "SELECT segment, sum(numerator)::int AS adds FROM v_metric WHERE dataset = %s AND "
            "metric_key = 'add_to_cart' AND window_start >= (SELECT max(window_start) "
            "FROM v_metric WHERE dataset = %s) - interval '55 minutes' "
            "GROUP BY segment ORDER BY adds DESC LIMIT 8", (dataset, dataset))
        alerts = self._query(
            f"SELECT {', '.join(ALERT_COLS)} FROM v_alert WHERE dataset = %s "  # noqa: S608
            "AND window_start >= now() - interval '1 day' ORDER BY window_start DESC LIMIT 20",
            (dataset,))
        return {"metrics": metrics, "products": products, "alerts": alerts}
