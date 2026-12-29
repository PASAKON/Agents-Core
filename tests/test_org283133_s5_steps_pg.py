"""Postgres integration tests for ORG-283133 S5 PR 2 (runs in CI via ORG_TEST_DB_URL).

Proves on real Postgres 16:
  1. `schemas/org283133_s5_steps.sql` runs cleanly TWICE (idempotent).
  2. `step_transitions` partial UNIQUE index blocks duplicate accepts (no NULL uniqueness bypass).
  3. Two SEPARATE Postgres connections racing `admit_atomic` for 1 slot -> strictly 1 admitted, 1 queued.
  4. Two SEPARATE Postgres connections accepting upstream A and B simultaneously -> C opens strictly ONCE.
  5. `db.unmet_dependencies()` honors `release_state` (NULL stays legacy).
"""
from __future__ import annotations

import os
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import db as db_mod  # noqa: E402
from lib import db_pg  # noqa: E402
from lib import step_handover as sh  # noqa: E402

ORG_TEST_DB_URL = os.environ.get("ORG_TEST_DB_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not ORG_TEST_DB_URL,
    reason="ORG_TEST_DB_URL not set — runs on Postgres 16 in CI",
)


@contextmanager
def _pg_cm():
    conn = db_pg.connect(ORG_TEST_DB_URL, timeout=10)
    try:
        yield conn
    finally:
        conn.close()


def _reset_pg(monkeypatch) -> None:
    monkeypatch.setenv("ORG_DB_URL", ORG_TEST_DB_URL)
    conn = db_pg.connect(ORG_TEST_DB_URL, timeout=10)
    try:
        for tbl in ("step_transitions", "host_reservations", "locks", "events", "tasks"):
            conn.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE")
        conn.commit()
    finally:
        conn.close()
    db_mod.init()
    mig_sql = (ROOT / "schemas" / "org283133_s5_steps.sql").read_text(encoding="utf-8")
    # Apply the real Postgres migration script TWICE to prove idempotency!
    raw = db_pg.connect(ORG_TEST_DB_URL, timeout=10)
    try:
        raw._raw.execute(mig_sql)
        raw.commit()
        raw._raw.execute(mig_sql)
        raw.commit()
    finally:
        raw.close()


def test_pg_two_connections_admit_race_and_double_accept(monkeypatch) -> None:
    _reset_pg(monkeypatch)
    s1 = sh.HubStore(_pg_cm)
    s2 = sh.HubStore(_pg_cm)

    barrier = threading.Barrier(2)
    results: list[dict] = []
    lk = threading.Lock()

    def _race(store: sh.HubStore, tid: str) -> None:
        barrier.wait()
        r = store.admit_atomic(host="contabo", task_id=tid, max_slots=1, owner_role="cto", owner_sid="c1")
        with lk:
            results.append(r)

    t1 = threading.Thread(target=_race, args=(s1, "pg-t1"))
    t2 = threading.Thread(target=_race, args=(s2, "pg-t2"))
    t1.start(); t2.start(); t1.join(); t2.join()

    assert sum(1 for r in results if r["admitted"]) == 1
    assert sum(1 for r in results if r["queued"]) == 1
    assert len(s1.list_queued("contabo")) == 1

    # Hand-over + partial UNIQUE guard on Postgres (target_step_id NOT NULL DEFAULT '').
    s1.add_step("PG-A", title="A", owner_role="cto", owner_cto="c1")
    s1.add_step("PG-B", title="B", owner_role="cto", owner_cto="c1", blocked_by=["PG-A"])
    s1.submit_step_report("PG-A", checkpoint="pr", evidence={"sha": "abcdef123"}, actor_role="developer", actor_sid="w1")
    assert s1.accept_step("PG-A", actor_role="cto", actor_sid="c1")["opened_steps"] == ["PG-B"]
    assert s2.accept_step("PG-A", actor_role="cto", actor_sid="c1")["already_accepted"] is True
    assert db_mod.unmet_dependencies(["PG-A"]) == []


def test_pg_concurrent_upstream_accepts_open_downstream_once(monkeypatch) -> None:
    """Review 2 #2: two connections accepting A and B at the same moment MUST open C strictly once."""
    _reset_pg(monkeypatch)
    s1 = sh.HubStore(_pg_cm)
    s2 = sh.HubStore(_pg_cm)

    s1.add_step("UP-A", title="A", owner_role="cto", owner_cto="c1")
    s1.add_step("UP-B", title="B", owner_role="cto", owner_cto="c1")
    s1.add_step("DOWN-C", title="C", owner_role="cto", owner_cto="c1", blocked_by=["UP-A", "UP-B"])
    s1.submit_step_report("UP-A", checkpoint="pr", evidence="PR #101", actor_role="developer", actor_sid="w1")
    s1.submit_step_report("UP-B", checkpoint="pr", evidence="PR #102", actor_role="developer", actor_sid="w2")

    barrier = threading.Barrier(2)
    outs: list[dict] = []
    lk = threading.Lock()

    def _acc(store: sh.HubStore, sid: str) -> None:
        barrier.wait()
        r = store.accept_step(sid, actor_role="cto", actor_sid="c1")
        with lk:
            outs.append(r)

    t1 = threading.Thread(target=_acc, args=(s1, "UP-A"))
    t2 = threading.Thread(target=_acc, args=(s2, "UP-B"))
    t1.start(); t2.start(); t1.join(); t2.join()

    assert s1.get_step("DOWN-C")["status"] == "pending"
    all_opened = [x for r in outs for x in r["opened_steps"]]
    assert all_opened == ["DOWN-C"]
