"""Validation of a complete vela.events.v1 envelope (tracking-contract.md, plan 0002 P13).

ONE definition, two byte-identical copies:
  addons/vela_analytics/services/envelope.py   (Odoo: what the outbox sends)
  pipeline/common/schema.py                     (gateway and Spark: what they accept)
CI fails if they differ. Both run the parity fixture
addons/vela_analytics/tests/parity/envelopes.jsonl. Standard library only.

envelope_errors(envelope) returns None when valid, else one short reason code. Checks run in
a fixed order, so both sides give the same first reason for the same envelope.
"""
import re
from datetime import datetime

SCHEMA_VERSION = 1

EVENTS = {"page_view", "product_view", "click", "search", "add_to_cart", "checkout_started",
          "checkout_error", "order_confirmed"}
BROWSER_EVENTS = {"page_view", "product_view", "click", "checkout_started", "checkout_error"}
ERROR_CODES = {"address_invalid", "delivery_unavailable", "out_of_stock", "payment_error",
               "payment_rejected", "server_error", "form_validation"}
BROWSER_ERROR_CODES = {"form_validation"}
ORIGINS = {"browser", "server", "demo"}
DEVICES = {"desktop", "mobile", "tablet"}

REQUIRED = ("v", "event_id", "event", "ts", "website_id", "is_synthetic")
FIELDS = set(REQUIRED) | {
    "track", "visitor", "session", "page", "ref", "product", "variant", "category", "position",
    "quantity", "search_results_count", "error_code", "device", "source", "origin", "region",
    "viewport", "utm", "field", "fields",
}

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})$")
TRACK_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+){1,4}$")
SKU_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{2,40}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
VISITOR_RE = re.compile(r"^[0-9a-f]{16}$")
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,253}[a-z0-9])?$")
VIEWPORT_RE = re.compile(r"^\d{2,5}x\d{2,5}$")
FIELD_RE = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")
REGION_RE = re.compile(r"^[A-Z]{2}$")


def _is_int(value, low, high):
    return type(value) is int and low <= value <= high


def _matches(regex, value, limit=255):
    return isinstance(value, str) and len(value) <= limit and bool(regex.match(value))


def _valid_ts(value):
    # Checked by hand, not with datetime.fromisoformat: Python 3.10 (the Spark image) rejects
    # 1, 2, 4 or 5 fraction digits that 3.11+ (Odoo, gateway) accepts. Same answer on both.
    if not isinstance(value, str) or not TS_RE.match(value):
        return False
    try:
        datetime(*(int(value[a:b]) for a, b in ((0, 4), (5, 7), (8, 10), (11, 13), (14, 16), (17, 19))))
    except ValueError:
        return False
    return value.endswith("Z") or (int(value[-5:-3]) < 24 and int(value[-2:]) < 60)


def _valid_page(value):
    return (isinstance(value, str) and value.startswith("/") and len(value) <= 512
            and "?" not in value and "#" not in value)


def _valid_utm(value):
    if not isinstance(value, dict) or set(value) - {"source", "medium", "campaign"}:
        return False
    return all(v == "" or _matches(SLUG_RE, v, 64) for v in value.values())


def _valid_fields(value):
    return (isinstance(value, list) and len(value) <= 20
            and all(_matches(FIELD_RE, f, 41) for f in value))


# optional field -> (check, reason); a present field must pass (None counts as absent)
OPTIONAL = (
    ("track", lambda v: _matches(TRACK_RE, v, 120), "bad_track"),
    ("visitor", lambda v: _matches(VISITOR_RE, v), "bad_visitor"),
    ("page", _valid_page, "bad_page"),
    ("ref", lambda v: _matches(HOST_RE, v), "bad_ref"),
    ("product", lambda v: _matches(SKU_RE, v, 41), "bad_product"),
    ("variant", lambda v: _matches(SKU_RE, v, 41), "bad_variant"),
    ("category", lambda v: _matches(SLUG_RE, v, 64), "bad_category"),
    ("position", lambda v: _is_int(v, 1, 1000), "bad_position"),
    ("quantity", lambda v: _is_int(v, 1, 100_000), "bad_quantity"),
    ("search_results_count", lambda v: _is_int(v, 0, 1_000_000), "bad_search_results_count"),
    ("device", lambda v: v in DEVICES, "bad_device"),
    ("source", lambda v: _matches(SLUG_RE, v, 64), "bad_source"),
    ("region", lambda v: _matches(REGION_RE, v), "bad_region"),
    ("viewport", lambda v: _matches(VIEWPORT_RE, v, 11), "bad_viewport"),
    ("utm", _valid_utm, "bad_utm"),
    ("field", lambda v: _matches(FIELD_RE, v, 41), "bad_field"),
    ("fields", _valid_fields, "bad_fields"),
)


def envelope_errors(envelope):
    """None if `envelope` is a valid vela.events.v1 envelope, else a reason code."""
    if not isinstance(envelope, dict):
        return "not_object"
    if "v" not in envelope:
        return "missing_field"
    if type(envelope["v"]) is not int or envelope["v"] != SCHEMA_VERSION:
        return "unsupported_version"
    if set(envelope) - FIELDS:
        return "unknown_field"
    if any(envelope.get(key) is None for key in REQUIRED):
        return "missing_field"
    event = envelope["event"]
    if event not in EVENTS:
        return "bad_event"
    if not _matches(UUID_RE, envelope["event_id"]):
        return "bad_event_id"
    if not _valid_ts(envelope["ts"]):
        return "bad_ts"
    if not _is_int(envelope["website_id"], 1, 2**31 - 1):
        return "bad_website_id"
    if type(envelope["is_synthetic"]) is not bool:
        return "bad_is_synthetic"
    session = envelope.get("session")
    if session is None:
        if event != "order_confirmed":
            return "missing_session"
    elif not _matches(UUID_RE, session):
        return "bad_session"
    origin = envelope.get("origin")
    if origin is not None and origin not in ORIGINS:
        return "bad_origin"
    for key, check, reason in OPTIONAL:
        if envelope.get(key) is not None and not check(envelope[key]):
            return reason
    error_code = envelope.get("error_code")
    if event == "checkout_error":
        if error_code not in ERROR_CODES:
            return "bad_error_code"
    elif error_code is not None:
        return "bad_error_code"
    if event == "click" and envelope.get("track") is None:
        return "bad_track"
    if envelope.get("search_results_count") is not None and event != "search":
        return "bad_search_results_count"
    if origin == "browser" and (event not in BROWSER_EVENTS or (
            error_code is not None and error_code not in BROWSER_ERROR_CODES)):
        return "not_allowed_from_browser"
    return None
