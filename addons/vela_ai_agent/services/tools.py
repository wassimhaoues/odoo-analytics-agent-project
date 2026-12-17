"""What the AI analyst may call (plan 0003 §4). Each tool checks its arguments, reads with the
user's own rights, and returns {"data": for the LLM, "evidence": records behind the numbers}.

The agent calls run(): it accepts only the tools listed in TOOLS, at the end of this file."""
from datetime import UTC, datetime, timedelta

from odoo import fields
from odoo.addons.vela_analytics.services.envelope import DEVICES, EVENTS, SKU_RE
from odoo.exceptions import AccessError

MAX_RANGE = timedelta(hours=24)
MAX_ROWS = 50
MAX_TEXT = 1000
MAX_INTEGER = 2**31 - 1    # the largest id PostgreSQL accepts
DEFAULT_MAX_QUANTITY = 100

# Which segments exist for each metric ("device:" stands for device:mobile, device:desktop...)
METRICS = {
    **{f"events.{event}": ("all", "device:", "source:") for event in sorted(EVENTS)},
    "checkout_error_ratio": ("all", "device:"),
    "add_to_cart": ("product:",),
    "search_zero_results": ("all",),
}


class ToolError(Exception):
    """A request the tool refuses. The message goes back to the LLM, so it can correct itself."""


def _parse_date(name, value):
    try:
        date = datetime.fromisoformat(value)
        if date.tzinfo:
            date = date.astimezone(UTC).replace(tzinfo=None)
        if date.year < 2000:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ToolError(f"{name} must be an ISO date in UTC, like 2026-12-09T04:00:00") from None
    return date


def _parse_range(since, until):
    """Default: the last 24 hours."""
    end = _parse_date("until", until) if until else fields.Datetime.now()
    start = _parse_date("since", since) if since else end - MAX_RANGE
    if not start < end:
        raise ToolError("since must be before until")
    if end - start > MAX_RANGE:
        raise ToolError("the range is limited to 24 hours per call")
    return start, end


def _check_choice(name, value, allowed):
    if value is not None and value not in allowed:
        raise ToolError(f"{name} must be one of: {', '.join(allowed)}")


def _iso(date):
    return date.isoformat() + "Z" if date else None


def _number(value):
    """30 instead of 30.0, at most 2 decimals."""
    value = round(value, 2)
    return int(value) if value == int(value) else value


def _percent(value):
    return f"{value:.1%}"


def _evidence(records):
    return [{"model": records._name, "id": record.id} for record in records]


def _freshness(snapshot, start, end):
    """Where the numbers come from, and whether they are up to date (IN-04)."""
    return {
        "source": snapshot["source"],
        "stale": snapshot["stale"],
        "pipeline_stale": snapshot["pipeline_stale"],
        "computed_at": _iso(snapshot["computed_at"]),
        "since": _iso(start),
        "until": _iso(end),
    }


def _find_products(env, sku):
    """One product, or every variant of a model. Analytics counts by model (VT-LAP-001), while
    stock and purchases are kept by variant (VT-LAP-001-1, VT-LAP-001-2...)."""
    Product = env["product.product"]
    products = Product.search([("default_code", "=", sku)]) if sku else Product
    if len(products) > 1:
        raise ToolError(f"several products have the SKU {sku!r}")
    if not products and SKU_RE.match(sku):    # checked first: % and _ have a meaning in =like
        products = Product.search([("default_code", "=like", f"{sku}-%")]).filtered(
            lambda p: p.default_code.removeprefix(f"{sku}-").isdigit()
            and p.product_tmpl_id.product_variant_count > 1)
    if len(products.product_tmpl_id) != 1:
        raise ToolError(f"no product has the SKU {sku!r}")
    return products


