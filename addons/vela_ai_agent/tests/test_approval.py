"""What an approval really does (plan 0003 §5-6, T5, IN-06), and the Overview (FR-04)."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install", "vela")
class TestApproval(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["vela.analytics.heartbeat"].search([]).unlink()   # pipeline off: local numbers
        cls.user = new_test_user(cls.env, "ai_asks", "vela_ai_agent.group_ai_user")
        cls.manager = new_test_user(cls.env, "ai_approves", "vela_ai_agent.group_ai_manager")
        cls.buyer = new_test_user(
            cls.env, "ai_buys", "vela_ai_agent.group_ai_manager,purchase.group_purchase_user")
        cls.vendor = cls.env["res.partner"].create({"name": "First vendor"})
        cls.product = cls.env["product.product"].create({
            "name": "Test laptop", "is_storable": True,
            "seller_ids": [(0, 0, {"partner_id": cls.vendor.id, "price": 12, "sequence": 1})]})

    def _proposal(self, kind="replenishment", reviewer=None, **vals):
        analysis = self.env["vela.ai.analysis"].create({"question": "Why?", "user_id": self.user.id})
        if kind == "replenishment":
            vals = {"product_id": self.product.id, "quantity": 5, **vals}
        return self.env["vela.ai.proposal"].create({
            "analysis_id": analysis.id, "kind": kind, "reason": "Demand <b>spike</b>", **vals,
        }).with_user(reviewer or self.buyer)

    def test_replenishment_creates_one_draft(self):
        proposal = self._proposal()
        proposal.quantity = 8    # corrected by the manager
        proposal.action_approve()
        self.assertEqual((proposal.state, proposal.reviewer_id), ("approved", self.buyer))
        order = self.env["purchase.order"].browse(proposal.result_id)
        self.assertEqual((order.state, order.partner_id), ("draft", self.vendor))
        self.assertEqual((order.order_line.product_qty, order.order_line.price_unit), (8, 12))
        self.assertEqual(proposal.action_open_result()["res_id"], order.id)
        with self.assertRaises(UserError):
            proposal.action_approve()
        self.assertEqual(self.env["purchase.order"].search_count(
            [("partner_id", "=", self.vendor.id)]), 1)

    def test_a_user_cannot_approve(self):
        proposal = self._proposal(reviewer=self.user)
        with self.assertRaises(AccessError):
            proposal.action_approve()
        self.assertEqual(proposal.state, "pending")

    def test_without_purchase_rights_it_stays_pending(self):
        proposal = self._proposal(reviewer=self.manager)
        with self.assertRaisesRegex(UserError, "Purchase rights"):
            proposal.action_approve()
        self.assertEqual(proposal.state, "pending")

    def test_no_vendor_any_more(self):
        proposal = self._proposal()
        self.product.seller_ids.unlink()
        proposal.action_approve()
        self.assertEqual(proposal.state, "failed")
        self.assertIn("no vendor", proposal.outcome)
        self.assertFalse(proposal.result_id)

    def test_follow_up_is_an_activity(self):
        for vals in ({}, {"product_id": self.product.id}):
            proposal = self._proposal("follow_up", self.manager, **vals)
            proposal.action_approve()
            activity = self.env["mail.activity"].browse(proposal.result_id)
            self.assertEqual((proposal.state, activity.user_id), ("approved", self.manager))
            self.assertEqual(activity.res_model, "product.product" if vals else "vela.ai.proposal")
            self.assertIn("&lt;b&gt;", activity.note)    # written by the LLM: text, never HTML
            proposal.action_open_result()

    def test_reject_creates_nothing(self):
        proposal = self._proposal()
        proposal.action_reject()
        self.assertEqual(proposal.state, "rejected")
        self.assertFalse(self.env["purchase.order"].search([("partner_id", "=", self.vendor.id)]))

    # ---- Overview ------------------------------------------------------------------------

    def _metric(self, minutes_ago, key, value, segment="all"):
        start = fields.Datetime.now().replace(second=0, microsecond=0) - timedelta(minutes=minutes_ago)
        start -= timedelta(minutes=start.minute % 5)
        self.env["vela.analytics.metric"].create({
            "metric_key": key, "segment": segment, "dataset": "demo", "source": "local",
            "window_start": start, "window_end": start + timedelta(minutes=5),
            "numerator": value, "value": value})

    def test_overview(self):
        self.env["vela.analytics.metric"].search([("dataset", "=", "demo")]).unlink()
        self.env["vela.analytics.alert"].search([("dataset", "=", "demo")]).unlink()
        self._metric(10, "events.checkout_started", 1)
        self._metric(10, "events.checkout_error", 1)
        self._metric(20, "events.checkout_started", 99)
        self._metric(20, "events.checkout_started", 7, "device:mobile")
        self._metric(20, "add_to_cart", 3, "product:VT-TEST-001")
        self._metric(300, "events.checkout_started", 50)
        start = fields.Datetime.now() - timedelta(minutes=10)
        alert = self.env["vela.analytics.alert"].create({
            "alert_type": "checkout_error_spike", "severity": "high", "window_start": start,
            "window_end": start + timedelta(minutes=5), "measured": 0.3, "baseline": 0.03,
            "sample_size": 40, "source": "local", "dataset": "demo"})
        Metric = self.env["vela.analytics.metric"].with_user(self.user)

        data = Metric.get_overview("demo", 1)
        self.assertEqual((data["totals"]["checkout_started"], data["error_ratio"]), (100, 0.01))
        self.assertEqual(data["products"], [("VT-TEST-001", 3)])
        self.assertEqual([a["id"] for a in data["alerts"]], [alert.id])
        self.assertEqual(len(data["points"]), 12)
        self.assertEqual(Metric.get_overview("demo", 6)["totals"]["checkout_started"], 150)
        mobile = Metric.get_overview("demo", 24, "device:mobile")
        self.assertEqual((mobile["totals"]["checkout_started"], mobile["alerts"]), (7, []))
        self.assertIsNone(Metric.get_overview("real", 1, "device:none")["error_ratio"])
        with self.assertRaises(UserError):
            Metric.get_overview("demo", 100000)
        with self.assertRaises(AccessError):
            Metric.with_user(new_test_user(self.env, "ai_none", "base.group_user")).get_overview()

        alert.action_resolve()
        self.assertEqual(Metric.get_overview("demo", 1)["alert_count"], 0)

        params = alert.with_user(self.user).action_ask_analyst()["params"]
        self.assertEqual(params["dataset"], "demo")
        self.assertIn(f"alert #{alert.id} ", params["question"])
