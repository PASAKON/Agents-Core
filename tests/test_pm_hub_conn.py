"""The PM registry must work through lib.db_pg.Connection (the real hub wrapper), not only through sqlite."""
from datetime import datetime, timezone

from lib import db_pg, pm_registry
from tools import pm_watch


class RawCursor:
    description = [("id",), ("cadence_min",), ("last_heartbeat_note",)]

    def __init__(self, log):
        self.log = log

    def execute(self, sql, params=None):
        assert "%%s" not in sql
        assert sql.count("%s") == len(params or ())
        self.log.append((sql, params))

    def fetchone(self):
        return (1, 90, "ok")

    def fetchall(self):
        return [(1, 90, "ok")]


class RawConn:
    def __init__(self):
        self.log = []

    def cursor(self):
        return RawCursor(self.log)

    def commit(self):
        self.log.append(("COMMIT", None))


def test_hub_conn_returns_mappings_and_keeps_placeholders():
    raw = RawConn()
    conn = pm_registry._HubConn(db_pg.Connection(raw))
    cur = conn.cursor()
    cur.execute("SELECT * FROM t WHERE a LIKE %s AND b = %s", ("x%", 2))
    assert cur.fetchone() == {"id": 1, "cadence_min": 90, "last_heartbeat_note": "ok"}
    assert cur.fetchall()[0]["cadence_min"] == 90
    assert raw.log[0][1] == ("x%", 2)


def test_watch_state_and_orders_read_through_the_hub_wrapper(monkeypatch):
    from contextlib import contextmanager

    from lib import db

    @contextmanager
    def fake_get_conn(**_kw):
        yield db_pg.Connection(RawConn())

    monkeypatch.setattr(db, "get_conn", fake_get_conn)
    reg = pm_registry.PostgresPMRegistry()
    assert pm_watch.read_watch_state(reg)["cadence_min"] == 90
    state = pm_watch.write_watch_state(reg, cadence_min=30, now=datetime(2026, 12, 27, tzinfo=timezone.utc))
    assert state["last_heartbeat_note"] == "ok"
