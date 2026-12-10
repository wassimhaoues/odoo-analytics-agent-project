"""Bridge contract of the gateway (tracking-contract.md, plan 0002 §4) with a fake Kafka."""
import json
import uuid

import pytest
from common.kafka_sink import SinkUnavailable, record_of
from fastapi.testclient import TestClient
from gateway.app.main import MAX_BODY_BYTES, create_app, lag_of
from gateway.app.serving import Unavailable

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeSink:
    def __init__(self):
        self.batches, self.down, self.is_ready = [], False, True

    def send(self, envelopes):
        if self.down:
            raise SinkUnavailable("simulated")
        self.batches.append(list(envelopes))

    def ready(self):
        return self.is_ready

    def end_offsets(self):
        return {0: (0, 120), 1: (50, 80), 2: (0, 0)}


def envelope(**extra):
    return {"v": 1, "event_id": str(uuid.uuid4()), "event": "page_view",
            "ts": "2026-11-15T10:00:00.000Z", "session": str(uuid.uuid4()), "website_id": 1,
            "is_synthetic": False, "origin": "browser", "page": "/", **extra}


@pytest.fixture
def sink():
    return FakeSink()


@pytest.fixture
def client(sink):
    return TestClient(create_app(sink, TOKEN))


def test_refuses_to_start_without_token(sink):
    for token in ("", "change-me"):
        with pytest.raises(RuntimeError):
            create_app(sink, token)


def test_accepts_valid_and_rejects_invalid_per_event(client, sink):
    good, bad = envelope(), envelope(v=2)
    resp = client.post("/v1/events", json={"events": [good, bad]}, headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["results"] == [
        {"event_id": good["event_id"], "status": "accepted"},
        {"event_id": bad["event_id"], "status": "rejected", "error": "unsupported_version"},
    ]
    assert sink.batches == [[good]]  # unchanged: no field added, dropped or renamed


def test_never_answers_duplicate(client, sink):
    event = envelope()
    for _i in range(2):
        resp = client.post("/v1/events", json={"events": [event]}, headers=AUTH)
        assert resp.json()["results"][0]["status"] == "accepted"
    assert len(sink.batches) == 2  # stateless: Spark deduplicates


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"},
                                     {"Authorization": TOKEN}])
def test_bad_token_401(client, sink, headers):
    resp = client.post("/v1/events", json={"events": [envelope()]}, headers=headers)
    assert resp.status_code == 401
    assert not sink.batches


@pytest.mark.parametrize("body", [b"not json", b"{}", b'{"events": []}', b'{"events": {}}',
                                  json.dumps({"events": [envelope()] * 501}).encode()])
def test_bad_body_400(client, body):
    resp = client.post("/v1/events", content=body, headers=AUTH)
    assert resp.status_code == 400


def test_body_over_1mb_413(client, sink):
    body = json.dumps({"events": [envelope(page="/" + "a" * 500)] * 3000}).encode()
    assert len(body) > MAX_BODY_BYTES
    assert client.post("/v1/events", content=body, headers=AUTH).status_code == 413
    assert not sink.batches


def test_kafka_down_503_so_odoo_retries(client, sink):
    sink.down = True
    resp = client.post("/v1/events", json={"events": [envelope()]}, headers=AUTH)
    assert resp.status_code == 503


def test_all_rejected_batch_does_not_touch_kafka(client, sink):
    sink.down = True
    resp = client.post("/v1/events", json={"events": [envelope(event="nope")]}, headers=AUTH)
    assert resp.status_code == 200 and resp.json()["results"][0]["status"] == "rejected"


def test_health(client, sink):
    body = client.get("/v1/health").json()
    assert body["kafka"] == "up"
    assert body["analytics_db"] == "absent"
    assert body["lag"] is None
    sink.is_ready = False
    assert client.get("/v1/health").status_code == 503


def test_record_key_is_session_else_event_id():
    with_session = envelope()
    key, value, headers = record_of(with_session)
    assert key == with_session["session"].encode()
    assert json.loads(value) == with_session
    assert headers == [("event_id", with_session["event_id"].encode())]
    order = envelope(event="order_confirmed", origin="server")
    del order["session"]
    assert record_of(order)[0] == order["event_id"].encode()


# ---- snapshot API, health, viewer (phase C) --------------------------------------------

SNAP = "s" * 32
SNAP_AUTH = {"Authorization": f"Bearer {SNAP}"}


