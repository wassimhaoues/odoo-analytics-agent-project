"""Write side of the windows query: metric upserts, alert detection, dirty dates, health.

apply_windows(store, rows) runs on the driver for each micro-batch (foreachBatch). Rows are the
changed metric groups of that batch (update mode). Alerts are detected for every window whose
own rows or baseline changed: the touched windows plus the stored windows up to
BASELINE_WINDOWS after them, oldest first, like Odoo's _compute_range.

Two stores with the same methods: MemoryStore (tests, rule parity) and PgStore (analytics-db,
role spark_writer). Window times are naive UTC datetimes, like Odoo's. Every write is a keyed upsert, so a batch replayed after a crash rewrites
the same rows (BD-04).
"""
import json
import os

from common import rules as M

from spark.alerts import RULE_KEYS, detect

HISTORY = M.BASELINE_WINDOWS * M.WINDOW


def apply_windows(store, rows):
    """Upsert metric rows, then (re)detect alerts of the affected windows. Returns alerts."""
    if not rows:
        return []
    store.upsert_metrics(rows)
    found = []
    for dataset in sorted({r["dataset"] for r in rows}):
        first = min(r["window_start"] for r in rows if r["dataset"] == dataset)
        touched = {r["window_start"] for r in rows if r["dataset"] == dataset}
        touched |= set(store.windows(dataset, first, first + HISTORY + M.WINDOW))
        for window_start in sorted(touched):
            current = store.window_rows(dataset, window_start)
            history = store.history(dataset, window_start)
            alerts = detect(current, history)
            for alert in alerts:
                alert.update(window_start=window_start, window_end=window_start + M.WINDOW,
                             dataset=dataset)
                alert["evidence"]["window_start"] = window_start.strftime("%Y-%m-%dT%H:%M:%SZ")
            store.upsert_alerts(alerts)
            found += alerts
    return found


class MemoryStore:
    """In-process store with the same behaviour as PgStore (tests)."""

    def __init__(self):
        self.metrics, self.alerts, self.dirty, self.health = {}, {}, set(), {}

    def upsert_metrics(self, rows):
        for r in rows:
            self.metrics[(r["metric_key"], r["window_start"], r["segment"], r["dataset"])] = dict(r)

    def windows(self, dataset, start, end):
        return {k[1] for k in self.metrics if k[3] == dataset and start <= k[1] < end}

    def window_rows(self, dataset, window_start):
        return [r for k, r in self.metrics.items() if k[3] == dataset and k[1] == window_start]

    def history(self, dataset, window_start):
        return [r for k, r in self.metrics.items() if k[3] == dataset and k[0] in RULE_KEYS
                and window_start - HISTORY <= k[1] < window_start]

    def upsert_alerts(self, alerts):
        for a in alerts:
            self.alerts[(a["alert_type"], a["segment"], a["window_start"], a["dataset"])] = a

    def mark_dirty(self, dates):
        self.dirty |= set(dates)

    def record_health(self, record):
        self.health[record["query"]] = record


