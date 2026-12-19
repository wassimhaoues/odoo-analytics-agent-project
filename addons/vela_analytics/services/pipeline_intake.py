"""Validation of the rows the pipeline pushes to Odoo (plan 0002 §9.2). Pure functions.

POST /vela/analytics/pipeline carries {"heartbeat": {...}, "metrics": [...], "alerts": [...]}
from the gateway's pusher. Every row is checked against the shared shape
(tracking-contract.md "Metrics and alerts") before anything is written: the route is public
(token-protected), so a row that a valid event stream could not produce is rejected.
"""
import math
from datetime import datetime, timedelta

from .envelope import DEVICES, EVENTS, SKU_RE, SLUG_RE

MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_ROWS = 500
MAX_EVIDENCE_CHARS = 4000
WINDOW = timedelta(minutes=5)
DATASETS = {"real", "demo"}
ALERT_TYPES = {"checkout_error_spike", "demand_spike", "zero_result_search_spike"}
SEVERITIES = {"medium", "high"}


class BadRow(ValueError):
    """The row's reason code (str)."""


def _ts(value, reason):
    """'YYYY-MM-DDTHH:MM:SSZ' (the gateway's format) → naive UTC datetime."""
    if not isinstance(value, str) or len(value) != 20 or not value.endswith("Z"):
        raise BadRow(reason)
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise BadRow(reason) from None


def _number(row, key, integer=False):
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0 or value > 1e12:
        raise BadRow(f"bad_{key}")
    if integer and value != int(value):
        raise BadRow(f"bad_{key}")
    return int(value) if integer else float(value)


def _window(row):
    start = _ts(row.get("window_start"), "bad_window_start")
    if start.minute % 5 or start.second:
        raise BadRow("bad_window_start")
    if _ts(row.get("window_end"), "bad_window_end") != start + WINDOW:
        raise BadRow("bad_window_end")
    return start


def _segment_ok(segment, kinds):
    """kinds ⊆ {all, device, source, product}"""
    if segment == "all":
        return "all" in kinds
    kind, _, value = segment.partition(":") if isinstance(segment, str) else ("", "", "")
    return kind in kinds and value != "" and {
        "device": lambda v: v in DEVICES,
        "source": lambda v: len(v) <= 64 and bool(SLUG_RE.match(v)),
        "product": lambda v: len(v) <= 41 and bool(SKU_RE.match(v)),
    }.get(kind, lambda _v: False)(value)


def _segment_kinds(metric_key):
    if not isinstance(metric_key, str):
        return None
    if metric_key.startswith("events."):
        return {"all", "device", "source"} if metric_key[7:] in EVENTS else None
    return {"checkout_error_ratio": {"all", "device"}, "add_to_cart": {"product"},
            "product_view": {"product"}, "order_confirmed": {"product"},
            "search_zero_results": {"all"}}.get(metric_key)


def _dataset(row):
    if row.get("dataset") not in DATASETS:
        raise BadRow("bad_dataset")
    return row["dataset"]


def metric_vals(row):
    """A pushed metric row → vela.analytics.metric values (source pipeline). Raises BadRow."""
    if not isinstance(row, dict):
        raise BadRow("not_an_object")
    kinds = _segment_kinds(row.get("metric_key"))
    if kinds is None:
        raise BadRow("bad_metric_key")
    if not _segment_ok(row.get("segment"), kinds):
        raise BadRow("bad_segment")
    start = _window(row)
    return {"metric_key": row["metric_key"], "segment": row["segment"], "dataset": _dataset(row),
            "window_start": start, "window_end": start + WINDOW,
            "numerator": _number(row, "numerator"), "denominator": _number(row, "denominator"),
            "value": _number(row, "value"), "source": "pipeline"}


def alert_vals(row):
    """A pushed alert row → vela.analytics.alert values (source pipeline). Raises BadRow."""
    import json

    if not isinstance(row, dict):
        raise BadRow("not_an_object")
    alert_type = row.get("alert_type")
    if alert_type not in ALERT_TYPES:
        raise BadRow("bad_alert_type")
    kinds = {"checkout_error_spike": {"all", "device"}, "demand_spike": {"product"},
             "zero_result_search_spike": {"all"}}[alert_type]
    if not _segment_ok(row.get("segment"), kinds):
        raise BadRow("bad_segment")
    if row.get("severity") not in SEVERITIES:
        raise BadRow("bad_severity")
    rule = row.get("detection_rule")
    if not isinstance(rule, str) or not 0 < len(rule) <= 300:
        raise BadRow("bad_detection_rule")
    evidence = row.get("evidence")
    if not isinstance(evidence, dict) or len(json.dumps(evidence)) > MAX_EVIDENCE_CHARS:
        raise BadRow("bad_evidence")
    start = _window(row)
    return {"alert_type": alert_type, "segment": row["segment"], "dataset": _dataset(row),
            "window_start": start, "window_end": start + WINDOW, "severity": row["severity"],
            "measured": _number(row, "measured"), "baseline": _number(row, "baseline"),
            "threshold": _number(row, "threshold"),
            "sample_size": _number(row, "sample_size", integer=True),
            "detection_rule": rule, "evidence": evidence, "source": "pipeline"}


def heartbeat_vals(value):
    """{"at": ts|None, "last_window": {dataset: ts|None}} → (at, last_window dict)."""
    if not isinstance(value, dict):
        raise BadRow("bad_heartbeat")
    at = value.get("at")
    at = None if at is None else _ts(at, "bad_heartbeat")
    windows = value.get("last_window") or {}
    if not isinstance(windows, dict) or set(windows) - DATASETS:
        raise BadRow("bad_heartbeat")
    for ts in windows.values():
        if ts is not None:
            _ts(ts, "bad_heartbeat")
    return at, windows
