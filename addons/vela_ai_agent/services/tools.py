"""What the AI analyst may call (plan 0003 §4). Each tool checks its arguments, reads with the
user's own rights, and returns {"data": for the LLM, "evidence": records behind the numbers}.

The agent calls run(): it accepts only the tools listed in TOOLS, at the end of this file."""
from datetime import UTC, datetime, timedelta

from odoo import fields
from odoo.addons.vela_analytics.services.envelope import DEVICES, EVENTS, SKU_RE
from odoo.exceptions import AccessError

DAY = timedelta(hours=24)
MAX_RANGE = timedelta(days=31)
MAX_ROWS = 50
DEFAULT_TOP = 10
MAX_TEXT = 1000
MAX_INTEGER = 2**31 - 1    # the largest id PostgreSQL accepts
DEFAULT_MAX_QUANTITY = 100

# Which segments exist for each metric ("device:" stands for device:mobile, device:desktop...)
METRICS = {
    **{f"events.{event}": ("all", "device:", "source:") for event in sorted(EVENTS)},
    "checkout_error_ratio": ("all", "device:"),
    "add_to_cart": ("product:",),
    "product_view": ("product:",),
    "search_zero_results": ("all",),
}


# get_top_products: metric, and the name of its count in the result
TOP_BY = {"cart": ("add_to_cart", "added_to_cart"), "views": ("product_view", "views")}
TOP_ORDER = ("most", "least")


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
    start = _parse_date("since", since) if since else end - DAY
    if not start < end:
        raise ToolError("since must be before until")
    if end - start > MAX_RANGE:
        raise ToolError("the range is limited to 31 days per call")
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
    """One metric over a period: the total, the peak, and the 5-minute windows, or the days when
    the period is longer than 24 hours."""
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

    def total_of(rows):
        if not rows:
            return None    # nothing measured is not the same as zero
        if not is_ratio:
            return {"value": _number(sum(rows.mapped("value")))}
        # Not the average of the windows: a quiet window must not weigh as much as a busy one
        errors, starts = sum(rows.mapped("numerator")), sum(rows.mapped("denominator"))
        return {"value": _percent(errors / starts) if starts else None,
                "errors": _number(errors), "checkout_starts": _number(starts)}

    def row(metric):
        counts = {"errors": _number(metric.numerator), "checkout_starts": _number(metric.denominator)}
        return {"window_start": _iso(metric.window_start), "value": quote(metric.value),
                **(counts if is_ratio else {})}

    if end - start > DAY:
        days = metrics.grouped(lambda m: m.window_start.date())
        detail = {"days": [{"day": day.isoformat(), **total_of(days[day])} for day in sorted(days)]}
    else:
        detail = {"truncated": len(metrics) > MAX_ROWS,
                  "windows": [row(metric) for metric in metrics[:MAX_ROWS]]}
    return {
        "data": {
            **_freshness(snapshot, start, end),
            "metric_key": metric_key,
            "segment": segment,
            "total": total_of(metrics),
            "measured_from": _iso(min(metrics.mapped("window_start"), default=None)),
            "peak": row(max(metrics, key=lambda m: m.value)) if metrics else None,
            "windows_measured": len(metrics),
            **detail,
        },
        # All of them, shown or not: the total comes from all of them
        "evidence": _evidence(metrics),
    }


def _skus_on_sale(env):
    """{sku: product} for the products a visitor can see in the shop."""
    sku_of = env["vela.analytics.event"]._sku_of
    templates = env["product.template"].search([("sale_ok", "=", True), ("is_published", "=", True)])
    products = {sku_of(template.product_variant_ids[:1])[0]: template for template in templates}
    products.pop(False, None)    # no SKU: never counted, so never "zero"
    return products


