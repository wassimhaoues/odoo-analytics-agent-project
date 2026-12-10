"""Pusher: analytics-db → Odoo (plan 0002 §4.1, P4, P17). A background task of the gateway.

Every 30 s: metric and alert rows with change_seq > the cursor (table push_cursor, one per
table), ≤ 500 of each, are POSTed to {ODOO_URL}/vela/analytics/pipeline as
{"heartbeat": {...}, "metrics": [...], "alerts": [...]} with Bearer VELA_PIPELINE_TOKEN. The
cursor moves to the highest change_seq sent only after a 200, so a crash or an Odoo outage
resends rows: they are keyed, a resend is a harmless re-upsert. A full page is followed at once
by the next one (catch-up after an outage). The heartbeat (last Spark progress, last window per
dataset) goes with every push, rows or not: Odoo's freshness (P17) depends on it.

Errors (Odoo down, 5xx, timeout) back off 30 s, 1, 2, 4, 8, 10 min; 401/403 stops the pusher
until the gateway restarts (a wrong token never fixes itself). Status for /v1/health: state,
last success, rows behind, last error. Odoo being down never slows the Spark stream: the
stream writes analytics-db, this reads it.
"""
import asyncio
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime

from fastapi.concurrency import run_in_threadpool

from .serving import iso

PAGE = 500
INTERVAL_S = 30
BACKOFF_S = (30, 60, 120, 240, 480, 600)
TIMEOUT_S = 30
PUSH_METRIC_COLS = ("metric_key", "window_start", "window_end", "segment", "dataset",
                    "numerator", "denominator", "value", "computed_at", "change_seq")
PUSH_ALERT_COLS = ("alert_type", "segment", "window_start", "window_end", "dataset", "severity",
                   "measured", "baseline", "threshold", "sample_size", "detection_rule",
                   "evidence", "computed_at", "change_seq")

log = logging.getLogger("vela.pusher")


class Unauthorized(Exception):
    """Odoo refused the token: no retry until restart."""


class PushError(Exception):
    """Odoo unreachable or failing: retry with backoff."""


def http_post(url, token, body, timeout=TIMEOUT_S):
    """POST JSON; returns the decoded answer of a 200, raises Unauthorized / PushError."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - ODOO_URL from .env
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise Unauthorized(f"Odoo answered {exc.code}") from exc
        if exc.code == 404:
            raise PushError("Odoo answered 404: VELA_DELIVERY_MODE=bridge in Odoo's .env?") from exc
        answer = exc.read()[:200]
        detail = f": {answer.decode(errors='replace')}" if answer.startswith(b"{") else ""
        raise PushError(f"Odoo answered {exc.code}{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise PushError(f"Odoo unreachable: {type(exc).__name__}") from exc


class PgPushDb:
    """analytics-db as gateway_pusher: SELECT on the views, UPDATE on push_cursor only."""

    def __init__(self, url):
        self.url = url

    def _conn(self):
        import psycopg

        return psycopg.connect(self.url, connect_timeout=5,
                               options="-c TimeZone=UTC -c statement_timeout=10000")

    def _query(self, sql, params=()):
        import psycopg

        try:
            with self._conn() as conn:
                cur = conn.execute(sql, params)
                cols = [c.name for c in cur.description]
                return [{k: iso(v) for k, v in zip(cols, row, strict=True)} for row in cur]
        except psycopg.Error as exc:
            raise PushError(f"analytics-db: {type(exc).__name__}") from exc

    def cursors(self):
        return {r["tbl"]: r["change_seq"] for r in self._query("SELECT tbl, change_seq FROM v_push_cursor")}

    def rows(self, table, after, limit=PAGE):
        view, cols = ("v_metric", PUSH_METRIC_COLS) if table == "metric" else ("v_alert", PUSH_ALERT_COLS)
        return self._query(f"SELECT {', '.join(cols)} FROM {view} WHERE change_seq > %s "  # noqa: S608 - fixed names
                           "ORDER BY change_seq LIMIT %s", (after, limit))

    def heartbeat(self):
        at = self._query("SELECT max(at) AS at FROM v_health")[0]["at"]
        windows = self._query("SELECT dataset, max(window_start) AS w FROM v_metric GROUP BY dataset")
        return {"at": at, "last_window": {r["dataset"]: r["w"] for r in windows}}

    def behind(self, cursors):
        return self._query(
            "SELECT (SELECT count(*) FROM v_metric WHERE change_seq > %s)"
            " + (SELECT count(*) FROM v_alert WHERE change_seq > %s) AS n",
            (cursors.get("metric", 0), cursors.get("alert", 0)))[0]["n"]

    def advance(self, moves):
        """moves: {table: change_seq}. Never moves a cursor backwards."""
        import psycopg

        try:
            with self._conn() as conn:
                for table, seq in moves.items():
                    conn.execute("UPDATE push_cursor SET change_seq = greatest(change_seq, %s), "
                                 "last_success = now() WHERE tbl = %s", (seq, table))
        except psycopg.Error as exc:
            raise PushError(f"analytics-db: {type(exc).__name__}") from exc


class Pusher:
    def __init__(self, db, post):
        """db: PgPushDb-like; post(body) → Odoo's answer (raises Unauthorized / PushError)."""
        self.db, self.post = db, post
        self.status = {"state": "starting", "last_success": None, "last_error": None,
                       "rows_behind": None, "last_result": None}

    def push_once(self):
        """One POST: heartbeat + the next page of each table. Returns True if a page was full."""
        cursors = self.db.cursors()
        metrics = self.db.rows("metric", cursors.get("metric", 0))
        alerts = self.db.rows("alert", cursors.get("alert", 0))
        body = {"heartbeat": {**self.db.heartbeat(), "sent_at": iso(datetime.now(UTC))},
                "metrics": metrics, "alerts": alerts}
        answer = self.post(body)
        moves = {t: rows[-1]["change_seq"] for t, rows in (("metric", metrics), ("alert", alerts))
                 if rows}
        if moves:
            self.db.advance(moves)
            cursors.update(moves)
        self.status.update(state="ok", last_success=iso(datetime.now(UTC)), last_error=None,
                           rows_behind=self.db.behind(cursors), last_result=answer)
        if metrics or alerts:
            log.info("pushed %s metrics, %s alerts to Odoo: %s", len(metrics), len(alerts), answer)
        return len(metrics) == PAGE or len(alerts) == PAGE

    def _behind(self):
        """Rows Odoo does not have yet, or None when analytics-db can't say."""
        try:
            return self.db.behind(self.db.cursors())
        except PushError:
            return None

    async def run(self, interval=INTERVAL_S, sleep=asyncio.sleep):
        failures = 0
        while True:
            try:
                more = await run_in_threadpool(self.push_once)
                failures = 0
                await sleep(0 if more else interval)
            except Unauthorized as exc:
                self.status.update(state="unauthorized", last_error=str(exc))
                log.error("pusher stopped: %s (check VELA_PIPELINE_TOKEN in both .env files, "
                          "then restart the gateway)", exc)
                return
            except Exception as exc:  # noqa: BLE001 - PushError, or a bug: log, back off, go on
                if not isinstance(exc, PushError):
                    log.exception("pusher error")
                wait = BACKOFF_S[min(failures, len(BACKOFF_S) - 1)]
                failures += 1
                self.status.update(state="retrying", last_error=str(exc),
                                   next_try=iso(datetime.fromtimestamp(time.time() + wait, UTC)),
                                   rows_behind=await run_in_threadpool(self._behind))
                log.warning("push failed (%s), next try in %s s", exc, wait)
                await sleep(wait)
