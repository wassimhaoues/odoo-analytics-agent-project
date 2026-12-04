"""Gateway: the Odoo → Kafka bridge (plan 0002 §4). Phase A: POST /v1/events, GET /v1/health.

Config (environment, from pipeline/.env):
  VELA_BRIDGE_TOKEN   bearer token Odoo sends (required: the gateway refuses to start without)
  KAFKA_BOOTSTRAP     default kafka:9092
"""
import hmac
import json
import logging
import os

from common.kafka_sink import SinkUnavailable
from common.schema import envelope_errors
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

MAX_EVENTS = 500
MAX_BODY_BYTES = 1024 * 1024
PLACEHOLDER = "change-me"

log = logging.getLogger("vela.gateway")


def _error(status, message):
    return JSONResponse({"error": message}, status_code=status)


def create_app(sink, token):
    if not token or token == PLACEHOLDER:
        raise RuntimeError("VELA_BRIDGE_TOKEN is not set: run scripts/pipeline.sh up")
    expected = f"Bearer {token}".encode()
    app = FastAPI(title="vela gateway", docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/v1/events")
    async def events(request: Request):
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, expected):
            return _error(401, "bad token")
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

    @app.get("/v1/health")
    async def health():
        kafka = await run_in_threadpool(sink.ready)
        return JSONResponse({"kafka": "up" if kafka else "down"},
                            status_code=200 if kafka else 503)

    return app


def build():
    """Entry point for uvicorn --factory."""
    from common.kafka_sink import KafkaSink

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return create_app(KafkaSink(), os.environ.get("VELA_BRIDGE_TOKEN", "").strip())
