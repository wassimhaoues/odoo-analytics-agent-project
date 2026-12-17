from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..services import llm
from ..services.agent import MAX_CALLS, MAX_SECONDS
from ..services.tools import DEFAULT_MAX_QUANTITY


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    vela_ai_max_quantity = fields.Integer(
        "Largest replenishment", config_parameter="vela_ai_agent.max_quantity",
        default=DEFAULT_MAX_QUANTITY,
        help="The AI analyst cannot propose to buy more units than this.")
    vela_ai_max_calls = fields.Integer(
        "Tool calls per question", config_parameter="vela_ai_agent.max_calls", default=MAX_CALLS)
    vela_ai_max_seconds = fields.Integer(
        "Seconds per question", config_parameter="vela_ai_agent.max_seconds", default=MAX_SECONDS)
    vela_ai_provider = fields.Char("LLM", compute="_compute_vela_ai_provider")

    @api.constrains("vela_ai_max_calls", "vela_ai_max_seconds")
    def _check_vela_ai_limits(self):
        for rec in self:
            if not 1 <= rec.vela_ai_max_calls <= 20:
                raise ValidationError(self.env._("Tool calls per question: between 1 and 20."))
            # Odoo kills a request after 120 seconds (limit_time_real)
            if not 5 <= rec.vela_ai_max_seconds <= 100:
                raise ValidationError(self.env._("Seconds per question: between 5 and 100."))

    @api.depends_context("uid")
    def _compute_vela_ai_provider(self):
        self.vela_ai_provider = " / ".join(filter(None, llm.config()))