def get_top_products(env, dataset, by="cart", order="most", limit=DEFAULT_TOP, since=None, until=None):
    """The products most, or least, added to the cart or viewed over a period."""
    _check_choice("by", by, TOP_BY)
    _check_choice("order", order, TOP_ORDER)
    if not 1 <= limit <= MAX_ROWS:
        raise ToolError(f"limit must be between 1 and {MAX_ROWS}")
    metric_key, label = TOP_BY[by]
    start, end = _parse_range(since, until)
    snapshot = env["vela.analytics.metric"]._snapshot(dataset=dataset, since=start, until=end)
    metrics = snapshot["metrics"].filtered(lambda m: m.metric_key == metric_key)
    by_segment = metrics.grouped("segment")
    counts = {segment.removeprefix("product:"): sum(rows.mapped("value"))
              for segment, rows in by_segment.items()}
    on_sale, extra = {}, {}
    if order == "least":
        # Nothing measured at all is not the same as zero for every product
        on_sale = _skus_on_sale(env) if counts else {}
        counts = {sku: counts.get(sku, 0) for sku in on_sale}
        extra = {"with_zero": sum(not value for value in counts.values())}
    sign = 1 if order == "least" else -1
    ranked = sorted(counts.items(), key=lambda item: (sign * item[1], item[0]))

    def name(sku):
        if sku in on_sale:
            return on_sale[sku].name
        try:
            return _find_products(env, sku)[0].product_tmpl_id.name
        except ToolError:    # sold once, gone or renamed since
            return None

    shown = ranked[:limit]
    evidence = []
    for sku, _value in shown:
        # A zero has no metric behind it: the product itself is the record to open
        evidence += _evidence(by_segment.get(f"product:{sku}") or on_sale[sku])
    return {
        "data": {
            **_freshness(snapshot, start, end),
            "measured_from": _iso(min(metrics.mapped("window_start"), default=None)),
            "ranked_by": label,
            "order": order,
            "total": len(ranked),
            **extra,
            "truncated": len(ranked) > limit,
            "products": [{"sku": sku, "product": name(sku), label: _number(value)}
                         for sku, value in shown],
        },
        "evidence": evidence,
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


def _find_category(env, name):
    """By its exact name: "phone" alone would also match Headphones and Phone Cases."""
    categories = env["product.public.category"].search([])
    found = categories.filtered(lambda c: name.strip().lower() in (c.name.lower(), c.display_name.lower()))
    if not found:
        raise ToolError(f"category must be one of: {', '.join(categories.mapped('display_name'))}")
    return found


def _simulated_sales(env, category, sku, start, end):
    """What the demo visitors bought: one product for each order, and no Odoo order (ADR 0015)."""
    snapshot = env["vela.analytics.metric"]._snapshot(dataset="demo", since=start, until=end)
    orders = snapshot["metrics"].filtered(
        lambda m: m.metric_key == "events.order_confirmed" and m.segment == "all")
    metrics = snapshot["metrics"].filtered(lambda m: m.metric_key == "order_confirmed")
    in_category = env["product.template"].search(
        [("public_categ_ids", "child_of", category.ids)]) if category else None
    only = env["vela.analytics.event"]._sku_of(_find_products(env, sku)[0])[0] if sku else None
    sold, shown = [], metrics.browse()
    for segment, rows in metrics.grouped("segment").items():
        model_sku = segment.removeprefix("product:")
        try:
            template = _find_products(env, model_sku).product_tmpl_id
        except ToolError:    # gone or renamed since
            template = env["product.template"]
        if (only and model_sku != only) or (category and template not in in_category):
            continue
        shown += rows
        sold.append({"sku": model_sku, "product": template.name or None,
                     "units": _number(sum(rows.mapped("value")))})
    sold.sort(key=lambda product: (-product["units"], product["sku"]))
    return {
        **_freshness(snapshot, start, end),
        "units_sold": sum(product["units"] for product in sold) if metrics else None,
        "products": sold[:DEFAULT_TOP],
        "truncated": len(sold) > DEFAULT_TOP,
        "products_measured_from": _iso(min(metrics.mapped("window_start"), default=None)),
        "orders_of_all_products": _number(sum(orders.mapped("value"))) if orders else None,
        "orders_measured_from": _iso(min(orders.mapped("window_start"), default=None)),
        "note": "one product for each simulated order; their amount is not known",
    }, shown


def get_sales(env, dataset, category=None, sku=None, since=None, until=None):
    """Goods sold in confirmed orders, without anything about the customers (plan 0003 §6)."""
    start, end = _parse_range(since, until)
    domain = [("order_id.state", "=", "sale"), ("order_id.date_order", ">=", start),
              ("order_id.date_order", "<", end), ("display_type", "=", False),
              ("product_id.type", "=", "consu")]    # not the delivery, which is a service
    categories = _find_category(env, category) if category else None
    if categories:
        domain.append(("product_id.public_categ_ids", "child_of", categories.ids))
    if sku:
        domain.append(("product_id", "in", _find_products(env, sku).ids))
    lines = env["sale.order.line"].search(domain)
    sku_of = env["vela.analytics.event"]._sku_of

    def units(rows):
        return _number(sum(row.product_uom_id._compute_quantity(row.product_uom_qty, row.product_id.uom_id)
                           for row in rows))

    def amounts(rows):
        return {currency.name: _number(sum(group.mapped("price_total")))
                for currency, group in rows.grouped("currency_id").items()}

    products = sorted(({
        "sku": sku_of(rows.product_id[:1])[0] or None,
        "product": template.name,
        "units": units(rows),
        "amount": amounts(rows),
    } for template, rows in lines.grouped(lambda row: row.product_id.product_tmpl_id).items()),
        key=lambda product: (-product["units"], product["product"]))
    all_orders = env.user.has_group("sales_team.group_sale_salesman_all_leads")
    simulated, evidence = {}, _evidence(lines.order_id)
    if dataset == "demo":
        sales, metrics = _simulated_sales(env, categories, sku, start, end)
        simulated = {"simulated_sales": sales}
        evidence += _evidence(metrics)
    return {
        "data": {
            "source": "confirmed Odoo orders",
            **simulated,
            "scope": "all orders" if all_orders else "only the orders this user may read: say it",
            "since": _iso(start),
            "until": _iso(end),
            "category": category,
            "sku": sku,
            "orders": len(lines.order_id),
            "units_sold": units(lines),
            "amount": amounts(lines),
            "truncated": len(products) > MAX_ROWS,
            "products": products[:MAX_ROWS],
        },
        "evidence": evidence,
    }


def find_products(env, query=None):
    """Products on sale by name, SKU or category; without a query, the categories of the shop."""
    Template, Category = env["product.template"], env["product.public.category"]
    on_sale = [("sale_ok", "=", True), ("is_published", "=", True)]

    def categories():
        counts = ((category, Template.search_count([*on_sale, ("public_categ_ids", "child_of", category.id)]))
                  for category in Category.search([], limit=MAX_ROWS))
        return [{"category": category.display_name, "products": count} for category, count in counts if count]

    words = (query or "").replace("%", " ").replace("_", " ").split()
    if not words:
        return {"data": {"total": Template.search_count(on_sale), "categories": categories()},
                "evidence": []}
    domain = list(on_sale)
    for word in words:
        # "keyboards" must find "Keyboard"
        word = word[:-1] if len(word) > 3 and word.lower().endswith("s") else word
        domain += ["|", "|", ("name", "ilike", word), ("public_categ_ids", "ilike", word),
                   ("product_variant_ids.default_code", "ilike", word)]
    templates = Template.search(domain, order="name, id")
    shown = templates[:MAX_ROWS]
    # Quantities are computed from the moves. Without that right the names are still useful
    sees_stock = env["stock.move"].has_access("read")
    sku_of = env["vela.analytics.event"]._sku_of

    def row(template):
        variants = template.product_variant_ids
        return {
            "sku": sku_of(variants[:1])[0] or None,
            "product": template.name,
            "categories": template.public_categ_ids.mapped("name"),
            "variants": len(variants),
            **({"on_hand": _number(sum(variants.mapped("qty_available"))),
                "forecast": _number(sum(variants.mapped("virtual_available")))}
               if sees_stock and template.is_storable else {}),
        }

    return {
        "data": {
            "query": query,
            "products_found": len(templates),    # models, not units
            "truncated": len(templates) > MAX_ROWS,
            "stock": "units, all variants together" if sees_stock else "the user may not read the stock",
            "products": [row(template) for template in shown],
            **({} if templates else {"categories": categories()}),    # to try another word
        },
        "evidence": _evidence(shown),
    }


def get_product_availability(env, sku):
    """Stock now, for one product with its variants, or for several products with their total."""
    quantities = {"on_hand": "qty_available", "free": "free_qty", "forecast": "virtual_available"}
    skus = list(dict.fromkeys(part.strip() for part in sku.split(",") if part.strip()))
    if len(skus) > MAX_ROWS:
        raise ToolError(f"at most {MAX_ROWS} SKUs per call")
    if len(skus) > 1:
        by_sku = {sku: _find_products(env, sku) for sku in skus}
        products = env["product.product"].union(by_sku.values())    # each variant counted once
        return {
            "data": {
                "products_counted": len(products.product_tmpl_id),
                "total": {name: _number(sum(products.mapped(field)))
                          for name, field in quantities.items()},
                "products": [{
                    "sku": sku, "product": found[0].name,
                    **{name: _number(sum(found.mapped(field))) for name, field in quantities.items()},
                } for sku, found in by_sku.items()],
            },
            "evidence": _evidence(products.product_tmpl_id),
        }
    products = _find_products(env, skus[0] if skus else "")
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
    "since": {"type": "string", "description": "Start, ISO date in UTC. Default: 24 h before until, at most 31 days"},
    "until": {"type": "string", "description": "End, ISO date in UTC. Default: now"},
}
_SKU = {"type": "string", "description":
        "A model like VT-LAP-001 (all its variants), or one variant like VT-LAP-001-2"}