def get_metric_window(env, dataset, metric_key, since=None, until=None, segment="all"):
    """One metric over a period: the total, the peak, and the 5-minute windows."""
    _check_choice("metric_key", metric_key, METRICS)
    kind, colon, value = segment.partition(":")
    if kind + colon not in METRICS[metric_key] or (colon and not value):
        raise ToolError(f"segments of {metric_key}: {', '.join(METRICS[metric_key])}")
    if kind == "device":
        _check_choice("device", value, sorted(DEVICES))
    elif kind == "product":
        model_sku = env["vela.analytics.event"]._sku_of(_find_products(env, value)[0])[0]
        if value != model_sku:
            raise ToolError(f"demand is counted for all variants together: use product:{model_sku}")
    start, end = _parse_range(since, until)

    snapshot = env["vela.analytics.metric"]._snapshot(dataset=dataset, since=start, until=end)
    metrics = snapshot["metrics"].filtered(
        lambda m: m.metric_key == metric_key and m.segment == segment)
    is_ratio = metric_key == "checkout_error_ratio"
    quote = _percent if is_ratio else _number
    errors, starts = sum(metrics.mapped("numerator")), sum(metrics.mapped("denominator"))

    def row(metric):
        counts = {"errors": _number(metric.numerator), "checkout_starts": _number(metric.denominator)}
        return {"window_start": _iso(metric.window_start), "value": quote(metric.value),
                **(counts if is_ratio else {})}

    if not metrics:
        total = None    # nothing measured is not the same as zero
    elif is_ratio:
        # Not the average of the windows: a quiet window must not weigh as much as a busy one
        total = {"value": _percent(errors / starts) if starts else None,
                 "errors": _number(errors), "checkout_starts": _number(starts)}
    else:
        total = {"value": _number(sum(metrics.mapped("value")))}
    return {
        "data": {
            **_freshness(snapshot, start, end),
            "metric_key": metric_key,
            "segment": segment,
            "total": total,
            "peak": row(max(metrics, key=lambda m: m.value)) if metrics else None,
            "windows_measured": len(metrics),
            "truncated": len(metrics) > MAX_ROWS,
            "windows": [row(metric) for metric in metrics[:MAX_ROWS]],
        },
        # All of them, shown or not: the total comes from all of them
        "evidence": _evidence(metrics),
    }


def list_anomalies(env, dataset, since=None, until=None, alert_type=None, severity=None):
    """Alerts of the period, most recent first, with the numbers that triggered them."""
    Alert = env["vela.analytics.alert"]
    _check_choice("alert_type", alert_type, Alert._fields["alert_type"].get_values(env))
    _check_choice("severity", severity, Alert._fields["severity"].get_values(env))
    start, end = _parse_range(since, until)

    snapshot = env["vela.analytics.metric"]._snapshot(dataset=dataset, since=start, until=end)
    alerts = snapshot["alerts"].filtered(
        lambda a: alert_type in (None, a.alert_type) and severity in (None, a.severity))
    shown = alerts[:MAX_ROWS]

    def quote(alert, value):
        """Ready to quote: the LLM has nothing to convert."""
        return _percent(value) if alert.alert_type == "checkout_error_spike" else f"{value:.1f}"

    return {
        "data": {
            **_freshness(snapshot, start, end),
            "total": len(alerts),
            "truncated": len(alerts) > MAX_ROWS,
            "alerts": [{
                "id": alert.id,
                "type": alert.alert_type,
                "severity": alert.severity,
                "window_start": _iso(alert.window_start),
                "window_end": _iso(alert.window_end),
                "segment": alert.segment,
                "product": alert.product_id.display_name or None,
                "measured": quote(alert, alert.measured),
                "normal": quote(alert, alert.baseline),
                "threshold": quote(alert, alert.threshold),
                "sample_size": alert.sample_size,
                "rule": alert.detection_rule,
            } for alert in shown],
        },
        "evidence": _evidence(shown),
    }


def get_sale_order(env, order_name):
    """One order, without anything about the customer (plan 0003 §6)."""
    order = env["sale.order"].search([("name", "=", order_name)], limit=1)
    if not order:
        raise ToolError(f"no order is named {order_name!r}, or the user may not read it")
    # Product names only: the text of a line can hold what the customer typed
    lines = order.order_line.filtered(lambda line: not line.display_type)
    return {
        "data": {
            "order": order.name,
            "date": _iso(order.date_order),
            "state": order.state,
            "currency": order.currency_id.name,
            "total": _number(order.amount_total),
            "truncated": len(lines) > MAX_ROWS,
            "lines": [{
                "sku": line.product_id.default_code or None,
                "product": line.product_id.name or None,
                "quantity": _number(line.product_uom_qty),
                "subtotal": _number(line.price_total),
            } for line in lines[:MAX_ROWS]],
        },
        "evidence": _evidence(order),
    }


