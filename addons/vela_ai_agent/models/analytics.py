"""The Overview (FR-04) and the "Ask the analyst" button, on the models of vela_analytics."""
from collections import defaultdict
from datetime import timedelta

from odoo import api, fields, models
from odoo.addons.vela_analytics.models.analytics_metric import DATASETS
from odoo.addons.vela_analytics.services.envelope import DEVICES
from odoo.addons.vela_analytics.services.metrics import floor_window
from odoo.exceptions import UserError

# hours shown: minutes per point of the chart
RANGES = {1: 5, 6: 15, 24: 60}
MAX_ALERTS = 10
KPIS = ["events.page_view", "events.product_view", "events.search", "events.add_to_cart",
        "events.checkout_started", "events.checkout_error", "events.order_confirmed"]


class VelaAnalyticsMetric(models.Model):
    _inherit = "vela.analytics.metric"

    @api.model
    def get_overview(self, dataset="real", hours=24, segment="all"):
        """Same numbers as the analyst: both read _snapshot, with the user's own rights."""
        self.browse().check_access("read")
        if dataset not in dict(DATASETS) or hours not in RANGES or not isinstance(segment, str):
            raise UserError(self.env._("Unknown filter."))
        step = timedelta(minutes=RANGES[hours])
        # Whole points only: the first one starts on a multiple of the step
        now = fields.Datetime.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        until = midnight + ((floor_window(now) - midnight) // step + 1) * step
        since = until - timedelta(hours=hours)
        snapshot = self._snapshot(dataset=dataset, since=since, until=until)

        rows = snapshot["metrics"]
        segments = {"all"} | {f"device:{device}" for device in DEVICES} | {
            s for s in set(rows.mapped("segment")) if s.startswith("source:")}
        totals = defaultdict(float)
        points = defaultdict(lambda: defaultdict(float))
        demand = defaultdict(float)
        for row in rows:
            if row.metric_key == "add_to_cart":
                demand[row.segment.removeprefix("product:")] += row.value
            elif row.segment == segment and row.metric_key in KPIS:
                totals[row.metric_key] += row.value
                points[(row.window_start - since) // step][row.metric_key] += row.value

        def ratio(values):
            """errors / starts of the period, never the average of the windows"""
            starts = values["events.checkout_started"]
            return values["events.checkout_error"] / starts if starts else None

        alerts = snapshot["alerts"].filtered(
            lambda a: a.status != "resolved" and (segment == "all" or a.segment == segment))
        return {
            "source": snapshot["source"],
            "stale": snapshot["stale"],
            "pipeline_stale": snapshot["pipeline_stale"],
            "computed_at": snapshot["computed_at"],
            "since": since,
            "until": until,
            "segments": sorted(segments),
            "totals": {key.removeprefix("events."): totals[key] for key in KPIS},
            "error_ratio": ratio(totals),
            "points": [{
                "start": since + i * step,
                "page_view": points[i]["events.page_view"],
                "error_ratio": ratio(points[i]),
            } for i in range(timedelta(hours=hours) // step)],
            "products": sorted(demand.items(), key=lambda item: (-item[1], item[0]))[:5],
            "alert_count": len(alerts),
            "alerts": [{
                "id": alert.id,
                "name": alert.name,
                "severity": alert.severity,
                "window_start": alert.window_start,
                "is_ratio": alert.alert_type == "checkout_error_spike",
                "measured": alert.measured,
                "baseline": alert.baseline,
                "sample_size": alert.sample_size,
            } for alert in alerts[:MAX_ALERTS]],
        }


class VelaAnalyticsAlert(models.Model):
    _inherit = "vela.analytics.alert"

    def action_ask_analyst(self):
        """Open the analyst with the question filled in. The user still presses Ask."""
        self.ensure_one()
        start, end = (f"{date.isoformat()}Z" for date in (self.window_start, self.window_end))
        action = self.env["ir.actions.client"]._for_xml_id("vela_ai_agent.action_analyst")
        action["params"] = {
            "dataset": self.dataset,
            "question": self.env._(
                "Explain alert #%(id)s (%(name)s), from %(start)s to %(end)s, and propose an action.",
                id=self.id, name=self.name, start=start, end=end),
        }
        return action
