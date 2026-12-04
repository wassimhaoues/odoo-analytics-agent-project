"""Synthetic traffic into Kafka (plan 0002 §7). Run it through scripts/pipeline.sh gen.

    python -m generator <scenario> [--minutes 120] [--volume 20] [--sku VT-LAP-001]
                        [--seed 1] [--total N] [--rate EVENTS_PER_S] [--via-bridge] [--stdout]

Scenarios: normal, checkout_error_spike, demand_spike, zero_result_search, benchmark
(normal traffic, default 1 day at volume 100: about 150 000 events; cap with --total).
Default: produce straight to Kafka (KAFKA_BOOTSTRAP). --via-bridge: POST to the gateway like
Odoo does (GATEWAY_URL, VELA_BRIDGE_TOKEN). --stdout: print JSON lines, send nothing.
Every event is validated with common/schema.py before it leaves.
"""
import argparse
import itertools
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from common.schema import envelope_errors

from .traffic import SCENARIOS, generate

BATCH = 500


def load_catalog():
    data = json.loads(Path(__file__).with_name("catalog.json").read_text())
    return [(p["sku"], p["path"]) for p in data["products"]]


def post_to_gateway(url, token, batch, tries=6):
    body = json.dumps({"events": batch}).encode()
    for attempt in range(tries):
        req = urllib.request.Request(f"{url}/v1/events", data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - our gateway
                results = json.loads(resp.read())["results"]
            rejected = [r for r in results if r["status"] == "rejected"]
            if rejected:
                raise SystemExit(f"gateway rejected {len(rejected)} event(s): {rejected[0]}")
            return
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == tries - 1:
                raise SystemExit(f"gateway answered {exc.code}: {exc.read()[:200]!r}") from exc
        except urllib.error.URLError as exc:
            if attempt == tries - 1:
                raise SystemExit(f"gateway unreachable: {exc.reason}") from exc
        time.sleep(2 ** attempt)


def main(argv=None):
    p = argparse.ArgumentParser(prog="generator", description=__doc__.splitlines()[0])
    p.add_argument("scenario", choices=SCENARIOS)
    p.add_argument("--minutes", type=int)
    p.add_argument("--volume", type=int, help="visits per 5-minute window")
    p.add_argument("--sku")
    p.add_argument("--seed", type=int)
    p.add_argument("--total", type=int, help="stop after N events")
    p.add_argument("--rate", type=float, default=0, help="events per second (0 = no limit)")
    p.add_argument("--via-bridge", action="store_true")
    p.add_argument("--stdout", action="store_true")
    args = p.parse_args(argv)
    bench = args.scenario == "benchmark"
    events = generate("normal" if bench else args.scenario, load_catalog(),
                      minutes=args.minutes or (1440 if bench else 120),
                      volume=args.volume or (100 if bench else 20), sku=args.sku, seed=args.seed)
    if args.total:
        events = itertools.islice(events, args.total)

    if args.stdout:
        send = None
    elif args.via_bridge:
        url = os.environ.get("GATEWAY_URL", "http://gateway:8000").rstrip("/")
        token = os.environ.get("VELA_BRIDGE_TOKEN", "")
        def send(batch):
            post_to_gateway(url, token, batch)
    else:
        from common.kafka_sink import KafkaSink
        send = KafkaSink().send

    sent, started = 0, time.monotonic()
    batch = []
    for envelope in events:
        reason = envelope_errors(envelope)
        if reason:  # a generator bug, never send it
            raise SystemExit(f"generated an invalid envelope ({reason}): {envelope}")
        if send is None:
            print(json.dumps(envelope))
            continue
        batch.append(envelope)
        if len(batch) == BATCH:
            send(batch)
            sent += len(batch)
            batch = []
            if args.rate:
                time.sleep(max(0.0, sent / args.rate - (time.monotonic() - started)))
    if batch and send is not None:
        send(batch)
        sent += len(batch)
    if send is not None:
        took = time.monotonic() - started
        print(f"{sent} events sent in {took:.1f} s ({sent / max(took, 1e-9):.0f}/s)",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
