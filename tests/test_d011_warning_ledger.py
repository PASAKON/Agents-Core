"""Offline synthetic test suite for D011 Phase 1 Blameless Warning Ledger (Q-20270102-1021-c623).

All 22+ CAWO §5 synthetic cases run strictly in memory / tmp_path with 0 real warnings issued
and 0 writes to production state/patrol/d011_warning_audit.jsonl.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
from typing import Any

import pytest

from lib import warning_ledger_core as wlc
from tools import warning_ledger as wl

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)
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


def _svc(cards: dict[str, dict[str, Any]] | None = None, *, audit_jsonl: Path | None = None) -> wlc.WarningLedgerService:
    cmap = dict(cards or {})
    return wlc.WarningLedgerService(
        wlc.InMemoryWarningStore(),
        config=wlc.load_detector_config(ROOT / "config" / "c-level-detectors.yaml"),
        audit_jsonl_path=audit_jsonl,
        card_fetcher=lambda qid: cmap[qid],
    )


def _open_and_screen(
    svc: wlc.WarningLedgerService,
    case_id: str,
    *,
    role_key: str = "cto",
    root_cause_id: str = "rc_test",
    fault_class: str,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ev = evidence if evidence is not None else {"ref_id": f"EV-{case_id}"}
    svc.open_observation(
        case_id=case_id,
        role_key=role_key,
        root_cause_id=root_cause_id,
        rule_ref="R-D011",
        incident_summary="synthetic observation record",
        capa_owner="cto",
        detector_id="cto_worker_delegation_telemetry",
        actor_role="cawo",
        evidence=ev,
        now_utc=T0,
    )
    return svc.screen_case(case_id, actor_role="cawo", fault_class=fault_class, evidence=ev, now_utc=T0)


# Cases 1-2: approval_wait (2 variants) -> 0 warning issued.
@pytest.mark.parametrize(
    ("case_id", "root_cause_id", "ev_id"),
    [
        ("AW-001", "rc_wait_red_ddl_card", "RUN-20270102-0101-aa01"),
        ("AW-002", "rc_wait_budget_tap", "RUN-20270102-0102-aa02"),
    ],
)
def test_01_02_approval_wait_zero_warning(case_id: str, root_cause_id: str, ev_id: str) -> None:
    svc = _svc()
    res = _open_and_screen(svc, case_id, root_cause_id=root_cause_id, fault_class="approval_wait", evidence={"ref_id": ev_id})
    assert res["state"] == "reclassified_system_capa"
    assert res["occurrence_count"] == 0
    assert res["issued_q_id"] is None


# Cases 3-4: quota_or_dep (2 variants) -> 0 warning issued.
@pytest.mark.parametrize(
    ("case_id", "root_cause_id", "ev_id"),
    [
        ("QD-001", "rc_host_fill_92pct", "RUN-20270102-0103-aa03"),
        ("QD-002", "rc_upstream_rate_limit", "RUN-20270102-0104-aa04"),
    ],
)
def test_03_04_quota_or_dep_zero_warning(case_id: str, root_cause_id: str, ev_id: str) -> None:
    svc = _svc()
    res = _open_and_screen(svc, case_id, root_cause_id=root_cause_id, fault_class="quota_or_dep", evidence={"ref_id": ev_id})
    assert res["state"] == "reclassified_system_capa"
    assert res["occurrence_count"] == 0


# Cases 5-7: system_gap (incl. #208 telemetry gap + UI display observation reclassified on same case_id).
@pytest.mark.parametrize(
    ("case_id", "root_cause_id", "ev_id"),
    [
        ("SG-208", "rc_208_missing_delegation_log", "PR-1497"),
        ("SG-UI1", "rc_ui_display_stale_label", "RUN-20270102-0106-bb02"),
        ("SG-PIP", "rc_broken_pipe_mapping", "RUN-20270102-0107-bb03"),
    ],
)
def test_05_07_system_gap_reclassifies_same_case_id_zero_count(case_id: str, root_cause_id: str, ev_id: str) -> None:
    svc = _svc()
    res = _open_and_screen(svc, case_id, root_cause_id=root_cause_id, fault_class="system_gap", evidence={"ref_id": ev_id})
    assert res["case_id"] == case_id
    assert res["state"] == "reclassified_system_capa"
    assert res["occurrence_count"] == 0
    kinds = [e["event_kind"] for e in svc.store.list_events(case_id=case_id)]
    assert kinds == ["observation_opened", "cawo_screened", "reclassified_system_capa"]


# Cases 8-10: ceo_issued for minor(30d), standard(60d), critical(90d).
@pytest.mark.parametrize(
    ("case_id", "opt", "severity", "window_days"),
    [
        ("CI-008", 1, "minor", 30),
        ("CI-009", 2, "standard", 60),
        ("CI-010", 3, "critical", 90),
    ],
)
def test_08_10_ceo_issued_severities_and_windows(case_id: str, opt: int, severity: str, window_days: int) -> None:
    qid = f"Q-20270102-020{opt}-aa0{opt}"
    svc = _svc({qid: _card(qid, opt)})
    _open_and_screen(svc, case_id, role_key="cmo", root_cause_id=f"rc_{severity}", fault_class="behavior")
    out = svc.activate(case_id, actor_role="coo", question_id=qid, expected_sha256=DIGEST, now_utc=T0)
    assert out["state"] == "active"
    assert out["severity"] == severity
    assert out["window_days"] == window_days
    assert out["occurrence_count"] == 1
    assert out["issued_q_id"] == qid


# Cases 11-12: forged / unanswered / non-passkey Q-card or mismatched sha256 -> hard refused.
@pytest.mark.parametrize(
    ("qid", "card", "expected_sha"),
    [
        ("Q-20270102-0211-bb01", _card("Q-20270102-0211-bb01", 1, via="mailbox_letter"), DIGEST),
        ("Q-20270102-0212-bb02", _card("Q-20270102-0212-bb02", 1, status="pending"), DIGEST),
        ("Q-20270102-0213-bb03", _card("Q-20270102-0213-bb03", 1, sha="d" * 64), DIGEST),
    ],
)
def test_11_12_forged_or_mismatched_q_card_refused(qid: str, card: dict[str, Any], expected_sha: str) -> None:
    svc = _svc({qid: card})
    _open_and_screen(svc, "BAD-Q", role_key="cmo", fault_class="behavior")
    with pytest.raises(PermissionError):
        svc.activate("BAD-Q", actor_role="coo", question_id=qid, expected_sha256=expected_sha, now_utc=T0)
    assert svc.store.get_warning("BAD-Q")["state"] == "pending_ceo"


# Cases 13-15: active dedupe + 1 -> 2 -> 3 threshold (red_card_proposed) while reclassified adds 0.
def test_13_15_active_dedupe_and_recurrence_1_2_3_red_card_threshold() -> None:
    qid = "Q-20270102-0213-cc01"
    svc = _svc({qid: _card(qid, 2)})
    _open_and_screen(svc, "REC-A", role_key="cto", root_cause_id="rc_skip_gate", fault_class="behavior")
    _open_and_screen(svc, "REC-B", role_key="cto", root_cause_id="rc_skip_gate", fault_class="behavior")
    a = svc.activate("REC-A", actor_role="coo", question_id=qid, expected_sha256=DIGEST, now_utc=T0)
    assert a["state"] == "active" and a["occurrence_count"] == 1

    # Case 13: duplicate active (role_key, root_cause_id) dedupes onto REC-A.
    dup = svc.activate("REC-B", actor_role="coo", question_id=qid, expected_sha256=DIGEST, now_utc=T0)
    assert dup["deduped"] is True and dup["case_id"] == "REC-A"

    # Reclassified system_gap adds 0!
    after_sg = svc.confirm_recurrence("REC-A", actor_role="cawo", fault_class="system_gap", evidence={"ref_id": "SG-99"}, occurred_at=T0 + timedelta(days=1))
    assert after_sg["occurrence_count"] == 1 and not after_sg["red_card_eligible"]

    # Case 14: 1 -> 2 (not yet red card eligible).
    r2 = svc.confirm_recurrence("REC-A", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "REP-2"}, occurred_at=T0 + timedelta(days=2))
    assert r2["occurrence_count"] == 2 and not r2["red_card_eligible"]

    # Case 15: 2 -> 3 (red_card_threshold == 3 triggers red_card_proposed recommendation).
    r3 = svc.confirm_recurrence("REC-A", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "REP-3"}, occurred_at=T0 + timedelta(days=3))
    assert r3["occurrence_count"] == 3 and r3["red_card_eligible"] is True
    assert "red_card_proposed" in [e["event_kind"] for e in svc.store.list_events(case_id="REC-A")]


# Cases 16-17: detector coverage < 90% holds active vs >= 90% + capa_done_at archives.
def test_16_17_detector_coverage_90pct_archive_gate() -> None:
    qid = "Q-20270102-0216-dd01"
    svc = _svc({qid: _card(qid, 1)})
    _open_and_screen(svc, "COV-1", role_key="cgo", root_cause_id="rc_cov", fault_class="behavior")
    svc.activate("COV-1", actor_role="coo", question_id=qid, expected_sha256=DIGEST, now_utc=T0)
    svc.record_capa_completed("COV-1", actor_role="cawo", evidence={"ref_id": "CAPA-1"}, completed_at=T0 + timedelta(days=1))

    as_of = (T0 + timedelta(days=30)).date()
    for d in range(26):
        svc.record_detector_run("cto_worker_delegation_telemetry", as_of - timedelta(days=d), "measured")
    for d in range(26, 30):
        svc.record_detector_run("cto_worker_delegation_telemetry", as_of - timedelta(days=d), "missing_log")
    held = svc.evaluate_window("COV-1", actor_role="cawo", as_of_date=as_of, now_utc=T0 + timedelta(days=30))
    assert held["state"] == "active"
    assert held["outcome"] == "held_insufficient_detector_coverage"
    assert held["coverage_ratio"] == round(26 / 30, 4)

    svc.record_detector_run("cto_worker_delegation_telemetry", as_of - timedelta(days=26), "measured")
    archived = svc.evaluate_window("COV-1", actor_role="cawo", as_of_date=as_of, now_utc=T0 + timedelta(days=30))
    assert archived["state"] == "archived"
    assert archived["outcome"] == "archived"
    assert archived["coverage_ratio"] == round(27 / 30, 4)


# Case 18: post-archive recurrence reopens with prior history linked and intact.
def test_18_post_archive_recurrence_reopens_with_history() -> None:
    qid = "Q-20270102-0218-ee01"
    svc = _svc({qid: _card(qid, 1)})
    _open_and_screen(svc, "REOP-1", role_key="cgo", root_cause_id="rc_reop", fault_class="behavior")
    svc.activate("REOP-1", actor_role="coo", question_id=qid, expected_sha256=DIGEST, now_utc=T0)
    svc.record_capa_completed("REOP-1", actor_role="cawo", evidence={"ref_id": "CAPA-R"}, completed_at=T0 + timedelta(days=1))
    as_of = (T0 + timedelta(days=30)).date()
    for d in range(30):
        svc.record_detector_run("cto_worker_delegation_telemetry", as_of - timedelta(days=d), "measured")
    assert svc.evaluate_window("REOP-1", actor_role="cawo", as_of_date=as_of)["state"] == "archived"

    reop = svc.confirm_recurrence("REOP-1", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "REP-NEW"}, occurred_at=T0 + timedelta(days=40))
    assert reop["state"] == "active" and reop["occurrence_count"] == 2
    kinds = [e["event_kind"] for e in svc.store.list_events(case_id="REOP-1")]
    assert "archived" in kinds and "reopened" in kinds


# Case 19: CEO withdrawal preserves full hash-chained audit trail and sets 0 count.
def test_19_ceo_withdrawal_preserves_audit_and_zero_count() -> None:
    qid_act = "Q-20270102-0219-ff01"
    qid_wd = "Q-20270102-0219-ff02"
    svc = _svc({qid_act: _card(qid_act, 2), qid_wd: _card(qid_wd, 4)})
    _open_and_screen(svc, "WD-1", role_key="cfo", root_cause_id="rc_wd", fault_class="behavior")
    svc.activate("WD-1", actor_role="coo", question_id=qid_act, expected_sha256=DIGEST, now_utc=T0)
    wd = svc.withdraw("WD-1", actor_role="coo", question_id=qid_wd, expected_sha256=DIGEST, evidence={"ref_id": "NEW-EV"}, now_utc=T0 + timedelta(days=1))
    assert wd["state"] == "withdrawn"
    assert wd["occurrence_count"] == 0
    assert wd["red_card_eligible"] is False
    ok_chain, reason = wlc.verify_hash_chain(svc.store.list_events())
    assert ok_chain is True and reason == "ok"


# Case 20: immutable event mutation and JSONL symlink/tamper detection.
def test_20_immutable_events_and_jsonl_mirror_tamper_detection(tmp_path: Path) -> None:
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

    # Tamper a line -> verify_jsonl_mirror catches it!
    rows = [json.loads(ln) for ln in mirror.read_text(encoding="utf-8").splitlines() if ln.strip()]
    rows[1]["fault_class"] = "behavior"
    mirror.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    ok_bad, _, reason_bad = wlc.verify_jsonl_mirror(mirror)
    assert ok_bad is False and "mismatch" in reason_bad

    # Symlink mirror refused!
    link = tmp_path / "sym.jsonl"
    link.symlink_to(mirror)
    with pytest.raises(OSError):
        wlc.append_jsonl_mirror(link, rows[0])


# Case 21: audited lane self-edit refused (including cos -> coo alias), read-only show allowed.
def test_21_audited_lane_self_edit_refused_and_readonly_allowed(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    svc = _svc()
    _open_and_screen(svc, "SELF-1", role_key="coo", fault_class="unknown")
    for actor in ("coo", "cos"):
        with pytest.raises(PermissionError, match="self_edit_forbidden"):
            svc.screen_case("SELF-1", actor_role=actor, fault_class="system_gap", evidence={"ref_id": "X"})
        with pytest.raises(PermissionError, match="self_edit_forbidden"):
            svc.evaluate_window("SELF-1", actor_role=actor, as_of_date=date(2027, 2, 1))
    assert len(svc.show(role_key="coo")) == 1

    # CLI --all refused for audited non-privileged lane.
    monkeypatch.setenv("CXO_ROLE", "cmo")
    assert wl.main(["show", "--all"]) == 1
    assert "permitted only for" in capsys.readouterr().out


# Case 22: PII / customer handles / emails / phones / long digit runs / secret prefixes refused.
@pytest.mark.parametrize(
    "bad_ev",
    [
        {"customer": "@private_trader"},
        {"email": "user@example.com"},
        {"phone": "081-234-5678"},
        {"account": "1234567890"},
        {"tok": "sk" + "-abc123456"},
        {"prose": "x" * 201},
    ],
)
def test_22_pii_and_tokens_refused_before_write(bad_ev: dict[str, Any]) -> None:
    svc = _svc()
    with pytest.raises(ValueError):
        svc.open_observation(
            case_id="PII-1",
            role_key="cto",
            root_cause_id="rc_pii",
            rule_ref="R-PII",
            incident_summary="pii test",
            capa_owner="cto",
            detector_id="cto_worker_delegation_telemetry",
            actor_role="cawo",
            evidence=bad_ev,
            now_utc=T0,
        )
    assert svc.store.list_warnings() == []


def test_ddl_config_and_synthetic_report_cli(tmp_path: Path) -> None:
    cfg = wlc.load_detector_config(ROOT / "config" / "c-level-detectors.yaml")
    assert cfg["enabled"] is False
    assert cfg["red_card_threshold"] == 3
    assert cfg["min_coverage_ratio"] == 0.90

    sql = (ROOT / "scripts" / "hub" / "migrations" / "20270102_d011_warning_ledger.sql").read_text(encoding="utf-8")
    for snippet in (
        "CREATE TABLE IF NOT EXISTS c_level_warnings",
        "reclassified_system_capa",
        "idx_c_level_warnings_active_dedupe",
        "forbid_c_level_warning_events_mutation",
        "immutable_warning_audit_row",
        "CREATE TABLE IF NOT EXISTS c_level_detector_runs",
    ):
        assert snippet in sql

    out_path = tmp_path / "PHASE1_SYNTHETIC_REPORT.json"
    assert wl.main(["run-synthetic-suite", "--out", str(out_path)]) == 0
    rep = json.loads(out_path.read_text(encoding="utf-8"))
    assert rep["ok"] is True
    assert rep["total_cases"] == 22
    assert rep["passed_cases"] == 22
    assert rep["real_warnings_issued"] == 0
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o644
