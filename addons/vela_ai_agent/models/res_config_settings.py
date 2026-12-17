from odoo import fields, models

from ..services.tools import DEFAULT_MAX_QUANTITY


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    vela_ai_max_quantity = fields.Integer(
        "Largest replenishment", config_parameter="vela_ai_agent.max_quantity",
        default=DEFAULT_MAX_QUANTITY,
        help="The AI analyst cannot propose to buy more units than this.")
