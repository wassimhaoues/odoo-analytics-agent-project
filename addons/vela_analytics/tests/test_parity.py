"""Validation parity with the pipeline (plan 0002 P13, §12).

parity/envelopes.jsonl is also read by pipeline/tests/test_schema.py: Odoo and the gateway
must give the same reason for every envelope, and every envelope Odoo emits must be valid.
"""
import json
import uuid
from pathlib import Path

from odoo import fields
from odoo.tests import TransactionCase, tagged

from ..services.validation import envelope_errors

FIXTURE = Path(__file__).parent / "parity" / "envelopes.jsonl"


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
