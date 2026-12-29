"""ORG-283133 S5 PR 2 (Review 1) tests covering ALL 12 points + CTO's 19 probe cases.

Zero live DB, zero network, $0. Postgres parity tests live in `test_org283133_s5_steps_pg.py`.
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from lib import db, step_handover as sh

ROOT = Path(__file__).resolve().parent.parent


def test_migration_sql_has_nullable_release_state_and_notnull_target_step_id() -> None:
    sql = (ROOT / "schemas" / "org283133_s5_steps.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS release_state TEXT;" in sql
    assert "release_state TEXT NOT NULL DEFAULT" not in sql
    assert "target_step_id  TEXT NOT NULL DEFAULT ''" in sql
    assert "evidence_json   TEXT" in sql
    assert "CREATE UNIQUE INDEX IF NOT EXISTS idx_step_transitions_once" in sql
    assert "WHERE transition_kind IN ('accept', 'open_downstream')" in sql
    assert "CREATE TABLE IF NOT EXISTS host_reservations" in sql


def test_evidence_gate_rejects_all_probe_fakes_and_accepts_checkable_proof(tmp_path: Path) -> None:
    for bad in (
        "", "   ", "exit 0", "exit 0, done", "all done, exit 0", "rc=0 passed",
        "it works", "ok", "done", "passed",
        {"exit_code": 0}, {"ok": True}, {"status": "done"},
        {"file": "none"}, {"sha": "null"}, {"tests": "exit 0 ok"},
        {"tests": "0 passed"}, {"summary": "finished"},
    ):
        with pytest.raises(sh.HandoverRefused):
            sh.validate_completion_evidence(bad)

    real_file = tmp_path / "artifact.txt"
    real_file.write_text("ok", encoding="utf-8")
    for good in (
        {"sha": "abcdef123"},
        {"pr": "#1328"},
        {"pr_url": "https://github.com/PASAKON/Agents-Core/pull/1328"},
        {"md5": "0" * 32},
        {"drive_id": "1AbCdEfGhIjKlMnOp"},
        {"file": str(real_file)},
        {"tests": "6 passed"},
        {"tests": 6},
        "PR #1328 6 passed",
    ):
        assert sh.validate_completion_evidence(good)


def test_strict_state_machine_blocks_all_out_of_order_probe_cases(tmp_path: Path) -> None:
    db_file = tmp_path / "hub.db"
    ev = {"sha": "abcdef123"}

    s = sh.SqliteHubStore(db_file)
    s.add_step("A", title="a", owner_role="cto", owner_cto="c1")
    s.add_step("B", title="b", owner_role="cto", owner_cto="c1", blocked_by=["A"])
    s.add_step("C", title="c", owner_role="cto", owner_cto="c1", blocked_by=["B"])

    # Probe: report on blocked B -> REFUSED.
    with pytest.raises(sh.HandoverRefused, match="blocked by unaccepted"):
        s.submit_step_report("B", checkpoint="x", evidence=ev, actor_role="developer", actor_sid="w1")

    # Probe: accept B while A not accepted -> REFUSED.
    with pytest.raises(sh.HandoverRefused, match="cannot be accepted"):
        s.accept_step("B", actor_role="cto", actor_sid="c1")

    # Probe: accept A with NO worker report -> REFUSED.
    with pytest.raises(sh.HandoverRefused, match="must be reported first"):
        s.accept_step("A", actor_role="cto", actor_sid="c1", evidence=ev)

    # Report -> return -> clears evidence; accept right after return on old evidence -> REFUSED.
    s.submit_step_report("A", checkpoint="x", evidence=ev, actor_role="developer", actor_sid="w1")
    ret = s.return_step("A", actor_role="cto", actor_sid="c1", reason="fix edge case")
    assert ret["release_state"] == "returned" and ret["completion_evidence"] is None
    with pytest.raises(sh.HandoverRefused, match="must be reported first"):
        s.accept_step("A", actor_role="cto", actor_sid="c1")

    # Re-report -> kill session -> new session reads hub & accepts twice (opens B strictly ONCE).
    s.submit_step_report("A", checkpoint="x2", evidence=ev, actor_role="developer", actor_sid="w1")
    s.close()

    s2 = sh.SqliteHubStore(db_file)
    assert s2.resume_from_hub()["awaiting_accept"] == ["A"]
    assert s2.accept_step("A", actor_role="cto", actor_sid="c1") == {"step_id": "A", "already_accepted": False, "opened_steps": ["B"]}
    assert s2.accept_step("A", actor_role="cto", actor_sid="c1") == {"step_id": "A", "already_accepted": True, "opened_steps": []}
    assert s2.get_step("B")["status"] == "pending"

    # Probe: late worker report on accepted A -> REFUSED (does NOT revert B!).
    with pytest.raises(sh.HandoverRefused, match="already accepted"):
        s2.submit_step_report("A", checkpoint="y", evidence=ev, actor_role="developer", actor_sid="w1")

    # Probe: return accepted A -> REFUSED naming downstream B!
    with pytest.raises(sh.HandoverRefused, match="B"):
        s2.return_step("A", actor_role="cto", actor_sid="c1", reason="too late")
    assert s2.get_step("B")["status"] == "pending"
    s2.close()


def test_fail_closed_auth_pm_refusal_and_same_lane_restart() -> None:
    ev = {"sha": "abcdef123"}
    s = sh.SqliteHubStore(":memory:")

    # Probe: PH step without sponsor_lane -> CMO MUST be refused fail-closed!
    s.add_step("P", title="p", owner_role="project_head", owner_cto="ph1")
    s.submit_step_report("P", checkpoint="x", evidence=ev, actor_role="developer", actor_sid="w1")
    with pytest.raises(sh.HandoverRefused, match="no sponsor_lane"):
        s.accept_step("P", actor_role="cmo", actor_sid="m1")

    # Report by unknown role 'nobody' or PM -> REFUSED!
    s.add_step("A", title="a", owner_role="cto", owner_cto="c1")
    with pytest.raises(sh.HandoverRefused, match="disallowed reporter"):
        s.submit_step_report("A", checkpoint="x", evidence=ev, actor_role="nobody", actor_sid="x1")
    with pytest.raises(sh.HandoverRefused, match="project_manager"):
        s.submit_step_report("A", checkpoint="x", evidence=ev, actor_role="project_manager", actor_sid="pm1")

    # Point 12: another session of the SAME C-level lane IS accepted after a restart!
    s.submit_step_report("A", checkpoint="x", evidence=ev, actor_role="developer", actor_sid="w1")
    res = s.accept_step("A", actor_role="cto", actor_sid="OTHER_RESTARTED")
    assert res["already_accepted"] is False
    s.close()


def test_verify_delegation_owner_blocks_forged_sponsor_lane() -> None:
    # Probe: verified CTO trying to write sponsor_lane=cfo -> REFUSED!
    with pytest.raises(sh.HandoverRefused, match="sponsor_lane"):
        sh.verify_delegation_owner(
            owner_role="cto", owner_sid="c1", sponsor_lane="cfo", scope="CtoTools",
            verified_caller_role="cto", verified_caller_sid="c1",
        )
    # Matching lane succeeds; intermediary grants zero authority.
    rec = sh.verify_delegation_owner(
        owner_role="cto", owner_sid="c1", sponsor_lane="cto", scope="CtoTools",
        verified_caller_role="cto", verified_caller_sid="c1",
        intermediary="coo-4da7cfa6",
    )
    assert rec["sponsor_lane"] == "cto" and rec["intermediary_grants_authority"] is False


def test_unmet_dependencies_respects_release_state_and_keeps_legacy_rows(monkeypatch) -> None:
    rows = {
        "old-done": {"id": "old-done", "status": "done", "release_state": None},
        "s5-done-unacc": {"id": "s5-done-unacc", "status": "done", "release_state": "pending_accept"},
        "s5-done-acc": {"id": "s5-done-acc", "status": "done", "release_state": "accepted"},
    }
    monkeypatch.setattr(db, "get_task", lambda tid: rows.get(tid))
    assert db.unmet_dependencies(["old-done", "s5-done-acc"]) == []
    unmet = db.unmet_dependencies(["s5-done-unacc"])
    assert len(unmet) == 1 and "release=pending_accept" in unmet[0]["status"]


def test_resume_filter_persisted_queue_and_dead_reservation_reap(tmp_path: Path) -> None:
    db_file = tmp_path / "q.db"
    s = sh.SqliteHubStore(db_file)
    s.add_step("X1", title="x", owner_role="cto", owner_cto="c1", provenance={"scope": "CtoTools", "ceo_order": "O1"})
    s.add_step("Y1", title="y", owner_role="cmo", owner_cto="m1", provenance={"scope": "BL", "ceo_order": "O2"})
    assert s.resume_from_hub(scope="CtoTools")["ready_to_run"] == ["X1"]

    # Race for 1 slot -> 1 reserved, 1 persisted queued!
    barrier = threading.Barrier(2)
    out = []
    lk = threading.Lock()
    def _race(tid):
        barrier.wait()
        r = s.admit_atomic(host="contabo", task_id=tid, max_slots=1, owner_role="cto", owner_sid="c1", pid=999999)
        with lk:
            out.append(r)
    t1 = threading.Thread(target=_race, args=("r1",))
    t2 = threading.Thread(target=_race, args=("r2",))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert sum(1 for r in out if r["admitted"]) == 1
    queued = s.list_queued("contabo")
    assert len(queued) == 1

    # Reap dead reservation using pid_alive_fn on THIS host -> frees slot cleanly!
    freed = s.reap_dead_reservations(host="contabo", this_host="contabo", pid_alive_fn=lambda _p: False)
    assert len(freed) == 1
    # Unknown pid/status keeps reservation!
    s.admit_atomic(host="contabo", task_id="r3", max_slots=1, owner_role="cto", owner_sid="c1", pid=None)
    assert s.reap_dead_reservations(host="contabo", this_host="contabo", task_status_fn=lambda _t: None) == []
    s.close()


def test_review2_points_1_3_4_5_6_and_cross_host_admit() -> None:
    import time
    ev1, ev2 = "PR #1", "PR #2"
    s = sh.SqliteHubStore(":memory:")

    # Point 6: dates and phone numbers are NOT git SHAs; 40-digit token IS accepted.
    for fake in ("finished 20261229", "call 0812345678", {"sha": "20261229"}):
        with pytest.raises(sh.HandoverRefused):
            sh.validate_completion_evidence(fake)
    assert sh.validate_completion_evidence({"sha": "1" * 40})

    # Point 3: ledger keeps FULL evidence history across multiple reports and returns!
    s.add_step("h", title="h", owner_role="cto", owner_cto="c1")
    s.submit_step_report("h", checkpoint="c1", evidence=ev1, actor_role="developer", actor_sid="w1")
    s.return_step("h", actor_role="cto", actor_sid="c1", reason="r1")
    s.submit_step_report("h", checkpoint="c2", evidence=ev2, actor_role="developer", actor_sid="w1")
    s.return_step("h", actor_role="cto", actor_sid="c1", reason="r2")
    rets = [r[0] for r in s._conn.execute("SELECT evidence_json FROM step_transitions WHERE step_id='h' AND transition_kind='return' ORDER BY id").fetchall()]
    assert len(rets) == 2 and "PR #1" in rets[0] and "PR #2" in rets[1]

    # Point 4: filtered resume_from_hub sees accepted parent outside the filter!
    s.add_step("p", title="p", owner_role="cto", owner_cto="c1")
    s.add_step("c", title="c", owner_role="cto", owner_cto="c1", blocked_by=["p"])
    s.submit_step_report("p", checkpoint="cp", evidence="PR #3", actor_role="developer", actor_sid="w1")
    s.accept_step("p", actor_role="cto", actor_sid="c1")
    assert s.resume_from_hub(ids=["c"])["ready_to_run"] == ["c"]

    # Point 1: reaping from contabo MUST NOT touch a winbox row based on PID!
    s.admit_atomic(host="winbox", task_id="wb1", max_slots=3, owner_role="cto", pid=4194000)
    assert s.reap_dead_reservations(host="winbox", this_host="contabo", pid_alive_fn=lambda _p: False) == []

    # Bonus: same task_id cannot be admitted on two hosts at once!
    dup = s.admit_atomic(host="mac", task_id="wb1", max_slots=3, owner_role="cto")
    assert dup["admitted"] is False and dup["reason"] == "already_reserved_on_other_host"

    # Point 5: retrying a queued task preserves FIFO order (original reserved_at kept)!
    s.admit_atomic(host="mac", task_id="r", max_slots=1, owner_role="cto")
    s.admit_atomic(host="mac", task_id="q1", max_slots=1, owner_role="cto")
    time.sleep(1.1)
    s.admit_atomic(host="mac", task_id="q2", max_slots=1, owner_role="cto")
    time.sleep(1.1)
    s.admit_atomic(host="mac", task_id="q1", max_slots=1, owner_role="cto")
    assert [r["task_id"] for r in s.list_queued("mac")] == ["q1", "q2"]
    s.close()
