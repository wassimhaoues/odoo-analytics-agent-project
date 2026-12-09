"""Windows query and alert rules in Spark (plan 0002 §5, §12): rule parity with Odoo (P13),
deduplication within the watermark, late events, dirty dates.

parity/events.jsonl (in the addon: Odoo's tests read it too) is replayed in two micro-batches
through the real streaming query; the metric and alert rows must equal parity/expected.json,
which Odoo's _compute_range must produce as well (vela_analytics tests/test_parity.py).
"""
import json
import uuid
from datetime import datetime

import pytest
from conftest import REPO

pytest.importorskip("pyspark")

from spark.serving import MemoryStore  # noqa: E402
from spark.stream import ENVELOPE, start  # noqa: E402

PARITY = REPO / "addons/vela_analytics/tests/parity"


def normalized(store):
    """Store content in the shape of expected.json (sorted, rounded)."""
    def ts(dt):
        return dt.strftime("%Y-%m-%dT%H:%M:%S")
    metrics = sorted([ts(r["window_start"]), r["dataset"], r["metric_key"], r["segment"],
                      round(r["numerator"], 4), round(r["denominator"], 4)]
                     for r in store.metrics.values())
    alerts = sorted(({"window_start": ts(a["window_start"]), "dataset": a["dataset"],
                      "alert_type": a["alert_type"], "segment": a["segment"],
                      "severity": a["severity"], "measured": round(a["measured"], 4),
                      "baseline": round(a["baseline"], 4), "threshold": round(a["threshold"], 4),
                      "sample_size": a["sample_size"]} for a in store.alerts.values()),
                    key=lambda a: (a["window_start"], a["dataset"], a["alert_type"], a["segment"]))
    return {"metrics": metrics, "alerts": alerts}


def run_batches(spark, tmp_path, batches):
    """Each list of envelopes = one micro-batch through classify → clean → windows/dates."""
    src = tmp_path / "in"
    src.mkdir()
    store = MemoryStore()
    for i, envelopes in enumerate(batches):
        (src / f"{i}.txt").write_text("\n".join(json.dumps(e) for e in envelopes) + "\n")
        source = (spark.readStream.text(str(src))
                  .selectExpr("CAST(value AS BINARY) AS value", "0 AS partition",
                              "CAST(0 AS BIGINT) AS offset", "current_timestamp() AS timestamp"))
        for q in start(source, f"file://{tmp_path}/out", store, {"availableNow": True}):
            q.awaitTermination()
    return store


def parity_batches():
    lines = [json.loads(x) for x in (PARITY / "events.jsonl").read_text().splitlines() if x]
    return [[x["envelope"] for x in lines if x["batch"] == b] for b in (1, 2)]


def test_rule_parity_with_odoo(spark, tmp_path):
    store = run_batches(spark, tmp_path, parity_batches())
    expected = json.loads((PARITY / "expected.json").read_text())
    got = normalized(store)
    assert got["alerts"] == expected["alerts"]
    assert got["metrics"] == expected["metrics"]


def test_events_past_the_watermark_are_not_counted(spark, tmp_path):
    template = parity_batches()[0][-1]  # a valid page_view
    a, late = str(uuid.uuid4()), str(uuid.uuid4())

    def ev(ts, event_id):
        return {**template, "event_id": event_id, "ts": ts}
    store = run_batches(spark, tmp_path, [
        [ev("2025-03-01T10:31:00.000Z", a)],
        [ev("2025-03-01T10:05:00.000Z", late), ev("2025-03-01T10:31:00.000Z", a)],
    ])
    counts = {(r["window_start"].minute, r["metric_key"], r["segment"]): r["numerator"]
              for r in store.metrics.values()}
    assert counts == {(30, "events.page_view", "all"): 1.0,
                      (30, "events.page_view", "device:mobile"): 1.0,
                      (30, "events.page_view", "source:instagram"): 1.0}  # 26 min late: dropped; replay: once
    assert store.dirty == {datetime(2025, 3, 1).date()}  # still in clean/ for the daily job


def test_envelope_schema_has_contract_fields():
    names = set(ENVELOPE.fieldNames())
    assert {"event_id", "event", "ts", "device", "source", "product", "is_synthetic"} <= names
