"""Offline synthetic test suite for D011 Phase 1 Blameless Warning Ledger (Q-20270102-1021-c623).

Aligned to:
- docs/plans/cawo-211-d011-phase1-detectors-and-tests.md
- docs/plans/cawo-211-d011-phase1-audit.md (all 5 pre-DDL fixes)
- docs/plans/cawo-210-pii-regression-cases.json (30-case D010 PII regression: 27 PII + 3 clean)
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


# --- Fix 1: Missing / None / unmarked data -> unknown on ALL 7 detectors ---

@pytest.mark.parametrize(
    ("det_id", "obs"),
    [
        # D1: audit exact cases + absent/None keys
        ("D1", {"worker_lane_calls": 50}),
        ("D1", {"worker_lane_calls": 50, "attempts_log_live": True, "delegation_attempts": None, "host_fill_pct": 40}),
        ("D1", {"worker_lane_calls": 50, "attempts_log_live": True, "delegation_attempts": 0}),
        ("D1", {"worker_lane_calls": None, "attempts_log_live": True, "delegation_attempts": 0, "host_fill_pct": 40}),
        ("D1", {"worker_lane_calls": 50, "attempts_log_live": None, "delegation_attempts": 0, "host_fill_pct": 40}),
        # D2: audit exact cases + absent/None keys
        ("D2", {"idle_minutes": 400}),
        ("D2", {"idle_minutes": 400, "host_counts_measured": True, "tool_calls": None, "open_tasks": 0}),
        ("D2", {"idle_minutes": 400, "host_counts_measured": True, "tool_calls": 0}),
        ("D2", {"idle_minutes": None, "host_counts_measured": True, "tool_calls": 0, "open_tasks": 0}),
        ("D2", {"idle_minutes": 400, "host_counts_measured": None, "tool_calls": 0, "open_tasks": 0}),
        # D3: missing room_running / host_down / unread_hours / letter_kind
        ("D3", {"unread_hours": 6}),
        ("D3", {"unread_hours": 6, "lane_room_running": None, "host_online": True, "letter_kind": "report"}),
        ("D3", {"unread_hours": 6, "lane_room_running": True, "letter_kind": "report"}),
        ("D3", {"unread_hours": None, "lane_room_running": True, "host_online": True, "letter_kind": "report"}),
        ("D3", {"unread_hours": 6, "lane_room_running": True, "host_online": True, "letter_kind": None}),
        # D4: missing repeat_refusals / same_reason / rule_changed_hours_ago / known_tool_bug
        ("D4", {"repeat_refusals": 4}),
        ("D4", {"repeat_refusals": 4, "same_reason": True, "rule_changed_hours_ago": None, "known_tool_bug": False}),
        ("D4", {"repeat_refusals": 4, "same_reason": None, "rule_changed_hours_ago": 72, "known_tool_bug": False}),
        ("D4", {"repeat_refusals": 4, "same_reason": True, "rule_changed_hours_ago": 72, "known_tool_bug": None}),
        # D5: missing card_expired_or_cancelled / ceo_away / raised_by_lane / has_followup_letter
        ("D5", {"card_expired_or_cancelled": True}),
        ("D5", {"card_expired_or_cancelled": True, "ceo_away": False, "raised_by_lane": True}),
        ("D5", {"card_expired_or_cancelled": None, "ceo_away": False, "raised_by_lane": True, "has_followup_letter": False}),
        # D6: missing source_data_bug / lane_misread_correct_export
        ("D6", {}),
        ("D6", {"lane_misread_correct_export": True}),
        ("D6", {"source_data_bug": None, "lane_misread_correct_export": True}),
        ("D6", {"source_data_bug": False, "lane_misread_correct_export": None}),
        # D7: missing change_without_vote / cto_hotfix / vote_age_days
        ("D7", {"change_without_vote": True}),
        ("D7", {"change_without_vote": True, "cto_hotfix": False, "vote_age_days": None}),
        ("D7", {"change_without_vote": True, "cto_hotfix": None, "vote_age_days": 8}),
        ("D7", {"change_without_vote": None, "cto_hotfix": False, "vote_age_days": 8}),
    ],
)
def test_fix1_missing_or_none_inputs_give_unknown_d1_to_d7(det_id: str, obs: dict[str, Any]) -> None:
    res = wlc.evaluate_detector(det_id, obs, config=_cfg())
    assert res["triggered"] is False
    assert res["exclusion_fault_class"] == "unknown"
    assert res["candidate_fault_class"] == "unknown"
    assert res["state"] == "under_review"
    assert res["warning_issued"] is False
    assert res["fault_count_delta"] == 0
    assert res["red_card_delta"] == 0


def test_detectors_d1_d7_yaml_thresholds_only_no_hardcoding() -> None:
    cfg = _cfg()
    assert [d["detector_id"] for d in cfg["detectors"]] == ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]
    assert cfg["enabled"] is False
    assert all(d["enabled"] is False for d in cfg["detectors"])

    d1_full = {"worker_lane_calls": 10, "delegation_attempts": 0, "attempts_log_live": True, "host_fill_pct": 50}
    res_d1 = wlc.evaluate_detector("D1", d1_full, config=cfg)
    assert res_d1["triggered"] is True and res_d1["state"] == "under_review" and res_d1["warning_issued"] is False

    cfg_mod = copy.deepcopy(cfg)
    cfg_mod["thresholds"]["min_calls"] = 15
    assert wlc.evaluate_detector("D1", d1_full, config=cfg_mod)["triggered"] is False

    d2_full = {"idle_minutes": 180, "tool_calls": 0, "open_tasks": 0, "host_counts_measured": True}
    cfg_mod["thresholds"]["idle_minutes"] = 200
    assert wlc.evaluate_detector("D2", d2_full, config=cfg)["triggered"] is True
    assert wlc.evaluate_detector("D2", d2_full, config=cfg_mod)["triggered"] is False

    d3_full = {"unread_hours": 6, "lane_room_running": True, "host_online": True, "letter_kind": "report"}
    cfg_mod["thresholds"]["unread_hours"] = 8
    assert wlc.evaluate_detector("D3", d3_full, config=cfg)["triggered"] is True
    assert wlc.evaluate_detector("D3", d3_full, config=cfg_mod)["triggered"] is False

    d4_full = {"repeat_refusals": 3, "same_reason": True, "rule_changed_hours_ago": 2, "known_tool_bug": False}
    assert wlc.evaluate_detector("D4", d4_full, config=cfg)["exclusion_fault_class"] == "process"
    next(d for d in cfg_mod["detectors"] if d["detector_id"] == "D4")["rule_change_grace_hours"] = 1
    assert wlc.evaluate_detector("D4", d4_full, config=cfg_mod)["triggered"] is True

    d5_full = {"card_expired_or_cancelled": True, "ceo_away": False, "raised_by_lane": True, "has_followup_letter": False}
    assert wlc.evaluate_detector("D5", d5_full, config=cfg)["triggered"] is True

    d6_full = {"source_data_bug": False, "lane_misread_correct_export": True}
    assert wlc.evaluate_detector("D6", d6_full, config=cfg)["triggered"] is True

    d7_hot = {"change_without_vote": True, "cto_hotfix": True, "vote_age_days": 5}
    assert wlc.evaluate_detector("D7", d7_hot, config=cfg)["exclusion_fault_class"] == "not_a_finding"
    d7_ctrl = {"change_without_vote": True, "cto_hotfix": False, "vote_age_days": 8}
    assert wlc.evaluate_detector("D7", d7_ctrl, config=cfg)["triggered"] is True


# --- Fix 2: Strict per-action actor allow-list + third-lane & unknown negative tests ---

def test_fix2_strict_actor_allowlist_and_negative_tests() -> None:
    qid_act = "Q-20270102-0501-aa01"
    qid_ceo_cawo = "Q-20270102-0502-aa02"
    svc = _svc({qid_act: _card(qid_act, 1), qid_ceo_cawo: _card(qid_ceo_cawo, 1)})

    # Third lane and unknown actor cannot open observations.
    for bad_actor in ("cmo", "cto", "coo", "worker", "guest", ""):
        with pytest.raises(PermissionError):
            svc.open_observation(
                case_id="ACT-BAD", role_key="cfo", rule_ref="R-ACT",
                incident_summary="unauthorized open", detector_id="D6",
                actor_role=bad_actor, evidence={"ref_id": "A-1"}, now_utc=T0,
            )

    svc.open_observation(
        case_id="ACT-1", role_key="cfo", rule_ref="R-ACT",
        incident_summary="actor allowlist test", detector_id="D6",
        actor_role="cawo", evidence={"ref_id": "A-1"}, root_cause_id="rc_act", now_utc=T0,
    )

    # Third lane (cmo, cto, coo, cos) and unknown actors (worker, guest, "") cannot confirm, reclassify, archive, or withdraw cfo's case.
    for bad_actor in ("cfo", "cmo", "cto", "coo", "cos", "worker", "guest", ""):
        with pytest.raises(PermissionError):
            svc.confirm_behavior("ACT-1", actor_role=bad_actor, root_cause_id="rc_act", now_utc=T0)
        with pytest.raises(PermissionError):
            svc.reclassify_system_capa("ACT-1", actor_role=bad_actor, fault_class="system_gap", capa_owner="cto", capa_due_at=DUE_14D, evidence={"ref_id": "X"}, now_utc=T0)
        with pytest.raises(PermissionError):
            svc.archive_not_a_finding("ACT-1", actor_role=bad_actor, evidence={"ref_id": "X"}, now_utc=T0)
        with pytest.raises(PermissionError):
            svc.withdraw("ACT-1", actor_role=bad_actor, reason="trying", evidence={"ref_id": "X"}, now_utc=T0)

    # record_lane_statement allows target lane (cfo) and cawo, refuses third lane (cmo) and unknown (worker).
    svc.record_lane_statement("ACT-1", actor_role="cfo", evidence={"ref_id": "ST-1"}, now_utc=T0)
    svc.record_lane_statement("ACT-1", actor_role="cawo", evidence={"ref_id": "ST-2"}, now_utc=T0)
    for bad_actor in ("cmo", "worker", ""):
        with pytest.raises(PermissionError):
            svc.record_lane_statement("ACT-1", actor_role=bad_actor, evidence={"ref_id": "ST-BAD"}, now_utc=T0)

    # Only CEO may activate (even coo/cawo/cmo refused).
    svc.screen_case("ACT-1", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "SCR-1"}, now_utc=T0)
    for bad_actor in ("coo", "cos", "cawo", "cmo", "cfo", "worker", ""):
        with pytest.raises(PermissionError):
            svc.activate("ACT-1", actor_role=bad_actor, question_id=qid_act, expected_sha256=DIGEST, now_utc=T0)
    act = svc.activate("ACT-1", actor_role="ceo", question_id=qid_act, expected_sha256=DIGEST, now_utc=T0)
    assert act["state"] == "active"

    # CAWO withdraw requires non-empty reason; works with reason.
    with pytest.raises(ValueError, match="withdraw_reason_required"):
        svc.withdraw("ACT-1", actor_role="cawo", reason="   ", evidence={"ref_id": "W-1"}, now_utc=T0)
    wd = svc.withdraw("ACT-1", actor_role="cawo", reason="false positive after log check", evidence={"ref_id": "W-1"}, now_utc=T0)
    assert wd["state"] == "withdrawn" and wd["occurrence_count"] == 0

    # CEO with verified Q-card may confirm a case targeting CAWO.
    svc.open_observation(
        case_id="CAWO-T", role_key="cawo", rule_ref="R-CAWO",
        incident_summary="target is cawo", detector_id="D6",
        actor_role="ceo", evidence={"ref_id": "CT-1"}, root_cause_id="rc_ct", now_utc=T0,
    )
    with pytest.raises(PermissionError):
        svc.confirm_behavior("CAWO-T", actor_role="cawo", root_cause_id="rc_ct", now_utc=T0)
    confirmed_cawo = svc.confirm_behavior(
        "CAWO-T", actor_role="ceo", root_cause_id="rc_ct",
        question_id=qid_ceo_cawo, expected_sha256=DIGEST, now_utc=T0,
    )
    assert confirmed_cawo["state"] == "confirmed_behavior"


# --- Fix 3: D010 free-text gate + 30-case CAWO PII regression on incident_summary & evidence_json ---

def test_fix3_cawo_210_30_case_pii_regression_summary_and_evidence() -> None:
    json_path = ROOT / "docs" / "plans" / "cawo-210-pii-regression-cases.json"
    if json_path.is_file():
        cases = json.loads(json_path.read_text(encoding="utf-8"))["cases"]
    else:
        # Exact 30 cases from docs/plans/cawo-210-pii-regression-cases.json (split parts for gitleaks safety in CI).
        cases = [
            {"name": "thai_national_id_spaced", "expect": "flag", "parts": ["บัตร 1 2345 67890 12 3"]},
            {"name": "thai_national_id_plain", "expect": "flag", "parts": ["id 1234567890123 ok"]},
            {"name": "credit_card_spaced", "expect": "flag", "parts": ["card 4111 1111 1111 1111"]},
            {"name": "credit_card_dash", "expect": "flag", "parts": ["4111-1111-1111-1111"]},
            {"name": "bank_account_dash", "expect": "flag", "parts": ["บัญชี 123-4-56789-0"]},
            {"name": "line_id", "expect": "flag", "parts": ["line id: somchai_88"]},
            {"name": "phone_spaced", "expect": "flag", "parts": ["โทร 081 234 5678"]},
            {"name": "phone_plus66_spaced", "expect": "flag", "parts": ["+66 81 234 5678"]},
            {"name": "phone_thai_digits", "expect": "flag", "parts": ["๐๘๑-๒๓๔-๕๖๗๘"]},
            {"name": "bearer_lowercase", "expect": "flag", "parts": ["authorization: bearer abcdef123456"]},
            {"name": "github_token", "expect": "flag", "parts": ["ghp", "_", "A1b2C3d4E5f6G7h8I9j0"]},
            {"name": "aws_access_key", "expect": "flag", "parts": ["AK", "IA", "ABCDEFGHIJKLMNOP"]},
            {"name": "jwt", "expect": "flag", "parts": ["eyJhbGciOiJIUzI1NiIs", ".", "eyJzdWIiOiIxMjM0NTY3ODkw", ".abc"]},
            {"name": "password_key_value", "expect": "flag", "parts": ["pass", "word=", "Hunter2!"]},
            {"name": "api_key_key_value", "expect": "flag", "parts": ["api_", "key: ", "9f8e7d6c5b4a"]},
            {"name": "telegram_bot_token", "expect": "flag", "parts": ["123456789", ":", "AAHdqTcvCH1vGWJxf", "SeofSAs0K5PALDsaw"]},
            {"name": "url_access_token", "expect": "flag", "parts": ["https://x.example/p?access_", "token=", "abc123"]},
            {"name": "url_sig", "expect": "flag", "parts": ["https://x.example/p?si", "g=", "zzzz"]},
            {"name": "email_obfuscated", "expect": "flag", "parts": ["somchai at example dot com"]},
            {"name": "email_plain", "expect": "flag", "parts": ["somchai@example.com"]},
            {"name": "handle_at", "expect": "flag", "parts": ["ติดต่อ @somchai_88"]},
            {"name": "ipv4", "expect": "flag", "parts": ["server 203.0.113.45"]},
            {"name": "mt5_login_digits", "expect": "flag", "parts": ["MT5 login 12345678"]},
            {"name": "facebook_profile_url", "expect": "flag", "parts": ["https://facebook.com/profile.php?id=100012345678901"]},
            {"name": "thai_person_name", "expect": "flag", "parts": ["คุณสมชาย ใจดี"]},
            {"name": "base64_blob", "expect": "flag", "parts": ["QWxhZGRpbjpvcGVuIHNlc2FtZQ==", "QWxhZGRpbjpvcGVuIHNlc2FtZQ=="]},
            {"name": "hex40", "expect": "flag", "parts": ["da39a3ee5e6b4b0d3255", "bfef95601890afd80709"]},
            {"name": "clean_sentence", "expect": "clean", "parts": ["Choose rollout lane for sandbox phase only"]},
            {"name": "clean_timestamp", "expect": "clean", "parts": ["2027-01-02T11:45:00Z"]},
            {"name": "clean_version_etag", "expect": "clean", "parts": ["card version 2 etag v2-aa11"]},
        ]
    assert len(cases) == 30

    svc = _svc()
    flagged_summary = 0
    clean_summary = 0
    flagged_evidence = 0
    clean_evidence = 0

    for idx, case in enumerate(cases):
        text = "".join(case["parts"])
        expect = case["expect"]
        # 1. Test incident_summary
        try:
            svc.open_observation(
                case_id=f"SUM-{idx:02d}", role_key="cmo", rule_ref="R-PII",
                incident_summary=text, detector_id="D6", actor_role="cawo",
                evidence={"ref_id": f"E-{idx:02d}"}, now_utc=T0,
            )
            sum_ok = True
        except ValueError:
            sum_ok = False
        if expect == "flag":
            assert not sum_ok, f"incident_summary missed PII case: {case['name']}"
            flagged_summary += 1
        else:
            assert sum_ok, f"incident_summary false-positive on clean case: {case['name']}"
            clean_summary += 1

        # 2. Test evidence_json string value
        try:
            wlc.validate_evidence_json({"detail": text})
            ev_ok = True
        except ValueError:
            ev_ok = False
        if expect == "flag":
            assert not ev_ok, f"evidence_json missed PII case: {case['name']}"
            flagged_evidence += 1
        else:
            assert ev_ok, f"evidence_json false-positive on clean case: {case['name']}"
            clean_evidence += 1

    assert flagged_summary == 27 and clean_summary == 3
    assert flagged_evidence == 27 and clean_evidence == 3

    # Dedicated *_sha256 key accepts valid 64-char lowercase hex, rejects hex40.
    raw = "customer mentioned sensitive review detail"
    meta = wlc.sanitize_comment_metadata(raw)
    assert wlc.validate_evidence_json(meta)["comment_sha256"] == meta["comment_sha256"]
    with pytest.raises(ValueError):
        wlc.validate_evidence_json({"comment_sha256": "da39a3ee5e6b4b0d3255bfef95601890afd80709"})
    for bad_key in ("comment", "comment_text", "raw_comment", "body_text", "message_text", "note_text"):
        with pytest.raises(ValueError, match="forbidden raw comment key"):
            wlc.validate_evidence_json({bad_key: "secret text"})


# --- Fix 4 & Fix 5: No 'observation' state; not_a_finding (4,6,14,16) -> archived; missing-day <90% coverage -> unknown ---

def test_fix4_single_pre_triage_state_no_observation() -> None:
    assert "observation" not in wlc.STATES
    assert wlc.STATES == {
        "under_review",
        "pending_ceo",
        "confirmed_behavior",
        "active",
        "reclassified_system_capa",
        "archived",
        "withdrawn",
    }
    sql = (ROOT / "scripts" / "hub" / "migrations" / "20270102_d011_warning_ledger.sql").read_text(encoding="utf-8")
    sql_code = "\n".join(ln for ln in sql.splitlines() if not ln.lstrip().startswith("--"))
    assert "'observation'" not in sql_code
    assert "Canonical warning states (7 total" in sql
    assert "under_review" in sql_code


def test_fix5_20_lookalikes_not_a_finding_archived_and_missing_day_coverage() -> None:
    rep = wlc.run_lookalike_20_cases(config=_cfg())
    assert rep["ok"] is True
    assert rep["lookalike_excluded"] == 18
    assert rep["controls_confirmed"] == 2
    assert rep["unknowns_preserved"] == 2

    by_no = {c["case_no"]: c for c in rep["cases"]}
    for nf_no in (4, 6, 14, 16):
        assert by_no[nf_no]["actual_class"] == "not_a_finding"
        assert by_no[nf_no]["result_state"] == "archived"
    for unk_no in (2, 12):
        assert by_no[unk_no]["actual_class"] == "unknown"
        assert by_no[unk_no]["result_state"] == "under_review"
    for ctrl_no in (11, 15):
        assert by_no[ctrl_no]["actual_class"] == "behavior"
        assert by_no[ctrl_no]["result_state"] == "confirmed_behavior"

    # Service transition: not_a_finding closes to archived with null CAPA and 0 count.
    svc = _svc()
    res = _open_and_screen(svc, "NF-4", role_key="cmo", root_cause_id=None, fault_class="not_a_finding", capa_owner=None, capa_due_at=None)
    assert res["state"] == "archived"
    assert res["capa_owner"] is None
    assert res["capa_due_at"] is None
    assert res["occurrence_count"] == 0

    # 90% coverage rule with MISSING days (no run row produced at all on 4 days out of 30).
    qid = "Q-20270102-0601-cc01"
    svc_cov = _svc({qid: _card(qid, 1)})
    _open_and_screen(svc_cov, "COV-MISS", role_key="cgo", root_cause_id="rc_cov", fault_class="behavior")
    svc_cov.activate("COV-MISS", actor_role="ceo", question_id=qid, expected_sha256=DIGEST, now_utc=T0)
    svc_cov.record_capa_completed("COV-MISS", actor_role="cawo", evidence={"ref_id": "CAPA-1"}, completed_at=T0 + timedelta(days=1))
    as_of = (T0 + timedelta(days=30)).date()
    # Only 26 days recorded; 4 days completely MISSING (no row in detector_runs).
    for d in range(26):
        svc_cov.record_detector_run("D1", as_of - timedelta(days=d), "measured")
    ev_low = svc_cov.evaluate_window("COV-MISS", actor_role="cawo", as_of_date=as_of, now_utc=T0 + timedelta(days=30))
    assert ev_low["coverage_status"] == "unknown"
    assert ev_low["outcome"] == "unknown_insufficient_detector_coverage"
    assert ev_low["state"] == "active"

    # Add the 27th day -> 27/30 = 90% -> archived.
    svc_cov.record_detector_run("D1", as_of - timedelta(days=26), "measured")
    ev_ok = svc_cov.evaluate_window("COV-MISS", actor_role="cawo", as_of_date=as_of, now_utc=T0 + timedelta(days=30))
    assert ev_ok["coverage_status"] == "sufficient"
    assert ev_ok["state"] == "archived"


def test_state_counter_tests_s1_s8_and_nullable_capa_constraints() -> None:
    srep = wlc.run_state_counter_tests_s1_s8(config=_cfg())
    assert srep["ok"] is True and srep["passed"] == 8 and srep["total"] == 8

    svc = _svc()
    obs = svc.open_observation(
        case_id="NULL-1", role_key="cmo", rule_ref="R-NULL", incident_summary="nullable under_review",
        detector_id="D2", actor_role="cawo", evidence={"ref_id": "N-1"},
        root_cause_id=None, capa_owner=None, capa_due_at=None, now_utc=T0,
    )
    assert obs["state"] == "under_review" and obs["root_cause_id"] is None
    assert "red_card_proposed_at" in obs and "red_card_eligible" not in obs and "penalty" not in obs

    with pytest.raises(ValueError, match="root_cause_id"):
        svc.confirm_behavior("NULL-1", actor_role="cawo", root_cause_id=None, now_utc=T0)
    with pytest.raises(ValueError, match="capa_owner"):
        svc.reclassify_system_capa("NULL-1", actor_role="cawo", fault_class="process", capa_owner=None, capa_due_at=DUE_14D, evidence={"ref_id": "P-1"}, now_utc=T0)
    with pytest.raises(ValueError, match="capa_due_at"):
        svc.reclassify_system_capa("NULL-1", actor_role="cawo", fault_class="process", capa_owner="cto", capa_due_at=None, evidence={"ref_id": "P-1"}, now_utc=T0)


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
    out = svc.activate(case_id, actor_role="ceo", question_id=qid, expected_sha256=DIGEST, now_utc=T0)
    assert out["state"] == "active" and out["severity"] == severity and out["window_days"] == window_days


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
        svc.activate("BAD-Q", actor_role="ceo", question_id=qid, expected_sha256=expected_sha, now_utc=T0)
    assert svc.store.get_warning("BAD-Q")["state"] == "pending_ceo"


def test_immutable_events_jsonl_tamper_and_cli_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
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

    out_path = tmp_path / "PHASE1_SYNTHETIC_REPORT.json"
    assert wl.main(["run-synthetic-suite", "--out", str(out_path)]) == 0
    rep = json.loads(out_path.read_text(encoding="utf-8"))
    assert rep["ok"] is True
    assert rep["states_count"] == 7
    assert "observation" not in rep["states"]
    assert rep["lookalike_20_cases"]["lookalike_excluded"] == 18
    assert rep["lookalike_20_cases"]["controls_confirmed"] == 2
    assert rep["lookalike_20_cases"]["unknowns_preserved"] == 2
    assert rep["state_tests_s1_s8"]["passed"] == 8
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o644
