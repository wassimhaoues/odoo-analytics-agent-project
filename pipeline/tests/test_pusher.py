"""Pusher analytics-db → Odoo (plan 0002 §4.1, §12 "Gateway"): change_seq cursor, no move on
failure, heartbeat-only pushes, catch-up, backoff, 401 stops, status in /v1/health."""
import asyncio

import pytest
from fastapi.testclient import TestClient
from gateway.app.main import build_pusher, create_app
from gateway.app.pusher import BACKOFF_S, PAGE, Pusher, PushError, Unauthorized
from test_gateway import TOKEN, FakeSink

HEARTBEAT = {"at": "2026-12-09T10:00:00Z", "last_window": {"demo": "2026-12-09T09:55:00Z"}}


class FakeDb:
    def __init__(self, metrics=0, alerts=0):
        self.tables = {"metric": [{"metric_key": "events.page_view", "change_seq": i}
                                  for i in range(1, metrics + 1)],
                       "alert": [{"alert_type": "demand_spike", "change_seq": 1000 + i}
                                 for i in range(1, alerts + 1)]}
        self.cur = {"metric": 0, "alert": 0}

    def cursors(self):
        return dict(self.cur)

    def rows(self, table, after, limit=PAGE):
        return [r for r in self.tables[table] if r["change_seq"] > after][:limit]

    def heartbeat(self):
        return dict(HEARTBEAT)

    def behind(self, cursors):
        return sum(len(self.rows(t, cursors[t], 10**9)) for t in self.tables)

    def advance(self, moves):
        for table, seq in moves.items():
            self.cur[table] = max(self.cur[table], seq)


class FakeOdoo:
    def __init__(self, fail=None):
        self.bodies, self.fail = [], fail

    def __call__(self, body):
        if self.fail:
            raise self.fail
        self.bodies.append(body)
        return {"metrics": {"created": len(body["metrics"])}}


def test_cursor_moves_only_after_odoo_accepted():
    db, odoo = FakeDb(metrics=3, alerts=1), FakeOdoo(fail=PushError("Odoo down"))
    pusher = Pusher(db, odoo)
    with pytest.raises(PushError):
        pusher.push_once()
    assert db.cur == {"metric": 0, "alert": 0}  # nothing lost: everything is resent later
    odoo.fail = None
    assert pusher.push_once() is False
    assert db.cur == {"metric": 3, "alert": 1001}
    assert [r["change_seq"] for r in odoo.bodies[0]["metrics"]] == [1, 2, 3]
    assert pusher.status["state"] == "ok"
    assert pusher.status["rows_behind"] == 0


def test_heartbeat_sent_without_rows():  # P17: an idle store stays fresh in Odoo
    db, odoo = FakeDb(), FakeOdoo()
    Pusher(db, odoo).push_once()
    body = odoo.bodies[0]
    assert (body["metrics"], body["alerts"]) == ([], [])
    assert body["heartbeat"]["at"] == HEARTBEAT["at"]
    assert body["heartbeat"]["last_window"] == HEARTBEAT["last_window"]


def test_full_page_asks_for_the_next_one_at_once():
    db, odoo = FakeDb(metrics=PAGE + 20), FakeOdoo()
    pusher = Pusher(db, odoo)
    assert pusher.push_once() is True  # catch-up: no 30 s wait
    assert pusher.status["rows_behind"] == 20
    assert pusher.push_once() is False
    assert db.cur["metric"] == PAGE + 20
    assert [len(b["metrics"]) for b in odoo.bodies] == [PAGE, 20]


def run_loop(pusher, ticks):
    """Run Pusher.run with a fake sleep that records waits and stops after `ticks` sleeps."""
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) >= ticks:
            raise asyncio.CancelledError

    async def main():
        try:
            await pusher.run(sleep=sleep)
        except asyncio.CancelledError:
            pass
    asyncio.run(main())
    return waits


def test_backoff_then_recovery():
    db, odoo = FakeDb(metrics=1), FakeOdoo(fail=PushError("Odoo answered 502"))
    pusher = Pusher(db, odoo)
    waits = run_loop(pusher, ticks=8)
    assert waits == list(BACKOFF_S) + [BACKOFF_S[-1]] * 2  # 30 s … 10 min, then stays at 10
    assert pusher.status["state"] == "retrying"
    assert "502" in pusher.status["last_error"]
    assert pusher.status["rows_behind"] == 1  # visible while Odoo is down
    assert db.cur["metric"] == 0
    odoo.fail = None
    assert run_loop(pusher, ticks=1) == [30]
    assert (pusher.status["state"], db.cur["metric"]) == ("ok", 1)


def test_unauthorized_stops_the_pusher():
    pusher = Pusher(FakeDb(metrics=1), FakeOdoo(fail=Unauthorized("Odoo answered 401")))
    assert run_loop(pusher, ticks=5) == []  # returned at once, no retry loop
    assert pusher.status["state"] == "unauthorized"


def test_status_in_health():
    pusher = Pusher(FakeDb(), FakeOdoo())
    pusher.push_once()
    health = TestClient(create_app(FakeSink(), TOKEN, pusher=pusher)).get("/v1/health").json()
    assert health["odoo_push"]["state"] == "ok"
    assert TestClient(create_app(FakeSink(), TOKEN)).get("/v1/health").json()["odoo_push"] is None


def test_pusher_needs_url_token_and_db():
    env = {"ODOO_URL": "http://odoo:8069", "VELA_PIPELINE_TOKEN": "x" * 32,
           "PUSHER_DB_URL": "postgresql://gateway_pusher:pw@analytics-db/analytics",
           "VELA_PUSH": ""}
    assert build_pusher(env) is not None
    for key, value in (("VELA_PIPELINE_TOKEN", "change-me"), ("ODOO_URL", ""),
                       ("PUSHER_DB_URL", "postgresql://gateway_pusher:@analytics-db/analytics"),
                       ("VELA_PUSH", "0")):
        assert build_pusher({**env, key: value}) is None, key


def test_pusher_stops_even_when_the_gateway_fails():
    stopped = []

    class Pusher:
        async def run(self):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.append(True)

    async def crash():
        app = create_app(FakeSink(), TOKEN, pusher=Pusher())
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        await asyncio.sleep(0)
        await lifespan.__aexit__(RuntimeError, RuntimeError("crash"), None)
        await asyncio.sleep(0)
        assert stopped == [True]

    asyncio.run(crash())
