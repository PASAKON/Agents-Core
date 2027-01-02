"""Offline synthetic test suite for D011 Phase 1 Blameless Warning Ledger (Q-20270102-1021-c623).

Aligned to CAWO spec: docs/plans/cawo-211-d011-phase1-detectors-and-tests.md
Covers:
- D1..D7 detectors reading thresholds strictly from YAML (zero hard-coded thresholds) + 90% coverage gate
- All 20 look-alike synthetic cases (18/18 excluded, controls #11 & #15 behavior, #2 & #12 unknown)
- State and counter tests S1..S8 plus nullable root_cause_id and required CAPA owner/due date
- Privacy rules (comment_len + comment_sha256 only; raw comment keys and PII refused before write)
- Q-card passkey security, immutable hash-chained JSONL mirror, zero penalty columns, CLI report output
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import stat
from typing import Any

import pytest

from lib import warning_ledger_core as wlc
from tools import warning_ledger as wl

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)
DUE_14D = "2027-01-16T12:00:00Z"
DIGEST = "c" * 64


def _card(
    qid: str,
    option: int,
    *,
    sha: str = DIGEST,
    status: str = "answered",
    via: str = "operator_passkey_session",
) -> dict[str, Any]:
    return {
        "id": qid,
        "status": status,
        "proposal_sha256": sha,
        "answer": {"option": option, "via": via, "proposal_sha256": sha},
    }


def _cfg() -> dict[str, Any]:
    return wlc.load_detector_config(ROOT / "config" / "c-level-detectors.yaml")


def _svc(cards: dict[str, dict[str, Any]] | None = None, *, audit_jsonl: Path | None = None) -> wlc.WarningLedgerService:
    cmap = dict(cards or {})
    return wlc.WarningLedgerService(
        wlc.InMemoryWarningStore(),
        config=_cfg(),
        audit_jsonl_path=audit_jsonl,
        card_fetcher=lambda qid: cmap[qid],
    )


def _open_and_screen(
    svc: wlc.WarningLedgerService,
    case_id: str,
    *,
    role_key: str = "cto",
    root_cause_id: str | None = "rc_test",
    fault_class: str,
    capa_owner: str | None = "cto",
    capa_due_at: str | None = DUE_14D,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ev = evidence if evidence is not None else {"ref_id": f"EV-{case_id}"}
    svc.open_observation(
        case_id=case_id,
        role_key=role_key,
        root_cause_id=root_cause_id,
        rule_ref="R-D011",
        incident_summary="synthetic observation record",
        detector_id="D1",
        actor_role="cawo",
        evidence=ev,
        now_utc=T0,
    )
    return svc.screen_case(
        case_id,
        actor_role="cawo",
        fault_class=fault_class,
        capa_owner=capa_owner,
        capa_due_at=capa_due_at,
        evidence=ev,
        now_utc=T0,
    )


def test_detectors_d1_d7_yaml_thresholds_only_no_hardcoding() -> None:
    cfg = _cfg()
    det_ids = [d["detector_id"] for d in cfg["detectors"]]
    assert det_ids == ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]
    assert cfg["enabled"] is False
    assert all(d["enabled"] is False for d in cfg["detectors"])

    # Every detector hit ONLY opens under_review and never issues a warning or counts a fault.
    res_d1 = wlc.evaluate_detector("D1", {"worker_lane_calls": 10, "delegation_attempts": 0, "attempts_log_live": True}, config=cfg)
    assert res_d1["triggered"] is True and res_d1["state"] == "under_review" and res_d1["warning_issued"] is False
    assert res_d1["fault_count_delta"] == 0 and res_d1["red_card_delta"] == 0

    # Mutating YAML threshold min_calls from 10 to 15 changes D1 output -> zero hard-coded threshold.
    cfg_mod = copy.deepcopy(cfg)
    cfg_mod["thresholds"]["min_calls"] = 15
    assert wlc.evaluate_detector("D1", {"worker_lane_calls": 10, "delegation_attempts": 0, "attempts_log_live": True}, config=cfg_mod)["triggered"] is False

    # Mutating YAML idle_minutes from 120 to 200 changes D2 output.
    cfg_mod["thresholds"]["idle_minutes"] = 200
    assert wlc.evaluate_detector("D2", {"idle_minutes": 180, "tool_calls": 0, "open_tasks": 0}, config=cfg)["triggered"] is True
    assert wlc.evaluate_detector("D2", {"idle_minutes": 180, "tool_calls": 0, "open_tasks": 0}, config=cfg_mod)["triggered"] is False

    # Mutating YAML unread_hours changes D3 output.
    cfg_mod["thresholds"]["unread_hours"] = 8
    assert wlc.evaluate_detector("D3", {"unread_hours": 6, "target_room_running": True}, config=cfg)["triggered"] is True
    assert wlc.evaluate_detector("D3", {"unread_hours": 6, "target_room_running": True}, config=cfg_mod)["triggered"] is False

    # Mutating YAML rule_change_grace_hours changes D4 output.
    cfg_mod["thresholds"]["rule_change_grace_hours"] = 1
    assert wlc.evaluate_detector("D4", {"repeat_refusals": 3, "same_reason": True, "rule_changed_hours_ago": 2}, config=cfg)["exclusion_fault_class"] == "process"
    d4_mod_det = next(d for d in cfg_mod["detectors"] if d["detector_id"] == "D4")
    d4_mod_det["rule_change_grace_hours"] = 1
    assert wlc.evaluate_detector("D4", {"repeat_refusals": 3, "same_reason": True, "rule_changed_hours_ago": 2}, config=cfg_mod)["triggered"] is True

    # D5: self-raised expired card with no follow-up opens under_review; CEO away is approval_wait.
    assert wlc.evaluate_detector("D5", {"card_expired_or_cancelled": True, "ceo_away": True, "raised_by_lane": True}, config=cfg)["exclusion_fault_class"] == "approval_wait"
    assert wlc.evaluate_detector("D5", {"card_expired_or_cancelled": True, "ceo_away": False, "raised_by_lane": True, "has_followup_letter": False}, config=cfg)["triggered"] is True

    # D6: source data bug excluded; lane misread triggers under_review.
    assert wlc.evaluate_detector("D6", {"source_data_bug": True, "lane_misread_correct_export": True}, config=cfg)["exclusion_fault_class"] == "system_gap"
    assert wlc.evaluate_detector("D6", {"source_data_bug": False, "lane_misread_correct_export": True}, config=cfg)["triggered"] is True

    # D7: hotfix within grace excluded; non-hotfix overdue triggers under_review; YAML vote_grace_days respected.
    assert wlc.evaluate_detector("D7", {"change_without_vote": True, "cto_hotfix": True, "vote_age_days": 5}, config=cfg)["exclusion_fault_class"] == "not_a_finding"
    d7_mod_det = next(d for d in cfg_mod["detectors"] if d["detector_id"] == "D7")
    d7_mod_det["vote_grace_days"] = 3
    assert wlc.evaluate_detector("D7", {"change_without_vote": True, "cto_hotfix": True, "vote_age_days": 5}, config=cfg_mod)["triggered"] is False
    assert wlc.evaluate_detector("D7", {"change_without_vote": True, "cto_hotfix": False, "vote_age_days": 8}, config=cfg)["triggered"] is True


def test_detector_coverage_below_90pct_is_unknown() -> None:
    cfg = _cfg()
    d0 = date(2027, 1, 1)
    runs_low = [{"run_date_bkk": d0 + timedelta(days=i), "coverage_status": "measured"} for i in range(26)]
    low = wlc.check_detector_coverage("D1", 30, runs_low, config=cfg)
    assert low["status"] == "unknown" and low["can_claim_non_recurrence"] is False

    runs_ok = [{"run_date_bkk": d0 + timedelta(days=i), "coverage_status": "measured"} for i in range(27)]
    ok = wlc.check_detector_coverage("D1", 30, runs_ok, config=cfg)
    assert ok["status"] == "sufficient" and ok["can_claim_non_recurrence"] is True


def test_20_lookalike_cases_18_excluded_2_controls_2_unknown() -> None:
    rep = wlc.run_lookalike_20_cases(config=_cfg())
    assert rep["ok"] is True
    assert rep["total"] == 20
    assert rep["lookalike_total"] == 18
    assert rep["lookalike_excluded"] == 18
    assert rep["controls_total"] == 2
    assert rep["controls_confirmed"] == 2
    assert rep["unknowns_preserved"] == 2

    by_no = {c["case_no"]: c for c in rep["cases"]}
    # Controls #11 and #15 must come out as behavior / confirmed_behavior.
    assert by_no[11]["actual_class"] == "behavior" and by_no[11]["result_state"] == "confirmed_behavior"
    assert by_no[15]["actual_class"] == "behavior" and by_no[15]["result_state"] == "confirmed_behavior"
    # #2 and #12 must stay unknown.
    assert by_no[2]["actual_class"] == "unknown" and by_no[2]["result_state"] == "under_review"
    assert by_no[12]["actual_class"] == "unknown" and by_no[12]["result_state"] == "under_review"
    # Case #7 process, #17 quota_or_dep, #20 reclassified_system_capa.
    assert by_no[7]["actual_class"] == "process"
    assert by_no[17]["actual_class"] == "quota_or_dep"
    assert by_no[20]["actual_class"] == "reclassified_system_capa"

    # Case #19 shared tool bug counts once for cause and 0 for lanes.
    c19 = wlc.classify_lookalike_case(
        {"detector_id": None, "facts": {"shared_tool_bug": True, "affected_lanes": 2, "distinct_root_causes": 1}},
        config=_cfg(),
    )
    assert c19["cause_count"] == 1 and c19["lane_fault_delta"] == 0 and c19["fault_count_delta"] == 0


def test_state_counter_tests_s1_s8_and_cos_coo_alias() -> None:
    srep = wlc.run_state_counter_tests_s1_s8(config=_cfg())
    assert srep["ok"] is True
    assert srep["total"] == 8
    assert srep["passed"] == 8
    assert [t["test_id"] for t in srep["tests"]] == ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"]

    # Extra checks: cos -> coo alias blocked in S7; double reclassify on same incident does not double-decrement.
    svc = _svc()
    svc.open_observation(
        case_id="ALI-1", role_key="coo", rule_ref="R-ALI", incident_summary="alias check",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "ALI-1"},
        root_cause_id="rc_ali", incident_id="INC-ALI-1", now_utc=T0,
    )
    svc.confirm_behavior("ALI-1", actor_role="cawo", root_cause_id="rc_ali", now_utc=T0)
    for actor in ("coo", "cos"):
        with pytest.raises(PermissionError, match="self_edit_forbidden"):
            svc.reclassify_system_capa(
                "ALI-1", actor_role=actor, fault_class="system_gap", capa_owner="cto",
                capa_due_at=DUE_14D, evidence={"ref_id": "SELF"}, now_utc=T0,
            )
    svc.open_observation(
        case_id="ALI-2", role_key="coo", rule_ref="R-ALI", incident_summary="alias second",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "INC-ALI-2"},
        root_cause_id="rc_ali", incident_id="INC-ALI-2", now_utc=T0 + timedelta(hours=1),
    )
    svc.confirm_behavior("ALI-2", actor_role="cawo", root_cause_id="rc_ali", incident_id="INC-ALI-2", now_utc=T0 + timedelta(hours=1))
    after_first = svc.reclassify_system_capa(
        "ALI-1", actor_role="cawo", fault_class="system_gap", capa_owner="cto",
        capa_due_at=DUE_14D, incident_id="INC-ALI-2", evidence={"ref_id": "RC-1"}, now_utc=T0 + timedelta(hours=2),
    )
    after_second = svc.reclassify_system_capa(
        "ALI-1", actor_role="cawo", fault_class="system_gap", capa_owner="cto",
        capa_due_at=DUE_14D, incident_id="INC-ALI-2", evidence={"ref_id": "RC-2"}, now_utc=T0 + timedelta(hours=3),
    )
    assert after_first["occurrence_count"] == 1
    assert after_second["occurrence_count"] == 1


def test_nullable_under_review_and_required_confirmed_and_capa_constraints() -> None:
    svc = _svc()
    obs = svc.open_observation(
        case_id="NULL-1", role_key="cmo", rule_ref="R-NULL", incident_summary="nullable under_review",
        detector_id="D2", actor_role="cawo", evidence={"ref_id": "N-1"},
        root_cause_id=None, capa_owner=None, capa_due_at=None, now_utc=T0,
    )
    assert obs["state"] == "under_review"
    assert obs["root_cause_id"] is None
    assert obs["capa_owner"] is None
    assert obs["capa_due_at"] is None
    assert "red_card_proposed_at" in obs and obs["red_card_proposed_at"] is None
    assert "red_card_eligible" not in obs and "penalty" not in obs

    # confirmed_behavior requires non-empty root_cause_id.
    with pytest.raises(ValueError, match="root_cause_id"):
        svc.confirm_behavior("NULL-1", actor_role="cawo", root_cause_id=None, now_utc=T0)

    # reclassified_system_capa requires non-empty capa_owner and capa_due_at.
    with pytest.raises(ValueError, match="capa_owner"):
        svc.reclassify_system_capa("NULL-1", actor_role="cawo", fault_class="process", capa_owner=None, capa_due_at=DUE_14D, evidence={"ref_id": "P-1"}, now_utc=T0)
    with pytest.raises(ValueError, match="capa_due_at"):
        svc.reclassify_system_capa("NULL-1", actor_role="cawo", fault_class="process", capa_owner="cto", capa_due_at=None, evidence={"ref_id": "P-1"}, now_utc=T0)

    recl = svc.reclassify_system_capa("NULL-1", actor_role="cawo", fault_class="process", capa_owner="cto", capa_due_at=DUE_14D, evidence={"ref_id": "P-1"}, now_utc=T0)
    assert recl["state"] == "reclassified_system_capa"
    assert recl["capa_owner"] == "cto"
    assert recl["capa_due_at"] == DUE_14D


@pytest.mark.parametrize(
    ("case_id", "opt", "severity", "window_days"),
    [
        ("CI-008", 1, "minor", 30),
        ("CI-009", 2, "standard", 60),
        ("CI-010", 3, "critical", 90),
    ],
)
def test_ceo_issued_severities_and_windows(case_id: str, opt: int, severity: str, window_days: int) -> None:
    qid = f"Q-20270102-020{opt}-aa0{opt}"
    svc = _svc({qid: _card(qid, opt)})
    _open_and_screen(svc, case_id, role_key="cmo", root_cause_id=f"rc_{severity}", fault_class="behavior")
    out = svc.activate(case_id, actor_role="coo", question_id=qid, expected_sha256=DIGEST, now_utc=T0)
    assert out["state"] == "active"
    assert out["severity"] == severity
    assert out["window_days"] == window_days
    assert out["occurrence_count"] == 1
    assert out["red_card_proposed_at"] is None


@pytest.mark.parametrize(
    ("qid", "card", "expected_sha"),
    [
        ("Q-20270102-0211-bb01", _card("Q-20270102-0211-bb01", 1, via="mailbox_letter"), DIGEST),
        ("Q-20270102-0212-bb02", _card("Q-20270102-0212-bb02", 1, status="pending"), DIGEST),
        ("Q-20270102-0213-bb03", _card("Q-20270102-0213-bb03", 1, sha="d" * 64), DIGEST),
    ],
)
def test_forged_or_mismatched_q_card_refused(qid: str, card: dict[str, Any], expected_sha: str) -> None:
    svc = _svc({qid: card})
    _open_and_screen(svc, "BAD-Q", role_key="cmo", fault_class="behavior")
    with pytest.raises(PermissionError):
        svc.activate("BAD-Q", actor_role="coo", question_id=qid, expected_sha256=expected_sha, now_utc=T0)
    assert svc.store.get_warning("BAD-Q")["state"] == "pending_ceo"


def test_comment_privacy_length_and_hash_only_and_pii_refused() -> None:
    raw = "customer mentioned sensitive review detail"
    meta = wlc.sanitize_comment_metadata(raw)
    assert meta == {"comment_len": len(raw), "comment_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest()}

    svc = _svc()
    svc.open_observation(
        case_id="PRV-1", role_key="cmo", rule_ref="R-PRV", incident_summary="privacy test",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "PRV-1"}, now_utc=T0,
    )
    svc.record_lane_statement("PRV-1", actor_role="cawo", evidence={"ref_id": "ST-1"}, comment_text=raw, now_utc=T0)
    ev = svc.store.list_events(case_id="PRV-1")[-1]["evidence_json"]
    assert ev["comment_len"] == len(raw)
    assert ev["comment_sha256"] == meta["comment_sha256"]
    assert raw not in json.dumps(ev)

    for bad_key in ("comment", "comment_text", "raw_comment", "body_text", "message_text", "note_text"):
        with pytest.raises(ValueError, match="forbidden raw comment key"):
            wlc.validate_evidence_json({bad_key: "secret text"})

    for bad_ev in (
        {"customer": "@private_trader"},
        {"email": "user@example.com"},
        {"phone": "081-234-5678"},
        {"account": "1234567890"},
        {"tok": "sk" + "-abc123456"},
        {"prose": "x" * 201},
    ):
        with pytest.raises(ValueError):
            wlc.validate_evidence_json(bad_ev)


def test_immutable_events_jsonl_tamper_and_cli_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    mirror = tmp_path / "d011_warning_audit.jsonl"
    svc = _svc(audit_jsonl=mirror)
    _open_and_screen(svc, "IMM-1", fault_class="system_gap")

    with pytest.raises(RuntimeError, match="immutable_warning_audit_row"):
        svc.store.update_event(1, {"fault_class": "behavior"})
    with pytest.raises(RuntimeError, match="immutable_warning_audit_row"):
        svc.store.delete_event(1)

    assert stat.S_IMODE(mirror.stat().st_mode) == 0o644
    ok_m, cnt_m, _ = wlc.verify_jsonl_mirror(mirror)
    assert ok_m is True and cnt_m == 3

    rows = [json.loads(ln) for ln in mirror.read_text(encoding="utf-8").splitlines() if ln.strip()]
    rows[1]["fault_class"] = "behavior"
    mirror.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    ok_bad, _, reason_bad = wlc.verify_jsonl_mirror(mirror)
    assert ok_bad is False and "mismatch" in reason_bad

    link = tmp_path / "sym.jsonl"
    link.symlink_to(mirror)
    with pytest.raises(OSError):
        wlc.append_jsonl_mirror(link, rows[0])

    monkeypatch.setenv("CXO_ROLE", "cmo")
    assert wl.main(["show", "--all"]) == 1
    assert "permitted only for" in capsys.readouterr().out


def test_sql_ddl_constraints_and_synthetic_report_cli(tmp_path: Path) -> None:
    sql = (ROOT / "scripts" / "hub" / "migrations" / "20270102_d011_warning_ledger.sql").read_text(encoding="utf-8")
    for snippet in (
        "CREATE TABLE IF NOT EXISTS c_level_warnings",
        "incident_id TEXT",
        "'confirmed_behavior'",
        "red_card_proposed_at TIMESTAMPTZ",
        "chk_c_level_warnings_confirmed_root",
        "chk_c_level_warnings_reclass_capa",
        "idx_c_level_warnings_active_dedupe",
        "idx_c_level_warnings_incident_dedupe",
        "'process'",
        "'not_a_finding'",
        "forbid_c_level_warning_events_mutation",
        "immutable_warning_audit_row",
        "CREATE TABLE IF NOT EXISTS c_level_detector_runs",
    ):
        assert snippet in sql
    assert "red_card_eligible" not in sql
    assert "penalty" not in sql.lower().replace("zero penalty columns", "")

    out_path = tmp_path / "PHASE1_SYNTHETIC_REPORT.json"
    assert wl.main(["run-synthetic-suite", "--out", str(out_path)]) == 0
    rep = json.loads(out_path.read_text(encoding="utf-8"))
    assert rep["ok"] is True
    assert rep["phase"] == 1
    assert rep["red_card_threshold"] == 3
    assert rep["real_warnings_issued"] == 0
    assert rep["phase2_timers_enabled"] is False
    assert len(rep["detectors_d1_d7"]) == 7
    assert rep["lookalike_20_cases"]["lookalike_excluded"] == 18
    assert rep["lookalike_20_cases"]["controls_confirmed"] == 2
    assert rep["lookalike_20_cases"]["unknowns_preserved"] == 2
    assert rep["state_tests_s1_s8"]["passed"] == 8
    assert rep["comment_privacy_check_ok"] is True
    assert len(rep["schema_sha256"]) == 64
    assert len(rep["config_sha256"]) == 64
    assert len(rep["core_sha256"]) == 64
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o644