def get_product_availability(env, sku):
    """Stock now, for one product or for each variant of a model."""
    products = _find_products(env, sku)
    quantities = {"on_hand": "qty_available", "free": "free_qty", "forecast": "virtual_available"}
    return {
        "data": {
            "sku": sku,
            "product": products[0].name,
            "stock_tracked": products[0].is_storable,    # if not, the quantities mean nothing
            "total": {name: _number(sum(products.mapped(field)))
                      for name, field in quantities.items()},
            "truncated": len(products) > MAX_ROWS,
            "variants": [{
                "sku": product.default_code,
                "name": product.display_name,
                **{name: _number(product[field]) for name, field in quantities.items()},
            } for product in products[:MAX_ROWS]],
        },
        "evidence": _evidence(products),
    }


def get_purchase_status(env, sku):
    """What is already being bought: requests not confirmed yet, and orders not fully received."""
    products = _find_products(env, sku)
    lines = env["purchase.order.line"].search([
        ("product_id", "in", products.ids), ("state", "not in", ("cancel", False)),
    ], order="date_planned, id")

    def received(line):
        return line.uom_id._compute_quantity(line.qty_received, line.product_id.uom_id)

    def remaining(line):
        return max(line.product_uom_qty - received(line), 0)

    open_lines = lines.filtered(remaining)
    confirmed = open_lines.filtered(lambda line: line.state == "purchase")
    return {
        "data": {
            "sku": sku,
            "product": products[0].name,
            "confirmed_quantity_to_receive": _number(sum(map(remaining, confirmed))),
            "quantity_in_unconfirmed_requests": _number(
                sum(map(remaining, open_lines - confirmed))),
            "total": len(open_lines),
            "truncated": len(open_lines) > MAX_ROWS,
            "lines": [{
                "order": line.order_id.name,
                "sku": line.product_id.default_code,
                "state": line.state,
                "ordered": _number(line.product_uom_qty),
                "received": _number(received(line)),
                "expected": _iso(line.date_planned),
            } for line in open_lines[:MAX_ROWS]],
        },
        "evidence": _evidence(open_lines.order_id),
    }


def propose_action(env, analysis, kind, reason, sku=None, quantity=None, alert_id=None):
    """The only tool that writes: one pending proposal. Nothing happens until a manager approves."""
    Proposal = env["vela.ai.proposal"]
    _check_choice("kind", kind, Proposal._fields["kind"].get_values(env))
    if not reason.strip():
        raise ToolError("reason is required")
    if Proposal.search_count([("analysis_id", "=", analysis.id)]):
        raise ToolError("this analysis already made its proposal")

    products = _find_products(env, sku) if sku else env["product.product"]
    product = products[:1]    # a follow-up on a model is attached to its first variant
    if kind == "replenishment":
        # sudo: one setting, a number; users cannot read ir.config_parameter
        limit = env["ir.config_parameter"].sudo().get_int(
            "vela_ai_agent.max_quantity", DEFAULT_MAX_QUANTITY)
        if not product:
            raise ToolError("a replenishment needs a sku")
        if len(products) > 1:
            raise ToolError("choose one variant to buy: "
                            + ", ".join(products[:MAX_ROWS].mapped("default_code")))
        if not product.purchase_ok or not product._get_filtered_sellers(quantity=None):
            raise ToolError(f"{sku} has no vendor: it cannot be replenished")
        if quantity is None or not 1 <= quantity <= limit:
            raise ToolError(f"quantity must be between 1 and {limit}")
    elif quantity is not None:
        raise ToolError("quantity is only for a replenishment")

    alert = env["vela.analytics.alert"]
    if alert_id is not None:
        alert = alert.search([("id", "=", alert_id), ("dataset", "=", analysis.dataset)])
        if not alert:
            raise ToolError(f"no alert has the id {alert_id}")

    # sudo: nobody has create rights on proposals; every value was checked just above
    proposal = Proposal.sudo().create({
        "analysis_id": analysis.id,
        "alert_id": alert.id,
        "kind": kind,
        "reason": reason.strip(),
        "product_id": product.id,
        "quantity": quantity or 0,
    })
    return {
        "data": {"proposal_id": proposal.id, "state": proposal.state,
                 "quantity": _number(proposal.quantity) or None,
                 "note": "Nothing was executed: a manager has to approve it."},
        "evidence": _evidence(proposal) + _evidence(product) + _evidence(alert),
    }


# ---- the allow-list ---------------------------------------------------------------------

