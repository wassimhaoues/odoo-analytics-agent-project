"""Alert rules shared with Odoo (plan 0002 P13): one definition, two byte-identical copies."""
from datetime import datetime

from common import rules as M
from conftest import REPO

ODOO_COPY = REPO / "addons" / "vela_analytics" / "services" / "metrics.py"
T = M.THRESHOLDS


def test_rules_are_byte_identical_to_odoo_copy():
    assert (REPO / "pipeline" / "common" / "rules.py").read_bytes() == ODOO_COPY.read_bytes(), (
        "copy addons/vela_analytics/services/metrics.py to pipeline/common/rules.py")


def test_checkout_error_rule_needs_volume_and_history():
    assert M.checkout_error_rule(12, 30, [0.03] * 11, T)["severity"] == "high"
    assert M.checkout_error_rule(4, 30, [0.03] * 11, T) is None  # < 5 errors
    assert M.checkout_error_rule(12, 19, [0.03] * 11, T) is None  # < 20 starts
    assert M.checkout_error_rule(12, 30, [0.03] * 2, T) is None  # < 3 baseline windows


def test_demand_and_zero_search_pad_missing_windows_with_zero():
    hit = M.demand_rule(25, [2] * 11, T)
    assert round(hit["baseline"], 4) == round(22 / 12, 4)
    assert M.zero_search_rule(15, [1] * 11, T)["baseline"] == 11 / 12
    assert M.zero_search_rule(9, [], T) is None  # below the minimum count


def test_floor_window_is_utc_clock_aligned():
    assert M.floor_window(datetime(2026, 12, 8, 10, 7, 31)) == datetime(2026, 12, 8, 10, 5)
