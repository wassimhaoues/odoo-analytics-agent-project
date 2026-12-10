import hmac
import json
import logging
import os

from odoo import http
from odoo.http import request

from ..services import delivery
from ..services import pipeline_intake as P

_logger = logging.getLogger(__name__)


class VelaAnalyticsPipeline(http.Controller):
    @http.route(
        "/vela/analytics/pipeline", type="http", auth="public", methods=["POST"],
        csrf=False,  # server-to-server (gateway pusher), Bearer token instead of a session
        save_session=False, sitemap=False,
    )
    def ingest(self, **_kw):
        """Results of the Spark pipeline (plan 0002 §9.2). Order matters: 404 unless bridge
        mode → size cap before reading → token → parse → per-row validation → upsert."""
        if delivery.config()[0] != "bridge":
            return request.not_found()
        http_req = request.httprequest
        if (http_req.content_length or 0) > P.MAX_BODY_BYTES:
            return self._json(413, {"error": "body larger than 2 MB"})
        token = (os.environ.get("VELA_PIPELINE_TOKEN") or "").strip()
        sent = http_req.headers.get("Authorization", "")
        if not token or token == "change-me" or not hmac.compare_digest(
                sent.encode(), f"Bearer {token}".encode()):
            return self._json(401, {"error": "bad token"})
        raw = http_req.get_data(cache=False)
        if len(raw) > P.MAX_BODY_BYTES:
            return self._json(413, {"error": "body larger than 2 MB"})
        try:
            body = json.loads(raw)
            metrics, alerts = body.get("metrics") or [], body.get("alerts") or []
            heartbeat = P.heartbeat_vals(body.get("heartbeat") or {})
        except (ValueError, AttributeError):
            return self._json(400, {"error": "body must be {heartbeat, metrics, alerts}"})
        if not isinstance(metrics, list) or not isinstance(alerts, list) \
                or len(metrics) > P.MAX_ROWS or len(alerts) > P.MAX_ROWS:
            return self._json(400, {"error": "metrics and alerts: lists of at most 500 rows"})
        # sudo: trust boundary. Token checked above, every row validated in _ingest_pipeline;
        # writes only vela.analytics.metric / .alert / .heartbeat
        env = request.env(su=True)
        result = {"metrics": env["vela.analytics.metric"]._ingest_pipeline(metrics),
                  "alerts": env["vela.analytics.alert"]._ingest_pipeline(alerts)}
        env["vela.analytics.heartbeat"]._store(*heartbeat)
        rejected = result["metrics"]["rejected"] + result["alerts"]["rejected"]
        if rejected:
            _logger.warning("vela_analytics: pipeline push, %s rows rejected: %s", rejected,
                            result["metrics"]["errors"] + result["alerts"]["errors"])
        return self._json(200, result)

    @staticmethod
    def _json(status, payload):
        return request.make_json_response(payload, status=status)
