"""Phase D of plan 0002: results pushed by the pipeline, _snapshot, requeue (plan §9, §12)."""
import json
import os
import uuid
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import HttpCase, TransactionCase, tagged

from ..services import pipeline_intake as P

URL = "/vela/analytics/pipeline"
TOKEN = "pipeline-test-token"


def bridge(mode="bridge", token=TOKEN):
    return patch.dict(os.environ, {"VELA_DELIVERY_MODE": mode, "VELA_PIPELINE_TOKEN": token})


def metric(**kw):
    return {"metric_key": "events.page_view", "segment": "all", "dataset": "demo",
            "window_start": "2026-12-01T10:05:00Z", "window_end": "2026-12-01T10:10:00Z",
            "numerator": 7, "denominator": 0, "value": 7, "change_seq": 1, **kw}


def alert(**kw):
    return {"alert_type": "checkout_error_spike", "segment": "all", "dataset": "demo",
            "window_start": "2026-12-01T10:05:00Z", "window_end": "2026-12-01T10:10:00Z",
            "severity": "high", "measured": 0.5, "baseline": 0.05, "threshold": 0.1,
            "sample_size": 40, "detection_rule": "error ratio ≥ 2 × mean",
            "evidence": {"checkout_errors": 20, "checkout_starts": 40}, **kw}


def heartbeat(at="2026-12-01T10:11:00Z"):
    return {"at": at, "last_window": {"demo": "2026-12-01T10:05:00Z"}, "sent_at": at}


