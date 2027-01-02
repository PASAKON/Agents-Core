"""Offline unit tests for D013 CTO Parallel Workforce Pilot (Q-20270102-1407-7d8f)."""
from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import cto_workforce_queue as q  # noqa: E402


def _paths(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    state_dir = tmp_path / "patrol"
    briefs_dir = tmp_path / "briefs"
    briefs_dir.mkdir(parents=True, exist_ok=True)
    flag_file = tmp_path / "d013-enabled"
    return state_dir / "cto_workforce_queue.json", state_dir / "cto_worker_events.jsonl", flag_file, briefs_dir


def test_killswitch_flag_and_symlink_refusal(tmp_path: Path) -> None:
    qf, ef, flag, _ = _paths(tmp_path)
    assert q.is_pilot_enabled(flag) is False
    r_off = q.next_ready_items(queue_file=qf, events_file=ef, flag_file=flag)
    assert r_off == {"ok": True, "enabled": False, "mode": "pilot_disabled", "selected": [], "skipped": []}
    s_off = q.check_stale_workers(queue_file=qf, events_file=ef, flag_file=flag)
    assert s_off == {"ok": True, "enabled": False, "mode": "pilot_disabled", "actions": []}

    real_flag = tmp_path / "real_flag"
    real_flag.write_text("true\n", encoding="utf-8")
    sym_flag = tmp_path / "sym_flag"
    sym_flag.symlink_to(real_flag)
    assert q.is_pilot_enabled(sym_flag) is False
    assert q.is_pilot_enabled(real_flag) is True

    real_flag.write_text("1", encoding="utf-8")
    assert q.is_pilot_enabled(real_flag) is True


def test_sensitive_guardrails_and_brief_pii_gate(tmp_path: Path) -> None:
    qf, ef, flag, briefs = _paths(tmp_path)
    flag.write_text("true", encoding="utf-8")

    # Sensitive CTO-only paths refused by default.
    for sens_path in ("tools/agy_permit.py", "roles/cto.md", "config/org-pipes.yaml", "scripts/hub/migrations/001.sql"):
        with pytest.raises(ValueError, match="sensitive_cto_only"):
            q.enqueue_item(
                queue_file=qf, events_file=ef, order_id="O-20270102-0001-aa11",
                project_id="core", task_id="T1", priority_class="P2_APPROVED_BUILD",
                touches=[sens_path],
            )

    # Explicitly approved draft forces can_worker_merge=False & requires_ceo_runcard=True.
    it = q.enqueue_item(
        queue_file=qf, events_file=ef, queue_id="SENS-1", order_id="O-20270102-0001-aa11",
        project_id="core", task_id="T1", priority_class="P2_APPROVED_BUILD",
        touches=["tools/agy_permit.py"], cto_sensitive_draft_approved=True,
    )
    assert it["can_worker_merge"] is False
    assert it["requires_ceo_runcard"] is True

    # Clean brief with safe org IDs, ISO dates, and 40-hex git SHA passes.
    clean_brief = briefs / "clean.md"
    clean_brief.write_text(
        "Order O-20270102-0001-aa11 card Q-20270102-1407-7d8f RUN-20270102-1530-f33e "
        "PM-20270102-004 date 2027-01-02T14:00:00Z sha c0285d2de31f2175f5304b9339b0a4b71a8be97e\n",
        encoding="utf-8",
    )
    ok_item = q.enqueue_item(
        queue_file=qf, events_file=ef, queue_id="CLEAN-1", order_id="O-20270102-0001-aa11",
        project_id="core", task_id="T2", priority_class="P2_APPROVED_BUILD",
        touches=["tools/alpha.py"], brief_path=str(clean_brief), allowed_brief_roots=(briefs,),
    )
    assert ok_item["queue_id"] == "CLEAN-1"

    # Planted PII/secret brief refuses without echoing the raw secret.
    secret_val = "sk" + "-proj-neverEcho999999"
    bad_brief = briefs / "bad.md"
    bad_brief.write_text(f"use token {secret_val} and call 089-123-4567\n", encoding="utf-8")
    with pytest.raises(ValueError, match="brief_pii_or_secret") as exc_info:
        q.enqueue_item(
            queue_file=qf, events_file=ef, queue_id="BAD-1", order_id="O-20270102-0001-aa11",
            project_id="core", task_id="T3", priority_class="P2_APPROVED_BUILD",
            touches=["tools/beta.py"], brief_path=str(bad_brief), allowed_brief_roots=(briefs,),
        )
    assert secret_val not in str(exc_info.value)
    assert "089-123-4567" not in str(exc_info.value)

    # Brief outside allowed_brief_roots or symlink refused.
    outside = tmp_path / "outside.md"
    outside.write_text("clean\n", encoding="utf-8")
    with pytest.raises(ValueError, match="path_denied"):
        q.read_and_validate_brief(outside, allowed_brief_roots=(briefs,))

    sym_brief = briefs / "sym.md"
    sym_brief.symlink_to(clean_brief)
    with pytest.raises(ValueError, match="path_denied"):
        q.read_and_validate_brief(sym_brief, allowed_brief_roots=(briefs,))

    # File permissions check (0640 files, 0750 parent).
    assert stat.S_IMODE(qf.stat().st_mode) == 0o640
    assert stat.S_IMODE(ef.stat().st_mode) == 0o640
    assert stat.S_IMODE(qf.parent.stat().st_mode) == 0o750


def test_dag_path_collision_fairness_reserved_urgent_and_host_fill(tmp_path: Path) -> None:
    qf, ef, flag, _ = _paths(tmp_path)
    flag.write_text("1", encoding="utf-8")

    # Parent not merged_live yet blocks dependent.
    q.enqueue_item(queue_file=qf, events_file=ef, queue_id="P-1", order_id="O-1", project_id="projA", task_id="t1", priority_class="P2_APPROVED_BUILD", touches=["tools/pkg/"], now_utc="2027-01-02T10:00:00Z")
    q.transition_item("P-1", "pr_open", queue_file=qf, events_file=ef, assigned_worker="CtoTools", now_utc="2027-01-02T10:05:00Z")
    q.enqueue_item(queue_file=qf, events_file=ef, queue_id="DEP-1", order_id="O-1", project_id="projA", task_id="t2", priority_class="P0_CEO_LIVE", touches=["tools/other.py"], depends_on=["P-1"], now_utc="2027-01-02T10:06:00Z")
    # Same-project directory prefix collision with active P-1 (tools/pkg/ vs tools/pkg/sub.py).
    q.enqueue_item(queue_file=qf, events_file=ef, queue_id="COL-1", order_id="O-1", project_id="projA", task_id="t3", priority_class="P1_BROKEN_PIPE", touches=["tools/pkg/sub.py"], now_utc="2027-01-02T10:07:00Z")

    # Host fill >= 90% blocks all dispatches.
    res_full = q.next_ready_items(queue_file=qf, events_file=ef, flag_file=flag, host_fill_pct=90.0)
    assert res_full["selected"] == [] and res_full["blocked_reason"] == "host_fill_limit_90"

    # Two P2 items on projB + one P2 on projC + one P2 on projA (non-collision) -> reserved urgent slot leaves 3 total non-urgent slots (P-1 active = 1, so only 2 more P2 picked).
    q.enqueue_item(queue_file=qf, events_file=ef, queue_id="B-1", order_id="O-2", project_id="projB", task_id="b1", priority_class="P2_APPROVED_BUILD", touches=["src/b1.py"], now_utc="2027-01-02T10:08:00Z")
    q.enqueue_item(queue_file=qf, events_file=ef, queue_id="B-2", order_id="O-2", project_id="projB", task_id="b2", priority_class="P2_APPROVED_BUILD", touches=["src/b2.py"], now_utc="2027-01-02T10:09:00Z")
    q.enqueue_item(queue_file=qf, events_file=ef, queue_id="C-1", order_id="O-3", project_id="projC", task_id="c1", priority_class="P2_APPROVED_BUILD", touches=["src/c1.py"], now_utc="2027-01-02T10:10:00Z")

    res = q.next_ready_items(queue_file=qf, events_file=ef, flag_file=flag, host_fill_pct=50.0)
    sel_ids = [s["queue_id"] for s in res["selected"]]
    # P-1 is already active (1 non-urgent slot used). Non-urgent cap = 4 - 1 = 3 -> pick 2 fair projects: B-1 and C-1 (NOT B-2!).
    assert sel_ids == ["B-1", "C-1"]
    skip_map = {s["queue_id"]: s["reason"] for s in res["skipped"]}
    assert skip_map["DEP-1"] == "waiting_dependencies"
    assert skip_map["COL-1"] == "path_collision"

    # Once P-1 transitions to merged_live, DEP-1 can take the urgent slot immediately (even with 3 active P2!).
    q.transition_item("P-1", "merged_live", queue_file=qf, events_file=ef, first_pass_ci_ok=True, now_utc="2027-01-02T10:20:00Z")
    q.transition_item("B-1", "dispatched", queue_file=qf, events_file=ef, now_utc="2027-01-02T10:20:00Z")
    q.transition_item("B-2", "dispatched", queue_file=qf, events_file=ef, now_utc="2027-01-02T10:20:00Z")
    q.transition_item("C-1", "dispatched", queue_file=qf, events_file=ef, now_utc="2027-01-02T10:20:00Z")
    res_urg = q.next_ready_items(queue_file=qf, events_file=ef, flag_file=flag)
    assert [s["queue_id"] for s in res_urg["selected"]] == ["DEP-1"]


def test_stale_watchdog_bounded_retry_zero_spam_and_metrics(tmp_path: Path) -> None:
    qf, ef, flag, _ = _paths(tmp_path)
    flag.write_text("true", encoding="utf-8")

    q.enqueue_item(queue_file=qf, events_file=ef, queue_id="S-1", order_id="O-1", project_id="core", task_id="s1", priority_class="P1_BROKEN_PIPE", touches=["tools/s1.py"], assigned_worker="CtoTools", now_utc="2027-01-02T10:00:00Z")
    q.transition_item("S-1", "dispatched", queue_file=qf, events_file=ef, assigned_worker="CtoTools", now_utc="2027-01-02T10:00:00Z")

    # 13m elapsed -> stale_no_start -> reroute_once (retry_count 0 -> 1).
    sc1 = q.check_stale_workers(queue_file=qf, events_file=ef, flag_file=flag, now_utc="2027-01-02T10:13:00Z")
    assert sc1["actions"] == [{"queue_id": "S-1", "stale_kind": "stale_no_start", "elapsed_minutes": 13.0, "action": "reroute_once", "retry_count": 1, "state": "dispatched"}]

    # 26m elapsed -> retry_count == max_retries -> halt_and_escalate_cto.
    sc2 = q.check_stale_workers(queue_file=qf, events_file=ef, flag_file=flag, now_utc="2027-01-02T10:26:00Z")
    assert sc2["actions"][0]["action"] == "halt_and_escalate_cto"
    assert sc2["actions"][0]["state"] == "blocked_escalated"

    # Subsequent watchdog call does NOT re-fire on blocked_escalated (0 spam).
    sc3 = q.check_stale_workers(queue_file=qf, events_file=ef, flag_file=flag, now_utc="2027-01-02T11:00:00Z")
    assert sc3["actions"] == []

    # Hung turn detection (>35m in ack_started).
    q.enqueue_item(queue_file=qf, events_file=ef, queue_id="H-1", order_id="O-2", project_id="core", task_id="h1", priority_class="P2_APPROVED_BUILD", touches=["tools/h1.py"], now_utc="2027-01-02T10:00:00Z")
    q.transition_item("H-1", "ack_started", queue_file=qf, events_file=ef, assigned_worker="CtoDesk", now_utc="2027-01-02T10:00:00Z")
    sc_h = q.check_stale_workers(queue_file=qf, events_file=ef, flag_file=flag, now_utc="2027-01-02T10:36:00Z")
    assert sc_h["actions"][0]["queue_id"] == "H-1" and sc_h["actions"][0]["stale_kind"] == "stale_hung_turn"

    # Metrics check with 2 merged_live items.
    for idx, (mins, ci_ok) in enumerate([(20, True), (40, False)], start=1):
        qid = f"M-{idx}"
        q.enqueue_item(queue_file=qf, events_file=ef, queue_id=qid, order_id="O-3", project_id="core", task_id=f"m{idx}", priority_class="P2_APPROVED_BUILD", touches=[f"tools/m{idx}.py"], now_utc="2027-01-02T10:00:00Z")
        q.transition_item(qid, "dispatched", queue_file=qf, events_file=ef, assigned_worker="CtoTools", now_utc="2027-01-02T10:00:00Z")
        q.transition_item(qid, "merged_live", queue_file=qf, events_file=ef, first_pass_ci_ok=ci_ok, now_utc=f"2027-01-02T10:{mins:02d}:00Z")

    m = q.compute_pilot_metrics(queue_file=qf, events_file=ef)
    assert m["pilot_window_days"] == 14
    assert m["target_verified_tasks"] == 30
    assert m["merged_live_count"] == 2
    assert m["target_met"] is False
    assert m["first_pass_ci_rate"] == 0.5
    assert m["median_wall_minutes"] == 30.0
    assert m["p90_wall_minutes"] == 38.0
    assert m["blocked_escalated_count"] == 1
    assert m["stale_reroute_count"] == 2
    assert m["by_worker"]["CtoTools"]["merged_live"] == 2

    # CLI JSON smoke check.
    assert q.main(["metrics", "--queue-file", str(qf), "--events-file", str(ef), "--json"]) == 0


def test_symlinks_rejected_for_queue_and_events_files(tmp_path: Path) -> None:
    qf, ef, _, _ = _paths(tmp_path)
    qf.parent.mkdir(parents=True, exist_ok=True)
    real_q = tmp_path / "real_q.json"
    real_q.write_text(json.dumps({"schema_version": "1.0", "items": []}), encoding="utf-8")
    qf.symlink_to(real_q)
    with pytest.raises(ValueError, match="path_denied"):
        q.enqueue_item(queue_file=qf, events_file=ef, order_id="O-1", project_id="core", task_id="t1", priority_class="P2_APPROVED_BUILD", touches=["tools/a.py"])
