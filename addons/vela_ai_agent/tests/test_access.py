"""Who can read, change and review analyses and proposals (plan 0003 §6, T5, IN-06)."""
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install", "vela")
class TestAccess(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(cls.env, "ai_user", "vela_ai_agent.group_ai_user")
        cls.other = new_test_user(cls.env, "ai_other", "vela_ai_agent.group_ai_user")
        cls.manager = new_test_user(cls.env, "ai_manager", "vela_ai_agent.group_ai_manager")
        cls.outsider = new_test_user(cls.env, "ai_outsider", "base.group_user")
        cls.analysis = cls.env["vela.ai.analysis"].create({
            "question": "Why are checkouts failing?", "user_id": cls.user.id})
        cls.proposal = cls.env["vela.ai.proposal"].create({
            "analysis_id": cls.analysis.id, "kind": "replenishment", "reason": "Low stock",
            "product_id": cls.env["product.product"].create({"name": "Test laptop"}).id,
            "quantity": 5})

    def _visible(self, record, user):
        return record.with_user(user).search([("id", "=", record.id)])

    def test_user_sees_only_their_own(self):
        for record in (self.analysis, self.proposal):
            self.assertTrue(self._visible(record, self.user))
            self.assertFalse(self._visible(record, self.other))
            self.assertTrue(self._visible(record, self.manager))
            with self.assertRaises(AccessError):
                self._visible(record, self.outsider)

    def test_nobody_can_forge_an_analysis(self):
        for user in (self.user, self.manager):
            with self.assertRaises(AccessError):
                self.env["vela.ai.analysis"].with_user(user).create({"question": "Fake"})
            with self.assertRaises(AccessError):
                self.analysis.with_user(user).write({"answer": "Fake"})

    def test_user_cannot_review(self):
        with self.assertRaises(AccessError):
            self.proposal.with_user(self.user).action_reject()
        self.assertEqual(self.proposal.state, "pending")

    def test_manager_rejects_once(self):
        proposal = self.proposal.with_user(self.manager)
        proposal.action_reject()
        self.assertEqual(proposal.state, "rejected")
        self.assertEqual(proposal.reviewer_id, self.manager)
        with self.assertRaises(UserError):
            proposal.action_reject()

    def test_manager_edits_only_the_quantity(self):
        proposal = self.proposal.with_user(self.manager)
        proposal.write({"quantity": 8})
        self.assertEqual(proposal.quantity, 8)
        for vals in ({"state": "approved"}, {"user_id": self.other.id}):
            with self.assertRaises(AccessError):
                proposal.write(vals)
        proposal.action_reject()
        with self.assertRaises(UserError):
            proposal.write({"quantity": 100})
