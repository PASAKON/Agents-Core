"""ORG-283133 S5 PR 2 tests: hub step hand-over, session-kill restart recovery,
double-accept idempotency, evidence gate (rejects 'exit 0' alone), PM refusal,
verified ownership (no spoofing), atomic admission race, and migration SQL sanity.

Zero live DB, zero network, $0.
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from lib import step_handover as sh

ROOT = Path(__file__).resolve().parent.parent


def test_migration_sql_file_is_idempotent_and_minimal() -> None:
    sql_path = ROOT / "schemas" / "org283133_s5_steps.sql"
    assert sql_path.is_file()
    sql = sql_path.read_text(encoding="utf-8")
    for col in ("completion_evidence", "release_state", "accepted_at", "accepted_by", "ceo_order", "intermediary", "sponsor_lane", "ph_sid", "scope"):
        assert f"ADD COLUMN IF NOT EXISTS {col}" in sql
    assert "CREATE TABLE IF NOT EXISTS step_transitions" in sql
    assert "CREATE TABLE IF NOT EXISTS host_reservations" in sql
    assert "UNIQUE (step_id, transition_kind, target_step_id)" in sql


def test_evidence_gate_refuses_empty_and_exit_0_alone() -> None:
    for bad in ("", "   ", "exit 0", "EXIT CODE: 0", "ok", "done", "passed", {"exit_code": 0}, {"ok": True}, {"status": "done"}):
        with pytest.raises(sh.HandoverRefused):
            sh.validate_completion_evidence(bad)

    good = sh.validate_completion_evidence({"sha": "2ef3c2667", "tests": "44 passed"})
    assert "2ef3c2667" in good


def test_session_kill_restart_and_double_accept_idempotency(tmp_path: Path) -> None:
    db_file = tmp_path / "hub.db"

    # Session 1 creates 3 steps: A & B independent (no blocked_by), C blocked by BOTH A and B.
    s1 = sh.SqliteHubStore(db_file)
    s1.add_step("step-A", title="Build A", owner_role="cto", owner_cto="c93d9ff5", blocked_by=[])
    s1.add_step("step-B", title="Build B", owner_role="cto", owner_cto="c93d9ff5", blocked_by=[])
    s1.add_step("step-C", title="Integrate C", owner_role="cto", owner_cto="c93d9ff5", blocked_by=["step-A", "step-B"])

    # Both independent steps ready together; C is blocked.
    state0 = s1.resume_from_hub()
    assert state0["ready_to_run"] == ["step-A", "step-B"]
    assert state0["blocked"] == ["step-C"]

    # Worker reports A (never opens C by itself!).
    s1.submit_step_report("step-A", checkpoint="pr_opened", evidence={"sha": "aaa111111", "tests": "10 passed"}, actor_role="developer")
    assert s1.get_step("step-C")["status"] == "blocked"
    # Simulate session crash / kill right between steps!
    s1.close()

    # Session 2 opens hub fresh with ZERO chat context and resumes at the exact right step!
    s2 = sh.SqliteHubStore(db_file)
    state1 = s2.resume_from_hub()
    assert state1["awaiting_accept"] == ["step-A"]
    assert state1["ready_to_run"] == ["step-B"]
    assert state1["blocked"] == ["step-C"]

    # Accepting A does NOT open C yet (B still not accepted).
    r_a1 = s2.accept_step("step-A", actor_role="cto", actor_sid="c93d9ff5")
    assert r_a1 == {"step_id": "step-A", "already_accepted": False, "opened_steps": []}
    # Accepting A twice is idempotent.
    r_a2 = s2.accept_step("step-A", actor_role="cto", actor_sid="c93d9ff5")
    assert r_a2 == {"step_id": "step-A", "already_accepted": True, "opened_steps": []}

    # Worker reports B; owner accepts B TWICE -> C opens strictly ONCE!
    s2.submit_step_report("step-B", checkpoint="pr_opened", evidence={"sha": "bbb222222", "tests": "12 passed"}, actor_role="developer")
    r_b1 = s2.accept_step("step-B", actor_role="cto", actor_sid="c93d9ff5")
    assert r_b1 == {"step_id": "step-B", "already_accepted": False, "opened_steps": ["step-C"]}
    r_b2 = s2.accept_step("step-B", actor_role="cto", actor_sid="c93d9ff5")
    assert r_b2 == {"step_id": "step-B", "already_accepted": True, "opened_steps": []}
    assert s2.get_step("step-C")["status"] == "pending"
    s2.close()


def test_pm_cannot_dispatch_accept_or_return_and_return_keeps_downstream_blocked() -> None:
    store = sh.SqliteHubStore(":memory:")
    store.add_step("s1", title="Work", owner_role="cto", owner_cto="c93d9ff5", blocked_by=[])
    store.add_step("s2", title="Next", owner_role="cto", owner_cto="c93d9ff5", blocked_by=["s1"])

    with pytest.raises(sh.HandoverRefused, match="project_manager"):
        store.submit_step_report("s1", checkpoint="cp", evidence="PR #100 passed", actor_role="project_manager")

    store.submit_step_report("s1", checkpoint="cp", evidence={"pr": "#100"}, actor_role="developer")

    with pytest.raises(sh.HandoverRefused, match="project_manager"):
        store.accept_step("s1", actor_role="project_manager", actor_sid="pm000001")
    with pytest.raises(sh.HandoverRefused, match="project_manager"):
        store.return_step("s1", actor_role="project_manager", actor_sid="pm000001", reason="no")

    # Wrong C-level lane cannot accept either.
    with pytest.raises(sh.HandoverRefused, match="cannot decide"):
        store.accept_step("s1", actor_role="cmo", actor_sid="e785343f")

    # Return keeps downstream blocked and records reason.
    ret = store.return_step("s1", actor_role="cto", actor_sid="c93d9ff5", reason="missing edge case test")
    assert ret["release_state"] == "returned"
    assert ret["returned_reason"] == "missing edge case test"
    assert store.get_step("s2")["status"] == "blocked"
    store.close()


def test_verified_ownership_refuses_spoofed_argument() -> None:
    # No verified caller or card -> refused.
    with pytest.raises(sh.HandoverRefused, match="neither verified caller"):
        sh.verify_delegation_owner(owner_role="cto", owner_sid="c93d9ff5", sponsor_lane="cto", scope="CtoTools")

    # Spoofed owner != verified caller -> refused.
    with pytest.raises(sh.HandoverRefused, match="does not match verified caller"):
        sh.verify_delegation_owner(
            owner_role="cto", owner_sid="c93d9ff5", sponsor_lane="cto", scope="CtoTools",
            verified_caller_role="cmo", verified_caller_sid="e785343f",
        )

    # Matching verified caller succeeds; intermediary grants zero authority.
    rec = sh.verify_delegation_owner(
        owner_role="cto", owner_sid="c93d9ff5", sponsor_lane="cto", scope="CtoTools",
        verified_caller_role="cto", verified_caller_sid="c93d9ff5",
        ceo_order="O-20261229-0800", intermediary="coo-4da7cfa6", ph_sid="42d94121",
    )
    assert rec["owner_role"] == "cto" and rec["intermediary_grants_authority"] is False


def test_atomic_admission_two_threads_racing_last_slot(tmp_path: Path) -> None:
    store = sh.SqliteHubStore(tmp_path / "admit.db")
    barrier = threading.Barrier(2)
    results: list[dict] = []
    lock = threading.Lock()

    def _race(tid: str) -> None:
        barrier.wait()
        res = store.admit_atomic(host="contabo", task_id=tid, max_slots=1, owner_role="cto", owner_sid="c93d9ff5")
        with lock:
            results.append(res)

    t1 = threading.Thread(target=_race, args=("task-1",))
    t2 = threading.Thread(target=_race, args=("task-2",))
    t1.start(); t2.start(); t1.join(); t2.join()

    admitted = [r for r in results if r["admitted"]]
    queued = [r for r in results if not r["admitted"] and r["queued"]]
    assert len(admitted) == 1 and len(queued) == 1
    assert queued[0]["reason"] == "host_full"

    # After releasing the slot, the queued task can be admitted.
    store.release_reservation(admitted[0]["task_id"])
    r_next = store.admit_atomic(host="contabo", task_id=queued[0]["task_id"], max_slots=1, owner_role="cto", owner_sid="c93d9ff5")
    assert r_next["admitted"] is True
    store.close()
