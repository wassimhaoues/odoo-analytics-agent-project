"""One action suggested by the AI analyst, waiting for a person (plan 0003 §5)."""
from odoo import fields, models
from odoo.exceptions import AccessError, UserError

# The only business field a manager may edit is the quantity. Our own code writes the rest.
SERVER_FIELDS = {
    "analysis_id", "user_id", "alert_id", "kind", "reason", "product_id", "state",
    "reviewer_id", "reviewed_at", "result_model", "result_id", "outcome",
}


class VelaAiProposal(models.Model):
    _name = "vela.ai.proposal"
    _description = "AI Proposal"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "create_date desc, id desc"
    _rec_name = "reason"

    # Why it was proposed
    analysis_id = fields.Many2one("vela.ai.analysis", required=True, readonly=True,
                                  ondelete="restrict")
    user_id = fields.Many2one(related="analysis_id.user_id", string="Asked by", store=True,
                              index=True)
    alert_id = fields.Many2one("vela.analytics.alert", readonly=True, ondelete="set null")

    # What is proposed
    kind = fields.Selection(
        [("follow_up", "Follow-up activity"), ("replenishment", "Draft replenishment request")],
        required=True, readonly=True)
    reason = fields.Text(required=True, readonly=True)
    product_id = fields.Many2one("product.product", readonly=True, ondelete="restrict")
    quantity = fields.Float(digits="Product Unit", tracking=True)

    # Who decided, and when
    state = fields.Selection(
        [("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected"),
         ("failed", "Failed")],
        required=True, default="pending", readonly=True, index=True, tracking=True)
    reviewer_id = fields.Many2one("res.users", readonly=True, tracking=True)
    reviewed_at = fields.Datetime(readonly=True)

    # What our code created after the approval
    result_model = fields.Char(readonly=True)
    result_id = fields.Many2oneReference(model_field="result_model", readonly=True)
    outcome = fields.Char(readonly=True)

    _one_per_analysis = models.Constraint(
        "unique (analysis_id)", "An analysis can make only one proposal.")
    _replenishment_complete = models.Constraint(
        "CHECK (kind != 'replenishment' OR (product_id IS NOT NULL AND quantity > 0))",
        "A replenishment needs a product and a quantity above zero.")

    def write(self, vals):
        """readonly=True only protects the screen: an API call could still write these."""
        if not self.env.su:
            if SERVER_FIELDS & set(vals):
                raise AccessError(self.env._("Use the buttons to review a proposal."))
            if "quantity" in vals:
                self._check_pending()
        return super().write(vals)

    def _check_pending(self):
        """A proposal is reviewed once: lock it, then check nobody decided before us."""
        self.check_access("write")
        self.lock_for_update()
        if any(proposal.state != "pending" for proposal in self):
            raise UserError(self.env._("This proposal was already reviewed."))

    def action_reject(self):
        self._check_pending()
        # sudo: write() refuses these fields to users; the rights were checked just above
        # sudo: write() refuses these fields to users; the rights were checked just above
        self.sudo().write({
            "state": "rejected",
            "reviewer_id": self.env.uid,
            "reviewed_at": fields.Datetime.now(),
        })
