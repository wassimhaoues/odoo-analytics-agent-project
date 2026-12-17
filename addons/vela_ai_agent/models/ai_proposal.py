"""One action suggested by the AI analyst, waiting for a person (plan 0003 §5)."""
from odoo import fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import plaintext2html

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
    dataset = fields.Selection(related="analysis_id.dataset")
    answer = fields.Text(related="analysis_id.answer", string="Answer of the analyst")
    unverified_numbers = fields.Char(related="analysis_id.unverified_numbers")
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

    def _close(self, state, **vals):
        # sudo: write() refuses these fields to users; _check_pending checked the rights
        self.sudo().write({"state": state, "reviewer_id": self.env.uid,
                           "reviewed_at": fields.Datetime.now(), **vals})

    def action_reject(self):
        self._check_pending()
        self._close("rejected")

    def action_approve(self):
        """Our code acts, with the manager's own rights, and never confirms a purchase."""
        self.ensure_one()
        self._check_pending()
        create = {"follow_up": self._create_activity, "replenishment": self._create_rfq}[self.kind]
        try:
            with self.env.cr.savepoint():
                record, outcome = create()
        except AccessError:
            # Still pending: another manager may have the right
            raise UserError(self.env._(
                "You do not have the rights to create this in Odoo. A draft replenishment "
                "request needs the Purchase rights.")) from None
        except UserError as exc:
            self._close("failed", outcome=str(exc))
            return
        self._close("approved", outcome=outcome, result_model=record._name, result_id=record.id)

    def _create_activity(self):
        """On the product when there is one; alerts do not support activities."""
        target = self.product_id or self
        activity = target.activity_schedule(
            "mail.mail_activity_data_todo", user_id=self.env.uid,
            summary=self.env._("AI proposal: %s", self.alert_id.name or self.env._("follow-up")),
            note=plaintext2html(self.reason))
        return activity, self.env._("Activity created on %s", target.display_name)

    def _create_rfq(self):
        seller = self.product_id._get_filtered_sellers(quantity=None)[:1]
        if not seller:
            raise UserError(self.env._("%s has no vendor any more.", self.product_id.display_name))
        order = self.env["purchase.order"].create({
            "partner_id": seller.partner_id.id,
            "origin": self.env._("AI proposal %s", self.id),
            "order_line": [fields.Command.create({
                "product_id": self.product_id.id,
                "product_qty": self.quantity,
                "uom_id": self.product_id.uom_id.id,
            })],
        })
        return order, self.env._("Draft request %s created", order.name)

    def action_open_result(self):
        self.ensure_one()
        if self.result_model == "mail.activity":    # it lives on a record: open that record
            record = self.product_id or self
        else:
            record = self.env[self.result_model].browse(self.result_id)
        if not record.exists():
            raise UserError(self.env._("This record was deleted."))
        return record._get_records_action()
