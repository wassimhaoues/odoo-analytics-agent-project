from odoo import api, fields, models

from ..services import delivery

P = "vela_analytics."


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    vela_tracking_paused = fields.Boolean(
        "Pause tracking", config_parameter=P + "tracking_paused",
        help="Stop recording browser and server events (orders included). Demo data still works.")
    vela_retention_days = fields.Integer(
        "Keep raw events (days)", config_parameter=P + "retention_days", default=90)
    vela_checkout_error_factor = fields.Float(
        "Checkout error: × baseline", config_parameter=P + "checkout_error_factor", default=2.0)
    vela_checkout_error_min_errors = fields.Integer(
        "Checkout error: min errors", config_parameter=P + "checkout_error_min_errors", default=5)
    vela_checkout_error_min_starts = fields.Integer(
        "Checkout error: min checkout starts", config_parameter=P + "checkout_error_min_starts",
        default=20)
    vela_demand_sigma = fields.Float(
        "Demand: σ above mean", config_parameter=P + "demand_sigma", default=3.0)
    vela_demand_min_adds = fields.Integer(
        "Demand: min add-to-carts", config_parameter=P + "demand_min_adds", default=10)
    vela_zero_search_factor = fields.Float(
        "Zero-result search: × baseline", config_parameter=P + "zero_search_factor", default=3.0)
    vela_zero_search_min = fields.Integer(
        "Zero-result search: min searches", config_parameter=P + "zero_search_min", default=10)

    # read-only pipeline status (plan 0002 P17): computed, not stored
    vela_delivery_mode = fields.Char("Kafka delivery", compute="_compute_vela_pipeline")
    vela_pipeline_heartbeat = fields.Datetime("Last Spark progress", compute="_compute_vela_pipeline")
    vela_pipeline_status = fields.Char("Results shown from", compute="_compute_vela_pipeline")

    @api.depends_context("uid")
    def _compute_vela_pipeline(self):
        mode = delivery.config()[0]
        snap = self.env["vela.analytics.metric"]._snapshot("real", since=fields.Datetime.now())
        if snap["source"] == "pipeline":
            status = self.env._("Spark pipeline (fresh)")
        elif snap["pipeline_stale"]:
            status = self.env._("Odoo local metrics: pipeline stale, no heartbeat for 15 min")
        else:
            status = self.env._("Odoo local metrics")
        for rec in self:
            rec.vela_delivery_mode = {"bridge": self.env._("bridge: events to Kafka, results back"),
                                      "local": self.env._("local: events stay in Odoo")}[mode]
            rec.vela_pipeline_heartbeat = snap["heartbeat"]
            rec.vela_pipeline_status = status
