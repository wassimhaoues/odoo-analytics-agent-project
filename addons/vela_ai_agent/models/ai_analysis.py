"""One question to the AI analyst, and how it was answered (plan 0003 §5)."""
from odoo import fields, models
from odoo.addons.vela_analytics.models.analytics_metric import DATASETS, SOURCES


class VelaAiAnalysis(models.Model):
    _name = "vela.ai.analysis"
    _description = "AI Analysis"
    _order = "create_date desc, id desc"
    _rec_name = "question"

    # Who asked what, on which data
    question = fields.Text(required=True, readonly=True)
    user_id = fields.Many2one("res.users", string="Asked by", required=True, readonly=True,
                              index=True, default=lambda self: self.env.user)
    dataset = fields.Selection(DATASETS, required=True, default="real", readonly=True)

    # The result
    state = fields.Selection(
        [("running", "Running"), ("done", "Done"), ("failed", "Failed")],
        required=True, default="running", readonly=True, index=True)
    answer = fields.Text(readonly=True)
    error = fields.Char(readonly=True)

    # The proof: every tool call, and the records the numbers came from
    tool_trace = fields.Json(readonly=True)
    evidence = fields.Json(readonly=True)
    unverified_numbers = fields.Char(readonly=True)

    # Origin and freshness of the numbers, copied from _snapshot
    source = fields.Selection(SOURCES, readonly=True)
    stale = fields.Boolean(readonly=True)
    computed_at = fields.Datetime("Numbers computed at", readonly=True)

    # Which LLM answered, and how long it took
    provider = fields.Char(readonly=True)
    model = fields.Char("LLM model", readonly=True)
    duration = fields.Float("Duration (s)", readonly=True)
