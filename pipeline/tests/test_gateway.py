"""Bridge contract of the gateway (tracking-contract.md, plan 0002 §4) with a fake Kafka."""
import json
import uuid

import pytest
from common.kafka_sink import SinkUnavailable, record_of
from fastapi.testclient import TestClient
from gateway.app.main import MAX_BODY_BYTES, create_app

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
    assert resp.status_code == 401 and not sink.batches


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
    assert client.get("/v1/health").json() == {"kafka": "up"}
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
