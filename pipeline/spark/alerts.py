"""Alert detection for one window, the pipeline twin of Odoo's vela.analytics.alert._detect.

Pure Python on metric rows; the rules themselves are common/rules.py (= Odoo's
services/metrics.py). Rows are dicts with metric_key, segment, numerator, denominator, value.
"""
from collections import defaultdict

from common import rules as M

RULE_KEYS = ("checkout_error_ratio", "add_to_cart", "search_zero_results")


def detect(current, history, t=None):
    """Alerts of one window: `current` = its metric rows, `history` = rows of the previous
    BASELINE_WINDOWS windows (same dataset). Returns alert dicts without window/dataset."""
    t = t or M.THRESHOLDS
    by_key = defaultdict(dict)
    for row in current:
        by_key[row["metric_key"]][row["segment"]] = row
    past = defaultdict(list)
    for row in history:
        past[(row["metric_key"], row["segment"])].append(row)

    found = []
    for segment, row in by_key["checkout_error_ratio"].items():
        ratios = [r["value"] for r in past[("checkout_error_ratio", segment)] if r["denominator"]]
        if hit := M.checkout_error_rule(int(row["numerator"]), int(row["denominator"]), ratios, t):
            found.append(_alert("checkout_error_spike", segment, row, hit, {
                "checkout_errors": int(row["numerator"]),
                "checkout_starts": int(row["denominator"]),
                "baseline_windows": len(ratios)}))
    for segment, row in by_key["add_to_cart"].items():
        counts = [r["numerator"] for r in past[("add_to_cart", segment)]]
        if hit := M.demand_rule(int(row["numerator"]), counts, t):
            found.append(_alert("demand_spike", segment, row, hit, {
                "add_to_cart": int(row["numerator"]), "sku": segment.split(":", 1)[1],
                "baseline_counts": counts}))
    if row := by_key["search_zero_results"].get("all"):
        counts = [r["numerator"] for r in past[("search_zero_results", "all")]]
        if hit := M.zero_search_rule(int(row["numerator"]), counts, t):
            found.append(_alert("zero_result_search_spike", "all", row, hit, {
                "zero_result_searches": int(row["numerator"]), "baseline_counts": counts}))
    return found


def _alert(alert_type, segment, row, hit, evidence):
    return {
        "alert_type": alert_type, "segment": segment, "severity": hit["severity"],
        "measured": hit["measured"], "baseline": hit["baseline"], "threshold": hit["threshold"],
        "sample_size": int(row["denominator"] or row["numerator"]),
        "detection_rule": hit["rule"], "evidence": evidence,
    }