class FakeReader:
    def __init__(self):
        self.down, self.calls = False, []
        self.rows = [{"metric_key": "events.page_view", "dataset": "real", "change_seq": n}
                     for n in range(1, 6)]
        self.queries = {"windows": {"kind": "progress", "age_s": 12,
                                    "offsets": {"0": 100, "1": 10}},
                        "ingest_clean": {"kind": "idle", "age_s": 4, "offsets": None}}

    def _check(self):
        if self.down:
            raise Unavailable("OperationalError")

    def page(self, view, cols, after, limit, dataset, key):
        self._check()
        self.calls.append((view, after, limit, dataset, key))
        return [r for r in self.rows if r["change_seq"] > after][:limit]

    def health(self):
        self._check()
        return {"queries": self.queries, "last_window": {"real": "2026-12-08T10:00:00Z"},
                "quarantine": {"rows": 2, "since": "2026-12-08T09:00:00Z"}}

    def viewer(self, dataset):
        self._check()
        return {"metrics": [{"window_start": "2026-12-08T10:00:00Z"}], "products": [],
                "alerts": []}


@pytest.fixture
def reader():
    return FakeReader()


@pytest.fixture
def full(sink, reader):
    return TestClient(create_app(sink, TOKEN, reader=reader, snapshot_token=SNAP))


def test_snapshot_needs_its_own_token(full):
    assert full.get("/v1/snapshot/metrics").status_code == 401
    assert full.get("/v1/snapshot/metrics", headers=AUTH).status_code == 401  # bridge token
    assert full.get("/v1/snapshot/metrics", headers=SNAP_AUTH).status_code == 200


def test_snapshot_pages_by_change_seq(full, reader):
    first = full.get("/v1/snapshot/metrics?limit=2&dataset=real", headers=SNAP_AUTH).json()
    assert [r["change_seq"] for r in first["rows"]] == [1, 2]
    assert first["next_after"] == 2
    assert first["more"] is True
    last = full.get("/v1/snapshot/metrics?after=4&limit=2", headers=SNAP_AUTH).json()
    assert [r["change_seq"] for r in last["rows"]] == [5]
    assert last["more"] is False
    empty = full.get("/v1/snapshot/alerts?after=9", headers=SNAP_AUTH).json()
    assert empty == {"rows": [], "next_after": 9, "more": False}  # cursor stays put
    assert reader.calls[0] == ("v_metric", 0, 2, "real", None)
    assert reader.calls[-1][0] == "v_alert"


@pytest.mark.parametrize("query", ["dataset=other", "limit=0", "limit=1001", "after=-1"])
def test_snapshot_validates_parameters(full, query):
    assert full.get(f"/v1/snapshot/metrics?{query}", headers=SNAP_AUTH).status_code == 422


def test_snapshot_503_without_db_or_token(sink, reader):
    reader.down = True
    down = TestClient(create_app(sink, TOKEN, reader=reader, snapshot_token=SNAP))
    assert down.get("/v1/snapshot/metrics", headers=SNAP_AUTH).status_code == 503
    for app in (create_app(sink, TOKEN, reader=FakeReader(), snapshot_token="change-me"),
                create_app(sink, TOKEN)):
        assert TestClient(app).get("/v1/snapshot/alerts", headers=SNAP_AUTH).status_code == 503


def test_health_heartbeat_lag_and_stale(full, reader):
    body = full.get("/v1/health").json()
    assert body["analytics_db"] == "up"
    assert body["stale"] is False
    assert body["heartbeat_age_s"] == 4
    assert body["lag"] == 20 + 30 + 0  # p1: processed 10 < earliest 50 → from 50
    assert body["quarantine"]["rows"] == 2
    for q in reader.queries.values():
        q["age_s"] = 600
    assert full.get("/v1/health").json()["stale"] is True
    reader.down = True
    body = full.get("/v1/health").json()
    assert body["analytics_db"] == "down"
    assert body["lag"] is None


def test_lag_of():
    ends = {0: (0, 10), 1: (5, 9)}
    assert lag_of(ends, {"0": 4}) == 6 + 4  # partition 1 unseen: from its earliest offset
    assert lag_of(ends, {"0": 10, "1": 9}) == 0
    assert lag_of(None, {"0": 1}) is None
    assert lag_of(ends, None) is None


def test_viewer_page_and_data(full, reader):
    page = full.get("/")
    assert page.status_code == 200
    assert "Vela pipeline" in page.text
    data = full.get("/viewer/data?dataset=demo").json()
    assert data["dataset"] == "demo"
    assert data["metrics"]
    assert data["health"]["kafka"] == "up"
    reader.down = True
    assert full.get("/viewer/data").json()["metrics"] == []
    assert full.get("/viewer/data?dataset=x").status_code == 422
