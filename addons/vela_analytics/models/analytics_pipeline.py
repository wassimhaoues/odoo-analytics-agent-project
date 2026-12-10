"""Results from the Spark pipeline (plan 0002 §9.2, P4, P17).

The gateway's pusher POSTs metric and alert rows to /vela/analytics/pipeline (controllers/
pipeline.py), which validates them (services/pipeline_intake.py) and calls _ingest here. Rows are
stored in vela.analytics.metric / .alert with source=pipeline, next to Odoo's own (source=local).

_snapshot picks ONE source for metrics and alerts together: the pipeline when its heartbeat
(last Spark progress, sent with every push) is at most 15 minutes old, else Odoo's local
numbers, and says which and whether they are stale (IN-04). Odoo's local cron always runs.

The heartbeat lives in its own one-row model, not ir.config_parameter: every config parameter
write clears the registry's "stable" cache in all workers, and the pusher writes every 30 s.
"""
import logging

from odoo import api, fields, models

from ..services import delivery
from ..services import metrics as M
from ..services import pipeline_intake as P

_logger = logging.getLogger(__name__)


class VelaAnalyticsHeartbeat(models.Model):
    """The pipeline's last heartbeat (one row, written by the intake controller only)."""

    _name = "vela.analytics.heartbeat"
    _description = "Pipeline heartbeat"

    at = fields.Datetime("Last Spark progress", readonly=True)
    received_at = fields.Datetime("Last push received", readonly=True)
    last_window = fields.Json("Last window per dataset", readonly=True)

    @api.model
    def _current(self):
        return self.sudo().search([], limit=1)

    @api.model
    def _store(self, at, last_window):
        """sudo: called by the intake controller after token check and validation."""
        current = self._current()
        vals = {"at": at, "last_window": last_window, "received_at": fields.Datetime.now()}
        if current:
            current.write(vals)
        else:
            self.sudo().create(vals)

    @api.model
    def _fresh(self, now=None):
        """(fresh, at): bridge mode and a heartbeat at most STALE_AFTER old (P17)."""
        at = self._current().at
        now = now or fields.Datetime.now()
        fresh = delivery.config()[0] == "bridge" and bool(at) and now - at <= M.STALE_AFTER
        return fresh, at


class VelaAnalyticsMetric(models.Model):
    _inherit = "vela.analytics.metric"

    @api.model
    def _ingest_pipeline(self, rows):
        """Validated pushed rows → upsert (source=pipeline). Returns counts and reasons."""
        result = {"created": 0, "updated": 0, "unchanged": 0, "rejected": 0, "errors": []}
        valid = {}
        for row in rows:
            try:
                vals = P.metric_vals(row)
            except P.BadRow as exc:
                result["rejected"] += 1
                result["errors"] = (result["errors"] + [str(exc)])[:10]
                continue
            valid[(vals["metric_key"], vals["window_start"], vals["segment"], vals["dataset"])] = vals
        if not valid:
            return result
        existing = {(m.metric_key, m.window_start, m.segment, m.dataset): m for m in self.search([
            ("source", "=", "pipeline"),
            ("window_start", "in", list({k[1] for k in valid})),
            ("metric_key", "in", list({k[0] for k in valid}))])}
        now = fields.Datetime.now()
        to_create = []
        for key, vals in valid.items():
            record = existing.get(key)
            if not record:
                to_create.append({**vals, "computed_at": now})
            elif (record.numerator, record.denominator, record.value) != (
                    vals["numerator"], vals["denominator"], vals["value"]):
                record.write({k: vals[k] for k in ("numerator", "denominator", "value")}
                             | {"computed_at": now})
                result["updated"] += 1
            else:
                result["unchanged"] += 1
        self.create(to_create)
        result["created"] = len(to_create)
        return result

    @api.model
    def _snapshot(self, dataset="real", since=None, until=None):
        """Metrics AND alerts from one source (P17), for views and vela_ai_agent.

        Returns {source, stale, pipeline_stale, heartbeat, computed_at, metrics, alerts}:
        source "pipeline" when the heartbeat is fresh, else "local"; stale says whether the
        chosen numbers are out of date; pipeline_stale whether bridge mode is on but the
        pipeline stopped reporting (the owner should look at the pipeline, not the shop).
        """
        fresh, at = self.env["vela.analytics.heartbeat"]._fresh()
        source = "pipeline" if fresh else "local"
        domain = [("dataset", "=", dataset), ("source", "=", source)]
        if since:
            domain.append(("window_start", ">=", since))
        if until:
            domain.append(("window_start", "<", until))
        local = self._freshness(dataset)
        return {
            "source": source,
            "stale": False if fresh else local["stale"],
            "pipeline_stale": delivery.config()[0] == "bridge" and not fresh,
            "heartbeat": at,
            "computed_at": at if fresh else local["computed_at"],
            "metrics": self.search(domain),
            "alerts": self.env["vela.analytics.alert"].search(domain),
        }


class VelaAnalyticsAlert(models.Model):
    _inherit = "vela.analytics.alert"

    @api.model
    def _ingest_pipeline(self, rows):
        """Validated pushed alerts → upsert (source=pipeline); an alert's status set in Odoo
        (acknowledged, resolved) is kept, like local alerts."""
        result = {"created": 0, "updated": 0, "rejected": 0, "errors": []}
        valid = {}
        for row in rows:
            try:
                vals = P.alert_vals(row)
            except P.BadRow as exc:
                result["rejected"] += 1
                result["errors"] = (result["errors"] + [str(exc)])[:10]
                continue
            valid[(vals["alert_type"], vals["segment"], vals["window_start"], vals["dataset"])] = vals
        if not valid:
            return result
        existing = {(a.alert_type, a.segment, a.window_start, a.dataset): a for a in self.search([
            ("source", "=", "pipeline"),
            ("window_start", "in", list({k[2] for k in valid}))])}
        products = self._products_of({v["segment"][8:] for v in valid.values()
                                      if v["segment"].startswith("product:")})
        to_create = []
        for key, vals in valid.items():
            vals["product_id"] = products.get(vals["segment"][8:]) \
                if vals["segment"].startswith("product:") else False
            if record := existing.get(key):
                record.write({k: v for k, v in vals.items()
                              if k not in ("alert_type", "segment", "window_start", "dataset")})
                result["updated"] += 1
            else:
                to_create.append(vals)
        for alert in self.create(to_create):
            _logger.info("vela_analytics: pipeline alert %s %s (%s)", alert.alert_type,
                         alert.segment, alert.dataset)
        result["created"] = len(to_create)
        return result

    @api.model
    def _products_of(self, skus):
        """{sku: product.product id}: exact default_code, else the first variant of a
        multi-variant template (its SKU is the variant code without the last part)."""
        out = {}
        Product = self.env["product.product"].sudo().with_context(active_test=False)
        for product in Product.search([("default_code", "in", list(skus))]):
            out[product.default_code] = product.id
        for sku in skus - set(out):
            product = Product.search([("default_code", "=like", f"{sku}-%")], limit=1)
            if product:
                out[sku] = product.id
        return out

