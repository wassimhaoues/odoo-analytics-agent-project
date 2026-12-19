"""Gateway (plan 0002 §4): the Odoo → Kafka bridge and the read side of analytics-db.

  POST /v1/events            Odoo → Kafka (VELA_BRIDGE_TOKEN)
  GET  /v1/snapshot/metrics  metric rows by change_seq cursor (VELA_SNAPSHOT_TOKEN)
  GET  /v1/snapshot/alerts   alert rows, same paging
  GET  /v1/health            Kafka, streaming heartbeat, last windows, lag, quarantine; no data
  GET  /                     viewer page (P10); GET /viewer/data its aggregates, no token:
                             the port is bound to 127.0.0.1 and the rows hold no personal data
  background task            pusher → Odoo POST /vela/analytics/pipeline (app/pusher.py, phase D)

Config (environment, from pipeline/.env):
  VELA_BRIDGE_TOKEN    bearer token Odoo sends (required: the gateway refuses to start without)
  VELA_SNAPSHOT_TOKEN  bearer token of snapshot readers (unset: snapshot answers 503)
  ANALYTICS_DB_URL     read-only role api_reader (unset or db down: snapshot 503, health partial)
  KAFKA_BOOTSTRAP      default kafka:9092
  ODOO_URL, VELA_PIPELINE_TOKEN, PUSHER_DB_URL   all three set: the pusher runs (else off);
  VELA_PUSH=0          pusher off (pipeline.sh sets it for profile core: no analytics-db)
"""
import asyncio
import contextlib
import hmac
import json
import logging
import os
from pathlib import Path

from common.kafka_sink import SinkUnavailable
from common.schema import envelope_errors
from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse

from .serving import ALERT_COLS, METRIC_COLS, Unavailable

MAX_EVENTS = 500
MAX_BODY_BYTES = 1024 * 1024
PLACEHOLDER = "change-me"
STALE_AFTER_S = 120  # trigger 30 s, idle ticks every 10 s: 2 minutes of silence = stuck job
LAG_QUERY = "windows"  # the query whose offsets say how far metrics are behind Kafka
VIEWER = Path(__file__).parent / "static" / "index.html"

log = logging.getLogger("vela.gateway")


def _error(status, message):
    return JSONResponse({"error": message}, status_code=status)


def _authorized(request, expected):
    given = request.headers.get("authorization", "").encode()
    return hmac.compare_digest(given, expected)


def lag_of(end_offsets, processed):
    """Kafka records not yet processed: Σ end − max(processed, earliest) over partitions.

    Structured Streaming keeps offsets in its checkpoint, not in a consumer group (plan §4):
    `processed` comes from stream_health ({"<partition>": next offset})."""
    if end_offsets is None or processed is None:
        return None
    return sum(max(0, high - max(int(processed.get(str(p), 0)), low))
               for p, (low, high) in end_offsets.items())


async def _read_batch(request):
    """The request's event list, or an error response (413 too large, 400 malformed)."""
    if int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
        return _error(413, "body larger than 1 MB")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            return _error(413, "body larger than 1 MB")
    try:
        batch = json.loads(body)["events"]
    except (ValueError, KeyError, TypeError):
        return _error(400, "body must be {events: [1..500]}")
    if not isinstance(batch, list) or not 0 < len(batch) <= MAX_EVENTS:
        return _error(400, "body must be {events: [1..500]}")
    return batch


async def _ingest(request, sink):
    """POST /v1/events after auth: validate each envelope, write the valid ones to Kafka."""
    batch = await _read_batch(request)
    if not isinstance(batch, list):
        return batch
    results, valid = [], []
    for envelope in batch:
        reason = envelope_errors(envelope)
        event_id = str(envelope.get("event_id", "")) if isinstance(envelope, dict) else ""
        if reason:
            results.append({"event_id": event_id, "status": "rejected", "error": reason})
        else:
            valid.append(envelope)
            results.append({"event_id": event_id, "status": "accepted"})
    if valid:
        try:
            await run_in_threadpool(sink.send, valid)
        except SinkUnavailable as exc:
            log.warning("batch of %s not written to Kafka: %s", len(valid), exc)
            return _error(503, "kafka unavailable, retry later")
    rejected = len(batch) - len(valid)
    log.info("batch: %s accepted, %s rejected", len(valid), rejected)
    return {"results": results}


async def _health_body(sink, reader, pusher=None):
    """(body of /v1/health, kafka up?): Kafka, analytics-db, heartbeat, staleness and lag."""
    kafka = await run_in_threadpool(sink.ready)
    body = {"kafka": "up" if kafka else "down", "analytics_db": "absent", "stale": None,
            "heartbeat_age_s": None, "lag": None, "queries": {}, "last_window": {},
            "quarantine": None, "odoo_push": dict(pusher.status) if pusher else None}
    if reader is not None:
        try:
            body.update(await run_in_threadpool(reader.health), analytics_db="up")
        except Unavailable:
            body["analytics_db"] = "down"
    if body["analytics_db"] != "up":
        return body, kafka
    ages = [q["age_s"] for q in body["queries"].values() if q.get("age_s") is not None]
    body["heartbeat_age_s"] = min(ages) if ages else None
    body["stale"] = not ages or min(ages) > STALE_AFTER_S
    if kafka:
        processed = body["queries"].get(LAG_QUERY, {}).get("offsets")
        body["lag"] = lag_of(await run_in_threadpool(sink.end_offsets), processed)
    return body, kafka


