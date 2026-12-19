"""Live demo visitors (generator/live.py): valid synthetic journeys, failure switch, history."""
import random
from datetime import datetime

from common.schema import envelope_errors
from generator.__main__ import load_catalog
from generator.live import envelope, journey, missing_windows

NOW = datetime(2026, 12, 19, 10, 3)


def journeys(rate, count=400):
    rng = random.Random(1)
    return [list(journey(rng, load_catalog(), lambda: rate)) for _ in range(count)]


def test_every_step_is_valid_and_synthetic():
    rng = random.Random(2)
    for steps in journeys(0.5, 100):
        for _wait, _text, _color, event, fields in steps:
            item = envelope(rng, "3f2b8c1e-1111-4222-8333-444455556666", "mobile", event, fields, NOW)
            assert envelope_errors(item) is None, item
            assert item["is_synthetic"] is True and item["origin"] == "demo"


def test_journeys_are_ordered_and_different():
    runs = journeys(0.5)
    assert len({tuple(s[1] for s in steps) for steps in runs}) > 300
    for steps in runs:
        events = [s[3] for s in steps]
        assert events[0] == "page_view"
        if "checkout_started" in events:
            assert events.index("add_to_cart") < events.index("checkout_started")
            assert events[-1] in ("checkout_error", "order_confirmed")
        if events[-1] == "order_confirmed":    # what they buy is what they put in the cart
            cart = steps[events.index("add_to_cart")][4]["product"]
            assert steps[-1][4]["product"] == cart


def test_failure_rate():
    def ratio(rate):
        events = [s[3] for steps in journeys(rate) for s in steps]
        return events.count("checkout_error") / events.count("checkout_started")
    assert ratio(0) == 0 and ratio(1) == 1 and 0.4 < ratio(0.5) < 0.6


def test_failure_switch_applies_to_visitors_already_inside():
    rate = {"now": 0}
    rng = random.Random(3)
    for _ in range(50):
        rate["now"] = 0
        for step in journey(rng, load_catalog(), lambda: rate["now"]):
            if step[3] == "checkout_started":
                rate["now"] = 1
            assert step[3] != "order_confirmed"


def test_missing_windows():
    assert missing_windows(NOW, {}) == 12
    assert missing_windows(NOW, {"demo": "2026-12-18T07:45:00Z", "real": None}) == 12
    assert missing_windows(NOW, {"demo": None, "real": "2026-12-19T09:30:00Z"}) == 5
    assert missing_windows(NOW, {"demo": "2026-12-19T10:00:00Z"}) == 0
