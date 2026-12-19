"""Generator (plan 0002 §7): valid, reproducible, spikes where Odoo's are."""
import subprocess
import sys
from collections import Counter
from datetime import datetime

from common.schema import envelope_errors
from conftest import PIPELINE, REPO
from generator.__main__ import load_catalog
from generator.build_catalog import theme_sku
from generator.traffic import generate

END = datetime(2026, 11, 15, 12, 0)


def run(scenario, **kw):
    return list(generate(scenario, load_catalog(), end=END, seed=3, **kw))


def test_catalog_json_is_up_to_date():
    subprocess.run([sys.executable, str(PIPELINE / "generator" / "build_catalog.py"), "--check"],
                   check=True, cwd=REPO)


def test_same_product_code_as_the_shop():
    def sku(*variants):
        return theme_sku({"sku": "VT-A-001", "variants": [{"values": values} for values in variants]})
    assert sku() == "VT-A-001"
    assert sku(["Black"]) == "VT-A-001-1"
    assert sku(["Black", "Gray"]) == sku(["Black"], ["S", "M"]) == "VT-A-001"


def test_every_envelope_valid_and_synthetic():
    for scenario in ("normal", "checkout_error_spike", "demand_spike", "zero_result_search"):
        for event in run(scenario, minutes=30, volume=5):
            assert envelope_errors(event) is None, event
            assert event["is_synthetic"] is True and event["origin"] == "demo"


def test_same_seed_same_events():
    first = run("normal", minutes=15, volume=3)
    second = run("normal", minutes=15, volume=3)
    assert first == second


def test_window_bounds():
    events = run("normal", minutes=60, volume=4)
    stamps = sorted(e["ts"] for e in events)
    assert stamps[0] >= "2026-11-15T11:00:00" and stamps[-1] < "2026-11-15T12:00:00"


def test_checkout_error_spike_in_last_three_windows():
    def errors(events):
        return Counter(e["ts"][11:15] for e in events if e["event"] == "checkout_error")
    spike = errors(run("checkout_error_spike", minutes=60, volume=10))
    late = sum(n for minute, n in spike.items() if minute >= "11:4")
    early = sum(n for minute, n in spike.items() if minute < "11:4")
    assert late > early