class PgStore:
    """analytics-db as spark_writer (ANALYTICS_DB_URL). One short transaction per call."""

    def __init__(self, url=None):
        self.url = url or os.environ["ANALYTICS_DB_URL"]

    def _run(self, sql, params_seq=None, fetch=False):
        import psycopg  # in the Spark image only (Dockerfile); tests use MemoryStore

        with psycopg.connect(self.url, connect_timeout=10, options="-c TimeZone=UTC") as conn, conn.cursor() as cur:
            if fetch:
                cur.execute(sql, params_seq)
                cols = [c.name for c in cur.description]
                return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
            cur.executemany(sql, params_seq)
            return None

    def upsert_metrics(self, rows):
        self._run(
            """INSERT INTO metric (metric_key, window_start, window_end, segment, dataset,
                                   numerator, denominator, value)
               VALUES (%(metric_key)s, %(window_start)s, %(window_end)s, %(segment)s,
                       %(dataset)s, %(numerator)s, %(denominator)s, %(value)s)
               ON CONFLICT (metric_key, window_start, segment, dataset) DO UPDATE
               SET numerator = EXCLUDED.numerator, denominator = EXCLUDED.denominator,
                   value = EXCLUDED.value
               WHERE (metric.numerator, metric.denominator)
                     IS DISTINCT FROM (EXCLUDED.numerator, EXCLUDED.denominator)""", rows)

    def windows(self, dataset, start, end):
        rows = self._run("""SELECT DISTINCT window_start FROM metric WHERE dataset = %s
                            AND window_start >= %s AND window_start < %s""",
                         (dataset, start, end), fetch=True)
        return {r["window_start"].replace(tzinfo=None) for r in rows}  # session is UTC

    def window_rows(self, dataset, window_start):
        return self._run("""SELECT metric_key, segment, numerator, denominator, value FROM metric
                            WHERE dataset = %s AND window_start = %s""",
                         (dataset, window_start), fetch=True)

    def history(self, dataset, window_start):
        return self._run("""SELECT metric_key, segment, numerator, denominator, value FROM metric
                            WHERE dataset = %s AND metric_key = ANY(%s)
                            AND window_start >= %s AND window_start < %s""",
                         (dataset, list(RULE_KEYS), window_start - HISTORY, window_start),
                         fetch=True)

    def upsert_alerts(self, alerts):
        if not alerts:
            return
        self._run(
            """INSERT INTO alert (alert_type, segment, window_start, window_end, dataset,
                                  severity, measured, baseline, threshold, sample_size,
                                  detection_rule, evidence)
               VALUES (%(alert_type)s, %(segment)s, %(window_start)s, %(window_end)s,
                       %(dataset)s, %(severity)s, %(measured)s, %(baseline)s, %(threshold)s,
                       %(sample_size)s, %(detection_rule)s, %(evidence)s)
               ON CONFLICT (alert_type, segment, window_start, dataset) DO UPDATE
               SET severity = EXCLUDED.severity, measured = EXCLUDED.measured,
                   baseline = EXCLUDED.baseline, threshold = EXCLUDED.threshold,
                   sample_size = EXCLUDED.sample_size,
                   detection_rule = EXCLUDED.detection_rule, evidence = EXCLUDED.evidence
               WHERE (alert.measured, alert.baseline, alert.evidence)
                     IS DISTINCT FROM (EXCLUDED.measured, EXCLUDED.baseline, EXCLUDED.evidence)""",
            [{**a, "evidence": json.dumps(a["evidence"])} for a in alerts])

    def mark_dirty(self, dates):
        self._run("""INSERT INTO dirty_date (date) VALUES (%s)
                     ON CONFLICT (date) DO UPDATE SET touched_at = now()""",
                  [(d,) for d in dates])

    def record_health(self, record):
        self._run(
            """INSERT INTO stream_health (query, kind, at, batch, input_rows, rows_per_s,
                                          offsets, error)
               VALUES (%(query)s, %(kind)s, %(at)s, %(batch)s, %(rows)s, %(rows_per_s)s,
                       %(offsets)s, %(error)s)
               ON CONFLICT (query) DO UPDATE SET kind = EXCLUDED.kind, at = EXCLUDED.at,
                   batch = COALESCE(EXCLUDED.batch, stream_health.batch),
                   input_rows = COALESCE(EXCLUDED.input_rows, stream_health.input_rows),
                   rows_per_s = COALESCE(EXCLUDED.rows_per_s, stream_health.rows_per_s),
                   offsets = COALESCE(EXCLUDED.offsets, stream_health.offsets),
                   error = EXCLUDED.error""",
            [{"batch": None, "rows": None, "rows_per_s": None, "error": None, "written": None,
              **record,
              "offsets": json.dumps(record["offsets"]) if record.get("offsets") else None}])
        if record.get("written"):  # rows written by an ingest query in this batch
            hour = record["at"].replace(minute=0, second=0, microsecond=0)
            self._run("""INSERT INTO ingest_hourly (hour, query, rows) VALUES (%s, %s, %s)
                         ON CONFLICT (hour, query) DO UPDATE
                         SET rows = ingest_hourly.rows + EXCLUDED.rows""",
                      [(hour, record["query"], record["written"])])

