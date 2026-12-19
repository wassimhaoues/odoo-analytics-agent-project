"""Synthetic vela.events.v1 traffic (plan 0002 §7).

Same funnel and spike rules as Odoo's demo generator (addons/vela_analytics/models/
analytics_demo.py), so both raise the same alerts. Every event: is_synthetic=true, origin=demo.
Pure and seeded: the same arguments give the same events.
"""
import random
import uuid
from datetime import UTC, datetime, timedelta

WINDOW = timedelta(minutes=5)
SPIKE_WINDOWS = 3  # the anomaly covers the last 15 minutes, like Odoo's
DEVICES = (["mobile"] * 6) + (["desktop"] * 3) + ["tablet"]
SCENARIOS = ("normal", "checkout_error_spike", "demand_spike", "zero_result_search", "benchmark")


def floor_window(moment):
    return moment.replace(minute=moment.minute - moment.minute % 5, second=0, microsecond=0)


def iso(moment):
    return moment.isoformat(timespec="milliseconds") + "Z"


class Window:
    """The events of one 5-minute window, as envelopes."""

    def __init__(self, rng, start, website_id, catalog):
        self.rng, self.start, self.website_id, self.catalog = rng, start, website_id, catalog
        self.events = []

    def _session(self):
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4)), \
            self.rng.choice(DEVICES), self.rng.uniform(0, 200)

    def _add(self, session, device, offset, event, **fields):
        self.events.append({
            "v": 1, "event_id": str(uuid.UUID(int=self.rng.getrandbits(128), version=4)),
            "event": event, "ts": iso(self.start + timedelta(seconds=min(offset, 299))),
            "session": session, "website_id": self.website_id, "is_synthetic": True,
            "origin": "demo", "device": device, **fields,
        })

    def visit(self):
        rng = self.rng
        session, device, t = self._session()
        self._add(session, device, t, "page_view", page="/")
        if rng.random() < 0.2:
            results = 0 if rng.random() < 0.1 else rng.randint(1, 30)
            self._add(session, device, t + 5, "search", page="/shop", search_results_count=results)
        cart = []
        for step in range(rng.randint(1, 3)):
            sku, path = rng.choice(self.catalog)
            t += rng.uniform(5, 20)
            self._add(session, device, t, "page_view", page=path)
            self._add(session, device, t + 1, "product_view", page=path, product=sku)
            if rng.random() < 0.4 / (step + 1):
                self._add(session, device, t + 3, "click", page=path, product=sku,
                          track="product.add_to_cart")
                self._add(session, device, t + 4, "add_to_cart", page=path, product=sku, quantity=1)
                cart.append(sku)
        if cart and rng.random() < 0.6:
            self._checkout(session, device, t + 10, rng.choice(cart), 0.05, ("form_validation", "address_invalid"))

    def _checkout(self, session, device, t, sku, error_rate, codes):
        self._add(session, device, t, "checkout_started", page="/shop/checkout")
        if self.rng.random() < error_rate:
            self._add(session, device, t + 20, "checkout_error", page="/shop/payment",
                      error_code=self.rng.choice(codes))
        elif self.rng.random() < 0.6:
            self._add(session, device, t + 30, "order_confirmed", page="/shop/confirmation",
                      product=sku, quantity=1)

    def spike(self, scenario, volume, sku):
        for _i in range(max(12, int(volume * 1.5))):
            session, device, t = self._session()
            if scenario == "checkout_error_spike":
                self._checkout(session, device, t, self.rng.choice(self.catalog)[0], 0.5, ("payment_error",))
            elif scenario == "demand_spike":
                path = dict(self.catalog)[sku]
                self._add(session, device, t, "product_view", page=path, product=sku)
                self._add(session, device, t + 3, "add_to_cart", page=path, product=sku, quantity=1)
            elif scenario == "zero_result_search":
                self._add(session, device, t, "search", page="/shop", search_results_count=0)


def generate(scenario, catalog, minutes=120, volume=20, sku=None, seed=None, website_id=1,
             end=None):
    """Yield envelopes window by window, oldest first, for `minutes` of closed windows ending
    at `end` (default: now, UTC). Spikes cover the last SPIKE_WINDOWS windows."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}, one of {SCENARIOS}")
    if not catalog:
        raise ValueError("empty catalog")
    rng = random.Random(seed)
    if scenario == "demand_spike":
        sku = sku or rng.choice(catalog)[0]
        if sku not in dict(catalog):
            raise ValueError(f"unknown SKU {sku}")
    end = floor_window(end or datetime.now(UTC).replace(tzinfo=None))
    count = max(1, minutes // 5)
    for i in range(count):
        window = Window(rng, end - WINDOW * (count - i), website_id, catalog)
        for _v in range(volume):
            window.visit()
        if i >= count - SPIKE_WINDOWS:
            window.spike(scenario, volume, sku)
        yield from window.events
