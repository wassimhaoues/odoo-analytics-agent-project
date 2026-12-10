"""Parity with the pipeline (plan 0002 P13, §12).

Validation: parity/envelopes.jsonl is also read by pipeline/tests/test_schema.py: Odoo and the
gateway must give the same reason for every envelope, and every envelope Odoo emits must be valid.

Rules: parity/events.jsonl → _compute_range must give parity/expected.json, the same rows the
Spark windows query gives (pipeline/tests/test_windows.py).
"""
import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from odoo import fields
from odoo.tests import TransactionCase, tagged

from ..services.validation import envelope_errors

PARITY = Path(__file__).parent / "parity"
FIXTURE = PARITY / "envelopes.jsonl"


@tagged("post_install", "-at_install", "vela")
class TestEnvelopeParity(TransactionCase):
    def test_fixture_reasons(self):
        cases = [json.loads(line) for line in FIXTURE.read_text().splitlines() if line.strip()]
        self.assertGreater(len(cases), 40)
        for case in cases:
            with self.subTest(case["note"]):
                self.assertEqual(envelope_errors(case["envelope"]), case["reason"])

    def test_every_emitted_envelope_is_valid(self):
        """Demo traffic of every scenario + the server-side event shapes."""
        Event = self.env["vela.analytics.event"].sudo()
        for scenario in ("normal", "checkout_error_spike", "demand_spike", "zero_result_search"):
            self.env["vela.analytics.demo"]._generate(scenario, minutes=15, volume=5, seed=7)
        website = self.env["website"].search([], limit=1)
        now = fields.Datetime.now()
        session = str(uuid.uuid4())
        base = {"origin": "server", "is_synthetic": False, "consent": True, "session": session,
                "website_id": website.id, "occurred_at": now, "device": "mobile"}
        Event._record([
            {**base, "event_id": str(uuid.uuid4()), "event": "search", "page": "/shop",
             "search_results_count": 0},
            {**base, "event_id": str(uuid.uuid4()), "event": "add_to_cart", "sku": "VT-LAP-001",
             "quantity": 2, "payload": {"variant": "VT-LAP-001-2"}},
            {**base, "event_id": str(uuid.uuid4()), "event": "checkout_error",
             "error_code": "address_invalid", "payload": {"fields": ["zip", "city"]}},
            {**base, "event_id": str(uuid.uuid4()), "event": "order_confirmed", "session": False,
             "consent": False, "quantity": 3},
        ], outbox=False)
        events = Event.search([])
        self.assertTrue(events)
        for event in events:
            envelope = event._to_envelope()
            with self.subTest(event=envelope["event"], origin=envelope.get("origin")):
                self.assertIsNone(envelope_errors(envelope), envelope)


@tagged("post_install", "-at_install", "vela")
class TestRuleParity(TransactionCase):
    def test_metrics_and_alerts_match_the_pipeline(self):
        lines = [json.loads(x) for x in (PARITY / "events.jsonl").read_text().splitlines() if x]
        Event = self.env["vela.analytics.event"].sudo()
        website = self.env["website"].search([], limit=1)
        fields_of = {"product": "sku", "device": "device", "source": "source",
                     "search_results_count": "search_results_count", "error_code": "error_code",
                     "quantity": "quantity", "page": "page"}
        for batch in (1, 2):  # same order as Spark's two micro-batches (dedup on event_id)
            vals = []
            for line in (x for x in lines if x["batch"] == batch):
                e = line["envelope"]
                vals.append({
                    "event_id": e["event_id"], "event": e["event"], "origin": e["origin"],
                    "is_synthetic": e["is_synthetic"], "consent": True, "session": e["session"],
                    "website_id": website.id,
                    "occurred_at": datetime.strptime(e["ts"], "%Y-%m-%dT%H:%M:%S.%fZ"),
                    **{f: e[k] for k, f in fields_of.items() if k in e}})
            Event._record(vals, outbox=False)
        times = [datetime.strptime(x["envelope"]["ts"][:19], "%Y-%m-%dT%H:%M:%S") for x in lines]
        start = min(times).replace(minute=min(times).minute // 5 * 5, second=0)
        self.env["vela.analytics.metric"]._compute_range(start, max(times) + timedelta(minutes=5))

        def ts(dt):
            return dt.strftime("%Y-%m-%dT%H:%M:%S")
        metrics = self.env["vela.analytics.metric"].search([
            ("source", "=", "local"), ("window_start", ">=", start),
            ("window_start", "<=", max(times))])
        alerts = self.env["vela.analytics.alert"].search([
            ("source", "=", "local"), ("window_start", ">=", start),
            ("window_start", "<=", max(times))])
        got = {
            "metrics": sorted([ts(m.window_start), m.dataset, m.metric_key, m.segment,
                               round(m.numerator, 4), round(m.denominator, 4)] for m in metrics),
            "alerts": sorted(({"window_start": ts(a.window_start), "dataset": a.dataset,
                               "alert_type": a.alert_type, "segment": a.segment,
                               "severity": a.severity, "measured": round(a.measured, 4),
                               "baseline": round(a.baseline, 4),
                               "threshold": round(a.threshold, 4), "sample_size": a.sample_size}
                              for a in alerts),
                             key=lambda a: (a["window_start"], a["dataset"], a["alert_type"],
                                            a["segment"])),
        }
        expected = json.loads((PARITY / "expected.json").read_text())
        self.assertEqual(got["alerts"], expected["alerts"])
        self.assertEqual(got["metrics"], expected["metrics"])
