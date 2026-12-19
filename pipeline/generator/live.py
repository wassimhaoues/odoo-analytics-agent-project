"""Live visitors for a demonstration: scripts/pipeline.sh demo [options].

    python -m generator.live [--every 2] [--fail 0.5] [--fail-after S] [--stop-after S]
                             [--no-history] [--seed N]

Each simulated visitor follows its own random journey (home, search, products, cart, order),
one step every few seconds, and every step is sent when it happens: gateway → Kafka → Spark,
the same road as the shop's events. Keys: f = orders start / stop failing, q = quit.

All events are is_synthetic=true (dataset "demo"), never mixed with real visitors' numbers.
The alert rule compares with the previous hour, so the start fills the missing 5-minute windows
of that hour with normal traffic (--no-history: skip).
"""
import argparse
import contextlib
import heapq
import itertools
import json
import os
import random
import select
import sys
import time
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta

from common.schema import envelope_errors

from .__main__ import BATCH, load_catalog, post_to_gateway
from .traffic import DEVICES, WINDOW, floor_window, generate, iso

HISTORY_WINDOWS = 12
BASELINE_MIN = 3  # common/rules.py: no alert without 3 windows of checkout traffic
NORMAL_FAILURE = 0.05
COLORS = {"dim": "2", "green": "32", "red": "1;31", "yellow": "33", "cyan": "36", "bold": "1"}


def utcnow():
    return datetime.now(UTC).replace(tzinfo=None)


def title(path):
    words = path.rsplit("/", 1)[-1].replace("-", " ").title()
    return words if len(words) <= 44 else words[:43] + "…"


def journey(rng, catalog, failure_rate):
    """One visitor: yields (seconds to wait, text, color, event, fields), step by step.

    failure_rate() is read when the visitor orders, so a change applies at once."""
    yield 0, "enters the shop", "cyan", "page_view", {"page": "/"}
    if rng.random() < 0.15:  # looks at the home page and leaves
        return
    if rng.random() < 0.2:
        results = 0 if rng.random() < 0.1 else rng.randint(1, 30)
        yield (rng.uniform(2, 5), f"searches: {results} results", "dim", "search",
               {"page": "/shop", "search_results_count": results})
    products = rng.sample(catalog, min(len(catalog), rng.randint(1, 4)))
    for sku, path in products:
        yield (rng.uniform(2, 5), f"looks at {title(path)}", "dim", "product_view",
               {"page": path, "product": sku})
    if rng.random() < 0.35:
        return
    sku, path = rng.choice(products)
    yield (rng.uniform(1, 4), f"adds to cart {title(path)}", "yellow", "add_to_cart",
           {"page": path, "product": sku, "quantity": 1})
    if rng.random() < 0.2:
        return
    yield rng.uniform(2, 4), "starts the order", "bold", "checkout_started", {"page": "/shop/checkout"}
    wait = rng.uniform(2, 5)
    if rng.random() < failure_rate():
        yield (wait, "✗ ORDER FAILED", "red", "checkout_error",
               {"page": "/shop/payment", "error_code": "server_error"})
    else:
        yield (wait, f"✓ order confirmed: {title(path)}", "green", "order_confirmed",
               {"page": "/shop/confirmation", "product": sku, "quantity": 1})


def envelope(rng, session, device, event, fields, now):
    return {"v": 1, "event_id": str(uuid.UUID(int=rng.getrandbits(128), version=4)),
            "event": event, "ts": iso(now), "session": session, "website_id": 1,
            "is_synthetic": True, "origin": "demo", "device": device, **fields}