_PERIOD = {
    "since": {"type": "string", "description": "Start, ISO date in UTC. Default: 24 h before until"},
    "until": {"type": "string", "description": "End, ISO date in UTC. Default: now"},
}
_SKU = {"type": "string", "description":
        "A model like VT-LAP-001 (all its variants), or one variant like VT-LAP-001-2"}

# function, what the server adds (never chosen by the LLM), description, arguments, required ones
TOOLS = {
    "list_anomalies": (
        list_anomalies, "dataset",
        "List the alerts of a period (24 h at most) with measured, normal and threshold values.",
        {**_PERIOD,
         "alert_type": {"type": "string", "enum": ["checkout_error_spike", "demand_spike",
                                                   "zero_result_search_spike"]},
         "severity": {"type": "string", "enum": ["medium", "high"]}},
        []),
    "get_metric_window": (
        get_metric_window, "dataset",
        "Read one metric over a period (24 h at most): total, peak and 5-minute windows.",
        {"metric_key": {"type": "string", "enum": list(METRICS)},
         **_PERIOD,
         "segment": {"type": "string", "description":
                     "all (default), device:mobile, source:google... add_to_cart needs product:VT-LAP-001"}},
        ["metric_key"]),
    "get_sale_order": (
        get_sale_order, None,
        "Read one sales order: date, state, lines, total. Never returns customer data.",
        {"order_name": {"type": "string", "description": "Order number, like S00042"}},
        ["order_name"]),
    "get_product_availability": (
        get_product_availability, None,
        "Read the stock of a product: on hand, free and forecast quantity, for each variant.",
        {"sku": _SKU}, ["sku"]),
    "get_purchase_status": (
        get_purchase_status, None,
        "Read the open purchase requests and orders of a product. Check it before a replenishment.",
        {"sku": _SKU}, ["sku"]),
    "propose_action": (
        propose_action, "analysis",
        "Suggest one action to a manager, once per analysis. It stays pending until approved.",
        {"kind": {"type": "string", "enum": ["follow_up", "replenishment"]},
         "reason": {"type": "string", "description": "Why, with the numbers that support it"},
         "sku": _SKU,
         "quantity": {"type": "integer", "description": "Units to buy, replenishment only"},
         "alert_id": {"type": "integer", "description": "The alert behind it, from list_anomalies"}},
        ["kind", "reason"]),
}


def schemas():
    """The tools as JSON Schema, the format LLM providers read."""
    return [{
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required,
                       "additionalProperties": False},
    } for name, (_function, _context, description, properties, required) in TOOLS.items()]


def _check_arguments(arguments, properties, required):
    if not isinstance(arguments, dict):
        raise ToolError("arguments must be an object")
    if unknown := [str(name) for name in arguments if name not in properties]:
        raise ToolError(f"unknown arguments: {', '.join(unknown)}")
    if missing := [name for name in required if arguments.get(name) is None]:
        raise ToolError(f"missing arguments: {', '.join(missing)}")
    for name, value in arguments.items():
        expected = properties[name]["type"]
        if expected == "string":
            if not isinstance(value, str) or len(value) > MAX_TEXT or "\x00" in value:
                raise ToolError(f"{name} must be a text of at most {MAX_TEXT} characters")
        # type(): for Python, True is also an integer
        elif type(value) is not int or not 0 < value <= MAX_INTEGER:
            raise ToolError(f"{name} must be a whole number above zero")
        if "enum" in properties[name]:
            _check_choice(name, value, properties[name]["enum"])


def run(analysis, name, arguments):
    """Run one tool asked by the LLM, as the person who asked the question."""
    if name not in TOOLS:
        raise ToolError(f"unknown tool, choose one of: {', '.join(TOOLS)}")
    function, context, _description, properties, required = TOOLS[name]
    if isinstance(arguments, dict):    # LLMs often send null for "not given"
        arguments = {key: value for key, value in arguments.items() if value is not None}
    _check_arguments(arguments, properties, required)

    # with_user: the loop may run in sudo, the tools never do
    analysis = analysis.with_user(analysis.user_id)
    added = {None: (), "dataset": (analysis.dataset,), "analysis": (analysis,)}[context]
    try:
        return function(analysis.env, *added, **arguments)
    except AccessError:
        raise ToolError("access denied: the user may not read this data in Odoo") from None