# function, what the server adds (never chosen by the LLM), description, arguments, required ones
TOOLS = {
    "list_anomalies": (
        list_anomalies, "dataset",
        "List the alerts of a period with measured, normal and threshold values.",
        {**_PERIOD,
         "alert_type": {"type": "string", "enum": ["checkout_error_spike", "demand_spike",
                                                   "zero_result_search_spike"]},
         "severity": {"type": "string", "enum": ["medium", "high"]}},
        []),
    "get_metric_window": (
        get_metric_window, "dataset",
        "Read one metric over a period: total, peak, and 5-minute windows (or days, over 24 h). "
        "measured_from is the first measure found: the period before it is unknown, not zero. "
        "Page views are not visitors: visitors are not measured.",
        {"metric_key": {"type": "string", "enum": list(METRICS)},
         **_PERIOD,
         "segment": {"type": "string", "description":
                     "all (default), device:mobile, source:google... add_to_cart and "
                     "product_view need product:VT-LAP-001"}},
        ["metric_key"]),
    "get_top_products": (
        get_top_products, "dataset",
        "Rank the products added to the cart, or viewed, over a period, with the count of each. Not "
        "sales: those are in get_sales. "
        "most: total is the number of products counted. least: only products on sale now, "
        "those with zero first; total is the number on sale, with_zero how many have none. Zero is "
        "only known since measured_from: say it. No product: nothing was measured, do not say zero. "
        "One product: use get_metric_window.",
        {"by": {"type": "string", "enum": list(TOP_BY), "description":
                "cart (default): added to the cart; views: product page views"},
         "order": {"type": "string", "enum": list(TOP_ORDER), "description": "most (default) or least"},
         "limit": {"type": "integer", "description":
                   f"How many products, 1 to {MAX_ROWS}. Default {DEFAULT_TOP}: more only if the user asks"},
         **_PERIOD}, []),
    "find_products": (
        find_products, None,
        "Find products by name, brand or category, with their SKU and their stock. Use it when you "
        "have no SKU: never guess a SKU, never ask the user for one. A category can hold other kinds "
        "of products: keep those that answer the question. For their total in units, give their SKUs "
        "to get_product_availability.",
        {"query": {"type": "string", "description": "One to three words in English, every word must "
                   "match: iphone 15, keyboard, lenovo. Empty: list the categories of the shop"}},
        []),
    "get_sales": (
        get_sales, "dataset",
        "What the shop sold: confirmed orders, units and amount (tax included, delivery not), in "
        "total and for each product, best sellers first. Returns are not deducted. 0 is a real "
        "zero. In demo data, simulated_sales is what the demo visitors bought: answer with it "
        "first and say it is simulated, then give the Odoo orders, never added together. "
        "Never use cart adds as sales.",
        {"category": {"type": "string", "description":
                      "Exact category name, like Smartphones. A wrong name returns the list"},
         "sku": _SKU, **_PERIOD}, []),
    "get_sale_order": (
        get_sale_order, None,
        "Read one sales order: date, state, lines, total. Never returns customer data.",
        {"order_name": {"type": "string", "description": "Order number, like S00042"}},
        ["order_name"]),
    "get_product_availability": (
        get_product_availability, None,
        "Read the stock of one SKU in detail, for each variant; or of several SKUs, with their "
        "total: use it when the user wants the total units of several products, with only the "
        "products they mean.",
        {"sku": {"type": "string", "description": _SKU["description"] + ", or several of them "
                 "separated by commas"}}, ["sku"]),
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