def create_app(sink, token, reader=None, snapshot_token=None, pusher=None):
    if not token or token == PLACEHOLDER:
        raise RuntimeError("VELA_BRIDGE_TOKEN is not set: run scripts/pipeline.sh up")
    expected = f"Bearer {token}".encode()
    snapshot_ok = bool(snapshot_token) and snapshot_token != PLACEHOLDER
    snapshot_expected = f"Bearer {snapshot_token}".encode() if snapshot_ok else b""

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        task = asyncio.create_task(pusher.run()) if pusher else None
        try:
            yield
        finally:
            if task:
                task.cancel()

    app = FastAPI(title="vela gateway", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)

    @app.post("/v1/events")
    async def events(request: Request):
        if not _authorized(request, expected):
            return _error(401, "bad token")
        return await _ingest(request, sink)

    async def snapshot(request, view, cols, after, dataset, key, limit):
        if not snapshot_ok or reader is None:
            return _error(503, "snapshot not configured: profile stream or full")
        if not _authorized(request, snapshot_expected):
            return _error(401, "bad token")
        try:
            rows = await run_in_threadpool(reader.page, view, cols, after, limit, dataset, key)
        except Unavailable as exc:
            return _error(503, f"analytics-db unavailable ({exc})")
        return {"rows": rows, "next_after": rows[-1]["change_seq"] if rows else after,
                "more": len(rows) == limit}

    paging = {"after": Query(0, ge=0), "dataset": Query(None, pattern="^(real|demo)$"),
              "limit": Query(500, ge=1, le=1000)}

    @app.get("/v1/snapshot/metrics")
    async def snapshot_metrics(request: Request, after: int = paging["after"],
                               dataset: str | None = paging["dataset"],
                               key: str | None = Query(None, max_length=80),
                               limit: int = paging["limit"]):
        return await snapshot(request, "v_metric", METRIC_COLS, after, dataset, key, limit)

    @app.get("/v1/snapshot/alerts")
    async def snapshot_alerts(request: Request, after: int = paging["after"],
                              dataset: str | None = paging["dataset"],
                              alert_type: str | None = Query(None, max_length=80),
                              limit: int = paging["limit"]):
        return await snapshot(request, "v_alert", ALERT_COLS, after, dataset, alert_type, limit)

    @app.get("/v1/health")
    async def health():
        body, kafka = await _health_body(sink, reader, pusher)
        return JSONResponse(body, status_code=200 if kafka else 503)

    @app.get("/")
    async def viewer():
        return FileResponse(VIEWER, headers={"Cache-Control": "no-store"})

    @app.get("/viewer/data")
    async def viewer_data(dataset: str = Query("real", pattern="^(real|demo)$")):
        body, _kafka = await _health_body(sink, reader, pusher)
        data = {"dataset": dataset, "health": body, "metrics": [], "products": [], "alerts": []}
        if body["analytics_db"] == "up":
            try:
                data.update(await run_in_threadpool(reader.viewer, dataset))
            except Unavailable:
                pass
        return data

    return app


def build():
    """Entry point for uvicorn --factory."""
    from common.kafka_sink import KafkaSink

    from .serving import PgReader

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    env = {k: os.environ.get(k, "").strip() for k in (
        "ANALYTICS_DB_URL", "VELA_BRIDGE_TOKEN", "VELA_SNAPSHOT_TOKEN", "ODOO_URL",
        "VELA_PIPELINE_TOKEN", "PUSHER_DB_URL", "VELA_PUSH")}
    url = env["ANALYTICS_DB_URL"]
    return create_app(KafkaSink(), env["VELA_BRIDGE_TOKEN"],
                      reader=PgReader(url) if url and ":@" not in url else None,
                      snapshot_token=env["VELA_SNAPSHOT_TOKEN"], pusher=build_pusher(env))


def build_pusher(env):
    """The Odoo pusher when ODOO_URL, VELA_PIPELINE_TOKEN and PUSHER_DB_URL are all set."""
    from .pusher import PgPushDb, Pusher, http_post

    odoo, token, db_url = env["ODOO_URL"], env["VELA_PIPELINE_TOKEN"], env["PUSHER_DB_URL"]
    if env["VELA_PUSH"] == "0":  # profile core: no analytics-db to read
        return None
    if not odoo or token in ("", PLACEHOLDER) or not db_url or ":@" in db_url:
        log.info("pusher off: ODOO_URL, VELA_PIPELINE_TOKEN or PUSHER_DB_URL not set")
        return None
    url = f"{odoo.rstrip('/')}/vela/analytics/pipeline"
    return Pusher(PgPushDb(db_url), lambda body: http_post(url, token, body))