@tagged("post_install", "-at_install", "vela")
class TestPipelineIntake(HttpCase):
    def setUp(self):
        super().setUp()
        self.Metric = self.env["vela.analytics.metric"]
        self.Alert = self.env["vela.analytics.alert"]

    def post(self, body, token=TOKEN, raw=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return self.url_open(URL, data=raw if raw is not None else json.dumps(body),
                             headers=headers)

    def pipeline_rows(self, model):
        return model.search([("source", "=", "pipeline"), ("dataset", "=", "demo"),
                             ("window_start", "=", "2026-12-01 10:05:00")])

    def test_local_mode_answers_404(self):  # P18: both directions or none
        with bridge(mode="local"):
            res = self.post({"heartbeat": heartbeat(), "metrics": [metric()]})
        self.assertEqual(res.status_code, 404)
        self.assertFalse(self.pipeline_rows(self.Metric))

    def test_bad_or_missing_token(self):
        with bridge():
            self.assertEqual(self.post({"metrics": [metric()]}, token="wrong").status_code, 401)
            self.assertEqual(self.post({"metrics": [metric()]}, token=None).status_code, 401)
        with bridge(token="change-me"):  # placeholder never accepted
            self.assertEqual(self.post({"metrics": [metric()]}, token="change-me").status_code, 401)
        self.assertFalse(self.pipeline_rows(self.Metric))

    def test_oversize_refused_before_reading(self):
        with bridge():
            res = self.post(None, raw="x" * (P.MAX_BODY_BYTES + 1))
        self.assertEqual(res.status_code, 413)

    def test_bad_body_and_too_many_rows(self):
        with bridge():
            self.assertEqual(self.post(None, raw="not json").status_code, 400)
            self.assertEqual(self.post({"metrics": "x"}).status_code, 400)
            self.assertEqual(self.post({"metrics": [metric()] * 501}).status_code, 400)
            self.assertEqual(self.post({"heartbeat": {"at": "yesterday"}}).status_code, 400)

    def test_upsert_idempotent_and_invalid_rows_rejected(self):
        body = {"heartbeat": heartbeat(), "metrics": [
            metric(), metric(segment="device:mobile", numerator=3, value=3),
            metric(metric_key="events.drop_table"),            # unknown event
            metric(segment="product:VT-LAP-001"),              # wrong segment for the key
            metric(window_start="2026-12-01T10:07:00Z"),       # not a window start
            metric(numerator=-1),                              # negative count
        ]}
        with bridge():
            first = self.post(body).json()
            again = self.post(body).json()
        self.assertEqual((first["metrics"]["created"], first["metrics"]["rejected"]), (2, 4))
        self.assertEqual(sorted(first["metrics"]["errors"]), sorted(
            ["bad_metric_key", "bad_segment", "bad_window_start", "bad_numerator"]))
        self.assertEqual((again["metrics"]["created"], again["metrics"]["unchanged"]), (0, 2))
        rows = self.pipeline_rows(self.Metric)
        self.assertEqual(sorted(rows.mapped("value")), [3.0, 7.0])
        with bridge():
            self.post({"heartbeat": heartbeat(), "metrics": [metric(numerator=9, value=9)]})
        self.assertEqual(sorted(self.pipeline_rows(self.Metric).mapped("value")), [3.0, 9.0])

    def test_alert_status_kept_and_heartbeat_stored(self):
        with bridge():
            self.post({"heartbeat": heartbeat(), "alerts": [alert()]})
        pushed = self.pipeline_rows(self.Alert)
        self.assertEqual((len(pushed), pushed.status, pushed.severity), (1, "new", "high"))
        pushed.action_acknowledge()
        with bridge():
            res = self.post({"heartbeat": heartbeat("2026-12-01T10:12:00Z"),
                             "alerts": [alert(measured=0.6), alert(alert_type="nope")]}).json()
        self.assertEqual((res["alerts"]["updated"], res["alerts"]["rejected"]), (1, 1))
        self.assertEqual((pushed.status, pushed.measured), ("acknowledged", 0.6))
        hb = self.env["vela.analytics.heartbeat"]._current()
        self.assertEqual(hb.at, fields.Datetime.to_datetime("2026-12-01 10:12:00"))
        self.assertEqual(hb.last_window, {"demo": "2026-12-01T10:05:00Z"})

    def test_only_analytics_models_written(self):
        partners = self.env["res.partner"].search_count([])
        with bridge():
            self.post({"heartbeat": heartbeat(), "metrics": [metric()], "alerts": [alert()],
                       "res.partner": [{"name": "x"}]})
        self.assertEqual(self.env["res.partner"].search_count([]), partners)


@tagged("post_install", "-at_install", "vela")
class TestSnapshotAndRequeue(TransactionCase):
    def setUp(self):
        super().setUp()
        self.Metric = self.env["vela.analytics.metric"]
        self.Heartbeat = self.env["vela.analytics.heartbeat"]
        self.window = fields.Datetime.to_datetime("2026-12-01 10:05:00")
        for source in ("local", "pipeline"):
            self.Metric.create({"metric_key": "events.page_view", "segment": "all",
                                "dataset": "real", "source": source,
                                "window_start": self.window,
                                "window_end": self.window + timedelta(minutes=5),
                                "numerator": 1, "value": 1,
                                "computed_at": fields.Datetime.now()})

    def snapshot(self):
        return self.Metric._snapshot("real", since=self.window, until=self.window + timedelta(minutes=5))

    def test_fresh_heartbeat_pipeline_for_metrics_and_alerts(self):  # P17, IN-04
        self.Heartbeat._store(fields.Datetime.now() - timedelta(minutes=14), {})
        with bridge():
            snap = self.snapshot()
        self.assertEqual((snap["source"], snap["stale"], snap["pipeline_stale"]),
                         ("pipeline", False, False))
        self.assertEqual(set(snap["metrics"].mapped("source")), {"pipeline"})

    def test_idle_store_with_fresh_heartbeat_is_not_stale(self):
        # no event for hours: Spark's idle ticks keep the heartbeat moving
        self.Heartbeat._store(fields.Datetime.now() - timedelta(seconds=30), {})
        with bridge():
            self.assertFalse(self.Metric._snapshot("real")["stale"])

    def test_stale_heartbeat_falls_back_to_local(self):
        self.Heartbeat._store(fields.Datetime.now() - timedelta(minutes=16), {})
        with bridge():
            snap = self.snapshot()
        self.assertEqual((snap["source"], snap["pipeline_stale"]), ("local", True))
        self.assertEqual(set(snap["metrics"].mapped("source")), {"local"})

    def test_local_mode_ignores_pipeline_rows(self):
        self.Heartbeat._store(fields.Datetime.now(), {})
        with bridge(mode="local"):
            snap = self.snapshot()
        self.assertEqual((snap["source"], snap["pipeline_stale"]), ("local", False))

    def make_rows(self, **vals):
        website = self.env["website"].search([], limit=1)
        events = self.env["vela.analytics.event"].sudo()._record([{
            "event_id": str(uuid.uuid4()), "event": "page_view", "origin": "server",
            "occurred_at": fields.Datetime.now() - timedelta(days=2), "website_id": website.id,
            "session": str(uuid.uuid4()), "page": "/shop"} for _ in range(3)])
        events.outbox_ids.write(vals)
        return events

    def test_requeue_local_and_dead_rows(self):  # plan §9.1
        local = self.make_rows(state="sent", channel="local", sent_at=fields.Datetime.now())
        dead = self.make_rows(state="dead", attempts=20)
        bridged = self.make_rows(state="sent", channel="bridge")
        rows = (local | dead | bridged).outbox_ids
        with bridge(mode="local"), self.assertRaises(UserError):
            rows.action_requeue()
        with bridge():
            rows.action_requeue()
        self.assertEqual(set((local | dead).outbox_ids.mapped("state")), {"pending"})
        self.assertEqual(set((local | dead).outbox_ids.mapped("attempts")), {0})
        self.assertEqual(set(bridged.outbox_ids.mapped("state")), {"sent"})  # already in Kafka

    def test_wizard_recreates_cleaned_rows_but_not_demo(self):
        cleaned = self.make_rows()
        cleaned.outbox_ids.unlink()  # sent rows are deleted after 7 days
        demo = self.make_rows()
        demo.write({"is_synthetic": True})
        demo.outbox_ids.unlink()
        wizard = self.env["vela.analytics.requeue.wizard"].create({
            "date_from": fields.Datetime.now() - timedelta(days=3),
            "date_to": fields.Datetime.now()})
        with bridge():
            wizard.action_requeue()
        self.assertEqual(set(cleaned.outbox_ids.mapped("state")), {"pending"})
        self.assertFalse(demo.outbox_ids)