def missing_windows(now, last_window):
    """How many closed 5-minute windows before `now` have no events yet, 12 at most.

    Spark ignores events older than its newest event − 10 min, in both datasets: never go back
    before the newest window it knows."""
    end = floor_window(now)
    known = [datetime.fromisoformat(w.rstrip("Z")) for w in (last_window or {}).values() if w]
    start = max([end - HISTORY_WINDOWS * WINDOW, *(w + WINDOW for w in known)])
    return max(0, (end - start) // WINDOW)


def get_json(url):
    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - our gateway
        return json.loads(resp.read())


def warm_up(url, token, catalog, seed, say):
    last = get_json(f"{url}/v1/health").get("last_window") or {}
    now = utcnow()
    count = missing_windows(now, last)
    if count:
        events = generate("normal", catalog, minutes=count * 5, volume=50, seed=seed, end=now)
        while batch := list(itertools.islice(events, BATCH)):
            post_to_gateway(url, token, batch)
        say(f"Normal traffic of the last {count * 5} minutes sent, to compare with.", "dim")
    recent = last.get("demo") and \
        now - datetime.fromisoformat(last["demo"].rstrip("Z")) < timedelta(minutes=20)
    if count < BASELINE_MIN and not recent:
        say("Not enough history for an alert yet: let normal traffic run 15 minutes first.",
            "yellow")


@contextlib.contextmanager
def keyboard():
    """Yields key(timeout) → a pressed key or ''; only sleeps when there is no terminal."""
    if not sys.stdin.isatty():
        def no_key(timeout):
            time.sleep(timeout)
            return ""
        yield no_key
        return
    import termios
    import tty
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)

    def key(timeout):
        return os.read(fd, 1).decode(errors="ignore").lower() \
            if select.select([fd], [], [], timeout)[0] else ""
    try:
        tty.setcbreak(fd)
        yield key
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def run(args, send, say, key):
    rng, catalog = random.Random(args.seed), load_catalog()
    failing = False
    queue, order = [], itertools.count()  # (due, n, visitor, pending step)
    visitors = itertools.count(1)
    started = next_visitor = time.monotonic()
    next_summary = started + 15
    box, orders, failed = floor_window(utcnow()), 0, 0

    def rate():
        return args.fail if failing else NORMAL_FAILURE

    def plan(visitor, now):
        step = next(visitor["steps"], None)
        if step:
            heapq.heappush(queue, (now + step[0], next(order), visitor, step))

    while True:
        now = time.monotonic()
        if args.stop_after and now - started >= args.stop_after:
            return
        if args.fail_after is not None and now - started >= args.fail_after:
            args.fail_after, failing = None, True
            say(f"━━ Orders start to fail ({args.fail:.0%}) ━━", "red")
        if now >= next_visitor:
            next_visitor = now + args.every * rng.uniform(0.5, 1.5)
            plan({"n": next(visitors), "device": rng.choice(DEVICES),
                  "session": str(uuid.UUID(int=rng.getrandbits(128), version=4)),
                  "steps": journey(rng, catalog, rate)}, now)
        batch, lines = [], []
        while queue and queue[0][0] <= now:
            _due, _n, visitor, (_wait, text, color, event, fields) = heapq.heappop(queue)
            stamp = utcnow()
            item = envelope(rng, visitor["session"], visitor["device"], event, fields, stamp)
            if reason := envelope_errors(item):
                raise SystemExit(f"invalid envelope ({reason}): {item}")
            batch.append(item)
            lines.append((f"Visitor {visitor['n']:<4}{visitor['device']:<9}{text}", color))
            if floor_window(stamp) != box:
                box, orders, failed = floor_window(stamp), 0, 0
            orders += event == "checkout_started"
            failed += event == "checkout_error"
            plan(visitor, now)
        if batch:
            send(batch)  # printed only once the gateway has accepted it
            for text, color in lines:
                say(text, color)
        if now >= next_summary:
            next_summary = now + 15
            say(f"── this 5-minute box ({box:%H:%M} UTC): {orders} orders started, "
                f"{failed} failed ──", "bold")
        pressed = key(0.1)
        if pressed == "q":
            return
        if pressed == "f":
            failing = not failing
            say(f"━━ Orders start to fail ({args.fail:.0%}) ━━" if failing
                else "━━ Orders work again ━━", "red" if failing else "green")


def main(argv=None):
    p = argparse.ArgumentParser(prog="demo", description=__doc__.splitlines()[0])
    p.add_argument("--every", type=float, default=2, help="seconds between two new visitors")
    p.add_argument("--fail", type=float, default=0.5, help="share of failing orders after f")
    p.add_argument("--fail-after", type=float, help="start failing after S seconds, without f")
    p.add_argument("--stop-after", type=float, help="stop after S seconds")
    p.add_argument("--no-history", action="store_true")
    p.add_argument("--seed", type=int)
    args = p.parse_args(argv)
    if args.every <= 0 or not 0 <= args.fail <= 1:
        p.error("--every must be > 0 and --fail between 0 and 1")
    url = os.environ.get("GATEWAY_URL", "http://gateway:8000").rstrip("/")
    token = os.environ.get("VELA_BRIDGE_TOKEN", "")
    color_on = sys.stdout.isatty()

    def say(text, color="dim"):
        line = f"{datetime.now(UTC):%H:%M:%S}  {text}"
        print(f"\033[{COLORS[color]}m{line}\033[0m" if color_on else line, flush=True)

    say("Simulated visitors (demo data). Keys: f = orders fail / work again, q = quit", "bold")
    if not args.no_history:
        warm_up(url, token, load_catalog(), args.seed, say)
    with contextlib.suppress(KeyboardInterrupt), keyboard() as key:
        run(args, lambda batch: post_to_gateway(url, token, batch), say, key)
    say("Stopped.", "bold")
    return 0


if __name__ == "__main__":
    sys.exit(main())
